"""0.6.3 §4 MCP integration: registry context, approval governance, session lifecycle."""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import mini_cochise.mcp_service as mcp_service_module
from mini_cochise.api import SessionManager, create_app
from mini_cochise.lab import CommandResult
from mini_cochise.logger import EventLogger
from mini_cochise.models import ToolResult
from mini_cochise.runtime import SessionRuntime, SessionRuntimeError
from mini_cochise.sessions import SessionState
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools import ToolRegistry


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)


# --------------------------------------------------------------------------- fakes


class FakeLabLog:
    def __init__(self) -> None:
        self.entries: list[tuple[str, dict[str, Any]]] = []

    def write(self, kind: str, **kwargs: Any) -> None:
        self.entries.append((kind, kwargs))


class FakeMcpService:
    """Minimal stand-in for the 0.6.3 MCPManager contract."""

    def __init__(
        self,
        specs: list[dict[str, Any]] | None = None,
        *,
        resolve_errors: list[str] | None = None,
    ) -> None:
        self.specs = {spec["name"]: dict(spec) for spec in (specs or [])}
        self.resolve_errors = set(resolve_errors or [])
        self.calls: list[dict[str, Any]] = []
        self.closed: list[str] = []

    def enabled_tool_specs(self) -> list[dict[str, Any]]:
        return [dict(spec) for spec in self.specs.values()]

    def enabled_tool_names(self) -> list[str]:
        return list(self.specs)

    def resolve(self, full_name: str) -> dict[str, Any] | None:
        if full_name in self.resolve_errors:
            raise RuntimeError("resolve exploded")
        spec = self.specs.get(full_name)
        return dict(spec) if spec is not None else None

    def call(
        self,
        full_name: str,
        args: dict[str, Any] | None = None,
        *,
        stop_event: Any = None,
        context: Any = None,
    ) -> ToolResult:
        self.calls.append(
            {
                "tool": full_name,
                "args": args,
                "stop_event": stop_event,
                "context": context,
            }
        )
        return ToolResult(
            tool=full_name,
            ok=True,
            output={"text": "ok", "content": [], "truncated": False},
        )

    def close_session(self, session_id: str) -> None:
        self.closed.append(session_id)


class FakeTools:
    def __init__(self) -> None:
        self.available_tools = ["run_shell", "read_file", "http_request"]
        self.workspace_root = "/workspace"
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.http_requests: list[tuple[str, str]] = []

    def external_capabilities(self) -> list[dict[str, Any]]:
        return []

    def http_request(self, method: str, url: str, timeout_s: float = 10) -> ToolResult:
        self.http_requests.append((method, url))
        return ToolResult(
            tool="http_request",
            ok=True,
            output={
                "status_code": 200,
                "headers": {"server": "Fake/1.0"},
                "body": "ok",
                "url": url,
                "truncated": False,
            },
        )

    def call(self, tool: str, args: dict[str, Any]) -> ToolResult:
        self.calls.append((tool, args))
        if tool == "http_request":
            return self.http_request(
                args.get("method", "GET"),
                args.get("url", ""),
                args.get("timeout_s", 10),
            )
        if tool == "read_file":
            return ToolResult(tool="read_file", ok=True, output={"path": args.get("path")})
        return ToolResult(
            tool=tool,
            ok=True,
            output={"exit_code": 0, "stdout": "ok\n", "stderr": "", "truncated": False},
        )


def _mcp_spec(
    full_name: str,
    *,
    server_id: str = "srv",
    server_name: str = "Server",
    tool: str = "echo",
    risk: str = "read",
    approval: str = "inherit",
    transport: str = "stdio",
    enabled: bool = True,
    timeout_s: int = 10,
) -> dict[str, Any]:
    return {
        "name": full_name,
        "kind": "mcp",
        "server_id": server_id,
        "server": server_id,
        "server_name": server_name,
        "tool": tool,
        "tool_name": tool,
        "description": "test MCP tool",
        "input_schema": {"type": "object"},
        "timeout_s": timeout_s,
        "risk": risk,
        "approval": approval,
        "transport": transport,
        "full_name": full_name,
        "enabled": enabled,
    }


