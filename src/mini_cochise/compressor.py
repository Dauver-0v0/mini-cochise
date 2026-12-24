"""Context compressor with evidence-traceability enforcement (S6)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from pydantic import Field, JsonValue, ValidationError

from .kb import KnowledgeBase
from .llm_client import LLMClient, LLMClientError, LLMConfigurationError, LLMUsage
from .models import StrictModel

DEFAULT_COMPRESSOR_PROMPT_PATH = (
    Path(__file__).resolve().parent / "prompts" / "compressor.md"
)


class CompressorError(RuntimeError):
    """Raised when the compressor prompt cannot be loaded."""


class CompressedFact(StrictModel):
    type: str
    value: JsonValue
    evidence_event: str = Field(min_length=1)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class CompressedAttempt(StrictModel):
    tool: str
    args: dict[str, JsonValue] = Field(default_factory=dict)
    result: str = ""
    error: str | None = None
    evidence_event: str = Field(min_length=1)


class CompressorOutput(StrictModel):
    facts: list[CompressedFact] = Field(default_factory=list)
    failed_attempts: list[CompressedAttempt] = Field(default_factory=list)
    next_hints: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


class CompressionResult(StrictModel):
    output: CompressorOutput
    usage: LLMUsage = Field(default_factory=LLMUsage)
    model: str | None = None
    dropped_facts: int = Field(default=0, ge=0)
    dropped_attempts: int = Field(default=0, ge=0)
    fallback_used: bool = False
    error: str | None = None


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def _parse_json_object(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    payload = json.loads(stripped)
    if not isinstance(payload, dict):
        raise ValueError("compressor output must be a JSON object")
    return payload


def _valid_ids(kb: KnowledgeBase, extra: set[str] | None) -> set[str]:
    valid = set(extra or set())
    valid.update(fact.evidence_event for fact in kb.facts)
    valid.update(attempt.evidence_event for attempt in kb.attempts)
    valid.update(summary.evidence_event for summary in kb.summaries)
    return {value for value in valid if value}


class Compressor:
    def __init__(
        self,
        client: LLMClient,
        *,
        prompt_path: Path | str = DEFAULT_COMPRESSOR_PROMPT_PATH,
    ) -> None:
        self.client = client
        self.prompt_path = Path(prompt_path)
        try:
            self.system_prompt = self.prompt_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CompressorError(
                f"compressor prompt is not readable: {self.prompt_path}"
            ) from exc
        if not self.system_prompt.strip():
            raise CompressorError(f"compressor prompt is empty: {self.prompt_path}")

    @staticmethod
    def _deterministic(
        kb: KnowledgeBase, valid: set[str]
    ) -> tuple[CompressorOutput, int, int]:
        facts: list[CompressedFact] = []
        dropped_facts = 0
        seen_facts: set[str] = set()
        for fact in kb.facts:
            if fact.evidence_event not in valid:
                dropped_facts += 1
                continue
            key = json.dumps(
                [fact.type, fact.value],
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
            if key in seen_facts:
                continue
            seen_facts.add(key)
            facts.append(
                CompressedFact(
                    type=fact.type,
                    value=fact.value,
                    evidence_event=fact.evidence_event,
                    confidence=fact.confidence,
                )
            )
        attempts: list[CompressedAttempt] = []
        dropped_attempts = 0
        for attempt in kb.unique_failed_attempts():
            if attempt.evidence_event not in valid:
                dropped_attempts += 1
                continue
            attempts.append(
                CompressedAttempt(
                    tool=attempt.tool,
                    args=attempt.args,
                    result=attempt.result,
                    error=attempt.error,
                    evidence_event=attempt.evidence_event,
                )
            )
        hints = (
            ["Try a new argument or hypothesis for the failed actions listed."]
            if attempts
            else []
        )
        return (
            CompressorOutput(
                facts=facts,
                failed_attempts=attempts,
                next_hints=hints,
                open_questions=[],
            ),
            dropped_facts,
            dropped_attempts,
        )

    def compress(
        self,
        kb: KnowledgeBase,
        *,
        goal: str = "",
        valid_evidence_ids: set[str] | None = None,
    ) -> CompressionResult:
        valid = _valid_ids(kb, valid_evidence_ids)
        if self.client.mock:
            output, dropped_facts, dropped_attempts = self._deterministic(kb, valid)
            return CompressionResult(
                output=output,
                model="mock/compressor",
                dropped_facts=dropped_facts,
                dropped_attempts=dropped_attempts,
            )

        context = {
            "goal": goal,
            "facts": [fact.model_dump() for fact in kb.facts],
            "failed_attempts": [
                attempt.model_dump() for attempt in kb.unique_failed_attempts()
            ],
            "recent_summaries": [
                summary.model_dump() for summary in kb.recent_summaries(3)
            ],
            "candidate_proofs": [
                {"status": candidate.status, "source": candidate.source}
                for candidate in kb.candidate_proofs
            ],
            "valid_evidence_ids": sorted(valid),
        }
        messages = [
            {"role": "system", "content": self.system_prompt},
            {
                "role": "user",
                "content": (
                    "Compress this KB for the Planner. Preserve evidence_event IDs.\n\n"
                    + json.dumps(context, ensure_ascii=False, indent=2)
                ),
            },
        ]
        response = None
        try:
            response = self.client.complete(
                "compressor",
                messages,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            payload = _parse_json_object(response.text)
            parsed = CompressorOutput.model_validate(payload)
        except (LLMConfigurationError, LLMClientError, ValueError, ValidationError) as exc:
            output, dropped_facts, dropped_attempts = self._deterministic(kb, valid)
            return CompressionResult(
                output=output,
                # A provider response that arrived but failed validation still
                # consumed tokens/cost; keep its usage in the fallback result so
                # the controller budget does not under-count it.
                usage=response.usage if response is not None else LLMUsage(),
                model=response.model if response is not None else None,
                dropped_facts=dropped_facts,
                dropped_attempts=dropped_attempts,
                fallback_used=True,
                error=str(exc)[:500],
            )

        facts: list[CompressedFact] = []
        seen_facts: set[str] = set()
        dropped_facts = 0
        for fact in parsed.facts:
            if fact.evidence_event not in valid:
                dropped_facts += 1
                continue
            key = json.dumps(
                [fact.type, fact.value],
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
            if key in seen_facts:
                continue
            seen_facts.add(key)
            facts.append(fact)

        attempts: list[CompressedAttempt] = []
        seen_attempts: set[str] = set()
        dropped_attempts = 0
        for attempt in parsed.failed_attempts:
            if attempt.evidence_event not in valid:
                dropped_attempts += 1
                continue
            key = json.dumps(
                {"tool": attempt.tool, "args": attempt.args},
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
            if key in seen_attempts:
                continue
            seen_attempts.add(key)
            attempts.append(attempt)

        output = CompressorOutput(
            facts=facts,
            failed_attempts=attempts,
            next_hints=parsed.next_hints,
            open_questions=parsed.open_questions,
        )
        return CompressionResult(
            output=output,
            usage=response.usage,
            model=response.model,
            dropped_facts=dropped_facts,
            dropped_attempts=dropped_attempts,
        )
