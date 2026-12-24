"""Planner: turns a task and compact context into a validated PlannerTaskSpec (S4)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, JsonValue, ValidationError

from .llm_client import (
    LLMClient,
    LLMClientError,
    LLMConfigurationError,
    LLMUsage,
)
from .models import PlannerTaskSpec, StrictModel, TaskManifest
from .skills_store import normalize_skill_context

DEFAULT_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "planner.md"
CUSTOM_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "planner_custom.md"
CUSTOM_TASK_CATEGORY = "custom-red-team"


class PlannerError(RuntimeError):
    """Raised when planner prompt or configuration cannot be loaded."""


class PlannerBudget(StrictModel):
    remaining_steps: int = Field(default=25, ge=0)
    remaining_tokens: int = Field(default=120000, ge=0)
    remaining_seconds: float = Field(default=900.0, ge=0)


class PlannerResult(StrictModel):
    status: Literal["ok", "format_error", "llm_error"]
    task_spec: PlannerTaskSpec | None = None
    error: str | None = None
    model: str | None = None
    attempts: int = Field(default=0, ge=0)
    usage: LLMUsage = Field(default_factory=LLMUsage)


def _repair_prompt(error: str) -> str:
    return (
        "Your previous response was not a valid PlannerTaskSpec. "
        f"Validation error: {error}\n"
        "Return ONLY one JSON object with exactly these fields: "
        "goal (string), hypothesis (string), allowed_tools (non-empty list of "
        "strings from the task's allowed_tools), "
        "max_executor_steps (integer 1-100), "
        "success_criteria (string). Do not include markdown fences or extra text."
    )


class Planner:
    """Produce one validated PlannerTaskSpec per planning call.

    The Planner only receives the task description, compact KB summary and
    remaining budget. It never executes tools and never sees full run history.
    """

    def __init__(
        self,
        client: LLMClient,
        *,
        prompt_path: Path | str | None = None,
    ) -> None:
        self.client = client
        self._explicit_prompt = prompt_path is not None
        self.prompt_path = Path(prompt_path) if prompt_path is not None else DEFAULT_PROMPT_PATH
        try:
            self.system_prompt = self.prompt_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise PlannerError(f"planner prompt is not readable: {self.prompt_path}") from exc
        if not self.system_prompt.strip():
            raise PlannerError(f"planner prompt is empty: {self.prompt_path}")
        self._custom_prompt: str | None = None

    def system_prompt_for(self, task: TaskManifest) -> str:
        if self._explicit_prompt or task.category != CUSTOM_TASK_CATEGORY:
            return self.system_prompt
        if self._custom_prompt is None:
            try:
                text = CUSTOM_PROMPT_PATH.read_text(encoding="utf-8")
            except OSError as exc:
                raise PlannerError(
                    f"planner prompt is not readable: {CUSTOM_PROMPT_PATH}"
                ) from exc
            if not text.strip():
                raise PlannerError(f"planner prompt is empty: {CUSTOM_PROMPT_PATH}")
            self._custom_prompt = text
        return self._custom_prompt

    def build_messages(
        self,
        task: TaskManifest,
        *,
        kb_summary: str | dict[str, JsonValue] = "",
        budget: PlannerBudget | None = None,
        external_tools: list[dict[str, Any]] | None = None,
        skills: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, str]]:
        budget = budget or PlannerBudget()
        task_payload: dict[str, object] = {
            "id": task.id,
            "title": task.title,
            "description": task.description,
            "allowed_tools": task.allowed_tools,
            "max_steps": task.max_steps,
        }
        if task.objective:
            task_payload["objective"] = task.objective
        if task.credentials:
            task_payload["credentials"] = [
                credential.model_dump() for credential in task.credentials
            ]
        if task.target is not None:
            task_payload["entry"] = task.entry
            task_payload["target"] = task.target.model_dump()
            task_payload["scope"] = task.scope
        skill_context = normalize_skill_context(skills)
        if skill_context and isinstance(kb_summary, dict) and "skills" in kb_summary:
            # Avoid duplicating the same skill context (Controller supplies both).
            kb_summary = {
                key: value for key, value in kb_summary.items() if key != "skills"
            }
        context = {
            "task": task_payload,
            "kb_summary": kb_summary,
            "remaining_budget": budget.model_dump(),
            "reasoning_effort": getattr(self.client, "reasoning_effort", "auto"),
        }
        if skill_context:
            context["skills"] = skill_context
        if external_tools:
            context["external_tools"] = external_tools
        return [
            {"role": "system", "content": self.system_prompt_for(task)},
            {
                "role": "user",
                "content": (
                    "Plan the next minimal verifiable step for this authorized task.\n\n"
                    "Context:\n"
                    + json.dumps(context, ensure_ascii=False, indent=2)
                ),
            },
        ]

    @staticmethod
    def _parse_spec(text: str) -> PlannerTaskSpec:
        stripped = text.strip()
        if stripped.startswith("```"):
            lines = stripped.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            stripped = "\n".join(lines).strip()
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"not valid JSON: {exc.msg}") from exc
        if not isinstance(payload, dict):
            raise ValueError("Planner output must be a JSON object")
        return PlannerTaskSpec.model_validate(payload)

    @staticmethod
    def _validate_spec_tools(
        spec: PlannerTaskSpec,
        task: TaskManifest,
        external_names: set[str] | None = None,
    ) -> None:
        # The task manifest is the hard upper bound. External tools may only be
        # used when the session manifest already granted them, so enabled
        # plugins can never expand a session's tool whitelist.
        allowed = set(task.allowed_tools)
        if external_names:
            allowed |= set(external_names) & set(task.allowed_tools)
        if task.category == CUSTOM_TASK_CATEGORY:
            allowed.add("finish_task")
        unknown = [tool for tool in spec.allowed_tools if tool not in allowed]
        if unknown:
            raise ValueError(
                "allowed_tools contains tools outside the task manifest: "
                + ", ".join(unknown)
            )
        if (
            task.category != CUSTOM_TASK_CATEGORY
            and "submit_proof" in allowed
            and "submit_proof" not in spec.allowed_tools
        ):
            raise ValueError(
                "allowed_tools must include submit_proof because the task can submit an access proof"
            )

    @staticmethod
    def _mock_payload(task: TaskManifest, budget: PlannerBudget) -> str:
        preferred = [
            tool for tool in ("read_file", "submit_proof", "run_shell")
            if tool in task.allowed_tools
        ]
        tools = preferred[:2] or list(task.allowed_tools[:2])
        steps = max(1, min(3, task.max_steps, max(1, budget.remaining_steps)))
        return json.dumps(
            {
                "goal": f"Recover and submit the access proof for {task.id}.",
                "hypothesis": "The task workspace can be inspected with the allowed local tools.",
                "allowed_tools": tools,
                "max_executor_steps": steps,
                "success_criteria": "The local verifier accepts the submitted access proof.",
            },
            ensure_ascii=False,
        )

    def plan(
        self,
        task: TaskManifest,
        *,
        kb_summary: str | dict[str, JsonValue] = "",
        budget: PlannerBudget | None = None,
        external_tools: list[dict[str, Any]] | None = None,
        skills: list[dict[str, Any]] | None = None,
    ) -> PlannerResult:
        budget = budget or PlannerBudget()
        messages = self.build_messages(
            task,
            kb_summary=kb_summary,
            budget=budget,
            external_tools=external_tools,
            skills=skills,
        )
        external_names = {
            str(item.get("name"))
            for item in external_tools or []
            if isinstance(item, dict) and item.get("name")
        }
        totals = LLMUsage()
        last_model: str | None = None

        for attempt in range(1, 3):
            mock_response = None
            if self.client.mock and self.client.mock_handler is None:
                mock_response = self._mock_payload(task, budget)
            try:
                response = self.client.complete(
                    "planner",
                    messages,
                    temperature=0.0,
                    response_format={"type": "json_object"},
                    mock_response=mock_response,
                )
            except LLMConfigurationError:
                raise
            except LLMClientError as exc:
                return PlannerResult(
                    status="llm_error",
                    error=str(exc),
                    model=last_model,
                    attempts=attempt,
                    usage=totals,
                )

            totals = LLMUsage(
                prompt_tokens=totals.prompt_tokens + response.usage.prompt_tokens,
                completion_tokens=totals.completion_tokens + response.usage.completion_tokens,
                total_tokens=totals.total_tokens + response.usage.total_tokens,
                cost=totals.cost + response.usage.cost,
                duration_ms=totals.duration_ms + response.usage.duration_ms,
            )
            last_model = response.model
            try:
                spec = self._parse_spec(response.text)
                self._validate_spec_tools(spec, task, external_names)
            except (ValueError, ValidationError) as exc:
                error = f"invalid PlannerTaskSpec JSON: {exc}"
                if attempt == 2:
                    return PlannerResult(
                        status="format_error",
                        error=error,
                        model=last_model,
                        attempts=attempt,
                        usage=totals,
                    )
                messages = messages + [
                    {"role": "assistant", "content": response.text},
                    {"role": "user", "content": _repair_prompt(error)},
                ]
                continue
            return PlannerResult(
                status="ok",
                task_spec=spec,
                model=last_model,
                attempts=attempt,
                usage=totals,
            )

        return PlannerResult(
            status="format_error",
            error="planner retry loop ended unexpectedly",
            model=last_model,
            attempts=2,
            usage=totals,
        )