def _make_state(
    tmp_path: Path,
    permission_mode: str,
    *,
    roe: dict[str, Any] | None = None,
) -> SessionState:
    sid = f"sess-{permission_mode}-{uuid.uuid4().hex[:8]}"
    state = SessionState(
        id=sid,
        task_id="P01",
        task_title="t",
        mode="live",
        log_file=tmp_path / f"{sid}.jsonl",
        permission_mode=permission_mode,
        roe=roe
        or {
            "require_confirmation": False,
            "confirm_tools": ["run_shell"],
            "notes": "",
        },
    )
    state.logger = EventLogger(
        state.log_file,
        sid,
        "P01",
        on_event=lambda event, st=state: st.events.append(event),
    )
    return state


# --------------------------------------------------------------------------- registry


def test_registry_passes_mcp_context_and_exposes_governance_capabilities(tmp_path):
    full_name = "mcp__srv-read__echo"
    spec = _mcp_spec(
        full_name,
        server_id="srv-read",
        server_name="Reader",
        tool="echo",
        risk="read",
        approval="always",
        transport="http",
    )
    service = FakeMcpService([spec])
    context = SimpleNamespace(
        session_id="sess-ctx",
        container="attacker-1",
        workspace="/workspace",
        scope=("127.0.0.1:8080",),
        artifact_dir=None,
        allow_unscoped=False,
    )
    task = load_task("P01").model_copy(update={"allowed_tools": [full_name, "run_shell"]})
    stop_event = threading.Event()
    log = FakeLabLog()

    registry = ToolRegistry(
        workspace_dir=tmp_path / "ws",
        task=task,
        mcp_service=service,
        mcp_context=context,
        stop_event=stop_event,
        logger=log,
    )
    assert registry.mcp_context is context

    # Capabilities keep the compatibility fields and add governance metadata.
    caps = registry.external_capabilities()
    cap = next(item for item in caps if item["name"] == full_name)
    assert cap["kind"] == "mcp"
    assert cap["server"] == "srv-read"
    assert cap["server_name"] == "Reader"
    assert cap["capabilities"] == ["echo"]
    assert cap["timeout_s"] == 10
    assert {"name", "id", "kind", "server", "description", "args_schema"} <= set(cap)
    assert cap["risk"] == "read"
    assert cap["approval"] == "always"
    assert cap["full_name"] == full_name
    assert cap["transport"] == "http"

    result = registry.call(full_name, {"text": "hi"})
    assert result.ok is True
    assert len(service.calls) == 1
    called = service.calls[0]
    assert called["tool"] == full_name
    assert called["args"] == {"text": "hi"}
    assert called["context"] is context
    assert called["stop_event"] is stop_event

    # Tool log detail carries transport/risk without needing the full spec dump.
    kind, entry = log.entries[-1]
    assert kind == "tool_result"
    assert entry["detail"]["transport"] == "http"
    assert entry["detail"]["risk"] == "read"
    assert entry["detail"]["server"] == "srv-read"


def test_registry_for_task_and_from_environment_accept_mcp_context(tmp_path):
    context = SimpleNamespace(session_id="sess-env")
    service = FakeMcpService([])
    task = load_task("P01")

    direct = ToolRegistry.for_task(
        task,
        workspace_dir=tmp_path / "ws",
        mcp_service=service,
        mcp_context=context,
    )
    assert direct.mcp_context is context

    env = SimpleNamespace(
        runner=object(),
        config=SimpleNamespace(attacker_container="attacker", scope_entries=[]),
        workspace_dir=tmp_path / "ws",
        log=FakeLabLog(),
    )
    from_env = ToolRegistry.from_environment(
        env,
        mcp_service=service,
        mcp_context=context,
    )
    assert from_env.mcp_context is context
    assert ToolRegistry(workspace_dir=tmp_path / "ws").mcp_context is None


# --------------------------------------------------------------------------- approval policy


