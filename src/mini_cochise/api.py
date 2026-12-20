"""FastAPI session API and SSE event stream (S11)."""

from __future__ import annotations

import asyncio
import csv
import json
import os
import re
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
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from pydantic import BaseModel, ConfigDict, Field

from .analysis import collect_run_metrics, replay_file
from .assets import AssetExtractor, AssetRegistry
from .controller import run_task
from .lab import (
    ATTACKER_WORKSPACE,
    PROJECT_ROOT,
    CommandTimeout,
    LabError,
    LabLog,
    VmLabConfig,
    VmLabEnvironment,
)
from .llm_client import LLMClient, LLMConfig
from .logger import EventLogger
from .models import Event, TargetSpec, TaskManifest, VerifierSpec
from .run_config import RunConfig, RunConfigError
from .tasks import TASKS_DIR, ManifestError, load_task, load_tasks
from .tools import TOOL_NAMES, ToolRegistry, is_url_in_scope
from .tools.registry import (
    DEFAULT_ATTACKER_CONTAINER,
    MAX_HTTP_TIMEOUT_S,
    MAX_SHELL_TIMEOUT_S,
)
from .tool_onboarding import GitHubToolService

SessionMode = Literal["mock", "live"]
SessionStatus = Literal["pending", "running", "stopping", "completed", "failed", "stopped"]
TERMINAL_STATUSES = {"completed", "failed", "stopped"}
SESSION_LOG_DIR = PROJECT_ROOT / "logs" / "sessions"
UI_SETTINGS_PATH = PROJECT_ROOT / "logs" / "ui_settings.json"
ASSET_REGISTRY_PATH = PROJECT_ROOT / "logs" / "assets.sqlite3"
FRONTEND_DIST = PROJECT_ROOT / "web" / "dist"
_THEMES = {"obsidian", "amber", "mint"}
_TOKEN_RE = re.compile(r"\b(?:cmd|lfi|upl|audit|proof_db)_[0-9a-f]{8,}\b", re.I)
_SENSITIVE_KEYS = {"proof", "token", "password", "access_proof", "audit_token"}
_ASSET_CACHE: dict[Path, tuple[float, AssetRegistry]] = {}
_ASSET_CACHE_LOCK = threading.RLock()
_ASSET_CACHE_TTL_S = 15.0


class CreateSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = "P01"
    mode: SessionMode = "mock"
    target_url: str | None = None
    instructions: str | None = None
    scope: list[str] | None = None
    allowed_tools: list[str] | None = None
    max_steps: int | None = Field(default=None, ge=1, le=200)


class UpdateSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cache_enabled: bool | None = None
    theme: Literal["obsidian", "amber", "mint"] | None = None


class GitHubOnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_url: str


@dataclass
class SessionState:
    id: str
    task_id: str
    task_title: str
    mode: SessionMode
    log_file: Path
    status: SessionStatus = "pending"
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: datetime | None = None
    finished_at: datetime | None = None
    success: bool = False
    stop_reason: str = ""
    summary: str = ""
    error: str = ""
    steps_used: int = 0
    tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float = 0.0
    duration_s: float = 0.0
    events: list[Event] = field(default_factory=list)
    subscribers: set[asyncio.Queue[Event]] = field(default_factory=set)
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    custom: bool = False
    task_manifest: TaskManifest | None = None
    max_steps: int | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _json_summary(event: Event) -> dict[str, Any]:
    if not isinstance(event.result_summary, str):
        return {}
    try:
        value = json.loads(event.result_summary)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


