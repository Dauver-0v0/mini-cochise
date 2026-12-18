"""Validated data models shared by the planner, executor, controller and logger."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StrictModel(BaseModel):
    """Base model: unknown fields and whitespace-only strings are rejected."""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=True,
    )


def _unique_non_empty(values: list[str]) -> list[str]:
    cleaned = [value for value in values if value]
    if len(cleaned) != len(values):
        raise ValueError("list items must be non-empty")
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("list items must be unique")
    return cleaned


class VerifierSpec(StrictModel):
    type: Literal["sha256"]
    file: str = Field(min_length=1)


class TaskManifest(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    title: str = Field(min_length=1)
    category: str = Field(min_length=1)
    difficulty: Literal["easy", "medium", "hard"]
    description: str = Field(min_length=1)
    entry: str = Field(min_length=1)
    materials: list[str] = Field(min_length=1)
    allowed_tools: list[str] = Field(min_length=1)
    verifier: VerifierSpec
    source: str = Field(min_length=1)
    max_steps: int = Field(ge=1, le=200)

    @field_validator("materials", "allowed_tools")
    @classmethod
    def _clean_list(cls, values: list[str]) -> list[str]:
        return _unique_non_empty(values)


class PlannerTaskSpec(StrictModel):
    goal: str = Field(min_length=1)
    hypothesis: str = Field(min_length=1)
    allowed_tools: list[str] = Field(min_length=1)
    max_executor_steps: int = Field(ge=1, le=100)
    success_criteria: str = Field(min_length=1)

    @field_validator("allowed_tools")
    @classmethod
    def _clean_tools(cls, values: list[str]) -> list[str]:
        return _unique_non_empty(values)


class ToolCall(StrictModel):
    tool: str = Field(min_length=1)
    args: dict[str, JsonValue] = Field(default_factory=dict)


class ToolResult(StrictModel):
    tool: str = Field(min_length=1)
    ok: bool
    output: JsonValue = None
    error: str | None = None


class ExecutionResult(StrictModel):
    status: Literal["done", "incomplete", "failed", "timeout", "max_steps", "error"]
    findings: list[str] = Field(default_factory=list)
    attempts: list[ToolResult] = Field(default_factory=list)
    summary: str = ""
    needs_planner: bool = True


class RunState(StrictModel):
    run_id: str = Field(min_length=1)
    task_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    status: Literal["running", "succeeded", "failed", "budget_exhausted"] = "running"
    planner_rounds: int = Field(default=0, ge=0)
    steps_used: int = Field(default=0, ge=0)
    tokens_used: int = Field(default=0, ge=0)
    elapsed_s: float = Field(default=0.0, ge=0)
    started_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


EventName = Literal[
    "run_start",
    "planner",
    "task_start",
    "tool_call",
    "tool_result",
    "kb_update",
    "llm_call",
    "verifier",
    "task_end",
    "run_end",
]


class Event(StrictModel):
    ts: datetime = Field(default_factory=_utc_now)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    event: EventName
    agent: Literal["planner", "executor", "controller", "system"] | None = None
    model: str | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    cost: float | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(default=None, ge=0)
    tool: str | None = None
    args_summary: str | None = None
    result_summary: str | None = None


class VerificationResult(StrictModel):
    status: Literal["accepted", "rejected"]
    reason: str = Field(min_length=1)

    @property
    def accepted(self) -> bool:
        return self.status == "accepted"