def test_mcp_approval_policy_matrix_for_sandbox(tmp_path):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    manager.approval_timeout_s = 0.05
    specs = [
        _mcp_spec(
            "mcp__srv__read_inherit",
            server_id="srv",
            server_name="Srv",
            tool="read_inherit",
            risk="read",
            approval="inherit",
            transport="stdio",
        ),
        _mcp_spec(
            "mcp__srv__active_inherit",
            server_id="srv",
            server_name="Srv",
            tool="active_inherit",
            risk="active",
            approval="inherit",
            transport="http",
        ),
        _mcp_spec(
            "mcp__srv__exploit_inherit",
            server_id="srv",
            server_name="Srv",
            tool="exploit_inherit",
            risk="exploit",
            approval="inherit",
            transport="stdio",
        ),
        _mcp_spec(
            "mcp__srv__read_always",
            server_id="srv",
            server_name="Srv",
            tool="read_always",
            risk="read",
            approval="always",
            transport="http",
        ),
        _mcp_spec(
            "mcp__srv__exploit_never",
            server_id="srv",
            server_name="Srv",
            tool="exploit_never",
            risk="exploit",
            approval="never",
            transport="stdio",
        ),
    ]
    service = FakeMcpService(specs, resolve_errors=["mcp__srv__boom"])
    manager.mcp_service = service

    # read+inherit and never are allowed without any approval card.
    for tool in ("mcp__srv__read_inherit", "mcp__srv__exploit_never"):
        state = _make_state(tmp_path, "sandbox")
        callback = manager._make_confirmation_callback(state)
        assert callback(tool, {"text": "ok"}, "masked-summary") == (True, "")
        assert state.approvals == []
        assert state.events == []

    expected_metadata = {
        "mcp__srv__active_inherit": (
            "srv",
            "Srv",
            "active_inherit",
            "active",
            "inherit",
            "http",
        ),
        "mcp__srv__exploit_inherit": (
            "srv",
            "Srv",
            "exploit_inherit",
            "exploit",
            "inherit",
            "stdio",
        ),
        "mcp__srv__read_always": (
            "srv",
            "Srv",
            "read_always",
            "read",
            "always",
            "http",
        ),
        # Unknown mapping, resolve exception, and missing service are conservative.
        "mcp__unknown__tool": ("", "", "", "", "", ""),
        "mcp__srv__boom": ("", "", "", "", "", ""),
    }
    keys = (
        "server_id",
        "server_name",
        "mcp_tool",
        "risk",
        "approval_policy",
        "transport",
    )
    for tool, expected in expected_metadata.items():
        state = _make_state(tmp_path, "sandbox")
        callback = manager._make_confirmation_callback(state)
        args = {"password": "super-secret-arg"}
        assert callback(tool, args, "masked-summary") == (False, "timeout")
        assert len(state.approvals) == 1
        item = state.approvals[0]
        assert item["status"] == "denied"
        assert item["reason"] == "timeout"
        # args_summary is passed through untouched; the full args are never serialized.
        assert item["args_summary"] == "masked-summary"
        serialized_item = json.dumps(item, ensure_ascii=False)
        assert "super-secret-arg" not in serialized_item
        assert tuple(item[key] for key in keys) == expected

        required_events = [e for e in state.events if e.event == "approval_required"]
        assert len(required_events) == 1
        required = required_events[0]
        required_payload = json.loads(required.result_summary or "{}")
        assert required_payload["approval_id"] == item["id"]
        assert required_payload["tool"] == tool
        assert "super-secret-arg" not in (required.result_summary or "")
        assert tuple(required_payload[key] for key in keys) == expected

        decision_events = [e for e in state.events if e.event == "approval_decision"]
        assert len(decision_events) == 1
        decision_payload = json.loads(decision_events[0].result_summary or "{}")
        assert decision_payload["approval_id"] == item["id"]
        assert decision_payload["decision"] == "deny"
        assert decision_payload["reason"] == "timeout"
        assert tuple(decision_payload[key] for key in keys) == expected

    # Missing service still requires approval for mcp__ tools (never auto-allowed).
    manager.mcp_service = None
    state = _make_state(tmp_path, "sandbox")
    callback = manager._make_confirmation_callback(state)
    assert callback("mcp__srv__exploit_never", {}, "sum") == (False, "timeout")
    assert state.approvals and state.approvals[0]["tool"] == "mcp__srv__exploit_never"