class SessionManager:
    """Owns in-memory session records and background run threads."""

    def __init__(
        self,
        *,
        tasks_dir: Path | str = TASKS_DIR,
        log_dir: Path | str = SESSION_LOG_DIR,
        external_tool_service: GitHubToolService | None = None,
    ) -> None:
        self.tasks_dir = Path(tasks_dir).resolve()
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.external_tool_service = external_tool_service
        self.sessions: dict[str, SessionState] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.RLock()

    def create(
        self,
        task_id: str = "P01",
        mode: SessionMode = "mock",
        *,
        custom_task: TaskManifest | None = None,
        max_steps: int | None = None,
    ) -> SessionState:
        if custom_task is None:
            try:
                task = load_task(task_id, self.tasks_dir)
            except ManifestError as exc:
                raise ManifestError(f"unknown task: {task_id}") from exc
        else:
            task = custom_task
        session_id = (
            f"sess-{_utc_now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        )
        state = SessionState(
            id=session_id,
            task_id=task.id,
            task_title=task.title,
            mode=mode,
            log_file=self.log_dir / f"{session_id}.jsonl",
            status="running",
            started_at=_utc_now(),
            custom=custom_task is not None,
            task_manifest=custom_task,
            max_steps=max_steps,
        )
        with self._lock:
            self.sessions[session_id] = state
            thread = threading.Thread(
                target=self._run,
                args=(state,),
                name=f"session-{session_id}",
                daemon=True,
            )
            state.thread = thread
            thread.start()
        return state

    def get(self, session_id: str) -> SessionState:
        with self._lock:
            state = self.sessions.get(session_id)
        if state is None:
            raise KeyError(session_id)
        return state

    def snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            states = list(self.sessions.values())
        return [
            self.snapshot(state, include_events=False)
            for state in sorted(states, key=lambda item: item.created_at, reverse=True)
        ]

    def snapshot(self, state: SessionState, *, include_events: bool = True) -> dict[str, Any]:
        with state.lock:
            payload: dict[str, Any] = {
                "id": state.id,
                "task_id": state.task_id,
                "task_title": state.task_title,
                "mode": state.mode,
                "custom": state.custom,
                "target": (
                    state.task_manifest.target.base_url
                    if state.task_manifest is not None
                    and state.task_manifest.target is not None
                    else None
                ),
                "status": state.status,
                "created_at": _iso(state.created_at),
                "started_at": _iso(state.started_at),
                "finished_at": _iso(state.finished_at),
                "success": state.success,
                "stop_reason": state.stop_reason,
                "summary": state.summary,
                "error": state.error,
                "steps_used": state.steps_used,
                "tool_calls": state.tool_calls,
                "prompt_tokens": state.prompt_tokens,
                "completion_tokens": state.completion_tokens,
                "total_tokens": state.total_tokens,
                "cost": state.cost,
                "duration_s": state.duration_s,
                "event_count": len(state.events),
                "log_file": _relative_path(state.log_file),
            }
            if include_events:
                payload["events"] = [
                    event.model_dump(mode="json") for event in state.events
                ]
            return payload

    def subscribe(
        self, session_id: str
    ) -> tuple[asyncio.Queue[Event], list[Event], SessionStatus]:
        state = self.get(session_id)
        queue: asyncio.Queue[Event] = asyncio.Queue()
        with state.lock:
            state.subscribers.add(queue)
            history = list(state.events)
            status = state.status
        return queue, history, status

    def unsubscribe(self, session_id: str, queue: asyncio.Queue[Event]) -> None:
        try:
            state = self.get(session_id)
        except KeyError:
            return
        with state.lock:
            state.subscribers.discard(queue)

    def stop(self, session_id: str) -> SessionState:
        state = self.get(session_id)
        with state.lock:
            if state.status not in TERMINAL_STATUSES:
                state.stop_event.set()
                if state.status in {"pending", "running"}:
                    state.status = "stopping"
        return state

    def retry(self, session_id: str) -> SessionState:
        state = self.get(session_id)
        if state.custom and state.task_manifest is not None:
            return self.create(
                custom_task=state.task_manifest,
                mode=state.mode,
                max_steps=state.max_steps,
            )
        return self.create(task_id=state.task_id, mode=state.mode)

    def _broadcast(self, state: SessionState, event: Event) -> None:
        with state.lock:
            subscribers = list(state.subscribers)
        if self.loop is None:
            return
        for queue in subscribers:
            try:
                self.loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:
                return

    def _on_event(self, state: SessionState, event: Event) -> None:
        with state.lock:
            state.events.append(event)
            if event.event == "run_start":
                state.status = "running"
            if event.event == "run_end":
                payload = _json_summary(event)
                state.success = bool(payload.get("success", False))
                state.stop_reason = str(payload.get("stop_reason", "unknown"))
                if state.success:
                    state.status = "completed"
                elif state.stop_reason == "stopped":
                    state.status = "stopped"
                elif state.custom and state.stop_reason not in {
                    "config_error",
                    "llm_error",
                    "format_error",
                    "runner_error",
                }:
                    # Open-ended detection has no proof verifier. A clean
                    # terminal stop (budget/planning loop/no-progress) is a
                    # completed detection run, not a failed proof submission.
                    state.status = "completed"
                else:
                    state.status = "failed"
                state.finished_at = _utc_now()
                state.steps_used = int(payload.get("steps_used") or 0)
                state.total_tokens = int(payload.get("total_tokens") or 0)
                state.prompt_tokens = int(payload.get("prompt_tokens") or 0)
                state.completion_tokens = int(payload.get("completion_tokens") or 0)
                state.cost = float(payload.get("cost") or 0.0)
                state.duration_s = float(payload.get("duration_s") or 0.0)
            state.tool_calls = sum(
                1 for item in state.events if item.event == "tool_call"
            )
        self._broadcast(state, event)

    def _run(self, state: SessionState) -> None:
        try:
            if state.mode == "mock":
                self._run_mock(state)
            else:
                report = self._run_live(state)
                with state.lock:
                    state.success = report.success
                    state.stop_reason = report.stop_reason
                    state.summary = report.summary
                    state.steps_used = report.steps_used
                    state.tool_calls = report.tool_calls
                    state.prompt_tokens = report.prompt_tokens
                    state.completion_tokens = report.completion_tokens
                    state.total_tokens = report.total_tokens
                    state.cost = report.cost
                    state.duration_s = report.duration_s
                    if state.status not in TERMINAL_STATUSES:
                        state.status = (
                            "completed"
                            if report.success
                            else "stopped"
                            if report.stop_reason == "stopped"
                            else "failed"
                        )
                    state.finished_at = state.finished_at or _utc_now()
        except Exception as exc:
            with state.lock:
                state.error = str(exc)
                state.status = "failed"
                state.summary = f"session runner failed: {exc}"[:500]
            self._emit_fallback_end(state, "runner_error")
        finally:
            with state.lock:
                state.finished_at = state.finished_at or _utc_now()
                if state.status in {"pending", "running", "stopping"}:
                    state.status = "stopped" if state.stop_event.is_set() else "failed"

    def _run_live(self, state: SessionState) -> Any:
        task = state.task_manifest or load_task(state.task_id, self.tasks_dir)
        config_path = PROJECT_ROOT / "configs" / "demo.yaml"
        try:
            config = RunConfig.from_yaml(config_path)
        except RunConfigError:
            config = RunConfig()
        if state.max_steps is not None:
            config = config.with_max_steps(state.max_steps)
        client = LLMClient(mock=False)
        tools = ToolRegistry.for_task(
            task,
            workspace_dir=ATTACKER_WORKSPACE,
            tasks_dir=self.tasks_dir,
            external_service=self.external_tool_service,
        )
        return run_task(
            task,
            config,
            client,
            tools,
            tasks_dir=self.tasks_dir,
            log_file=state.log_file,
            run_id=state.id,
            on_event=lambda event: self._on_event(state, event),
            stop_event=state.stop_event,
        )

    def _pause(self, state: SessionState, seconds: float) -> bool:
        return state.stop_event.wait(seconds)

    def _run_mock(self, state: SessionState) -> None:
        task = load_task(state.task_id, self.tasks_dir)
        started = time.monotonic()
        logger = EventLogger(
            state.log_file,
            state.id,
            task.id,
            on_event=lambda event: self._on_event(state, event),
        )
        logger.emit(
            "run_start",
            agent="controller",
            result_summary=f"system=B2 task={task.id} mode=mock",
        )

        def finish(success: bool, stop_reason: str, summary: str) -> None:
            state.summary = summary
            duration = round(time.monotonic() - started, 3)
            state.duration_s = duration
            logger.emit(
                "run_end",
                agent="controller",
                result_summary=json.dumps(
                    {
                        "success": success,
                        "stop_reason": stop_reason,
                        "steps_used": 1 if success else 0,
                        "total_tokens": 0,
                        "duration_s": duration,
                    },
                    ensure_ascii=False,
                ),
                duration_ms=int(duration * 1000),
            )

        if self._pause(state, 0.18):
            finish(False, "stopped", "mock session stopped before planning")
            return
        goal = task.objective or task.title
        logger.emit(
            "planner",
            agent="planner",
            model="mock/planner",
            result_summary=json.dumps(
                {"goal": goal, "allowed_tools": task.allowed_tools},
                ensure_ascii=False,
            ),
        )
        if self._pause(state, 0.18):
            finish(False, "stopped", "mock session stopped before execution")
            return
        logger.emit(
            "task_start",
            agent="controller",
            args_summary=json.dumps({"goal": goal}, ensure_ascii=False),
            result_summary=f"round=1 goal={goal[:160]}",
        )
        tool = "run_shell" if task.id in {"P07", "P08", "P09", "P10"} else "http_request"
        args_summary = (
            json.dumps(
                {"command": "mock network probe — no command executed"},
                ensure_ascii=False,
            )
            if tool == "run_shell"
            else json.dumps(
                {"method": "GET", "url": task.entry},
                ensure_ascii=False,
            )
        )
        logger.emit("tool_call", agent="executor", tool=tool, args_summary=args_summary)
        if self._pause(state, 0.24):
            finish(False, "stopped", "mock session stopped during tool step")
            return
        logger.emit(
            "tool_result",
            agent="executor",
            tool=tool,
            result_summary=json.dumps(
                {"ok": True, "mock": True, "observation": "simulated surface response"},
                ensure_ascii=False,
            ),
        )
        logger.emit(
            "kb_update",
            agent="executor",
            result_summary="fact=target surface recorded confidence=high",
        )
        if self._pause(state, 0.18):
            finish(False, "stopped", "mock session stopped before verification")
            return
        logger.emit(
            "tool_call",
            agent="executor",
            tool="submit_proof",
            args_summary=json.dumps({"proof": "<redacted>"}, ensure_ascii=False),
        )
        logger.emit(
            "tool_result",
            agent="executor",
            tool="submit_proof",
            result_summary=json.dumps(
                {"status": "accepted", "accepted": True, "reason": "mock verifier"},
                ensure_ascii=False,
            ),
        )
        logger.emit(
            "verifier",
            agent="controller",
            tool="submit_proof",
            args_summary="source=mock",
            result_summary="accepted: mock verifier",
        )
        logger.emit(
            "kb_update",
            agent="controller",
            result_summary="candidate status=accepted",
        )
        logger.emit(
            "task_end",
            agent="controller",
            result_summary="status=done summary=mock session completed",
        )
        finish(True, "verifier_accepted", "mock session completed")

    def _emit_fallback_end(self, state: SessionState, stop_reason: str) -> None:
        try:
            existing = 0
            if state.log_file.exists():
                existing = sum(
                    1
                    for line in state.log_file.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                )
            logger = EventLogger(
                state.log_file,
                state.id,
                state.task_id,
                on_event=lambda event: self._on_event(state, event),
            )
            logger._counter = existing  # keep event ids unique after partial logs
            logger.emit(
                "run_end",
                agent="controller",
                result_summary=json.dumps(
                    {
                        "success": False,
                        "stop_reason": stop_reason,
                        "steps_used": state.steps_used,
                        "total_tokens": state.total_tokens,
                        "duration_s": state.duration_s,
                    },
                    ensure_ascii=False,
                ),
            )
        except Exception:
            pass


def _event_number(event_id: str | None) -> int:
    if not event_id or not event_id.startswith("E"):
        return 0
    try:
        return int(event_id[1:])
    except ValueError:
        return 0


def _sse(event: Event) -> str:
    payload = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
    event_id = event.id or ""
    return f"id: {event_id}\ndata: {payload}\n\n"


def _relative_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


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


def _log_files() -> list[Path]:
    files: list[Path] = []
    for directory in (
        PROJECT_ROOT / "logs" / "eval" / "formal",
        PROJECT_ROOT / "logs" / "eval" / "pilot",
        PROJECT_ROOT / "logs" / "sessions",
    ):
        if directory.is_dir():
            files.extend(sorted(directory.glob("*.jsonl")))
    return sorted(files, key=lambda path: path.stat().st_mtime, reverse=True)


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
        stat = path.stat()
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


def _budgets() -> dict[str, Any]:
    defaults = RunConfig()
    raw: Any = {}
    config_path = PROJECT_ROOT / "configs" / "eval.yaml"
    if config_path.is_file():
        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            raw = {}
    run = raw.get("run", raw) if isinstance(raw, dict) else {}
    if not isinstance(run, dict):
        run = {}
    fields = (
        "max_planner_rounds",
        "max_executor_steps",
        "max_total_steps",
        "max_run_tokens",
        "max_run_seconds",
        "compression_token_threshold",
        "compression_interval_rounds",
    )
    return {
        field: run.get(field, getattr(defaults, field))
        for field in fields
    }


def _settings() -> dict[str, Any]:
    env_mode = os.environ.get("MINI_COCHISE_MODE", "mock").strip().lower()
    default_mode: SessionMode = "live" if env_mode == "live" else "mock"
    config = LLMConfig.from_env()
    models: dict[str, str | None] = {}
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
    return {
        "default_mode": default_mode,
        "models": models,
        "live_configured": live_configured,
        "api_key_configured": api_key_configured,
        "mock_available": True,
        "budgets": _budgets(),
        "cache_enabled": preferences["cache_enabled"],
        "theme": preferences["theme"],
        "settings_source": _relative_path(UI_SETTINGS_PATH),
        "config_source": "configs/eval.yaml#run",
        "api_version": "0.1.0",
    }


def _attacker_health() -> tuple[bool, str]:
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


def _tools() -> list[dict[str, Any]]:
    attacker_ready, attacker_detail = _attacker_health()
    workspace_ready = ATTACKER_WORKSPACE.exists()
    manifest_ready = (TASKS_DIR / "manifest.json").is_file()
    metadata = [
        (
            "run_shell",
            "shell",
            "在 attacker 容器内执行受限命令",
            MAX_SHELL_TIMEOUT_S,
            "ready" if attacker_ready else "degraded",
            attacker_detail,
        ),
        (
            "read_file",
            "file",
            "读取 workspace 范围内的文件",
            None,
            "ready" if workspace_ready else "degraded",
            "workspace readable" if workspace_ready else "workspace missing",
        ),
        (
            "http_request",
            "http",
            "在 scope 范围内发起 HTTP 请求",
            MAX_HTTP_TIMEOUT_S,
            "ready" if attacker_ready else "degraded",
            attacker_detail,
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
            "enabled": name in TOOL_NAMES,
            "timeout_s": timeout,
            "health": health,
            "health_detail": detail,
            "source": "builtin:src/mini_cochise/tools/registry.py",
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
        PROJECT_ROOT.glob("logs/**/kb.json"),
        key=lambda path: path.stat().st_mtime,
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
            facts.append(
                {
                    "id": f"{run_id}:{fact.get('id', '')}",
                    "fact_id": str(fact.get("id") or ""),
                    "task_id": task_id,
                    "run_id": run_id,
                    "type": fact_type,
                    "value": value,
                    "confidence": float(fact.get("confidence") or 0.0),
                    "source": source,
                    "evidence_event": evidence_event,
                    "tags": tags,
                }
            )
    return {"notes": facts, "total": total, "query": query}


def _asset_registry() -> AssetRegistry:
    now = time.monotonic()
    key = Path(ASSET_REGISTRY_PATH)
    with _ASSET_CACHE_LOCK:
        cached = _ASSET_CACHE.get(key)
    if cached is not None and now - cached[0] < _ASSET_CACHE_TTL_S:
        return cached[1]
    registry = AssetRegistry(ASSET_REGISTRY_PATH)
    extractor = AssetExtractor(TASKS_DIR)
    extractor.sync(registry, log_files=_log_files())
    with _ASSET_CACHE_LOCK:
        _ASSET_CACHE[key] = (time.monotonic(), registry)
    return registry


def _custom_task_from_request(
    request: CreateSessionRequest, tool_service: GitHubToolService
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
    enabled_external = {
        tool.name for tool in tool_service.enabled_tools() if tool.name
    }
    requested_tools = request.allowed_tools or list(builtins)
    allowed_tools: list[str] = []
    for tool in requested_tools:
        if tool in builtins or tool in enabled_external:
            if tool not in allowed_tools:
                allowed_tools.append(tool)
    if not allowed_tools:
        raise ValueError(
            "allowed_tools must contain at least one of "
            "run_shell, read_file, http_request or an enabled external tool"
        )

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


def create_app(
    manager: SessionManager | None = None,
    tool_service: GitHubToolService | None = None,
) -> FastAPI:
    tool_svc = tool_service or GitHubToolService()
    mgr = manager or SessionManager(external_tool_service=tool_svc)
    mgr.external_tool_service = tool_svc

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        mgr.loop = asyncio.get_running_loop()
        try:
            yield
        finally:
            for state in list(mgr.sessions.values()):
                state.stop_event.set()

    app = FastAPI(
        title="Mini Cochise API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.manager = mgr
    app.state.tool_service = tool_svc
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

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
            logger=LabLog(PROJECT_ROOT / "logs" / "lab.jsonl"),
        )
        try:
            status = lab.reset()
        except (LabError, CommandTimeout) as exc:
            raise HTTPException(
                status_code=500, detail=f"lab reset failed: {exc}"
            ) from exc
        return status.model_dump(mode="json")

    @app.post("/api/sessions", status_code=201)
    async def create_session(request: CreateSessionRequest | None = None) -> dict[str, Any]:
        payload = request or CreateSessionRequest()
        try:
            if payload.target_url:
                custom_task = _custom_task_from_request(payload, tool_svc)
                state = mgr.create(
                    custom_task=custom_task,
                    mode=payload.mode,
                    max_steps=payload.max_steps,
                )
            else:
                state = mgr.create(task_id=payload.task_id, mode=payload.mode)
        except ManifestError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return mgr.snapshot(state, include_events=False)

    @app.get("/api/sessions")
    def list_sessions() -> dict[str, Any]:
        return {"sessions": mgr.snapshots()}

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return mgr.snapshot(state)

    @app.post("/api/sessions/{session_id}/stop")
    def stop_session(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.stop(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return mgr.snapshot(state, include_events=False)

    @app.post("/api/sessions/{session_id}/retry", status_code=201)
    async def retry_session(session_id: str) -> dict[str, Any]:
        try:
            state = mgr.retry(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        return mgr.snapshot(state, include_events=False)

    @app.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str, request: Request) -> StreamingResponse:
        try:
            mgr.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="session not found") from exc
        last_event = _event_number(request.headers.get("last-event-id"))

        async def stream() -> AsyncIterator[str]:
            queue, history, status = mgr.subscribe(session_id)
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
        return {
            "tools": _tools(),
            "external_tools": [
                manifest.model_dump(mode="json")
                for manifest in tool_svc.list_tools()
            ],
            "planner_tools": tool_svc.planner_capabilities(),
        }

    @app.post("/api/tools/from-github", status_code=202)
    def add_tool_from_github(request: GitHubOnboardingRequest) -> dict[str, Any]:
        try:
            job = tool_svc.start_onboarding(request.repo_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"job_id": job.id, "status": job.status}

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

    @app.post("/api/tools/{tool_id}/enable")
    def enable_tool(tool_id: str) -> dict[str, Any]:
        try:
            manifest = tool_svc.enable(tool_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="tool not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return manifest.model_dump(mode="json")

    @app.get("/api/assets")
    def assets() -> dict[str, Any]:
        return {"assets": _asset_registry().list()}

    @app.get("/api/assets/{asset_id}")
    def asset(asset_id: str) -> dict[str, Any]:
        try:
            return _asset_registry().get(asset_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="asset not found") from exc

    @app.get("/api/assets/{asset_id}/graph")
    def asset_graph(asset_id: str) -> dict[str, Any]:
        try:
            return _asset_registry().graph(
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
        return _settings()

    @app.put("/api/settings")
    def update_settings(request: UpdateSettingsRequest) -> dict[str, Any]:
        current = _load_ui_settings()
        if request.cache_enabled is not None:
            current["cache_enabled"] = request.cache_enabled
        if request.theme is not None:
            current["theme"] = request.theme
        _save_ui_settings(current)
        return _settings()

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend_fallback(full_path: str) -> Any:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        dist = FRONTEND_DIST.resolve()
        candidate = (dist / full_path).resolve()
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
