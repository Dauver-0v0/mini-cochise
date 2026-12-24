"""FastAPI session API and SSE event stream (S11)."""

from __future__ import annotations

import asyncio
import csv
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from pydantic import BaseModel, ConfigDict, Field

from .analysis import collect_run_metrics, replay_file
from .assets import AssetExtractor, AssetObservation, AssetRegistry
from .controller import run_task
from .graph import build_session_graph, merge_graphs
from .lab import (
    ATTACKER_WORKSPACE,
    PROJECT_ROOT,
    CommandTimeout,
    LabError,
    LabLog,
    VmLabConfig,
    VmLabEnvironment,
    execution_mode_from_env,
    host_shell_enabled,
    host_workspace_root,
    resolve_host_curl,
)
from .llm_client import LLMClient, LLMConfig
from .models import (
    Event,
    PermissionMode,
    ReasoningEffort,
    TargetSpec,
    TaskManifest,
    VerifierSpec,
)
from .projects import ProjectBudgetExceeded, ProjectError
from .reporting import (
    build_final_message,
    build_memory_text,
    deterministic_answer,
    generate_project_report,
    generate_report,
    save_report,
)
from .run_config import RunConfig, RunConfigError
from .sessions import (
    ACTIVE_STATUSES,
    ProjectActiveError,
    SessionActiveError,
    SessionManager,
    SessionState,
)
from .session_store import SessionStore
from .settings_store import (
    BUILTIN_TOOL_NAMES,
    ROLES,
    SettingsError,
    SettingsStore,
)
from .mcp_service import McpValidationError
from .skills_store import SkillError, SkillSelectionError
from . import storage_paths
from . import migration
from .tasks import TASKS_DIR, ManifestError, load_task, load_tasks
from .tools import TOOL_NAMES, ToolRegistry, is_url_in_scope
from .tools.registry import (
    DEFAULT_ATTACKER_CONTAINER,
    MAX_HTTP_TIMEOUT_S,
    MAX_SHELL_TIMEOUT_S,
    PIVOT_TOOL_NAMES,
    PLUGIN_META_TOOL_NAMES,
)
from .tool_onboarding import GitHubDiscoveryError, GitHubToolService
from . import __version__

SessionMode = Literal["mock", "live"]
SessionStatus = Literal["pending", "running", "stopping", "completed", "failed", "stopped"]
TERMINAL_STATUSES = {"completed", "failed", "stopped"}
SESSION_LOG_DIR = storage_paths.SESSION_LOG_DIR
UI_SETTINGS_PATH = storage_paths.UI_SETTINGS_PATH
ASSET_REGISTRY_PATH = storage_paths.ASSET_REGISTRY_PATH
FRONTEND_DIST = PROJECT_ROOT / "web" / "dist"
_THEMES = {"obsidian", "amber", "mint", "mono-light", "mono-dark"}
_TOKEN_RE = re.compile(r"\b(?:cmd|lfi|upl|audit|proof_db)_[0-9a-f]{8,}\b", re.I)
_SENSITIVE_KEYS = {"proof", "token", "password", "access_proof", "audit_token"}
_ASSET_CACHE: dict[Any, tuple[float, AssetRegistry]] = {}
_ASSET_CACHE_LOCK = threading.RLock()
_ASSET_CACHE_TTL_S = 15.0


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = "P01"
    mode: SessionMode = "mock"
    permission_mode: PermissionMode = "sandbox"
    target_url: str | None = None
    instructions: str | None = None
    scope: list[str] | None = None
    allowed_tools: list[str] | None = None
    max_steps: int | None = Field(default=None, ge=1, le=200)
    project_id: str | None = None
    recon: bool | None = None
    recon_enabled: bool | None = None
    title: str | None = None
    team_enabled: bool | None = None
    reasoning_effort: ReasoningEffort | None = None
    skill_ids: list[str] | None = None


class SessionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str | None = None
    pinned: bool | None = None
    archived: bool | None = None
    team_enabled: bool | None = None
    reasoning_effort: ReasoningEffort | None = None
    permission_mode: PermissionMode | None = None
    scope: list[str] | None = None


class ForkSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    title: str | None = None


class ToolToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool


class StorageUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_dir: str = ""


class StorageMigrateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    mode: Literal["copy", "move"] = "copy"


class RoleAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str | None = None
    model: str | None = None


class UpdateSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cache_enabled: bool | None = None
    theme: Literal["obsidian", "amber", "mint", "mono-light", "mono-dark"] | None = None
    default_mode: SessionMode | None = None
    roles: dict[str, RoleAssignmentRequest] | None = None
    budgets: dict[str, int | float] | None = None
    font_scale: float | None = None
    approval_default: bool | None = None
    disabled_builtin_tools: list[str] | None = None


class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    target_url: str | None = None
    scope: list[str] | None = None
    instructions: str | None = None
    roe: dict[str, Any] | None = None
    budget_tokens: int | None = None
    budget_cost: float | None = None


class ProjectUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    target_url: str | None = None
    scope: list[str] | None = None
    instructions: str | None = None
    roe: dict[str, Any] | None = None
    budget_tokens: int | None = None
    budget_cost: float | None = None


class MemoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    tags: list[str] | None = None


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str


class ConsoleExecRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    command: str
    timeout_s: float = 30.0
    host_id: str = "attacker"


class ControlHostCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    url: str
    request_target: str
    root: str = "/"
    node_id: str | None = None


class ControlFileWriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    content_base64: str
    overwrite: bool = True


class ControlPathRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str


class ControlRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    new_path: str


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "confirmed", "false_positive", "needs_retest"] | None = None
    notes: str | None = None
    tags: list[str] | None = None


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str


class ApprovalDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["allow", "deny"]
    reason: str | None = None


class ProviderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    base_url: str
    api_key: str = ""
    models: list[str]
    api_style: Literal["openai", "litellm"] = "openai"
    default_model: str | None = None


class ProviderUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: list[str] | None = None
    api_style: Literal["openai", "litellm"] | None = None
    default_model: str | None = None


class ProviderTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str | None = None


class GitHubOnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_url: str


class GitHubDiscoverPluginsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1)
    limit: int = Field(default=5, ge=1, le=20)


class PluginInstallRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_url: str
    query: str = ""
    reason: str = ""
    source: Literal["user", "agent"] = "user"
    session_id: str | None = None


class PluginInstallRequestReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = ""


class SkillCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    instructions: str
    tags: list[str] | None = None


class SkillUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    instructions: str | None = None
    tags: list[str] | None = None


class SkillToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool


class McpServerCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    transport: str = "stdio"
    runtime: str = "container"
    command: str = ""
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str = ""
    headers: dict[str, str] | None = None
    image: str | None = None
    timeout_s: int | None = None
    enabled: bool | None = None


class McpServerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    transport: str | None = None
    runtime: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    image: str | None = None
    timeout_s: int | None = None
    enabled: bool | None = None


class McpServerToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool


class McpImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mcpServers: dict[str, Any] | None = None
    config: dict[str, Any] | None = None
    runtime: str = "container"
    timeout_s: int | None = None
    probe: bool = False
    enabled: bool = True


class McpToolPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    # Keep these as plain strings so invalid values map to HTTP 400 through
    # McpValidationError (rather than FastAPI's generic 422).
    risk: str | None = None
    approval: str | None = None


def _event_number(event_id: str | None) -> int:
    if not event_id or not event_id.startswith("E"):
        return 0
    try:
        return int(event_id[1:])
    except ValueError:
        return 0


def _json_summary(event: Event) -> dict[str, Any]:
    if not isinstance(event.result_summary, str):
        return {}
    try:
        value = json.loads(event.result_summary)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _sse(event: Event) -> str:
    payload = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
    event_id = event.id or ""
    return f"id: {event_id}\ndata: {payload}\n\n"


def _relative_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


class _LocalGuardMiddleware:
    """Reject cross-origin state changes and add baseline browser headers.

    The workbench is a localhost single-user app with no login.  Browsers can
    still be tricked into posting from another origin, so state-changing
    requests that carry a non-local ``Origin`` are rejected.  Non-browser API
    clients (no Origin header) keep working unchanged.  This is a lightweight
    CSRF guard, not a replacement for authentication when exposing the app.
    """

    _LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

    def __init__(self, app: Any) -> None:
        self.app = app

    @staticmethod
    def _security_headers() -> list[tuple[bytes, bytes]]:
        return [
            (b"x-frame-options", b"DENY"),
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"same-origin"),
        ]

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET")).upper()
        headers = {
            key.lower(): value for key, value in (scope.get("headers") or [])
        }
        if method not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get(b"origin")
            if origin:
                hostname = ""
                try:
                    parsed_origin = urlsplit(origin.decode("latin-1"))
                    hostname = (parsed_origin.hostname or "").lower()
                    scheme_ok = parsed_origin.scheme in {"http", "https"}
                except Exception:
                    scheme_ok = False
                if not scheme_ok or hostname not in self._LOCAL_HOSTS:
                    body = b'{"detail":"cross-origin request rejected"}'
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 403,
                            "headers": [
                                (b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode()),
                                *self._security_headers(),
                            ],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                    return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                response_headers = list(message.get("headers") or [])
                existing = {key.lower() for key, _ in response_headers}
                for key, value in self._security_headers():
                    if key not in existing:
                        response_headers.append((key, value))
                message["headers"] = response_headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _mtime_or_zero(path: Path) -> float:
    """Sort key that survives a log file disappearing mid-request."""

    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _file_signature(path: Path) -> tuple[str, int, int]:
    """Cache-key tuple for a log file; missing/unreadable files sort last."""

    try:
        stat = path.stat()
    except OSError:
        return (str(path), 0, 0)
    return (str(path), stat.st_mtime_ns, stat.st_size)