def test_mcp_approval_full_skips_and_qa_always_denies(tmp_path):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    manager.approval_timeout_s = 0.05
    specs = [
        _mcp_spec(
            "mcp__srv__always",
            tool="always",
            risk="read",
            approval="always",
            transport="http",
        ),
        _mcp_spec(
            "mcp__srv__never",
            tool="never",
            risk="exploit",
            approval="never",
            transport="stdio",
        ),
    ]
    service = FakeMcpService(specs, resolve_errors=["mcp__srv__boom"])
    manager.mcp_service = service

    for tool in (
        "mcp__srv__always",
        "mcp__srv__never",
        "mcp__unknown__tool",
        "mcp__srv__boom",
    ):
        state = _make_state(tmp_path, "full")
        callback = manager._make_confirmation_callback(state)
        assert callback(tool, {"x": 1}, "sum") == (True, "")
        assert state.approvals == []
        assert state.events == []

    for tool in (
        "mcp__srv__always",
        "mcp__srv__never",
        "mcp__unknown__tool",
        "mcp__srv__boom",
    ):
        state = _make_state(tmp_path, "qa")
        callback = manager._make_confirmation_callback(state)
        allowed, reason = callback(tool, {"x": 1}, "sum")
        assert allowed is False
        assert "qa" in reason
        assert state.approvals == []
        assert state.events == []

    # Non-MCP sandbox behavior is unchanged: run_shell still forces approval.
    state = _make_state(tmp_path, "sandbox")
    callback = manager._make_confirmation_callback(state)
    assert callback("run_shell", {"command": "id"}, "id") == (False, "timeout")
    sandbox_events = [e for e in state.events if e.event == "approval_required"]
    assert sandbox_events
    sandbox_payload = json.loads(sandbox_events[0].result_summary or "{}")
    assert sandbox_payload["tool"] == "run_shell"
    assert sandbox_payload["server_id"] == ""


def test_mcp_approval_allow_decision_keeps_metadata_on_item_and_events(tmp_path):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    service = FakeMcpService(
        [
            _mcp_spec(
                "mcp__srv__write",
                server_id="srv",
                server_name="Writer",
                tool="write",
                risk="active",
                approval="inherit",
                transport="http",
            )
        ]
    )
    manager.mcp_service = service
    state = _make_state(tmp_path, "sandbox")
    callback = manager._make_confirmation_callback(state)

    result: dict[str, Any] = {}

    def worker() -> None:
        result["value"] = callback("mcp__srv__write", {"a": 1}, "masked-summary")

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 5.0
    pending = None
    while time.monotonic() < deadline:
        with state.lock:
            pending = next(
                (item for item in state.approvals if item["status"] == "pending"),
                None,
            )
        if pending is not None:
            break
        time.sleep(0.01)
    assert pending is not None
    assert pending["tool"] == "mcp__srv__write"
    assert pending["server_id"] == "srv"
    assert pending["server_name"] == "Writer"
    assert pending["mcp_tool"] == "write"
    assert pending["risk"] == "active"
    assert pending["approval_policy"] == "inherit"
    assert pending["transport"] == "http"
    assert pending["args_summary"] == "masked-summary"

    decided = manager.decide_approval(state, pending["id"], "allow", "looks good")
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    assert result["value"] == (True, "looks good")
    assert decided["status"] == "allowed"
    assert decided["reason"] == "looks good"
    assert decided["server_id"] == "srv"
    assert decided["server_name"] == "Writer"
    assert decided["mcp_tool"] == "write"
    assert decided["risk"] == "active"
    assert decided["approval_policy"] == "inherit"
    assert decided["transport"] == "http"

    required = next(e for e in state.events if e.event == "approval_required")
    required_payload = json.loads(required.result_summary or "{}")
    assert required_payload["server_id"] == "srv"
    assert required_payload["server_name"] == "Writer"
    assert required_payload["mcp_tool"] == "write"
    assert required_payload["risk"] == "active"
    assert required_payload["approval_policy"] == "inherit"
    assert required_payload["transport"] == "http"

    decision_events = [e for e in state.events if e.event == "approval_decision"]
    assert decision_events
    decision_payload = json.loads(decision_events[-1].result_summary or "{}")
    assert decision_payload["approval_id"] == pending["id"]
    assert decision_payload["decision"] == "allow"
    assert decision_payload["reason"] == "looks good"
    assert decision_payload["server_id"] == "srv"
    assert decision_payload["server_name"] == "Writer"
    assert decision_payload["mcp_tool"] == "write"
    assert decision_payload["risk"] == "active"
    assert decision_payload["approval_policy"] == "inherit"
    assert decision_payload["transport"] == "http"

    # Persisted approvals keep the metadata fields as well.
    stored_path = manager.session_store.path_for(state.id)
    stored = json.loads(stored_path.read_text(encoding="utf-8"))
    stored_item = stored["approvals"][0]
    assert stored_item["status"] == "allowed"
    assert stored_item["server_id"] == "srv"
    assert stored_item["server_name"] == "Writer"
    assert stored_item["mcp_tool"] == "write"
    assert stored_item["risk"] == "active"
    assert stored_item["approval_policy"] == "inherit"
    assert stored_item["transport"] == "http"


