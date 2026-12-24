"""Knowledge Base with query, persistence and compact context helpers (S5/S6)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, JsonValue

from .models import StrictModel
from .storage import redact_value


class Fact(StrictModel):
    id: str
    type: str
    value: JsonValue
    evidence_event: str = Field(min_length=1)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class Attempt(StrictModel):
    id: str
    task_id: str
    tool: str
    args: dict[str, JsonValue]
    result: str
    error: str | None = None
    evidence_event: str = Field(min_length=1)


class CandidateProof(StrictModel):
    value: str
    source: str
    status: Literal["pending", "accepted", "rejected"] = "pending"


class Summary(StrictModel):
    id: str
    text: str
    evidence_event: str = Field(min_length=1)


class KnowledgeBase(StrictModel):
    run_id: str
    task_id: str
    facts: list[Fact] = Field(default_factory=list)
    attempts: list[Attempt] = Field(default_factory=list)
    candidate_proofs: list[CandidateProof] = Field(default_factory=list)
    summaries: list[Summary] = Field(default_factory=list)

    def add_fact(
        self,
        *,
        type: str,
        value: JsonValue,
        evidence_event: str,
        confidence: float = 0.5,
    ) -> Fact:
        fact = Fact(
            id=f"F{len(self.facts) + 1}",
            type=type,
            value=value,
            evidence_event=evidence_event,
            confidence=confidence,
        )
        self.facts.append(fact)
        return fact

    def add_attempt(
        self,
        *,
        tool: str,
        args: dict[str, JsonValue],
        result: str,
        error: str | None,
        evidence_event: str,
    ) -> Attempt:
        attempt = Attempt(
            id=f"A{len(self.attempts) + 1}",
            task_id=self.task_id,
            tool=tool,
            # KB snapshots are persisted on disk; never store raw credentials
            # that may have been placed in tool arguments (Authorization,
            # Cookie, tokens, passwords, proofs...).
            args=redact_value(dict(args)),
            result=result,
            error=error,
            evidence_event=evidence_event,
        )
        self.attempts.append(attempt)
        return attempt

    def add_candidate_proof(
        self,
        *,
        value: str,
        source: str,
        status: Literal["pending", "accepted", "rejected"] = "pending",
    ) -> CandidateProof:
        for existing in self.candidate_proofs:
            if existing.value == value:
                existing.status = status
                return existing
        candidate = CandidateProof(value=value, source=source, status=status)
        self.candidate_proofs.append(candidate)
        return candidate

    def set_candidate_status(
        self,
        value: str,
        status: Literal["pending", "accepted", "rejected"],
    ) -> CandidateProof | None:
        updated: CandidateProof | None = None
        for candidate in self.candidate_proofs:
            if candidate.value == value:
                candidate.status = status
                updated = candidate
        return updated

    def add_summary(self, *, text: str, evidence_event: str) -> Summary:
        summary = Summary(
            id=f"S{len(self.summaries) + 1}",
            text=text[:1000],
            evidence_event=evidence_event,
        )
        self.summaries.append(summary)
        return summary

    @staticmethod
    def attempt_signature(tool: str, args: dict[str, JsonValue]) -> str:
        payload = json.dumps(
            {"tool": tool, "args": args},
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def count_identical_attempts(self, tool: str, args: dict[str, JsonValue]) -> int:
        return sum(1 for attempt in self.attempts if attempt.tool == tool and attempt.args == args)

    @staticmethod
    def _matches_keyword(payload: object, keyword: str | None) -> bool:
        if not keyword:
            return True
        text = json.dumps(payload, ensure_ascii=False, default=str).lower()
        return keyword.lower() in text

    def query_facts(
        self,
        *,
        fact_type: str | None = None,
        keyword: str | None = None,
        limit: int | None = None,
    ) -> list[Fact]:
        items = [
            fact
            for fact in self.facts
            if (fact_type is None or fact.type == fact_type)
            and self._matches_keyword(fact.model_dump(), keyword)
        ]
        if limit is not None:
            items = items[-limit:]
        return items

    def query_attempts(
        self,
        *,
        tool: str | None = None,
        keyword: str | None = None,
        failed_only: bool = False,
        limit: int | None = None,
    ) -> list[Attempt]:
        items = [
            attempt
            for attempt in self.attempts
            if (tool is None or attempt.tool == tool)
            and (not failed_only or attempt.error is not None)
            and self._matches_keyword(attempt.model_dump(), keyword)
        ]
        if limit is not None:
            items = items[-limit:]
        return items

    def recent_facts(self, count: int = 5) -> list[Fact]:
        return self.facts[-max(0, count) :] if count > 0 else []

    def recent_attempts(self, count: int = 5) -> list[Attempt]:
        return self.attempts[-max(0, count) :] if count > 0 else []

    def recent_summaries(self, count: int = 3) -> list[Summary]:
        return self.summaries[-max(0, count) :] if count > 0 else []

    def unique_failed_attempts(self, limit: int | None = None) -> list[Attempt]:
        seen: set[str] = set()
        unique: list[Attempt] = []
        for attempt in self.attempts:
            if attempt.error is None:
                continue
            signature = self.attempt_signature(attempt.tool, attempt.args)
            if signature in seen:
                continue
            seen.add(signature)
            unique.append(attempt)
        if limit is not None:
            unique = unique[-limit:]
        return unique

    def summary(self, *, max_facts: int = 10, max_failures: int = 5) -> dict[str, JsonValue]:
        return self.planner_context(max_facts=max_facts, max_failures=max_failures)

    def planner_context(
        self,
        *,
        goal: str = "",
        max_summaries: int = 3,
        max_facts: int = 20,
        max_failures: int = 5,
    ) -> dict[str, JsonValue]:
        return {
            "goal": goal,
            "recent_summaries": [
                summary.model_dump() for summary in self.recent_summaries(max_summaries)
            ],
            "verified_facts": [fact.model_dump() for fact in self.recent_facts(max_facts)],
            "failed_attempts": [
                attempt.model_dump()
                for attempt in self.unique_failed_attempts(max_failures)
            ],
            "candidate_proofs": [
                {"status": candidate.status, "source": candidate.source}
                for candidate in self.candidate_proofs
            ],
            "counts": {
                "facts": len(self.facts),
                "attempts": len(self.attempts),
                "candidate_proofs": len(self.candidate_proofs),
                "summaries": len(self.summaries),
            },
        }

    def executor_context(
        self,
        *,
        goal: str = "",
        max_facts: int = 5,
        max_failures: int = 3,
    ) -> dict[str, JsonValue]:
        return {
            "goal": goal,
            "relevant_facts": [fact.model_dump() for fact in self.recent_facts(max_facts)],
            "failed_attempts": [
                attempt.model_dump()
                for attempt in self.unique_failed_attempts(max_failures)
            ],
            "candidate_proofs": [
                {"status": candidate.status, "source": candidate.source}
                for candidate in self.candidate_proofs
            ],
            "counts": {
                "facts": len(self.facts),
                "attempts": len(self.attempts),
                "candidate_proofs": len(self.candidate_proofs),
            },
        }

    def save(self, path: Path | str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> "KnowledgeBase":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))