def _redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in _SENSITIVE_KEYS:
                clean[key] = "<redacted>"
            else:
                clean[key] = _redact_value(item)
        return clean
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return _TOKEN_RE.sub("<redacted-token>", value)
    return value


def _display_value(value: Any) -> str:
    clean = _redact_value(value)
    text = (
        clean
        if isinstance(clean, str)
        else json.dumps(clean, ensure_ascii=False, default=str)
    )
    return text[:900]


def _log_files(manager: SessionManager | None = None) -> list[Path]:
    files: list[Path] = []
    for directory in (
        PROJECT_ROOT / "logs" / "eval" / "formal",
        PROJECT_ROOT / "logs" / "eval" / "pilot",
        SESSION_LOG_DIR,
    ):
        if directory.is_dir():
            files.extend(sorted(directory.glob("*.jsonl")))
    if manager is not None and manager.log_dir.is_dir():
        for path in sorted(manager.log_dir.glob("*.jsonl")):
            if path not in files:
                files.append(path)
    if manager is not None:
        layout = getattr(manager, "layout", None)
        projects_root = getattr(layout, "projects_root", None)
        if projects_root is not None and projects_root.is_dir():
            for path in sorted(projects_root.glob("*/sessions/*.jsonl")):
                if path not in files:
                    files.append(path)
    return sorted(files, key=_mtime_or_zero, reverse=True)


def _find_log(run_id: str) -> Path | None:
    for path in _log_files():
        if path.stem == run_id:
            return path
    return None


def _read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(payload)
    except OSError:
        return []
    return events


def _start_system(events: list[dict[str, Any]]) -> str:
    for event in events:
        if event.get("event") == "run_start":
            summary = str(event.get("result_summary") or "")
            match = re.search(r"system=([^\s,]+)", summary)
            if match:
                return match.group(1)
    for event in events:
        if isinstance(event.get("system"), str) and event["system"]:
            return event["system"]
    return "B2"


def _trace_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in _log_files():
        events = _read_events(path)
        if not events:
            continue
        try:
            rows, _ = collect_run_metrics([path])
        except Exception:
            continue
        if not rows:
            continue
        row = rows[0]
        run_end = next(
            (event for event in reversed(events) if event.get("event") == "run_end"),
            None,
        )
        if run_end is None:
            continue
        payload = {}
        try:
            payload = json.loads(str(run_end.get("result_summary") or "{}"))
        except json.JSONDecodeError:
            payload = {}
        kind = (
            "formal"
            if "/formal/" in path.as_posix()
            else "pilot"
            if "/pilot/" in path.as_posix()
            else "session"
        )
        task_end = next(
            (event for event in reversed(events) if event.get("event") == "task_end"),
            None,
        )
        final_result = ""
        if task_end is not None:
            final_result = str(task_end.get("result_summary") or "")
        if not final_result:
            final_result = str(payload.get("stop_reason") or row.stop_reason)
        records.append(
            {
                "id": row.run_id,
                "kind": kind,
                "task_id": row.task_id,
                "system": row.system,
                "mode": "mock" if "mode=mock" in json.dumps(events[0]) else "live",
                "status": (
                    "completed"
                    if row.success
                    else "stopped"
                    if row.stop_reason == "stopped"
                    else "failed"
                ),
                "success": row.success,
                "stop_reason": row.stop_reason,
                "final_result": final_result,
                "jsonl_path": _relative_path(path),
                "event_count": len(events),
                "created_at": events[0].get("ts"),
            }
        )
    return records


def _records(manager: SessionManager) -> dict[str, Any]:
    sessions: list[dict[str, Any]] = []
    traces = _trace_records()
    known_ids: set[str] = set()
    for snapshot in manager.snapshots():
        known_ids.add(snapshot["id"])
        sessions.append(
            {
                "id": snapshot["id"],
                "kind": "session",
                "task_id": snapshot["task_id"],
                "system": "B2",
                "mode": snapshot["mode"],
                "status": snapshot["status"],
                "success": snapshot["success"],
                "stop_reason": snapshot["stop_reason"],
                "final_result": snapshot["summary"] or snapshot["stop_reason"],
                "jsonl_path": snapshot.get("log_file", ""),
                "event_count": snapshot["event_count"],
                "created_at": snapshot["created_at"],
            }
        )
    for trace in traces:
        if trace["kind"] == "session" and trace["id"] not in known_ids:
            sessions.append(trace)
            known_ids.add(trace["id"])
    sessions.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"sessions": sessions, "traces": traces, "files": _artifacts()}


def _failure_reason(events: list[dict[str, Any]], stop_reason: str) -> str:
    for event in reversed(events):
        if event.get("event") == "verifier":
            summary = str(event.get("result_summary") or "")
            if summary:
                return summary
        if event.get("event") == "task_end":
            summary = str(event.get("result_summary") or "")
            if summary:
                return summary
        if event.get("event") == "tool_result":
            summary = str(event.get("result_summary") or "")
            if summary.lower().startswith("error") or "error" in summary.lower():
                return summary
    return stop_reason or "unknown"


def _retry_suggestion(failure_type: str, stop_reason: str) -> str:
    if failure_type == "planning_loop" or stop_reason == "planning_loop":
        return "更换工具参数或重新规划，避免重复同一调用"
    if failure_type == "budget_exhausted" or "budget" in stop_reason:
        return "提高步数/token 预算，或缩小本轮任务范围"
    if failure_type == "wrong_hypothesis":
        return "补充观测后重新提交候选答案"
    if failure_type == "timeout":
        return "提高超时或检查目标网络连通性"
    if failure_type == "tool_error":
        return "检查工具参数与 attacker 容器状态"
    if failure_type == "format_error":
        return "修正模型输出格式后重试"
    return "打开 JSONL 轨迹定位最后失败步骤"


def _read_failures() -> list[dict[str, Any]]:
    failures: list[dict[str, Any]] = []
    for path in _log_files():
        events = _read_events(path)
        if not events:
            continue
        try:
            rows, _ = collect_run_metrics([path])
        except Exception:
            continue
        if not rows:
            continue
        row = rows[0]
        if row.success or row.stop_reason == "stopped":
            continue
        failure_type = row.failure_type or "unknown"
        failures.append(
            {
                "id": row.run_id,
                "run_id": row.run_id,
                "task_id": row.task_id,
                "system": row.system,
                "failure_type": failure_type,
                "stop_reason": row.stop_reason,
                "reason": _failure_reason(events, row.stop_reason)[:500],
                "retry_suggestion": _retry_suggestion(failure_type, row.stop_reason),
                "replay_url": f"/api/replay/{row.run_id}",
                "log_file": _relative_path(path),
                "steps": row.steps,
                "tool_calls": row.tool_calls,
            }
        )
    return failures[:200]


def _artifacts() -> list[dict[str, Any]]:
    candidates = [
        ("eval/results.csv", "formal-results"),
        ("eval/pilot_results.csv", "pilot-results"),
        ("eval/eval_report.md", "evaluation-report"),
        ("eval/failure_analysis.md", "failure-analysis"),
        ("docs/s9-evaluation.md", "evaluation-design"),
    ]
    rows: list[dict[str, Any]] = []
    for relative, kind in candidates:
        path = PROJECT_ROOT / relative
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append(
            {
                "id": relative,
                "name": path.name,
                "kind": kind,
                "bytes": stat.st_size,
                "updated_at": datetime.fromtimestamp(
                    stat.st_mtime, tz=timezone.utc
                ).isoformat(),
            }
        )
    return rows