# --------------------------------------------------------------------------- live session lifecycle


def _resp(text: str) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _spec(tools: list[str], goal: str = "goal", steps: int = 1) -> dict[str, Any]:
    return {
        "goal": goal,
        "hypothesis": "evidence driven",
        "allowed_tools": tools,
        "max_executor_steps": steps,
        "success_criteria": "observation recorded",
    }


def _finish_plan() -> dict[str, Any]:
    return _spec(["finish_task"], "summarize")


def _finish_action(summary: str = "done") -> dict[str, Any]:
    return {"tool": "finish_task", "args": {"summary": summary}}


def _make_completion(plan_specs, executor_actions):
    state = {"planner": 0, "executor": 0}

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        if "Mini Cochise Planner" in system:
            index = state["planner"]
            state["planner"] += 1
            return _resp(json.dumps(plan_specs[min(index, len(plan_specs) - 1)]))
        if "Mini Cochise Executor" in system:
            index = state["executor"]
            state["executor"] += 1
            return _resp(
                json.dumps(executor_actions[min(index, len(executor_actions) - 1)])
            )
        raise RuntimeError("skip compressor")

    return completion


def _wait_terminal(manager: SessionManager, session_id: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    state = manager.get(session_id)
    while time.monotonic() < deadline and state.status not in {
        "completed",
        "failed",
        "stopped",
    }:
        time.sleep(0.05)
    if state.thread is not None:
        state.thread.join(timeout=5.0)
    return state


def test_live_session_builds_mcp_context_and_closes_before_runtime_stop(tmp_path, monkeypatch):
    # Interim shim: core may not have landed McpContext yet in a parallel branch.
    if not hasattr(mcp_service_module, "McpContext"):

        class _InterimMcpContext:
            def __init__(
                self,
                session_id: str = "admin",
                container: str | None = None,
                workspace: str = "/workspace",
                scope: tuple[str, ...] = (),
                artifact_dir: Path | None = None,
                allow_unscoped: bool = False,
            ) -> None:
                self.session_id = session_id
                self.container = container
                self.workspace = workspace
                self.scope = tuple(scope)
                self.artifact_dir = artifact_dir
                self.allow_unscoped = allow_unscoped

        monkeypatch.setattr(
            mcp_service_module, "McpContext", _InterimMcpContext, raising=False
        )

    events: list[tuple[str, str]] = []
    captured: dict[str, Any] = {}

    def fake_for_task(task, **kwargs):
        captured["task"] = task
        captured.update(kwargs)
        return FakeTools()

    monkeypatch.setattr(ToolRegistry, "for_task", fake_for_task)

    class FakeRuntime:
        def start(self, **kwargs):
            events.append(("runtime_start", str(kwargs.get("session_id"))))
            return SimpleNamespace(
                workspace_dir=tmp_path / "container-ws",
                container_name="fake-attacker-container",
            )

        def stop(self, session_id: str) -> None:
            events.append(("runtime_stop", session_id))

    class RecordingMcpService(FakeMcpService):
        def close_session(self, session_id: str) -> None:
            events.append(("mcp_close", session_id))
            super().close_session(session_id)

    service = RecordingMcpService([])
    runtime = FakeRuntime()
    tool_service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=tool_service,
        completion_fn=_make_completion([_finish_plan()], [_finish_action("done")]),
        runtime_enabled=True,
        runtime_factory=lambda: runtime,
    )
    manager.mcp_service = service
    client = TestClient(create_app(manager, tool_service=tool_service))
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Finish quickly.",
                "allowed_tools": ["read_file", "http_request"],
                "recon": False,
                "max_steps": 4,
            },
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        state = _wait_terminal(manager, session_id)

    assert state.status == "completed", (state.status, state.error, state.summary)
    assert "mcp_context" in captured
    context = captured["mcp_context"]
    assert context is not None
    assert context.session_id == session_id
    assert context.container == "fake-attacker-container"
    assert context.workspace == "/workspace"
    manifest = state.task_manifest
    assert manifest is not None and manifest.target is not None
    expected_scope = tuple(
        manifest.scope + (manifest.target.scope if manifest.target else [])
    )
    assert tuple(context.scope) == expected_scope
    assert "127.0.0.1:18080" in context.scope
    assert Path(context.artifact_dir) == Path(state.log_file).parent / "mcp"
    assert captured["mcp_service"] is service
    assert captured["stop_event"] is state.stop_event
    assert captured["attacker_container"] == "fake-attacker-container"
    assert captured["container_workspace"] == "/workspace"

    # Session cleanup: close MCP connections first, then stop the runtime.
    assert service.closed == [session_id]
    assert ("runtime_start", session_id) in events
    assert ("mcp_close", session_id) in events
    assert ("runtime_stop", session_id) in events
    assert events.index(("mcp_close", session_id)) < events.index(
        ("runtime_stop", session_id)
    )


