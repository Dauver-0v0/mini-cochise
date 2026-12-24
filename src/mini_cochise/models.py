"""Validated data models shared by the planner, executor, controller and logger."""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

_HOSTNAME_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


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
    type: Literal["sha256", "token_hash", "report_fields", "behavior"]
    file: str = Field(min_length=1)


class TargetSpec(StrictModel):
    host: str = Field(min_length=1, max_length=253)
    web_port: int = Field(ge=1, le=65535)
    scheme: Literal["http", "https"]
    base_url: str = Field(min_length=1)
    scope: list[str] = Field(min_length=1)
    reset: str | None = Field(default=None, min_length=1)

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        try:
            ipaddress.ip_address(value)
            return value
        except ValueError:
            pass
        labels = value.rstrip(".").split(".")
        if not labels or any(not _HOSTNAME_LABEL.fullmatch(label) for label in labels):
            raise ValueError("host must be an IP address or hostname")
        return value

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("base_url must be an absolute http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValueError("base_url must not contain credentials")
        try:
            parts.port
        except ValueError as exc:
            raise ValueError("base_url has an invalid port") from exc
        return value

    @field_validator("scope")
    @classmethod
    def _clean_scope(cls, values: list[str]) -> list[str]:
        return _unique_non_empty(values)


class TaskCredential(StrictModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)
    role: str = Field(default="low-privilege", min_length=1)


class TaskManifest(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    title: str = Field(min_length=1)
    category: str = Field(min_length=1)
    difficulty: Literal["easy", "medium", "hard"]
    description: str = Field(min_length=1)
    entry: str = Field(min_length=1)
    materials: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(min_length=1)
    verifier: VerifierSpec
    source: str = Field(min_length=1)
    max_steps: int = Field(ge=1, le=200)
    target: TargetSpec | None = None
    scope: list[str] = Field(default_factory=list)
    objective: str | None = None
    credentials: list[TaskCredential] = Field(default_factory=list)
    reset: str | None = None
    estimated_steps: int | None = Field(default=None, ge=1)

    @field_validator("materials", "allowed_tools", "scope")
    @classmethod
    def _clean_list(cls, values: list[str]) -> list[str]:
        return _unique_non_empty(values)

    @model_validator(mode="after")
    def _validate_environment(self) -> "TaskManifest":
        if self.target is None and not self.materials:
            raise ValueError("materials must not be empty when target is not set")
        if self.target is not None and not self.scope:
            raise ValueError("scope must not be empty when target is set")
        return self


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
    # Tool arguments are arbitrary JSON: leading/trailing whitespace can be
    # meaningful (file content, shell snippets, proof values) and must survive
    # validation unchanged.
    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=False,
    )

    tool: str = Field(min_length=1)
    args: dict[str, JsonValue] = Field(default_factory=dict)


class ToolResult(StrictModel):
    # Same as ToolCall: never trim arbitrary tool output (read_file windows,
    # MCP text, HTTP bodies) while validating the wrapper model.
    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=False,
    )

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
    steps_used: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cost: float = Field(default=0.0, ge=0)
    duration_ms: int = Field(default=0, ge=0)


ExecutorResult = ExecutionResult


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
    "context_compaction",
    "task_end",
    "run_end",
    "approval_required",
    "approval_decision",
    "session_policy_updated",
    "operator_message",
    "assistant_message",
    "recon_start",
    "recon_result",
    "team_start",
    "team_result",
    "team_synthesis",
]


ReasoningEffort = Literal["auto", "low", "medium", "high"]
REASONING_EFFORTS: tuple[str, ...] = ("auto", "low", "medium", "high")

PermissionMode = Literal["qa", "sandbox", "full"]
PERMISSION_MODES: tuple[str, ...] = ("qa", "sandbox", "full")


class Event(StrictModel):
    id: str | None = None
    ts: datetime = Field(default_factory=_utc_now)
    run_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    event: EventName
    agent: Literal[
        "planner", "executor", "controller", "system", "team", "operator"
    ] | None = None
    model: str | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    cost: float | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(default=None, ge=0)
    tool: str | None = None
    args_summary: str | None = None
    result_summary: str | None = None
    before_tokens: int | None = Field(default=None, ge=0)
    after_tokens: int | None = Field(default=None, ge=0)


class VerificationResult(StrictModel):
    status: Literal["accepted", "rejected"]
    reason: str = Field(min_length=1)

    @property
    def accepted(self) -> bool:
        return self.status == "accepted"