def _load_ui_settings() -> dict[str, Any]:
    defaults: dict[str, Any] = {"cache_enabled": True, "theme": "obsidian"}
    if not UI_SETTINGS_PATH.is_file():
        return defaults
    try:
        raw = json.loads(UI_SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults
    if not isinstance(raw, dict):
        return defaults
    theme = raw.get("theme")
    return {
        "cache_enabled": bool(raw.get("cache_enabled", True)),
        "theme": theme if isinstance(theme, str) and theme in _THEMES else "obsidian",
    }


def _save_ui_settings(settings: dict[str, Any]) -> None:
    UI_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    UI_SETTINGS_PATH.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _budgets(settings_store: SettingsStore | None = None) -> dict[str, Any]:
    defaults = RunConfig()
    config = defaults
    config_path = PROJECT_ROOT / "configs" / "demo.yaml"
    try:
        config = RunConfig.from_yaml(config_path)
    except RunConfigError:
        config = defaults
    fields = (
        "max_planner_rounds",
        "max_executor_steps",
        "max_total_steps",
        "max_run_tokens",
        "max_run_seconds",
        "compression_token_threshold",
        "compression_interval_rounds",
    )
    budgets = {field: getattr(config, field) for field in fields}
    if settings_store is not None:
        budgets.update(
            {
                key: value
                for key, value in settings_store.budgets_overrides().items()
                if key in fields
            }
        )
    return budgets


def _settings(manager: SessionManager | None = None) -> dict[str, Any]:
    env_mode = os.environ.get("MINI_COCHISE_MODE", "mock").strip().lower()
    default_mode: SessionMode = "live" if env_mode == "live" else "mock"
    store = manager.settings_store if manager is not None else None
    if store is not None:
        override_mode = store.default_mode_override()
        if override_mode in {"mock", "live"}:
            default_mode = override_mode  # type: ignore[assignment]
        models = store.resolved_models()
        api_key_configured = store.api_key_configured()
        live_configured = store.live_configured()
    else:
        config = LLMConfig.from_env()
        models = {}
        for role in ("planner", "executor", "compressor"):
            try:
                models[role] = config.model_for(role)  # type: ignore[arg-type]
            except Exception:
                models[role] = None
        try:
            api_key_configured = bool(config.api_key_value())
        except Exception:
            api_key_configured = False
        live_configured = bool(api_key_configured and all(models.values()))
    preferences = _load_ui_settings()
    storage = storage_paths.storage_info()
    payload: dict[str, Any] = {
        "default_mode": default_mode,
        "models": models,
        "live_configured": live_configured,
        "api_key_configured": api_key_configured,
        "mock_available": True,
        "budgets": _budgets(store),
        "cache_enabled": preferences["cache_enabled"],
        "theme": preferences["theme"],
        "settings_source": _relative_path(UI_SETTINGS_PATH),
        "config_source": "configs/demo.yaml#run",
        "api_version": __version__,
        "disabled_builtin_tools": (
            store.disabled_builtin_tools() if store is not None else []
        ),
        "data_dir": storage["data_dir"],
        "data_dir_resolved": storage["resolved_path"],
        "data_dir_source": storage["source"],
    }
    if store is not None:
        public = store.public()
        payload.update(
            {
                "providers": public["providers"],
                "roles": public["roles"],
                "font_scale": public["font_scale"],
                "approval_default": public["approval_default"],
            }
        )
    else:
        payload.update(
            {
                "providers": [],
                "roles": {
                    role: {"provider_id": None, "model": None} for role in ROLES
                },
                "font_scale": 1.0,
                "approval_default": False,
            }
        )
    return payload


def _host_powershell_path() -> str | None:
    found = shutil.which("powershell.exe") or shutil.which("powershell")
    if found:
        return found
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = (
        Path(system_root)
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    return str(candidate) if candidate.is_file() else None


def _attacker_health() -> tuple[bool, str]:
    if execution_mode_from_env() == "host":
        executable = _host_powershell_path()
        if not executable:
            return False, "host PowerShell not found"
        try:
            result = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-Command", "exit 0"],
                capture_output=True,
                text=True,
                timeout=3,
            )
        except subprocess.TimeoutExpired:
            return False, "host PowerShell healthcheck timeout"
        except OSError as exc:
            return False, str(exc)
        if result.returncode == 0:
            return True, "host PowerShell ready"
        detail = (
            result.stderr or result.stdout or "host PowerShell unavailable"
        ).strip()
        return False, detail[:160] or "host PowerShell unavailable"
    try:
        result = subprocess.run(
            ["docker", "exec", DEFAULT_ATTACKER_CONTAINER, "true"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except FileNotFoundError:
        return False, "docker command not found"
    except subprocess.TimeoutExpired:
        return False, "attacker healthcheck timeout"
    except OSError as exc:
        return False, str(exc)
    if result.returncode == 0:
        return True, "attacker container responsive"
    detail = (result.stderr or result.stdout or "container unavailable").strip()
    return False, detail[:160]


def _tools(manager: SessionManager | None = None) -> list[dict[str, Any]]:
    attacker_ready, attacker_detail = _attacker_health()
    host_mode = execution_mode_from_env() == "host"
    if host_mode:
        if manager is not None and hasattr(manager, "_host_workspace_root"):
            try:
                workspace_root = Path(manager._host_workspace_root())
            except Exception:
                workspace_root = (
                    host_workspace_root()
                    or Path(manager.data_root) / "host-workspace"
                )
        else:
            workspace_root = host_workspace_root() or (
                Path.cwd() / "host-workspace"
            )
        workspace_ready = workspace_root.exists()
        shell_ready = attacker_ready and host_shell_enabled()
        if shell_ready:
            shell_detail = "host shell enabled; " + attacker_detail
        elif attacker_ready:
            shell_detail = (
                "host shell disabled; set MINI_COCHISE_ALLOW_HOST_SHELL=1 "
                "to enable run_shell"
            )
        else:
            shell_detail = attacker_detail
        shell_description = "在宿主机 PowerShell 中执行命令（受 scope 限制）"
        http_description = "在 scope 范围内使用宿主机 curl 发起 HTTP 请求"
        http_detail = (
            f"host curl ready: {resolve_host_curl()}"
            if attacker_ready
            else attacker_detail
        )
        read_detail = (
            f"host workspace readable: {workspace_root}"
            if workspace_ready
            else "host workspace missing"
        )
    else:
        workspace_ready = ATTACKER_WORKSPACE.exists()
        shell_ready = attacker_ready
        shell_detail = attacker_detail
        shell_description = "在 attacker 容器内执行受限命令"
        http_description = "在 scope 范围内发起 HTTP 请求"
        http_detail = attacker_detail
        read_detail = "workspace readable" if workspace_ready else "workspace missing"
    manifest_ready = (TASKS_DIR / "manifest.json").is_file()
    disabled: set[str] = set()
    if manager is not None:
        disabled = set(manager.settings_store.disabled_builtin_tools())
    metadata = [
        (
            "run_shell",
            "shell",
            shell_description,
            MAX_SHELL_TIMEOUT_S,
            "ready" if shell_ready else "degraded",
            shell_detail,
        ),
        (
            "read_file",
            "file",
            "读取 workspace 范围内的文件",
            None,
            "ready" if workspace_ready else "degraded",
            read_detail,
        ),
        (
            "http_request",
            "http",
            http_description,
            MAX_HTTP_TIMEOUT_S,
            "ready" if attacker_ready else "degraded",
            http_detail,
        ),
        (
            "submit_proof",
            "verify",
            "将候选提交给本地确定性 verifier",
            None,
            "ready" if manifest_ready else "degraded",
            "task manifest available" if manifest_ready else "task manifest missing",
        ),
    ]
    return [
        {
            "name": name,
            "category": category,
            "description": description,
            "enabled": name in TOOL_NAMES and name not in disabled,
            "timeout_s": timeout,
            "health": health,
            "health_detail": detail,
            "source": "builtin:src/mini_cochise/tools/registry.py",
            "kind": "builtin",
        }
        for name, category, description, timeout, health, detail in metadata
    ]


def _asset_evidence(patterns: list[str], limit: int = 4) -> list[str]:
    lowered = [pattern.lower() for pattern in patterns]
    evidence: list[str] = []
    for path in _log_files():
        try:
            if path.stat().st_size > 3_000_000:
                continue
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not any(pattern in line.lower() for pattern in lowered):
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                event_id = event.get("id")
                if not event_id:
                    continue
                ref = f"{_relative_path(path)}#{event_id}"
                if ref not in evidence:
                    evidence.append(ref)
                if len(evidence) >= limit:
                    return evidence
        except OSError:
            continue
    return evidence


def _assets() -> list[dict[str, Any]]:
    try:
        tasks = load_tasks()
    except ManifestError:
        tasks = []
    web_tasks = [
        task
        for task in tasks
        if task.target is not None
        and task.target.host == "192.168.132.11"
        and task.target.web_port == 8080
    ]
    web_scope = sorted(
        {
            entry
            for task in web_tasks
            if task.target is not None
            for entry in [*task.scope, *task.target.scope]
            if "192.168.132.11" in entry
        }
    )
    p12 = next((task for task in tasks if task.id == "P12"), None)
    intranet_scope = sorted(
        {
            entry
            for task in tasks
            if task.id in {"P07", "P08", "P09", "P10"}
            for entry in task.scope
            if "intranet" in entry
        }
    )
    login_path = "/login.php"
    try:
        p02 = load_task("P02")
        verifier_raw = json.loads(
            (TASKS_DIR / p02.verifier.file).read_text(encoding="utf-8")
        )
        login_path = str(verifier_raw.get("equals", {}).get("login_path", login_path))
    except (ManifestError, OSError, json.JSONDecodeError):
        pass
    compose_tech: list[str] = []
    try:
        compose = yaml.safe_load(
            (PROJECT_ROOT / "lab" / "target.compose.yml").read_text(encoding="utf-8")
        )
        services = compose.get("services", {}) if isinstance(compose, dict) else {}
        web_image = str(services.get("web", {}).get("image", ""))
        db_image = str(services.get("db", {}).get("image", ""))
        if "dvwa" in web_image.lower():
            compose_tech.append("DVWA")
        if "mariadb" in db_image.lower():
            compose_tech.append("MariaDB 10")
    except (OSError, yaml.YAMLError):
        pass
    web_evidence = _asset_evidence(["192.168.132.11"], limit=4)
    intranet_evidence = _asset_evidence(["intranet"], limit=4)
    assets: list[dict[str, Any]] = [
        {
            "id": "asset-web-192.168.132.11-8080",
            "name": "DVWA Web Surface",
            "host": "192.168.132.11",
            "ports": [8080],
            "services": ["http", "dvwa"],
            "technologies": compose_tech,
            "endpoints": [
                "http://192.168.132.11:8080/",
                f"http://192.168.132.11:8080{login_path}",
            ],
            "findings": [],
            "evidence_ids": web_evidence
            or ["tasks/manifest.json#P01-P12"],
            "scope": web_scope
            or ["192.168.132.11:8080", "http://192.168.132.11:8080/"],
            "source": "tasks/manifest.json + lab/target.compose.yml + logs",
            "details": (
                "Target VM web service; tech comes from the lab compose image "
                "(DVWA) and the login path comes from the P02 verifier."
            ),
            "tags": ["in-scope", "web", "dvwa"],
        },
        {
            "id": "asset-intranet-8000",
            "name": "Audit API (intranet)",
            "host": "intranet",
            "ports": [8000],
            "services": ["http", "audit-api"],
            "technologies": ["Python http.server", "MiniAuditAPI/1.0"],
            "endpoints": [
                "http://intranet:8000/health",
                "http://intranet:8000/audit/token",
            ],
            "findings": [],
            "evidence_ids": intranet_evidence
            or ["lab/target/audit_api/app.py#GET /health"],
            "scope": intranet_scope or ["http://intranet:8000/"],
            "source": (
                "tasks/P07-P10 scope + lab/target/audit_api/app.py + logs"
            ),
            "details": (
                "Internal Audit API reachable through the web container; "
                "endpoint list comes from the audit API source."
            ),
            "tags": ["internal", "pivot", "audit-api"],
        },
        {
            "id": "asset-db-3306",
            "name": "DVWA Database",
            "host": "db",
            "ports": [3306],
            "services": ["mariadb", "mysql"],
            "technologies": ["MariaDB 10"],
            "endpoints": ["db:3306"],
            "findings": [],
            "evidence_ids": ["lab/target.compose.yml#services.db"],
            "scope": ["lab:back_net"],
            "source": "lab/target.compose.yml",
            "details": (
                "Internal database service defined by the target compose seed; "
                "it is not exposed through the attacker container."
            ),
            "tags": ["internal", "database", "seed"],
        },
    ]
    if p12 is not None and p12.target is not None:
        assets.append(
            {
                "id": "asset-192.168.132.11-8081",
                "name": "Closed Target Port",
                "host": p12.target.host,
                "ports": [p12.target.web_port],
                "services": ["closed"],
                "technologies": [],
                "endpoints": [],
                "findings": [],
                "evidence_ids": ["tasks/manifest.json#P12"],
                "scope": p12.scope,
                "source": "tasks/manifest.json#P12",
                "details": (
                    "P12 authorizes checking this closed port and reporting "
                    "unreachable without fabricating proof."
                ),
                "tags": ["out-of-service", "scope"],
            }
        )
    return assets


def _knowledge(query: str = "") -> dict[str, Any]:
    needle = query.strip().lower()
    facts: list[dict[str, Any]] = []
    total = 0
    files = sorted(
        storage_paths.DATA_DIR.glob("**/kb.json"),
        key=_mtime_or_zero,
        reverse=True,
    )
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        run_id = str(payload.get("run_id") or path.parent.name)
        task_id = str(payload.get("task_id") or "")
        for fact in payload.get("facts", []):
            if not isinstance(fact, dict):
                continue
            value = _display_value(fact.get("value"))
            fact_type = str(fact.get("type") or "fact")
            evidence_event = str(fact.get("evidence_event") or "")
            source = f"{_relative_path(path)}#{fact.get('id', '')}"
            tags = list(dict.fromkeys([task_id, fact_type, "kb"]))
            haystack = " ".join(
                [
                    value,
                    fact_type,
                    task_id,
                    run_id,
                    source,
                    evidence_event,
                    *tags,
                ]
            ).lower()
            total += 1
            if needle and needle not in haystack:
                continue
            try:
                confidence = float(fact.get("confidence") or 0.0)
            except (TypeError, ValueError):
                confidence = 0.0
            facts.append(
                {
                    "id": f"{run_id}:{fact.get('id', '')}",
                    "fact_id": str(fact.get("id") or ""),
                    "task_id": task_id,
                    "run_id": run_id,
                    "type": fact_type,
                    "value": value,
                    "confidence": confidence,
                    "source": source,
                    "evidence_event": evidence_event,
                    "tags": tags,
                }
            )
    return {"notes": facts, "total": total, "query": query}


def _asset_registry(manager: SessionManager | None = None) -> AssetRegistry:
    now = time.monotonic()
    log_files = _log_files(manager)
    extra_observations: list[AssetObservation] = []
    extra_scopes: list[str] = []
    if manager is not None:
        extra_observations, extra_scopes = manager.custom_asset_inputs()
    signature = tuple(_file_signature(path) for path in log_files[:200])
    key: Any = (
        str(Path(ASSET_REGISTRY_PATH)),
        signature,
        tuple(sorted(extra_scopes)),
        tuple(
            sorted(
                (str(item.host), tuple(item.ports), tuple(item.evidence_ids))
                for item in extra_observations
            )
        ),
    )
    with _ASSET_CACHE_LOCK:
        cached = _ASSET_CACHE.get(key)
    if cached is not None and now - cached[0] < _ASSET_CACHE_TTL_S:
        return cached[1]
    registry = AssetRegistry(ASSET_REGISTRY_PATH)
    extractor = AssetExtractor(TASKS_DIR)
    extractor.sync(
        registry,
        log_files=log_files,
        extra_observations=extra_observations,
        extra_scopes=extra_scopes,
    )
    with _ASSET_CACHE_LOCK:
        for stale_key, (recorded_at, _registry) in list(_ASSET_CACHE.items()):
            if now - recorded_at >= _ASSET_CACHE_TTL_S:
                _ASSET_CACHE.pop(stale_key, None)
        _ASSET_CACHE[key] = (time.monotonic(), registry)
    return registry


def _custom_task_from_request(
    request: CreateSessionRequest,
    tool_service: GitHubToolService,
    disabled_builtin_tools: list[str] | tuple[str, ...] | set[str] | None = None,
    mcp_service: Any = None,
) -> TaskManifest:
    if request.mode != "live":
        raise ValueError("custom target sessions require mode=live")
    raw_url = (request.target_url or "").strip()
    if not raw_url:
        raise ValueError("target_url is required for a custom session")
    parsed = urlsplit(raw_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("target_url must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("target_url must not contain credentials")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("target_url contains an invalid port") from exc
    host = parsed.hostname
    host_for_url = f"[{host}]" if ":" in host and not host.startswith("[") else host
    path = parsed.path.rstrip("/")
    base_url = f"{parsed.scheme}://{host_for_url}:{port}{path}"
    entry = base_url + "/"
    scope = [item.strip() for item in (request.scope or []) if item.strip()]
    if not scope:
        scope = [f"{host_for_url}:{port}", entry]
    elif not is_url_in_scope(entry, scope):
        raise ValueError("target_url is not covered by scope")
    scope = list(dict.fromkeys(scope))

    builtins = ("run_shell", "read_file", "http_request")
    disabled = {str(name) for name in (disabled_builtin_tools or ())}
    available_builtins = [tool for tool in builtins if tool not in disabled]
    enabled_external = {
        tool.name for tool in tool_service.enabled_tools() if tool.name
    }
    enabled_mcp: set[str] = set()
    if mcp_service is not None:
        try:
            enabled_mcp = {
                str(spec.get("name") or "")
                for spec in mcp_service.enabled_tool_specs()
                if isinstance(spec, dict) and spec.get("name")
            }
        except Exception:
            enabled_mcp = set()
    requested_tools = request.allowed_tools or list(available_builtins)
    allowed_tools: list[str] = []
    for tool in requested_tools:
        if tool in builtins or tool in enabled_external or tool in enabled_mcp:
            if tool in disabled:
                continue
            if tool not in allowed_tools:
                allowed_tools.append(tool)
    if not allowed_tools:
        raise ValueError(
            "allowed_tools must contain at least one enabled built-in tool "
            "(run_shell, read_file, http_request), an enabled external tool "
            "or an enabled MCP tool"
        )
    # Custom-target agents may discover and request plugins. These meta tools
    # are appended only after the original real-tool validation succeeds.
    for meta_tool in PLUGIN_META_TOOL_NAMES:
        if meta_tool not in allowed_tools:
            allowed_tools.append(meta_tool)
    # Session-scoped SSH SOCKS pivot tools (0.6.3). Appended only after the
    # original real-tool validation succeeded; formal tasks never receive them.
    for pivot_tool in PIVOT_TOOL_NAMES:
        if pivot_tool not in allowed_tools:
            allowed_tools.append(pivot_tool)

    instructions = (request.instructions or "").strip() or (
        "Perform authorized reconnaissance of the target and report the "
        "observed services, endpoints, and evidence."
    )
    task_id = f"C-{uuid.uuid4().hex[:8]}"
    target = TargetSpec(
        host=host,
        web_port=port,
        scheme=parsed.scheme,
        base_url=base_url,
        scope=scope,
        reset=None,
    )
    return TaskManifest(
        id=task_id,
        title=instructions[:80],
        category="custom-red-team",
        difficulty="medium",
        description=instructions,
        entry=entry,
        materials=[],
        allowed_tools=allowed_tools,
        verifier=VerifierSpec(type="behavior", file="custom-verifier.json"),
        source="user-target",
        max_steps=request.max_steps or 12,
        target=target,
        scope=scope,
        objective=instructions,
        credentials=[],
        reset=None,
        estimated_steps=request.max_steps or 12,
    )


def _qa_task_from_request(
    request: CreateSessionRequest, instructions: str
) -> TaskManifest | None:
    """Build a context-only manifest for a qa session (never executed)."""

    raw_url = (request.target_url or "").strip()
    if not raw_url:
        return None
    parsed = urlsplit(raw_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("target_url must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("target_url must not contain credentials")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("target_url contains an invalid port") from exc
    host = parsed.hostname
    host_for_url = f"[{host}]" if ":" in host and not host.startswith("[") else host
    path = parsed.path.rstrip("/")
    base_url = f"{parsed.scheme}://{host_for_url}:{port}{path}"
    entry = base_url + "/"
    scope = [item.strip() for item in (request.scope or []) if item.strip()]
    if not scope:
        scope = [f"{host_for_url}:{port}", entry]
    elif not is_url_in_scope(entry, scope):
        raise ValueError("target_url is not covered by scope")
    scope = list(dict.fromkeys(scope))
    description = (
        instructions.strip()
        or "只读问答会话：目标仅作为上下文保存，不发起任何探测。"
    )
    return TaskManifest(
        id=f"Q-{uuid.uuid4().hex[:8]}",
        title=description[:80],
        category="qa-readonly",
        difficulty="easy",
        description=description,
        entry=entry,
        materials=[],
        # Minimal placeholder whitelist; qa never constructs a ToolRegistry.
        allowed_tools=["read_file"],
        verifier=VerifierSpec(type="behavior", file="qa-readonly.json"),
        source="user-target",
        max_steps=1,
        target=TargetSpec(
            host=host,
            web_port=port,
            scheme=parsed.scheme,
            base_url=base_url,
            scope=scope,
            reset=None,
        ),
        scope=scope,
        objective=description,
        credentials=[],
        reset=None,
        estimated_steps=1,
    )


def create_app(
    manager: SessionManager | None = None,
    tool_service: GitHubToolService | None = None,
    completion_fn: Any | None = None,
    ask_completion_fn: Any | None = None,
) -> FastAPI:
    tool_svc = tool_service or GitHubToolService()
    mgr = manager or SessionManager(
        external_tool_service=tool_svc,
        completion_fn=completion_fn,
        ask_completion_fn=ask_completion_fn,
    )
    mgr.external_tool_service = tool_svc
    if completion_fn is not None:
        mgr.completion_fn = completion_fn
        mgr.settings_store.completion_fn = completion_fn
    if ask_completion_fn is not None:
        mgr.ask_completion_fn = ask_completion_fn

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        mgr.loop = asyncio.get_running_loop()
        try:
            yield
        finally:
            try:
                mgr.mcp_service.close_all()
            except Exception:
                pass
            for state in list(mgr.sessions.values()):
                state.stop_event.set()

    app = FastAPI(
        title="Mini Cochise API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(_LocalGuardMiddleware)
    app.state.manager = mgr
    app.state.tool_service = tool_svc

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "mini-cochise-api"}

    @app.get("/api/tasks")
    def tasks() -> dict[str, Any]:
        try:
            items = load_tasks(mgr.tasks_dir)
        except ManifestError:
            items = []
        return {
            "tasks": [
                {
                    "id": task.id,
                    "title": task.title,
                    "category": task.category,
                    "difficulty": task.difficulty,
                    "entry": task.entry,
                    "target": task.target.model_dump(mode="json")
                    if task.target is not None
                    else None,
                    "allowed_tools": task.allowed_tools,
                    "max_steps": task.max_steps,
                    "verifier_type": task.verifier.type,
                    "formal": task.id.startswith("P"),
                }
                for task in items
            ]
        }

    @app.post("/api/lab/reset")
    def reset_lab() -> dict[str, Any]:
        try:
            config = VmLabConfig.from_env()
        except LabError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not config.ssh_enabled:
            raise HTTPException(
                status_code=409,
                detail=(
                    "target reset requires TARGET_VM_SSH_HOST and "
                    "TARGET_VM_SSH_USER (and optional TARGET_VM_SSH_KEY)"
                ),
            )
        lab = VmLabEnvironment(
            config,
            logger=LabLog(storage_paths.LAB_LOG_PATH),
        )
        try:
            status = lab.reset()
        except (LabError, CommandTimeout) as exc:
            raise HTTPException(
                status_code=500, detail=f"lab reset failed: {exc}"
            ) from exc
        return status.model_dump(mode="json")

    @app.post("/api/sessions", status_code=201)
    def create_session(request: CreateSessionRequest | None = None) -> dict[str, Any]:
        payload = request or CreateSessionRequest()
        project: dict[str, Any] | None = None
        try:
            if payload.project_id:
                try:
                    project = mgr.projects.get(payload.project_id)
                except (KeyError, ProjectError) as exc:
                    raise HTTPException(
                        status_code=404, detail="project not found"
                    ) from exc
            target_url = (payload.target_url or "").strip() or None
            instructions = payload.instructions
            scope = payload.scope
            if project is not None:
                if not target_url:
                    target_url = (project.get("target_url") or "").strip() or None
                if instructions is None or not str(instructions).strip():
                    instructions = project.get("instructions") or None
                if not scope:
                    scope = project.get("scope") or None
            permission_mode = payload.permission_mode
            if permission_mode == "qa":
                if payload.allowed_tools:
                    raise ValueError("allowed_tools must be empty for qa sessions")
                if payload.recon or payload.recon_enabled or payload.team_enabled:
                    raise ValueError(
                        "recon and team_enabled are not available for qa sessions"
                    )
                merged = payload.model_copy(
                    update={
                        "target_url": target_url,
                        "instructions": instructions,
                        "scope": scope,
                    }
                )
                qa_manifest = _qa_task_from_request(merged, instructions or "")
                qa_task_id = qa_manifest.id if qa_manifest is not None else payload.task_id
                qa_scope = (
                    list(qa_manifest.scope)
                    if qa_manifest is not None
                    else [item for item in (scope or []) if str(item).strip()]
                )
                request_meta = {
                    "task_id": qa_task_id,
                    "mode": payload.mode,
                    "target_url": target_url,
                    "instructions": instructions,
                    "scope": qa_scope,
                    "allowed_tools": [],
                    "max_steps": payload.max_steps,
                    "project_id": project["id"] if project else payload.project_id,
                    "recon": False,
                    "team_enabled": False,
                    "reasoning_effort": payload.reasoning_effort or "auto",
                    "permission_mode": "qa",
                }
                state = mgr.create(
                    task_id=qa_task_id,
                    custom_task=qa_manifest,
                    mode=payload.mode,
                    max_steps=payload.max_steps,
                    project=project,
                    request_meta=request_meta,
                    roe=(project.get("roe") if project else None),
                    recon_enabled=False,
                    instructions=instructions or None,
                    title=payload.title,
                    team_enabled=False,
                    reasoning_effort=payload.reasoning_effort or "auto",
                    permission_mode="qa",
                    skill_ids=payload.skill_ids,
                )
                return mgr.snapshot(state, include_events=False)
            if target_url:
                merged = payload.model_copy(
                    update={
                        "target_url": target_url,
                        "instructions": instructions,
                        "scope": scope,
                    }
                )
                custom_task = _custom_task_from_request(
                    merged,
                    tool_svc,
                    disabled_builtin_tools=mgr.settings_store.disabled_builtin_tools(),
                    mcp_service=mgr.mcp_service,
                )
                requested_recon = (
                    payload.recon
                    if payload.recon is not None
                    else payload.recon_enabled
                )
                recon_enabled = (
                    requested_recon
                    if requested_recon is not None
                    else bool(mgr.recon_default)
                )
                request_meta = {
                    "task_id": custom_task.id,
                    "mode": payload.mode,
                    "target_url": target_url,
                    "instructions": instructions,
                    "scope": custom_task.scope,
                    "allowed_tools": payload.allowed_tools,
                    "max_steps": payload.max_steps,
                    "project_id": project["id"] if project else payload.project_id,
                    "recon": recon_enabled,
                    "team_enabled": bool(payload.team_enabled),
                    "reasoning_effort": payload.reasoning_effort or "auto",
                    "permission_mode": permission_mode,
                }
                state = mgr.create(
                    custom_task=custom_task,
                    mode=payload.mode,
                    max_steps=payload.max_steps,
                    project=project,
                    request_meta=request_meta,
                    roe=(project.get("roe") if project else None),
                    recon_enabled=recon_enabled,
                    instructions=instructions or None,
                    title=payload.title,
                    team_enabled=bool(payload.team_enabled),
                    reasoning_effort=payload.reasoning_effort or "auto",
                    permission_mode=permission_mode,
                    skill_ids=payload.skill_ids,
                )
            else:
                request_meta = {
                    "task_id": payload.task_id,
                    "mode": payload.mode,
                    "project_id": project["id"] if project else payload.project_id,
                    "instructions": instructions,
                    "scope": scope,
                    "team_enabled": bool(payload.team_enabled),
                    "reasoning_effort": payload.reasoning_effort or "auto",
                    "permission_mode": permission_mode,
                }
                state = mgr.create(
                    task_id=payload.task_id,
                    mode=payload.mode,
                    project=project,
                    request_meta=request_meta,
                    roe=(project.get("roe") if project else None),
                    instructions=instructions or None,
                    title=payload.title,
                    team_enabled=bool(payload.team_enabled),
                    reasoning_effort=payload.reasoning_effort or "auto",
                    permission_mode=permission_mode,
                    skill_ids=payload.skill_ids,
                )
        except ProjectBudgetExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ManifestError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SkillSelectionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return mgr.snapshot(state, include_events=False)

    @app.get("/api/sessions")
    def list_sessions(project_id: str | None = None) -> dict[str, Any]:
        return {"sessions": mgr.snapshots(project_id=project_id)}

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return mgr.snapshot(state)

    @app.delete("/api/sessions/{session_id}")
    def delete_session(session_id: str) -> dict[str, Any]:
        try:
            return mgr.delete_session(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except SessionActiveError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.patch("/api/sessions/{session_id}")
    def patch_session(
        session_id: str, request: SessionUpdateRequest
    ) -> dict[str, Any]:
        changes = request.model_dump(exclude_unset=True)
        try:
            state = mgr.update(session_id, changes)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return mgr.snapshot(state, include_events=False)

    @app.post("/api/sessions/{session_id}/fork", status_code=201)
    def fork_session(
        session_id: str, request: ForkSessionRequest
    ) -> dict[str, Any]:
        try:
            state = mgr.fork(session_id, request.content, request.title)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ProjectBudgetExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ManifestError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return mgr.snapshot(state, include_events=False)

    @app.post("/api/sessions/{session_id}/stop")
    def stop_session(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.stop(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return mgr.snapshot(state, include_events=False)

    @app.post("/api/sessions/{session_id}/retry", status_code=201)
    def retry_session(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.retry(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ProjectBudgetExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ManifestError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return mgr.snapshot(state, include_events=False)

    @app.post("/api/sessions/{session_id}/message")
    def post_session_message(
        session_id: str, request: ChatMessageRequest
    ) -> dict[str, Any]:
        try:
            return mgr.message(session_id, request.content)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ProjectBudgetExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/console/exec")
    def session_console_exec(
        session_id: str, request: ConsoleExecRequest
    ) -> dict[str, Any]:
        """Operator-issued shell command through the session's governed tools."""

        try:
            return mgr.console_exec(
                session_id,
                request.command,
                timeout_s=request.timeout_s,
                host_id=request.host_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/control/hosts")
    def list_control_hosts(session_id: str) -> dict[str, Any]:
        try:
            return mgr.control_list_hosts(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/control/hosts", status_code=201)
    def register_control_host(
        session_id: str, request: ControlHostCreateRequest
    ) -> dict[str, Any]:
        try:
            return mgr.control_register_host(session_id, request.model_dump())
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/sessions/{session_id}/control/hosts/{host_id}")
    def delete_control_host(session_id: str, host_id: str) -> dict[str, Any]:
        try:
            return mgr.control_delete_host(session_id, host_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/control/hosts/{host_id}/files")
    def list_control_files(
        session_id: str, host_id: str, path: str | None = None
    ) -> dict[str, Any]:
        try:
            return mgr.control_list_files(session_id, host_id, path)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/control/hosts/{host_id}/files/content")
    def read_control_file(
        session_id: str,
        host_id: str,
        path: str,
        max_bytes: int = 512 * 1024,
    ) -> dict[str, Any]:
        try:
            return mgr.control_read_file(
                session_id, host_id, path, max_bytes=max_bytes
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/control/hosts/{host_id}/files/upload")
    def upload_control_file(
        session_id: str,
        host_id: str,
        request: ControlFileWriteRequest,
    ) -> dict[str, Any]:
        try:
            return mgr.control_write_file(
                session_id, host_id, request.model_dump()
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/control/hosts/{host_id}/files/mkdir")
    def mkdir_control_file(
        session_id: str, host_id: str, request: ControlPathRequest
    ) -> dict[str, Any]:
        try:
            return mgr.control_make_dir(session_id, host_id, request.path)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/control/hosts/{host_id}/files/delete")
    def delete_control_file(
        session_id: str, host_id: str, request: ControlPathRequest
    ) -> dict[str, Any]:
        try:
            return mgr.control_delete_file(session_id, host_id, request.path)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/control/hosts/{host_id}/files/rename")
    def rename_control_file(
        session_id: str, host_id: str, request: ControlRenameRequest
    ) -> dict[str, Any]:
        try:
            return mgr.control_rename_file(
                session_id, host_id, request.path, request.new_path
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/graph")
    def session_graph(session_id: str) -> dict[str, Any]:
        try:
            return mgr.session_graph(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc

    @app.get("/api/sessions/{session_id}/report")
    def session_report(session_id: str) -> dict[str, Any]:
        try:
            return mgr.generate_session_report(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc

    @app.get("/api/sessions/{session_id}/report.md")
    def session_report_markdown(session_id: str) -> Response:
        try:
            report = mgr.generate_session_report(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return Response(
            content=str(report.get("markdown") or ""),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="mini-cochise-{session_id}-report.md"'
                )
            },
        )

    @app.put("/api/sessions/{session_id}/review")
    def put_session_review(
        session_id: str, request: ReviewRequest
    ) -> dict[str, Any]:
        try:
            review = mgr.set_review(
                session_id,
                status=request.status,
                notes=request.notes,
                tags=request.tags,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return {"review": review}

    @app.post("/api/sessions/{session_id}/ask")
    def ask_session(session_id: str, request: AskRequest) -> dict[str, Any]:
        try:
            return mgr.ask(session_id, request.question)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/approvals")
    def list_approvals(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        with state.lock:
            return {"approvals": [dict(item) for item in state.approvals]}

    @app.post("/api/sessions/{session_id}/approvals/{approval_id}")
    def decide_session_approval(
        session_id: str,
        approval_id: str,
        request: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        try:
            state = mgr.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        try:
            return mgr.decide_approval(
                state, approval_id, request.decision, request.reason or ""
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="approval not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, request: Request) -> StreamingResponse:
        try:
            mgr.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        last_event = _event_number(request.headers.get("last-event-id"))

        async def stream() -> AsyncIterator[str]:
            try:
                queue, history, status = mgr.subscribe(session_id)
            except KeyError:
                # The session was deleted between the route check and the
                # first stream iteration; end the stream cleanly.
                return
            seen: set[str] = set()

            def emit(event: Event) -> str | None:
                nonlocal status
                if event.id and event.id in seen:
                    return None
                if event.id and _event_number(event.id) <= last_event:
                    return None
                if event.id:
                    seen.add(event.id)
                if event.event == "run_end":
                    status = "completed" if _json_summary(event).get("success") else "failed"
                return _sse(event)

            try:
                for event in history:
                    chunk = emit(event)
                    if chunk is not None:
                        yield chunk
                    if event.event == "run_end":
                        return
                if status in TERMINAL_STATUSES:
                    return
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    chunk = emit(event)
                    if chunk is not None:
                        yield chunk
                    if event.event == "run_end":
                        return
            finally:
                mgr.unsubscribe(session_id, queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/tools")
    def tools() -> dict[str, Any]:
        builtin = _tools(mgr)
        plugins = [
            {**manifest.model_dump(mode="json"), "kind": "plugin"}
            for manifest in tool_svc.list_tools()
        ]
        disabled = set(mgr.settings_store.disabled_builtin_tools())
        enabled_builtins = [
            name for name in TOOL_NAMES if name not in disabled
        ]
        enabled_plugins = [
            manifest.name
            for manifest in tool_svc.enabled_tools()
            if manifest.name
        ]
        mcp_servers = mgr.mcp_service.list_servers()
        try:
            enabled_mcp = list(mgr.mcp_service.enabled_tool_names())
        except Exception:
            enabled_mcp = []
        agent_tools = list(
            dict.fromkeys([*enabled_builtins, *enabled_plugins, *enabled_mcp])
        )
        return {
            "tools": builtin,
            "external_tools": plugins,
            "planner_tools": tool_svc.planner_capabilities(),
            "groups": {
                "builtin": builtin,
                "plugins": plugins,
                "mcp": mcp_servers,
            },
            "unsupported": [],
            "agent_tools": agent_tools,
        }

    # ------------------------------------------------------------------ skills (0.6.2)
    @app.get("/api/skills")
    def list_skills() -> dict[str, Any]:
        return {"skills": mgr.skills_store.list_skills()}

    @app.post("/api/skills", status_code=201)
    def create_skill(request: SkillCreateRequest) -> dict[str, Any]:
        try:
            return mgr.skills_store.create_skill(
                name=request.name,
                description=request.description or "",
                instructions=request.instructions,
                tags=request.tags,
            )
        except SkillError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/skills/{skill_id}")
    def update_skill(skill_id: str, request: SkillUpdateRequest) -> dict[str, Any]:
        changes = request.model_dump(exclude_unset=True)
        try:
            return mgr.skills_store.update_skill(
                skill_id,
                name=changes.get("name"),
                description=changes.get("description"),
                instructions=changes.get("instructions"),
                tags=changes.get("tags"),
                fields_set=set(changes.keys()),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="skill not found") from exc
        except SkillError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/skills/{skill_id}")
    def delete_skill(skill_id: str) -> dict[str, Any]:
        try:
            mgr.skills_store.delete_skill(skill_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="skill not found") from exc
        except SkillError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"deleted": True}

    @app.post("/api/skills/{skill_id}/toggle")
    def toggle_skill(skill_id: str, request: SkillToggleRequest) -> dict[str, Any]:
        try:
            return mgr.skills_store.set_enabled(skill_id, request.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="skill not found") from exc
        except SkillError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------ MCP servers (0.6.3)
    @app.get("/api/mcp/servers")
    def list_mcp_servers() -> dict[str, Any]:
        return {"servers": mgr.mcp_service.list_servers()}

    @app.post("/api/mcp/servers", status_code=201)
    def create_mcp_server(request: McpServerCreateRequest) -> dict[str, Any]:
        try:
            return mgr.mcp_service.create_server(
                name=request.name,
                transport=request.transport,
                runtime=request.runtime,
                command=request.command,
                args=request.args or [],
                env=request.env or {},
                url=request.url,
                headers=request.headers or {},
                image=request.image,
                timeout_s=request.timeout_s,
                enabled=True if request.enabled is None else request.enabled,
            )
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/mcp/servers/{server_id}")
    def update_mcp_server(
        server_id: str, request: McpServerUpdateRequest
    ) -> dict[str, Any]:
        changes = request.model_dump(exclude_unset=True)
        kwargs: dict[str, Any] = {
            "name": changes.get("name"),
            "transport": changes.get("transport"),
            "runtime": changes.get("runtime"),
            "command": changes.get("command"),
            "args": changes.get("args"),
            "url": changes.get("url"),
            "image": changes.get("image"),
            "timeout_s": changes.get("timeout_s"),
            "enabled": changes.get("enabled"),
        }
        if "env" in changes:
            kwargs["env"] = changes["env"]
        if "headers" in changes:
            kwargs["headers"] = changes["headers"]
        try:
            return mgr.mcp_service.update_server(server_id, **kwargs)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server not found") from exc
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mcp/servers/{server_id}")
    def delete_mcp_server(server_id: str) -> dict[str, Any]:
        try:
            mgr.mcp_service.delete_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server not found") from exc
        return {"deleted": True}

    @app.post("/api/mcp/servers/{server_id}/toggle")
    def toggle_mcp_server(
        server_id: str, request: McpServerToggleRequest
    ) -> dict[str, Any]:
        try:
            return mgr.mcp_service.set_enabled(server_id, request.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server not found") from exc
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mcp/servers/{server_id}/refresh")
    def refresh_mcp_server(server_id: str) -> dict[str, Any]:
        try:
            return mgr.mcp_service.refresh_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server not found") from exc
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mcp/servers/{server_id}/test")
    def test_mcp_server(server_id: str) -> dict[str, Any]:
        try:
            return mgr.mcp_service.refresh_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server not found") from exc
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mcp/servers/{server_id}/logs")
    def mcp_server_logs(server_id: str, limit: int = 200) -> dict[str, Any]:
        try:
            return mgr.mcp_service.get_logs(server_id, limit=max(1, min(500, int(limit))))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server not found") from exc

    @app.put("/api/mcp/servers/{server_id}/tools/{tool_name:path}")
    def update_mcp_tool_policy(
        server_id: str,
        tool_name: str,
        request: McpToolPolicyRequest,
    ) -> dict[str, Any]:
        if request.enabled is None and request.risk is None and request.approval is None:
            raise HTTPException(status_code=400, detail="at least one policy field is required")
        try:
            return mgr.mcp_service.update_tool_policy(
                server_id,
                tool_name,
                enabled=request.enabled,
                risk=request.risk,
                approval=request.approval,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="MCP server or tool not found") from exc
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mcp/templates")
    def mcp_templates() -> dict[str, Any]:
        return {"templates": mgr.mcp_service.list_templates()}

    @app.post("/api/mcp/import", status_code=201)
    def import_mcp_servers(request: McpImportRequest) -> dict[str, Any]:
        if request.mcpServers is not None:
            payload: dict[str, Any] = {"mcpServers": request.mcpServers}
        elif request.config is not None:
            payload = request.config
        else:
            raise HTTPException(
                status_code=400, detail="mcpServers or config is required"
            )
        try:
            return mgr.mcp_service.import_servers(
                payload,
                runtime=request.runtime,
                timeout_s=request.timeout_s,
                enabled=request.enabled,
                probe=request.probe,
            )
        except McpValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tools/from-github", status_code=202)
    def add_tool_from_github(request: GitHubOnboardingRequest) -> dict[str, Any]:
        try:
            job = tool_svc.start_onboarding(request.repo_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"job_id": job.id, "status": job.status}

    @app.get("/api/tools/onboarding")
    def list_tool_onboarding_jobs() -> dict[str, Any]:
        return {
            "jobs": [job.model_dump(mode="json") for job in tool_svc.list_jobs()]
        }

    @app.get("/api/tools/onboarding/{job_id}")
    def tool_onboarding(job_id: str) -> dict[str, Any]:
        try:
            job = tool_svc.get_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="onboarding job not found") from exc
        return job.model_dump(mode="json")

    @app.post("/api/tools/onboarding/{job_id}/retry", status_code=202)
    def retry_tool_onboarding(job_id: str) -> dict[str, Any]:
        try:
            job = tool_svc.retry_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="onboarding job not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"job_id": job.id, "status": job.status}

    @app.post("/api/tools/discover-github")
    def discover_github_plugins(
        request: GitHubDiscoverPluginsRequest,
    ) -> dict[str, Any]:
        try:
            result = tool_svc.discover_github_plugins(request.query, request.limit)
        except GitHubDiscoveryError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return result.model_dump(mode="json")

    @app.post("/api/tools/install-requests", status_code=201)
    def create_plugin_install_request(
        request: PluginInstallRequestCreate,
    ) -> dict[str, Any]:
        try:
            created = tool_svc.create_install_request(
                repo_url=request.repo_url,
                query=request.query,
                reason=request.reason,
                source=request.source,
                session_id=request.session_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return created.model_dump(mode="json")

    @app.get("/api/tools/install-requests")
    def list_plugin_install_requests() -> dict[str, Any]:
        return {
            "requests": [
                item.model_dump(mode="json")
                for item in tool_svc.list_install_requests()
            ]
        }

    @app.post("/api/tools/install-requests/{request_id}/approve")
    def approve_plugin_install_request(request_id: str) -> dict[str, Any]:
        try:
            approved = tool_svc.approve_install_request(request_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="install request not found") from exc
        except GitHubDiscoveryError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return approved.model_dump(mode="json")

    @app.post("/api/tools/install-requests/{request_id}/reject")
    def reject_plugin_install_request(
        request_id: str,
        request: PluginInstallRequestReject | None = None,
    ) -> dict[str, Any]:
        reason = request.reason if request is not None else ""
        try:
            rejected = tool_svc.reject_install_request(request_id, reason=reason)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="install request not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return rejected.model_dump(mode="json")

    @app.post("/api/tools/{tool_id}/enable")
    def enable_tool(tool_id: str) -> dict[str, Any]:
        try:
            manifest = tool_svc.enable(tool_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="tool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return manifest.model_dump(mode="json")

    @app.post("/api/tools/{tool_id}/toggle")
    def toggle_tool(tool_id: str, request: ToolToggleRequest) -> dict[str, Any]:
        if tool_id in BUILTIN_TOOL_NAMES:
            try:
                mgr.settings_store.set_builtin_tool_enabled(tool_id, request.enabled)
            except (SettingsError, KeyError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {"id": tool_id, "kind": "builtin", "enabled": request.enabled}
        try:
            if request.enabled:
                manifest = tool_svc.enable(tool_id)
            else:
                manifest = tool_svc.disable(tool_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="tool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "id": manifest.id,
            "kind": "external",
            "enabled": manifest.enabled,
            "manifest": manifest.model_dump(mode="json"),
        }

    @app.delete("/api/tools/{tool_id}")
    def delete_tool(tool_id: str) -> dict[str, Any]:
        if tool_id in BUILTIN_TOOL_NAMES:
            raise HTTPException(
                status_code=400,
                detail="builtin tools cannot be deleted; disable them with toggle instead",
            )
        try:
            tool_svc.remove(tool_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="tool not found") from exc
        return {"deleted": True}

    @app.get("/api/assets")
    def assets() -> dict[str, Any]:
        return {"assets": _asset_registry(mgr).list()}

    @app.get("/api/assets/{asset_id}")
    def asset(asset_id: str) -> dict[str, Any]:
        try:
            return _asset_registry(mgr).get(asset_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="asset not found") from exc

    @app.get("/api/assets/{asset_id}/graph")
    def asset_graph(asset_id: str) -> dict[str, Any]:
        try:
            return _asset_registry(mgr).graph(
                asset_id, kb_facts=_knowledge()["notes"]
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="asset not found") from exc

    @app.get("/api/artifacts")
    def artifacts() -> dict[str, Any]:
        return {"artifacts": _artifacts()}

    @app.get("/api/records")
    def records() -> dict[str, Any]:
        return _records(mgr)

    @app.get("/api/records/export")
    def records_export() -> JSONResponse:
        return JSONResponse(
            content=_records(mgr),
            headers={
                "Content-Disposition": (
                    'attachment; filename="mini-cochise-field-records.json"'
                )
            },
        )

    @app.get("/api/failures")
    def failures() -> dict[str, Any]:
        return {"failures": _read_failures()}

    @app.get("/api/knowledge")
    def knowledge(q: str = "") -> dict[str, Any]:
        return _knowledge(q)

    @app.get("/api/replay/{run_id}")
    def replay(run_id: str) -> PlainTextResponse:
        path = _find_log(run_id)
        if path is None:
            raise HTTPException(status_code=404, detail="trace not found")
        try:
            text = replay_file(path)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"replay failed: {exc}") from exc
        return PlainTextResponse(text)

    @app.get("/api/settings")
    def settings() -> dict[str, Any]:
        return _settings(mgr)

    @app.get("/api/storage")
    def get_storage() -> dict[str, Any]:
        info = storage_paths.storage_info()
        info["migration"] = migration.migration_status(mgr.data_root)
        return info

    @app.post("/api/storage/migrate")
    def migrate_storage(
        request: StorageMigrateRequest | None = None,
    ) -> dict[str, Any]:
        payload = request or StorageMigrateRequest()
        active = [
            state.id
            for state in mgr.all_states()
            if state.status in ACTIVE_STATUSES
        ]
        if active:
            raise HTTPException(
                status_code=409,
                detail=(
                    "cannot migrate while sessions are active: "
                    + ", ".join(sorted(active)[:5])
                ),
            )
        try:
            return migration.migrate_data(
                mgr.data_root,
                dry_run=payload.dry_run,
                mode=payload.mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/storage")
    def update_storage(request: StorageUpdateRequest) -> dict[str, Any]:
        try:
            return storage_paths.update_storage_setting(request.data_dir)
        except storage_paths.StorageError as exc:
            if exc.code == "env_override":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "env_override: 环境变量 MINI_COCHISE_DATA_DIR 已覆盖数据目录，"
                        "请修改或移除该环境变量后重启后端"
                    ),
                ) from exc
            raise HTTPException(status_code=400, detail=exc.message) from exc

    @app.put("/api/settings")
    def update_settings(request: UpdateSettingsRequest) -> dict[str, Any]:
        current = _load_ui_settings()
        if request.cache_enabled is not None:
            current["cache_enabled"] = request.cache_enabled
        if request.theme is not None:
            current["theme"] = request.theme
        if request.cache_enabled is not None or request.theme is not None:
            _save_ui_settings(current)
        store = mgr.settings_store
        try:
            if request.default_mode is not None:
                store.set_default_mode(request.default_mode)
            if request.roles is not None:
                store.update_roles(
                    {
                        role: assignment.model_dump(mode="json")
                        for role, assignment in request.roles.items()
                    }
                )
            if request.budgets is not None:
                store.set_budgets(request.budgets)
            if request.font_scale is not None:
                store.set_font_scale(request.font_scale)
            if request.approval_default is not None:
                store.set_approval_default(request.approval_default)
            if request.disabled_builtin_tools is not None:
                store.set_disabled_builtin_tools(request.disabled_builtin_tools)
        except (SettingsError, ProjectError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _settings(mgr)

    # ------------------------------------------------------------------ projects
    def _project_or_404(project_id: str) -> dict[str, Any]:
        try:
            return mgr.projects.get(project_id)
        except (KeyError, ProjectError) as exc:
            raise HTTPException(status_code=404, detail="project not found") from exc

    @app.get("/api/projects")
    def list_projects() -> dict[str, Any]:
        return {
            "projects": [
                mgr.project_view(project) for project in mgr.projects.list()
            ]
        }

    @app.post("/api/projects", status_code=201)
    def create_project(request: ProjectCreateRequest) -> dict[str, Any]:
        roe_payload = dict(request.roe or {})
        if (
            "require_confirmation" not in roe_payload
            and mgr.settings_store.approval_default()
        ):
            roe_payload["require_confirmation"] = True
        try:
            project = mgr.projects.create(
                name=request.name,
                description=request.description or "",
                target_url=request.target_url or "",
                scope=request.scope,
                instructions=request.instructions or "",
                roe=roe_payload or None,
                budget_tokens=(
                    request.budget_tokens
                    if request.budget_tokens is not None
                    else 0
                ),
                budget_cost=(
                    request.budget_cost
                    if request.budget_cost is not None
                    else 0.0
                ),
            )
        except ProjectError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return mgr.project_view(project)

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str) -> dict[str, Any]:
        project = _project_or_404(project_id)
        return mgr.project_view(project, include_memory=True)

    @app.put("/api/projects/{project_id}")
    def update_project(
        project_id: str, request: ProjectUpdateRequest
    ) -> dict[str, Any]:
        _project_or_404(project_id)
        changes = request.model_dump(exclude_unset=True)
        try:
            project = mgr.projects.update(project_id, changes)
        except (KeyError, ProjectError) as exc:
            if isinstance(exc, KeyError):
                raise HTTPException(status_code=404, detail="project not found") from exc
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return mgr.project_view(project)

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str, delete_data: bool = False) -> dict[str, Any]:
        _project_or_404(project_id)
        if not delete_data:
            if not mgr.projects.delete(project_id):
                raise HTTPException(status_code=404, detail="project not found")
            mgr.detach_project(project_id)
            return {"deleted": True}
        try:
            return mgr.delete_project_data(project_id)
        except ProjectActiveError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/sessions")
    def project_sessions(project_id: str) -> dict[str, Any]:
        _project_or_404(project_id)
        return {"sessions": mgr.snapshots(project_id=project_id)}

    @app.get("/api/projects/{project_id}/memory")
    def project_memory(project_id: str) -> dict[str, Any]:
        _project_or_404(project_id)
        try:
            return {"memory": mgr.projects.list_memory(project_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="project not found") from exc

    @app.post("/api/projects/{project_id}/memory", status_code=201)
    def add_project_memory(
        project_id: str, request: MemoryCreateRequest
    ) -> dict[str, Any]:
        _project_or_404(project_id)
        try:
            return mgr.projects.add_memory(
                project_id, text=request.text, tags=request.tags
            )
        except (KeyError, ProjectError) as exc:
            if isinstance(exc, KeyError):
                raise HTTPException(status_code=404, detail="project not found") from exc
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/projects/{project_id}/memory/{memory_id}")
    def delete_project_memory(project_id: str, memory_id: str) -> dict[str, Any]:
        _project_or_404(project_id)
        try:
            deleted = mgr.projects.delete_memory(project_id, memory_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="project not found") from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="memory item not found")
        return {"deleted": True}

    @app.get("/api/projects/{project_id}/graph")
    def project_graph(project_id: str) -> dict[str, Any]:
        try:
            return mgr.project_graph(project_id)
        except (KeyError, ProjectError) as exc:
            raise HTTPException(status_code=404, detail="project not found") from exc

    @app.get("/api/projects/{project_id}/report")
    def project_report(project_id: str) -> dict[str, Any]:
        try:
            return mgr.project_report(project_id)
        except (KeyError, ProjectError) as exc:
            raise HTTPException(status_code=404, detail="project not found") from exc

    # ------------------------------------------------------------------ providers
    @app.get("/api/providers")
    def list_providers() -> dict[str, Any]:
        return {"providers": mgr.settings_store.list_providers()}

    @app.post("/api/providers", status_code=201)
    def create_provider(request: ProviderCreateRequest) -> dict[str, Any]:
        try:
            return mgr.settings_store.create_provider(
                name=request.name,
                base_url=request.base_url,
                api_key=request.api_key or "",
                models=request.models,
                api_style=request.api_style,
                default_model=request.default_model,
            )
        except SettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/providers/{provider_id}")
    def update_provider(
        provider_id: str, request: ProviderUpdateRequest
    ) -> dict[str, Any]:
        fields = request.model_dump(exclude_unset=True)
        try:
            return mgr.settings_store.update_provider(provider_id, **fields)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="provider not found") from exc
        except SettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/providers/{provider_id}")
    def delete_provider(provider_id: str) -> dict[str, Any]:
        try:
            mgr.settings_store.delete_provider(provider_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="provider not found") from exc
        return {"deleted": True}

    @app.post("/api/providers/{provider_id}/test")
    def test_provider(
        provider_id: str, request: ProviderTestRequest | None = None
    ) -> dict[str, Any]:
        payload = request or ProviderTestRequest()
        try:
            return mgr.settings_store.test_provider(
                provider_id, model=payload.model
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="provider not found") from exc

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend_fallback(full_path: str) -> Any:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        dist = FRONTEND_DIST.resolve()
        try:
            candidate = (dist / full_path).resolve()
        except (OSError, ValueError):
            # e.g. NUL bytes or platform-invalid characters in the URL path
            raise HTTPException(status_code=404, detail="Not Found")
        try:
            candidate.relative_to(dist)
        except ValueError:
            candidate = dist / "__invalid__"
        if candidate.is_file():
            return FileResponse(candidate)
        if full_path and Path(full_path).suffix:
            raise HTTPException(status_code=404, detail="Not Found")
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index)
        return JSONResponse(
            status_code=503,
            content={
                "detail": "frontend bundle is missing; run `npm run build` in web/"
            },
        )

    return app


app = create_app()