def test_fallback_registry_session_closes_mcp_session_without_runtime(tmp_path):
    service = FakeMcpService([])
    tool_service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=tool_service,
        completion_fn=_make_completion([_finish_plan()], [_finish_action("done")]),
        tools_factory=lambda task: FakeTools(),
    )
    manager.mcp_service = service
    client = TestClient(create_app(manager, tool_service=tool_service))
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Finish quickly.",
                "allowed_tools": ["read_file", "http_request"],
                "recon": False,
                "max_steps": 4,
            },
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        state = _wait_terminal(manager, session_id)

    assert state.status == "completed", (state.status, state.error, state.summary)
    assert service.closed == [session_id]


# --------------------------------------------------------------------------- runtime hardening


class _RuntimeFakeRunner:
    def __init__(self, on_run=None):
        self.calls: list[list[str]] = []
        self.on_run = on_run

    def run(self, args, *, timeout_s=120, cwd=None):
        cmd = [str(part) for part in args]
        self.calls.append(cmd)
        if self.on_run is not None:
            self.on_run(cmd)
        return CommandResult(exit_code=0, stdout="container-id\n")


def _runtime_task(scope=("127.0.0.1:18080",)):
    return SimpleNamespace(scope=list(scope), target=None)


def test_runtime_hardening_slug_collision_proxy_flags_and_invalid_args(tmp_path):
    runner = _RuntimeFakeRunner()
    runtime = SessionRuntime(
        runner=runner,
        attacker_workspace=tmp_path / "attacker",
        image="attacker:test",
        proxy_image="proxy:test",
    )
    handle = runtime.start(
        "sess-harden", _runtime_task(), workspace_dir=tmp_path / "ws"
    )
    calls_after_start = len(runner.calls)
    with pytest.raises(SessionRuntimeError):
        runtime.start("sess-harden", _runtime_task(), workspace_dir=tmp_path / "ws2")
    # A distinct session id with the same sanitized slug must not clobber the
    # live session's containers/network.
    with pytest.raises(SessionRuntimeError):
        runtime.start("SESS-HARDEN", _runtime_task(), workspace_dir=tmp_path / "ws3")
    assert len(runner.calls) == calls_after_start
    assert runtime.handle("SESS-HARDEN") is None
    assert runtime.handle("sess-harden") is handle

    proxy_run = next(
        cmd
        for cmd in runner.calls
        if cmd[:2] == ["docker", "run"] and "mc-proxy-sess-harden" in cmd
    )
    assert proxy_run[proxy_run.index("--cap-drop") + 1] == "ALL"
    assert proxy_run[proxy_run.index("--security-opt") + 1] == "no-new-privileges"
    attacker_run = next(
        cmd
        for cmd in runner.calls
        if cmd[:2] == ["docker", "run"] and "mc-attacker-sess-harden" in cmd
    )
    assert attacker_run[attacker_run.index("--cap-drop") + 1] == "ALL"

    # Unvalidated explicit arguments are rejected before any docker call.
    before = len(runner.calls)
    for kwargs in (
        {"image": "--privileged"},
        {"proxy_image": "--privileged"},
        {"egress_network": "--privileged"},
        {"proxy_image": "bad image!"},
    ):
        with pytest.raises(SessionRuntimeError):
            runtime.start(
                "sess-bad-args",
                _runtime_task(),
                workspace_dir=tmp_path / "ws-bad",
                **kwargs,
            )
    assert len(runner.calls) == before
    assert runtime.handle("sess-bad-args") is None
    assert runtime.stop("sess-harden") is True


