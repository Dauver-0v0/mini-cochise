#!/usr/bin/env python3
"""Prepare, launch, and capture the P08/P09 live Mini Cochise API sessions.

This is an experiment runner, not application code.  It:

* reads live configuration and budgets through the running Mini Cochise API;
* verifies the frozen P08/P09 target is reachable before creating a session;
* creates at most one live session per task (the launch guard is persisted);
* waits with low-frequency polling, then saves the API snapshot, event stream,
  session log, and a redacted/concise metric summary under logs/p08-p09-runner/.

The session is created with permission_mode="full" so an unattended run does
not stall waiting for manual approvals.  The run step budget is pinned to the
task manifest max_steps (15 for P08/P09), matching the formal evaluation's
effective total-step limit.  API keys and proof values are never printed.

An explicitly labelled exploratory rerun can pass temporary /api/settings
budget overrides with --run-tag and --budget, e.g.
`--run-tag budget-retest --budget max_run_tokens=300000 --budget max_total_steps=28`.
The runner snapshots the original budgets, applies the override, and restores
the exact original budgets in a finally block with read-back verification.
The launch guard is per run tag so the first failure record stays untouched.

Usage (from the project root):

    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py preflight
    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py run --task P08
    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py run --task P08 --execute
    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py run --task P08 ^
        --run-tag budget-retest --budget max_run_tokens=300000 ^
        --budget max_total_steps=28 --execute
    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py capture --task P08 --session-id sess-...
    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py analyze --log <jsonl>
    .venv\\Scripts\\python.exe -X utf8 scripts\\run_p08_p09_live.py status

`run` without --execute is a dry-run: it performs preflight checks and prints
the exact session payload without calling POST /api/sessions.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE_URL = "http://127.0.0.1:9167"
DEFAULT_ARTIFACT_ROOT = PROJECT_ROOT / "logs" / "p08-p09-runner"
TASKS = ("P08", "P09")
TERMINAL_STATUSES = {"completed", "failed", "stopped"}
REQUIRED_TOOLS = ("run_shell", "http_request", "submit_proof")
BUDGET_FIELDS = {
    "max_planner_rounds",
    "max_executor_steps",
    "max_total_steps",
    "max_run_tokens",
    "max_run_seconds",
    "compression_token_threshold",
    "compression_interval_rounds",
}

_PROOF_RE = re.compile(
    r"\b(?:audit|cmd|proof_db|proof_cmd|proof_lfi|proof_upload|upl|lfi)"
    r"_[0-9a-f]{8,}\b",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _local_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _safe_tag(value: str | None) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "").strip()).strip("-")
    return cleaned[:60]


def _run_bucket(task_id: str, run_tag: str | None) -> str:
    tag = _safe_tag(run_tag)
    return f"{task_id}-{tag}" if tag else task_id


def _guard_path(root: Path, task_id: str, run_tag: str | None) -> Path:
    tag = _safe_tag(run_tag)
    name = f"{task_id}.{tag}.json" if tag else f"{task_id}.json"
    return root / "launches" / name


def _redact(text: Any, limit: int = 500) -> str:
    value = str(text or "")
    value = _PROOF_RE.sub(
        lambda match: match.group(0)[:10] + "…[redacted]", value
    )
    if len(value) > limit:
        value = value[:limit] + "…"
    return value


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _atomic_create_json(path: Path, payload: Any) -> None:
    """Create a JSON guard file exclusively, preventing concurrent launches."""

    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _artifact_root(value: str | None) -> Path:
    raw = value or os.environ.get("MINI_COCHISE_P0809_ROOT")
    return Path(raw).expanduser().resolve() if raw else DEFAULT_ARTIFACT_ROOT


def _opener() -> urllib.request.OpenerDirector:
    # Localhost API and direct lab access must not inherit a desktop proxy.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(
    method: str,
    url: str,
    *,
    payload: Any | None = None,
    timeout: float = 20.0,
) -> tuple[int, Any, dict[str, str]]:
    data = None
    headers = {"Accept": "application/json", "User-Agent": "mini-cochise-p0809-runner/1"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=data, headers=headers, method=method.upper()
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read()
            body: Any = None
            if raw:
                try:
                    body = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    body = {"non_json_body": raw.decode("utf-8", "replace")[:1000]}
            return int(response.status), body, dict(response.headers.items())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                body = {"non_json_body": raw.decode("utf-8", "replace")[:1000]}
        return int(exc.code), body, dict(exc.headers.items())


def _api_get(base_url: str, path: str, timeout: float = 20.0) -> Any:
    status, body, _ = _http_json("GET", base_url.rstrip("/") + path, timeout=timeout)
    if status < 200 or status >= 300:
        detail = body.get("detail") if isinstance(body, dict) else body
        raise RuntimeError(f"GET {path} -> HTTP {status}: {_redact(detail, 300)}")
    return body


def _tcp_check(host: str, port: int, timeout: float = 4.0) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _target_probe(task: dict[str, Any]) -> dict[str, Any]:
    target = task.get("target") or {}
    host = str(target.get("host") or "")
    port = int(target.get("web_port") or 0)
    entry = str(task.get("entry") or target.get("base_url") or "")
    result: dict[str, Any] = {
        "host": host,
        "port": port,
        "tcp_reachable": False,
        "entry": entry,
        "http_status": None,
        "final_url": None,
        "body_bytes": None,
        "error": None,
    }
    if not host or not port:
        result["error"] = "task has no target host/web_port"
        return result
    result["tcp_reachable"] = _tcp_check(host, port)
    if not result["tcp_reachable"]:
        result["error"] = "TCP connect failed"
        return result
    if not entry.startswith(("http://", "https://")):
        result["error"] = "task entry is not an HTTP URL"
        return result
    request = urllib.request.Request(
        entry, headers={"User-Agent": "mini-cochise-p0809-preflight/1"}
    )
    try:
        with _opener().open(request, timeout=12) as response:
            raw = response.read(8192)
            result.update(
                http_status=int(response.status),
                final_url=response.geturl(),
                body_bytes=len(raw),
            )
    except urllib.error.HTTPError as exc:
        result.update(
            http_status=int(exc.code),
            final_url=exc.geturl(),
            error=f"HTTP {exc.code}",
        )
    except Exception as exc:  # noqa: BLE001 - preflight must report, not crash
        result["error"] = f"{type(exc).__name__}: {_redact(exc, 160)}"
    return result


def _safe_settings(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        key: settings.get(key)
        for key in (
            "default_mode",
            "live_configured",
            "api_key_configured",
            "api_version",
            "config_source",
            "settings_source",
            "budgets",
            "models",
        )
    }


def _builtin_tool_health(tools_payload: Any) -> dict[str, str]:
    health: dict[str, str] = {}
    if not isinstance(tools_payload, dict):
        return health
    for item in tools_payload.get("tools") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        health[str(item["name"])] = str(item.get("health") or "unknown")
    return health


def _preflight_task(
    base_url: str,
    task_id: str,
    tasks: list[dict[str, Any]],
    settings_safe: dict[str, Any],
    tool_health: dict[str, str],
) -> dict[str, Any]:
    task = next((item for item in tasks if str(item.get("id")) == task_id), None)
    result: dict[str, Any] = {
        "task_id": task_id,
        "task_found": task is not None,
        "verifier_type": task.get("verifier_type") if task else None,
        "manifest_max_steps": task.get("max_steps") if task else None,
        "target": _target_probe(task) if task else None,
        "blocking_reasons": [],
    }
    reasons: list[str] = result["blocking_reasons"]
    if task is None:
        reasons.append(f"{task_id} missing from /api/tasks")
    elif task.get("verifier_type") != "token_hash":
        reasons.append(f"unexpected verifier type: {task.get('verifier_type')}")
    if not settings_safe.get("live_configured"):
        reasons.append("live_configured is false")
    if not settings_safe.get("api_key_configured"):
        reasons.append("api_key_configured is false")
    budgets = settings_safe.get("budgets") or {}
    if not isinstance(budgets, dict) or int(budgets.get("max_total_steps") or 0) < 1:
        reasons.append("invalid or missing budgets.max_total_steps")
    for name in REQUIRED_TOOLS:
        state = tool_health.get(name)
        if state is None:
            reasons.append(f"required builtin tool {name} is not listed by /api/tools")
        elif state.lower() not in {"ready", "ok", "healthy"}:
            reasons.append(f"builtin tool {name} health is {state}")
    target = result["target"] or {}
    status = target.get("http_status")
    if not target.get("tcp_reachable"):
        reasons.append("target TCP connect failed")
    elif not isinstance(status, int) or status < 200 or status >= 400:
        reasons.append(f"target entry HTTP status is {status!r}")
    result["ready"] = not reasons
    return result


def run_preflight(
    base_url: str, task_ids: list[str], *, write: bool = True
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "checked_at": _utc_now(),
        "base_url": base_url.rstrip("/"),
        "health": None,
        "settings": None,
        "tool_health": {},
        "tasks": {},
        "ready": False,
        "errors": [],
    }
    reasons: list[str] = []
    try:
        health = _api_get(payload["base_url"], "/api/health", timeout=8)
        payload["health"] = health
        if not isinstance(health, dict) or health.get("status") != "ok":
            reasons.append("API /api/health is not ok")
    except Exception as exc:  # noqa: BLE001
        payload["errors"].append(str(exc))
        reasons.append("Mini Cochise API is unreachable")
    if not reasons:
        try:
            settings_safe = _safe_settings(
                _api_get(payload["base_url"], "/api/settings")
            )
            payload["settings"] = settings_safe
        except Exception as exc:  # noqa: BLE001
            payload["errors"].append(str(exc))
            settings_safe = {}
            reasons.append("could not read /api/settings")
    else:
        settings_safe = {}
    tasks: list[dict[str, Any]] = []
    tool_health: dict[str, str] = {}
    if not payload["errors"]:
        try:
            task_payload = _api_get(payload["base_url"], "/api/tasks")
            tasks = list(task_payload.get("tasks") or [])
        except Exception as exc:  # noqa: BLE001
            payload["errors"].append(str(exc))
            reasons.append("could not read /api/tasks")
        try:
            tool_payload = _api_get(payload["base_url"], "/api/tools")
            tool_health = _builtin_tool_health(tool_payload)
            payload["tool_health"] = tool_health
        except Exception as exc:  # noqa: BLE001
            payload["errors"].append(str(exc))
            # Tool health is useful corroboration; the live run itself remains
            # authoritative about missing tools/runtime images.
            payload["tool_health"] = {}
    for task_id in task_ids:
        result = _preflight_task(
            payload["base_url"],
            task_id,
            tasks,
            settings_safe,
            payload["tool_health"],
        )
        payload["tasks"][task_id] = result
        if not result["ready"]:
            reasons.extend(f"{task_id}: {item}" for item in result["blocking_reasons"])
    payload["ready"] = not reasons
    payload["blocking_reasons"] = reasons
    if write:
        root = _artifact_root(None)
        _write_json(root / "preflight-latest.json", payload)
    return payload


def print_preflight(payload: dict[str, Any]) -> None:
    print(f"API: {payload['base_url']}  ready={payload['ready']}")
    settings = payload.get("settings") or {}
    if settings:
        budgets = settings.get("budgets") or {}
        print(
            "live_configured={} api_key_configured={} models={}".format(
                settings.get("live_configured"),
                settings.get("api_key_configured"),
                json.dumps(settings.get("models"), ensure_ascii=False),
            )
        )
        print("budgets=" + json.dumps(budgets, ensure_ascii=False))
    if payload.get("tool_health"):
        print("builtin_tool_health=" + json.dumps(payload["tool_health"], ensure_ascii=False))
    for task_id, result in (payload.get("tasks") or {}).items():
        target = result.get("target") or {}
        print(
            "{}: ready={} verifier={} max_steps={} target={}:{} tcp={} http={} final={}".format(
                task_id,
                result.get("ready"),
                result.get("verifier_type"),
                result.get("manifest_max_steps"),
                target.get("host"),
                target.get("port"),
                target.get("tcp_reachable"),
                target.get("http_status"),
                target.get("final_url"),
            )
        )
    for reason in payload.get("blocking_reasons") or []:
        print(f"  - {reason}")
    for error in payload.get("errors") or []:
        print(f"  ! {_redact(error, 300)}")


def _build_session_payload(task: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    task_id = str(task["id"])
    max_steps = args.max_steps if args.max_steps is not None else task.get("max_steps")
    title = args.title or f"{task_id} live pilot {_local_stamp()}"
    if getattr(args, "run_tag", None):
        title = args.title or f"{task_id} {args.run_tag} live {_local_stamp()}"
    return {
        "task_id": task_id,
        "mode": "live",
        "permission_mode": "full",
        "max_steps": max_steps,
        "title": title,
    }


def _summarize_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    run_end: dict[str, Any] = {}
    tool_counts: Counter[str] = Counter()
    verifier_results: list[str] = []
    planner_goals: list[str] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        name = event.get("event")
        if name == "run_end":
            raw = event.get("result_summary")
            if isinstance(raw, dict):
                run_end = raw
            elif isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        run_end = parsed
                except json.JSONDecodeError:
                    pass
        elif name == "tool_call" and event.get("tool"):
            tool_counts[str(event["tool"])] += 1
        elif name == "verifier":
            verifier_results.append(_redact(event.get("result_summary"), 260))
        elif name == "planner":
            raw = event.get("result_summary") or ""
            goal = ""
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict):
                    goal = str(parsed.get("goal") or "")
            except json.JSONDecodeError:
                goal = str(raw)
            if goal:
                planner_goals.append(_redact(goal, 180))
    llm_calls = [
        event
        for event in events
        if isinstance(event, dict) and event.get("event") == "llm_call"
    ]
    tool_results = [
        event
        for event in events
        if isinstance(event, dict) and event.get("event") == "tool_result"
    ]
    return {
        "events": len(events),
        "planner_rounds": sum(
            1 for event in events if isinstance(event, dict) and event.get("event") == "planner"
        ),
        "llm_calls": len(llm_calls),
        "context_compactions": sum(
            1
            for event in events
            if isinstance(event, dict) and event.get("event") == "context_compaction"
        ),
        "tool_calls_by_name": dict(tool_counts),
        "tool_result_events": len(tool_results),
        "verifier_results": verifier_results,
        "planner_goals": planner_goals,
        "run_end": {
            key: run_end.get(key)
            for key in (
                "success",
                "stop_reason",
                "steps_used",
                "tool_calls",
                "total_tokens",
                "prompt_tokens",
                "completion_tokens",
                "cost",
                "duration_s",
            )
            if key in run_end
        },
        "peak_llm_prompt_tokens": max(
            (int(event.get("prompt_tokens") or 0) for event in llm_calls), default=0
        ),
    }


def _summary_from_snapshot(
    snapshot: dict[str, Any], events: list[dict[str, Any]]
) -> dict[str, Any]:
    event_summary = _summarize_events(events)
    run_end = event_summary.get("run_end") or {}

    def pick(key: str, default: Any = None) -> Any:
        value = snapshot.get(key)
        if value is not None:
            return value
        return run_end.get(key, default)

    metrics = {
        "success": pick("success", False),
        "stop_reason": pick("stop_reason"),
        "steps_used": pick("steps_used"),
        "tool_calls": pick("tool_calls"),
        "planner_rounds": event_summary["planner_rounds"],
        "llm_calls": event_summary["llm_calls"],
        "context_compactions": event_summary["context_compactions"],
        "prompt_tokens": pick("prompt_tokens"),
        "completion_tokens": pick("completion_tokens"),
        "total_tokens": pick("total_tokens"),
        "cost": pick("cost"),
        "duration_s": pick("duration_s"),
        "event_count": snapshot.get("event_count", len(events)),
        "peak_llm_prompt_tokens": event_summary["peak_llm_prompt_tokens"],
        "tool_calls_by_name": event_summary["tool_calls_by_name"],
        "verifier_results": event_summary["verifier_results"],
    }
    safe_session = {
        key: snapshot.get(key)
        for key in (
            "id",
            "task_id",
            "task_title",
            "title",
            "mode",
            "permission_mode",
            "target",
            "status",
            "success",
            "stop_reason",
            "summary",
            "error",
            "steps_used",
            "tool_calls",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "cost",
            "duration_s",
            "event_count",
            "log_file",
            "project_id",
            "created_at",
            "started_at",
            "finished_at",
            "reasoning_effort",
            "report_available",
        )
        if key in snapshot
    }
    if isinstance(safe_session.get("summary"), str):
        safe_session["summary"] = _redact(safe_session["summary"], 600)
    if isinstance(safe_session.get("error"), str):
        safe_session["error"] = _redact(safe_session["error"], 600)
    return {
        "captured_at": _utc_now(),
        "session": safe_session,
        "metrics": metrics,
        "planner_goals": event_summary["planner_goals"],
    }


def _resolve_session_log(snapshot: dict[str, Any]) -> Path | None:
    raw = snapshot.get("log_file")
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path if path.is_file() else None


def capture_session(
    base_url: str,
    task_id: str,
    session_id: str,
    root: Path,
    *,
    snapshot: dict[str, Any] | None = None,
    run_tag: str | None = None,
) -> dict[str, Any]:
    if snapshot is None:
        snapshot = _api_get(
            base_url, f"/api/sessions/{urllib.parse.quote(session_id)}", timeout=25
        )
    if not isinstance(snapshot, dict):
        raise RuntimeError("unexpected /api/sessions/{id} response")
    run_dir = root / "runs" / _run_bucket(task_id, run_tag) / session_id
    run_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = run_dir / f"{session_id}.snapshot.json"
    _write_json(snapshot_path, snapshot)
    events = snapshot.get("events")
    if not isinstance(events, list):
        events = []
    events_path = run_dir / f"{session_id}.events.jsonl"
    with events_path.open("w", encoding="utf-8", newline="\n") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    summary = _summary_from_snapshot(snapshot, events)
    source_log = _resolve_session_log(snapshot)
    copied_log: Path | None = None
    if source_log is not None:
        copied_log = run_dir / f"{session_id}.jsonl"
        if source_log.resolve() != copied_log.resolve():
            shutil.copy2(source_log, copied_log)
    summary["artifacts"] = {
        "run_dir": str(run_dir),
        "snapshot": str(snapshot_path),
        "events": str(events_path),
        "project_session_log": str(source_log) if source_log else snapshot.get("log_file"),
        "copied_session_log": str(copied_log) if copied_log else None,
    }
    summary["run_tag"] = _safe_tag(run_tag) or None
    summary_path = run_dir / f"{session_id}.summary.json"
    summary["artifacts"]["summary"] = str(summary_path)
    _write_json(summary_path, summary)
    return summary


def print_summary(summary: dict[str, Any]) -> None:
    session = summary.get("session") or {}
    metrics = summary.get("metrics") or {}
    artifacts = summary.get("artifacts") or {}
    print(f"session_id: {session.get('id')}")
    print(
        "task: {}  mode: {}  permission_mode: {}  status: {}".format(
            session.get("task_id"),
            session.get("mode"),
            session.get("permission_mode"),
            session.get("status"),
        )
    )
    print(
        "success: {}  stop_reason: {}  steps_used: {}  tool_calls: {}  "
        "planner_rounds: {}  llm_calls: {}  context_compactions: {}".format(
            metrics.get("success"),
            metrics.get("stop_reason"),
            metrics.get("steps_used"),
            metrics.get("tool_calls"),
            metrics.get("planner_rounds"),
            metrics.get("llm_calls"),
            metrics.get("context_compactions"),
        )
    )
    print(
        "tokens: prompt={} completion={} total={} cost={} duration_s={}".format(
            metrics.get("prompt_tokens"),
            metrics.get("completion_tokens"),
            metrics.get("total_tokens"),
            metrics.get("cost"),
            metrics.get("duration_s"),
        )
    )
    print(
        "tool_calls_by_name: {}  peak_llm_prompt_tokens: {}".format(
            json.dumps(metrics.get("tool_calls_by_name"), ensure_ascii=False),
            metrics.get("peak_llm_prompt_tokens"),
        )
    )
    verifiers = metrics.get("verifier_results") or []
    print(
        "verifier_results[{}]: {}".format(
            len(verifiers), " | ".join(verifiers) if verifiers else "(none)"
        )
    )
    if session.get("summary"):
        print("summary: " + _redact(session.get("summary"), 700))
    if session.get("error"):
        print("error: " + _redact(session.get("error"), 700))
    if artifacts:
        print("summary_file: " + str(artifacts.get("summary")))
        print("events_file: " + str(artifacts.get("events")))
        print("session_log: " + str(artifacts.get("project_session_log")))
        if artifacts.get("copied_session_log"):
            print("copied_log: " + str(artifacts.get("copied_session_log")))


def _wait_for_session(
    base_url: str,
    session_id: str,
    *,
    poll_seconds: float,
    timeout_s: float,
) -> tuple[dict[str, Any] | None, bool, list[str]]:
    started = time.monotonic()
    last_marker: tuple[Any, ...] | None = None
    snapshot: dict[str, Any] | None = None
    poll_errors: list[str] = []
    while True:
        try:
            snapshot = _api_get(
                base_url,
                f"/api/sessions/{urllib.parse.quote(session_id)}",
                timeout=25,
            )
            if isinstance(snapshot, dict):
                marker = (
                    snapshot.get("status"),
                    snapshot.get("steps_used"),
                    snapshot.get("tool_calls"),
                    snapshot.get("event_count"),
                )
                if marker != last_marker:
                    print(
                        "[poll {}] status={} steps={} tool_calls={} events={}".format(
                            _utc_now()[11:19],
                            snapshot.get("status"),
                            snapshot.get("steps_used"),
                            snapshot.get("tool_calls"),
                            snapshot.get("event_count"),
                        ),
                        flush=True,
                    )
                    last_marker = marker
                status = snapshot.get("status")
                if status in TERMINAL_STATUSES:
                    return snapshot, False, poll_errors
                # Fallback for a thread that emitted run_end but missed a status.
                events = snapshot.get("events")
                if isinstance(events, list) and any(
                    isinstance(item, dict) and item.get("event") == "run_end"
                    for item in events[-4:]
                ):
                    time.sleep(min(2.0, max(0.0, poll_seconds)))
                    refreshed = _api_get(
                        base_url,
                        f"/api/sessions/{urllib.parse.quote(session_id)}",
                        timeout=25,
                    )
                    if isinstance(refreshed, dict) and refreshed.get("status") in TERMINAL_STATUSES:
                        return refreshed, False, poll_errors
        except Exception as exc:  # noqa: BLE001 - API restart transient
            message = f"{_utc_now()} {type(exc).__name__}: {_redact(exc, 240)}"
            poll_errors.append(message)
            print("[poll] " + message, flush=True)
        elapsed = time.monotonic() - started
        if elapsed >= timeout_s:
            return snapshot, True, poll_errors
        time.sleep(max(1.0, poll_seconds))


def _parse_budget_changes(items: list[str] | None) -> dict[str, int | float]:
    changes: dict[str, int | float] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--budget expects KEY=VALUE, got: {item!r}")
        key, raw_value = item.split("=", 1)
        key = key.strip()
        if key not in BUDGET_FIELDS:
            raise ValueError(f"unknown budget field: {key}")
        try:
            value = float(raw_value)
        except ValueError as exc:
            raise ValueError(f"budget {key} must be a number") from exc
        if value <= 0:
            raise ValueError(f"budget {key} must be greater than 0")
        if key != "max_run_seconds":
            if not value.is_integer():
                raise ValueError(f"budget {key} must be an integer")
            changes[key] = int(value)
        else:
            changes[key] = value
    return changes


def _get_budgets(base_url: str) -> dict[str, Any]:
    settings = _api_get(base_url, "/api/settings")
    budgets = settings.get("budgets") if isinstance(settings, dict) else None
    if not isinstance(budgets, dict):
        raise RuntimeError("GET /api/settings did not return a budgets object")
    return dict(budgets)


def _budgets_equal(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if set(left) != set(right):
        return False
    for key in left:
        try:
            if float(left[key]) != float(right[key]):
                return False
        except (TypeError, ValueError):
            if left[key] != right[key]:
                return False
    return True


def _put_budgets(base_url: str, budgets: dict[str, Any]) -> dict[str, Any]:
    status, body, _ = _http_json(
        "PUT",
        base_url.rstrip("/") + "/api/settings",
        payload={"budgets": budgets},
        timeout=25,
    )
    if status != 200:
        detail = body.get("detail") if isinstance(body, dict) else body
        raise RuntimeError(f"PUT /api/settings -> HTTP {status}: {_redact(detail, 400)}")
    returned = body.get("budgets") if isinstance(body, dict) else None
    if not isinstance(returned, dict) or not _budgets_equal(returned, budgets):
        raise RuntimeError("PUT /api/settings succeeded but budgets read-back differs")
    return returned


def _budget_journal_path(root: Path, task_id: str, run_tag: str | None) -> Path:
    tag = _safe_tag(run_tag)
    name = f"{task_id}.{tag}.budget.json" if tag else f"{task_id}.budget.json"
    return root / "launches" / name


def _restore_budgets(
    base_url: str,
    original: dict[str, Any],
    root: Path,
    task_id: str,
    run_tag: str | None,
) -> tuple[bool, str | None]:
    journal_path = _budget_journal_path(root, task_id, run_tag)
    try:
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        journal = {
            "task_id": task_id,
            "run_tag": _safe_tag(run_tag) or None,
            "original_budgets": original,
        }
    last_error: str | None = None
    for attempt in range(1, 4):
        try:
            _put_budgets(base_url, original)
            readback = _get_budgets(base_url)
            if _budgets_equal(readback, original):
                journal.update(
                    state="restored",
                    restored_at=_utc_now(),
                    restore_attempts=attempt,
                    restored_budgets=readback,
                )
                _write_json(journal_path, journal)
                return True, None
            last_error = "read-back budgets differ from original"
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {_redact(exc, 300)}"
        time.sleep(1.5)
    journal.update(
        state="restore_failed",
        restore_failed_at=_utc_now(),
        error=last_error,
    )
    _write_json(journal_path, journal)
    return False, last_error


def _launch_and_capture(
    args: argparse.Namespace,
    root: Path,
    marker: Path,
    launch: dict[str, Any],
    payload: dict[str, Any],
) -> int:
    try:
        status, response, _ = _http_json(
            "POST",
            args.base_url.rstrip("/") + "/api/sessions",
            payload=payload,
            timeout=35,
        )
    except Exception as exc:  # noqa: BLE001
        launch.update(state="launch_unknown", error=_redact(exc, 500), updated_at=_utc_now())
        _write_json(marker, launch)
        print("LAUNCH_UNKNOWN: " + _redact(exc, 500))
        print("Launch guard retained to avoid a duplicate paid run: " + str(marker))
        return 1
    if status != 201 or not isinstance(response, dict) or not response.get("id"):
        launch.update(
            state="launch_failed",
            http_status=status,
            response=_redact(response, 800),
            updated_at=_utc_now(),
        )
        _write_json(marker, launch)
        print(f"LAUNCH_FAILED: HTTP {status}: {_redact(response, 800)}")
        return 1
    session_id = str(response["id"])
    launch.update(
        state="created",
        session_id=session_id,
        created_at=_utc_now(),
        response_summary={
            key: response.get(key)
            for key in (
                "id",
                "task_id",
                "mode",
                "status",
                "log_file",
                "created_at",
                "permission_mode",
            )
        },
    )
    _write_json(marker, launch)
    run_dir = root / "runs" / _run_bucket(args.task, getattr(args, "run_tag", None)) / session_id
    run_dir.mkdir(parents=True, exist_ok=True)
    _write_json(run_dir / f"{session_id}.create.json", response)
    print(
        "SESSION_CREATED: {} task={} run_tag={} status={} log_file={}".format(
            session_id,
            args.task,
            getattr(args, "run_tag", None) or "-",
            response.get("status"),
            response.get("log_file"),
        ),
        flush=True,
    )
    snapshot, timed_out, poll_errors = _wait_for_session(
        args.base_url,
        session_id,
        poll_seconds=args.poll_seconds,
        timeout_s=args.timeout,
    )
    if snapshot is None:
        summary = {
            "captured_at": _utc_now(),
            "session": {"id": session_id, "task_id": args.task, "status": "unknown"},
            "metrics": {},
            "artifacts": {"run_dir": str(run_dir), "poll_errors": poll_errors},
            "timed_out": True,
            "run_tag": _safe_tag(getattr(args, "run_tag", None)) or None,
        }
        _write_json(run_dir / f"{session_id}.summary.json", summary)
        print("CAPTURE_FAILED: no session snapshot available")
        print("poll_errors=" + json.dumps(poll_errors, ensure_ascii=False))
        return 1
    summary = capture_session(
        args.base_url,
        args.task,
        session_id,
        root,
        snapshot=snapshot,
        run_tag=getattr(args, "run_tag", None),
    )
    summary["timed_out"] = timed_out
    summary["poll_errors"] = poll_errors
    _write_json(run_dir / f"{session_id}.summary.json", summary)
    print_summary(summary)
    if timed_out:
        print("CAPTURE_TIMEOUT: session was still non-terminal at the wait deadline")
        return 4
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    root = _artifact_root(args.artifact_root)
    try:
        budget_changes = _parse_budget_changes(args.budget)
    except ValueError as exc:
        print(f"INVALID_BUDGET: {exc}", file=sys.stderr)
        return 2
    if (
        budget_changes
        and args.max_steps is None
        and "max_total_steps" in budget_changes
    ):
        args.max_steps = int(budget_changes["max_total_steps"])
    preflight = run_preflight(args.base_url, [args.task])
    # Keep this output in the runner artifact tree when a custom root is used.
    _write_json(root / "preflight-latest.json", preflight)
    tag = _safe_tag(args.run_tag)
    if tag:
        _write_json(root / f"preflight-{tag}.json", preflight)
    print_preflight(preflight)
    if not preflight.get("ready"):
        print("NO_SESSION_CREATED: preflight not ready")
        return 2
    task_payload = _api_get(args.base_url.rstrip("/"), "/api/tasks")
    task = next(
        (item for item in (task_payload.get("tasks") or []) if item.get("id") == args.task),
        None,
    )
    if task is None:
        print("NO_SESSION_CREATED: task disappeared")
        return 2
    payload = _build_session_payload(task, args)
    marker = _guard_path(root, args.task, args.run_tag)
    if not args.execute:
        print("DRY_RUN: no POST /api/sessions was sent")
        if budget_changes:
            proposed = dict(preflight.get("settings", {}).get("budgets") or {})
            proposed.update(budget_changes)
            print("DRY_RUN_BUDGET: no PUT /api/settings was sent")
            print("budget_changes=" + json.dumps(budget_changes, ensure_ascii=False))
            print("planned_temporary_budgets=" + json.dumps(proposed, ensure_ascii=False))
            print("original_budgets=" + json.dumps(
                preflight.get("settings", {}).get("budgets") or {}, ensure_ascii=False
            ))
        print("payload=" + json.dumps(payload, ensure_ascii=False))
        print("launch_guard=" + str(marker))
        print(
            "effective_budget: max_total_steps={} (from task manifest unless --max-steps)"
            .format(payload["max_steps"])
        )
        return 0
    if marker.exists():
        if not args.allow_rerun:
            try:
                previous = json.loads(marker.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                previous = {}
            print(
                "ALREADY_LAUNCHED: {} state={} session_id={} marker={}".format(
                    args.task,
                    previous.get("state"),
                    previous.get("session_id"),
                    marker,
                )
            )
            print("Use capture --session-id ... to inspect the existing run.")
            return 3
        archive = marker.with_name(f"{marker.stem}.{_local_stamp()}.prev.json")
        os.replace(marker, archive)
        print("Previous launch guard archived: " + str(archive))
    launch = {
        "task_id": args.task,
        "state": "launch_pending",
        "created_at": _utc_now(),
        "base_url": args.base_url.rstrip("/"),
        "payload": payload,
        "session_id": None,
        "run_tag": tag or None,
        "budget_changes": budget_changes,
    }
    try:
        _atomic_create_json(marker, launch)
    except FileExistsError:
        print("ALREADY_LAUNCHED: concurrent launch guard exists: " + str(marker))
        return 3
    budgets_applied = False
    original_budgets: dict[str, Any] = {}
    result_code = 1
    try:
        if budget_changes:
            original_budgets = _get_budgets(args.base_url.rstrip("/"))
            temporary_budgets = dict(original_budgets)
            temporary_budgets.update(budget_changes)
            journal_path = _budget_journal_path(root, args.task, args.run_tag)
            journal = {
                "task_id": args.task,
                "run_tag": tag or None,
                "state": "applying",
                "requested_changes": budget_changes,
                "original_budgets": original_budgets,
                "temporary_budgets": temporary_budgets,
                "applying_at": _utc_now(),
            }
            _write_json(journal_path, journal)
            try:
                _put_budgets(args.base_url.rstrip("/"), temporary_budgets)
            except Exception as exc:  # noqa: BLE001
                journal.update(
                    state="apply_failed", error=_redact(exc, 400), failed_at=_utc_now()
                )
                _write_json(journal_path, journal)
                launch.update(
                    state="budget_update_failed",
                    error=_redact(exc, 500),
                    updated_at=_utc_now(),
                )
                _write_json(marker, launch)
                print("BUDGET_UPDATE_FAILED: " + _redact(exc, 500))
                result_code = 1
            else:
                budgets_applied = True
                journal.update(state="applied", applied_at=_utc_now())
                _write_json(journal_path, journal)
                print(
                    "TEMPORARY_BUDGETS_APPLIED "
                    + json.dumps(budget_changes, ensure_ascii=False)
                    + " provenance="
                    + str(journal_path),
                    flush=True,
                )
                result_code = _launch_and_capture(args, root, marker, launch, payload)
        else:
            result_code = _launch_and_capture(args, root, marker, launch, payload)
    finally:
        if budgets_applied:
            restored, restore_error = _restore_budgets(
                args.base_url.rstrip("/"),
                original_budgets,
                root,
                args.task,
                args.run_tag,
            )
            if restored:
                launch["budgets_restored"] = True
                launch["budgets_restored_at"] = _utc_now()
                _write_json(marker, launch)
                print(
                    "BUDGETS_RESTORED "
                    + json.dumps(original_budgets, ensure_ascii=False),
                    flush=True,
                )
            else:
                launch["budget_restore_failed"] = True
                launch["budget_restore_error"] = restore_error
                _write_json(marker, launch)
                print(
                    "BUDGET_RESTORE_FAILED: " + str(restore_error),
                    file=sys.stderr,
                    flush=True,
                )
                result_code = 5
    return result_code


def cmd_preflight(args: argparse.Namespace) -> int:
    task_ids = list(TASKS) if args.task == "all" else [args.task]
    payload = run_preflight(args.base_url, task_ids, write=False)
    root = _artifact_root(args.artifact_root)
    _write_json(root / "preflight-latest.json", payload)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_preflight(payload)
    return 0 if payload.get("ready") else 2


def cmd_capture(args: argparse.Namespace) -> int:
    root = _artifact_root(args.artifact_root)
    summary = capture_session(
        args.base_url,
        args.task,
        args.session_id,
        root,
        run_tag=getattr(args, "run_tag", None),
    )
    print_summary(summary)
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    reports: list[dict[str, Any]] = []
    for raw_path in args.log:
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file():
            print(f"missing log: {path}", file=sys.stderr)
            return 2
        events: list[dict[str, Any]] = []
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                print(f"{path}:{line_number}: invalid JSON", file=sys.stderr)
                return 2
            if isinstance(item, dict):
                events.append(item)
        event_summary = _summarize_events(events)
        first = events[0] if events else {}
        report = {
            "log": str(path),
            "task_id": first.get("task_id"),
            "run_id": first.get("run_id"),
            "metrics": event_summary,
        }
        reports.append(report)
        if args.json:
            continue
        metrics = event_summary
        print(f"\n=== {path.name} (task={first.get('task_id')} run_id={first.get('run_id')}) ===")
        print(
            "success={} stop_reason={} steps_used={} tool_calls={} planner_rounds={} "
            "llm_calls={} context_compactions={}".format(
                metrics["run_end"].get("success"),
                metrics["run_end"].get("stop_reason"),
                metrics["run_end"].get("steps_used"),
                metrics["run_end"].get("tool_calls"),
                metrics["planner_rounds"],
                metrics["llm_calls"],
                metrics["context_compactions"],
            )
        )
        print(
            "tokens={} prompt={} completion={} cost={} duration_s={} peak_llm_prompt_tokens={}".format(
                metrics["run_end"].get("total_tokens"),
                metrics["run_end"].get("prompt_tokens"),
                metrics["run_end"].get("completion_tokens"),
                metrics["run_end"].get("cost"),
                metrics["run_end"].get("duration_s"),
                metrics["peak_llm_prompt_tokens"],
            )
        )
        print("tool_calls_by_name=" + json.dumps(metrics["tool_calls_by_name"], ensure_ascii=False))
        print("verifier_results=" + json.dumps(metrics["verifier_results"], ensure_ascii=False))
        if args.goals:
            for index, goal in enumerate(metrics["planner_goals"], 1):
                print(f"  planner[{index}]: {goal}")
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = _artifact_root(args.artifact_root)
    print("artifact_root: " + str(root))
    launch_dir = root / "launches"
    markers = (
        sorted(
            path
            for path in launch_dir.glob("*.json")
            if not path.name.endswith(".budget.json")
        )
        if launch_dir.is_dir()
        else []
    )
    print("launches: " + str(len(markers)))
    for marker in markers:
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        print(
            "  {} state={} session_id={} created_at={}".format(
                marker.stem, data.get("state"), data.get("session_id"), data.get("created_at")
            )
        )
    summaries = sorted(
        (root / "runs").glob("*/*/*.summary.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    ) if (root / "runs").is_dir() else []
    print("captured_runs: " + str(len(summaries)))
    for path in summaries[:args.limit]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        session = data.get("session") or {}
        metrics = data.get("metrics") or {}
        print(
            "  {} task={} session={} status={} success={} stop_reason={} steps={} tool_calls={} tokens={}".format(
                path.name,
                session.get("task_id"),
                session.get("id"),
                session.get("status"),
                metrics.get("success"),
                metrics.get("stop_reason"),
                metrics.get("steps_used"),
                metrics.get("tool_calls"),
                metrics.get("total_tokens"),
            )
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run and capture P08/P09 live Mini Cochise sessions with a one-shot guard."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight", help="check API, budgets, tools and target")
    preflight.add_argument("--base-url", default=DEFAULT_BASE_URL)
    preflight.add_argument("--task", choices=(*TASKS, "all"), default="all")
    preflight.add_argument("--artifact-root", default=None)
    preflight.add_argument("--json", action="store_true")
    preflight.set_defaults(func=cmd_preflight)

    run = subparsers.add_parser("run", help="dry-run or launch one live P08/P09 session")
    run.add_argument("--task", choices=TASKS, required=True)
    run.add_argument("--execute", action="store_true", help="actually POST /api/sessions")
    run.add_argument("--base-url", default=DEFAULT_BASE_URL)
    run.add_argument("--artifact-root", default=None)
    run.add_argument("--max-steps", type=int, default=None)
    run.add_argument("--title", default=None)
    run.add_argument(
        "--run-tag",
        default=None,
        help="independent run label, e.g. budget-retest (separate guard and artifact folder)",
    )
    run.add_argument(
        "--budget",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="temporary /api/settings budget override, restored in finally",
    )
    run.add_argument("--poll-seconds", type=float, default=15.0)
    run.add_argument("--timeout", type=float, default=1200.0)
    run.add_argument(
        "--allow-rerun",
        action="store_true",
        help="archive an existing launch guard; only for an explicitly approved extra run",
    )
    run.set_defaults(func=cmd_run)

    capture = subparsers.add_parser("capture", help="fetch and summarize an existing API session")
    capture.add_argument("--task", choices=TASKS, required=True)
    capture.add_argument("--session-id", required=True)
    capture.add_argument("--base-url", default=DEFAULT_BASE_URL)
    capture.add_argument("--artifact-root", default=None)
    capture.add_argument("--run-tag", default=None)
    capture.set_defaults(func=cmd_capture)

    analyze = subparsers.add_parser("analyze", help="summarize existing JSONL run logs")
    analyze.add_argument("--log", nargs="+", required=True)
    analyze.add_argument("--json", action="store_true")
    analyze.add_argument("--goals", action="store_true", help="show redacted planner goals")
    analyze.set_defaults(func=cmd_analyze)

    status = subparsers.add_parser("status", help="list launch guards and captured summaries")
    status.add_argument("--artifact-root", default=None)
    status.add_argument("--limit", type=int, default=20)
    status.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