def test_runtime_concurrent_start_guard_and_env_image_fallback(tmp_path, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def on_run(cmd):
        if cmd[:3] == ["docker", "network", "create"]:
            entered.set()
            release.wait(5.0)

    runner = _RuntimeFakeRunner(on_run=on_run)
    runtime = SessionRuntime(runner=runner, attacker_workspace=tmp_path / "attacker")
    results: dict[str, Any] = {}

    def first_start():
        try:
            results["handle"] = runtime.start(
                "sess-race",
                _runtime_task(),
                workspace_dir=tmp_path / "ws-race",
                image="attacker:race",
                proxy_image="proxy:race",
                egress_network="bridge",
            )
        except Exception as exc:  # pragma: no cover - reported via assertion
            results["error"] = exc

    thread = threading.Thread(target=first_start, daemon=True)
    thread.start()
    assert entered.wait(5.0)
    with pytest.raises(SessionRuntimeError):
        runtime.start(
            "sess-race",
            _runtime_task(),
            workspace_dir=tmp_path / "ws-race2",
            image="attacker:race",
            proxy_image="proxy:race",
            egress_network="bridge",
        )
    release.set()
    thread.join(timeout=10)
    assert "error" not in results, results.get("error")
    assert runtime.handle("sess-race") is not None
    runtime.stop("sess-race")

    # An invalid proxy image from the environment falls back to the safe default.
    monkeypatch.setenv("MINI_COCHISE_EGRESS_PROXY_IMAGE", "--privileged")
    runner2 = _RuntimeFakeRunner()
    runtime2 = SessionRuntime(runner=runner2, attacker_workspace=tmp_path / "attacker2")
    assert runtime2.proxy_image == "mini-cochise-egress-proxy:local"
    runtime2.start(
        "sess-env-image",
        _runtime_task(),
        workspace_dir=tmp_path / "ws-env2",
        image="attacker:env",
        proxy_image=None,
        egress_network="bridge",
    )
    proxy_run = next(
        cmd
        for cmd in runner2.calls
        if cmd[:2] == ["docker", "run"] and "mc-proxy-sess-env-image" in cmd
    )
    assert proxy_run[-1] == "mini-cochise-egress-proxy:local"
    assert "--privileged" not in proxy_run
    runtime2.stop("sess-env-image")
