"""0.6.3 backend audit regressions (API / sessions / tools / controller / LLM).

Covers concurrent session/project deletion, SSE subscribe races, approval
decision cleanup, streaming read_file, non-finite tool timeouts, controller
config-error and usage accounting, compressor fallback usage, and LLM usage
parsing robustness.
"""

from __future__ import annotations

import inspect
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import mini_cochise.api as api_module
from mini_cochise.api import SessionManager, create_app
from mini_cochise.compressor import Compressor
from mini_cochise.controller import Controller
from mini_cochise.executor import Executor
from mini_cochise.kb import KnowledgeBase
from mini_cochise.lab import CommandResult
from mini_cochise.llm_client import (
    LLMClient,
    LLMClientError,
    LLMConfig,
    LLMResponse,
    LLMUsage,
)
from mini_cochise.logger import EventLogger
from mini_cochise.models import (
    Event,
    ExecutionResult,
    PlannerTaskSpec,
    ToolResult,
)
from mini_cochise.planner import Planner, PlannerResult
from mini_cochise.run_config import RunConfig
from mini_cochise.sessions import SessionState
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools import ToolRegistry

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)


def _setup(tmp_path, **manager_kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        **manager_kwargs,
    )
    app = create_app(manager, tool_service=service)
    return manager, app, TestClient(app)


def _wait_terminal(client: TestClient, session_id: str, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.03)
    raise AssertionError(f"session {session_id} did not finish")


def _wait_finalized(manager: SessionManager, session_id: str, timeout: float = 8.0) -> SessionState:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = manager.get(session_id)
        if state.status in {"completed", "failed", "stopped"} and state.finalized:
            return state
        time.sleep(0.03)
    raise AssertionError(f"session {session_id} did not finalize")


def _bare_state(
    tmp_path: Path,
    session_id: str,
    *,
    permission_mode: str = "sandbox",
    roe: dict | None = None,
) -> SessionState:
    return SessionState(
        id=session_id,
        task_id="P01",
        task_title="t",
        mode="mock",
        log_file=tmp_path / f"{session_id}.jsonl",
        permission_mode=permission_mode,  # type: ignore[arg-type]
        roe=roe
        or {
            "require_confirmation": False,
            "confirm_tools": ["run_shell"],
            "notes": "",
        },
    )


class _FakeRunner:
    def __init__(self, handler=None):
        self.calls: list[tuple[list[str], float]] = []
        self.handler = handler

    def run(self, args, *, timeout_s=120, cwd=None):
        command = [str(item) for item in args]
        self.calls.append((command, timeout_s))
        if self.handler is not None:
            return self.handler(command, timeout_s)
        return CommandResult(exit_code=0, stdout="HTTP/1.1 200 OK\r\n\r\nok")


# --------------------------------------------------------------------------- API / static / SSE


def test_frontend_fallback_invalid_path_returns_404(tmp_path):
    _manager, _app, client = _setup(tmp_path)
    with client:
        # A NUL byte used to raise ValueError from Path.resolve() -> HTTP 500.
        assert client.get("/bad%00.js").status_code == 404
        # Ordinary SPA routes still resolve (index.html or the 503 bundle hint).
        assert client.get("/sessions/abc").status_code in {200, 503}


def test_knowledge_tolerates_corrupt_confidence_and_stat_helpers(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    run_dir = data_dir / "run-x"
    run_dir.mkdir(parents=True)
    (run_dir / "kb.json").write_text(
        json.dumps(
            {
                "run_id": "run-x",
                "task_id": "T00",
                "facts": [
                    {
                        "id": "f1",
                        "type": "artifact",
                        "value": "v",
                        "confidence": "not-a-number",
                        "evidence_event": "E1",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(api_module.storage_paths, "DATA_DIR", data_dir)
    _manager, _app, client = _setup(tmp_path)
    with client:
        response = client.get("/api/knowledge")
        assert response.status_code == 200, response.text
        notes = response.json()["notes"]
        assert len(notes) == 1
        assert notes[0]["confidence"] == 0.0
    # Helpers used for sorting/caching logs survive vanished files.
    missing = tmp_path / "ghost.jsonl"
    assert api_module._mtime_or_zero(missing) == 0.0
    assert api_module._file_signature(missing)[1:] == (0, 0)


def test_asset_registry_cache_prunes_expired_entries(tmp_path, monkeypatch):
    class _FakeRegistry:
        def __init__(self, path):
            self.path = path

    class _FakeExtractor:
        def __init__(self, tasks_dir):
            self.tasks_dir = tasks_dir

        def sync(self, registry, **kwargs):
            return []

    monkeypatch.setattr(api_module, "AssetRegistry", _FakeRegistry)
    monkeypatch.setattr(api_module, "AssetExtractor", _FakeExtractor)
    monkeypatch.setattr(api_module, "ASSET_REGISTRY_PATH", tmp_path / "assets.sqlite3")
    monkeypatch.setattr(api_module, "_log_files", lambda manager=None: [])
    monkeypatch.setattr(
        api_module,
        "_ASSET_CACHE",
        {"stale-key": (time.monotonic() - 10_000.0, object())},
    )
    registry = api_module._asset_registry(None)
    assert isinstance(registry, _FakeRegistry)
    assert "stale-key" not in api_module._ASSET_CACHE
    assert len(api_module._ASSET_CACHE) == 1


def test_blocking_session_endpoints_run_in_threadpool(tmp_path):
    _manager, app, _client = _setup(tmp_path)
    wanted = {
        ("/api/sessions", "POST"),
        ("/api/sessions/{session_id}/retry", "POST"),
    }
    found: dict[tuple[str, str], object] = {}
    for route in app.routes:
        path = getattr(route, "path", None)
        for method in getattr(route, "methods", set()) or set():
            if (path, method) in wanted:
                found[(path, method)] = route.endpoint
    assert set(found) == wanted
    for handler in found.values():
        # Blocking disk/thread work must not run on the event loop.
        assert not inspect.iscoroutinefunction(handler)


class _RacySubscribeManager(SessionManager):
    def subscribe(self, session_id):  # type: ignore[override]
        raise KeyError(session_id)


def test_sse_subscribe_race_ends_stream_cleanly(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = _RacySubscribeManager(
        log_dir=tmp_path / "sessions", external_tool_service=service
    )
    with TestClient(create_app(manager, tool_service=service)) as client:
        created = client.post("/api/sessions", json={"mode": "mock", "task_id": "P04"})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        # subscribe() raising KeyError (session deleted between route check and
        # generator start) used to bubble out of the streaming generator.
        response = client.get(f"/api/sessions/{sid}/events")
        assert response.status_code == 200
        assert response.text == ""
        client.post(f"/api/sessions/{sid}/stop")


def test_on_event_preserves_stopping_status_and_counts_tool_calls(tmp_path):
    manager, _app, _client = _setup(tmp_path)
    state = manager.create(task_id="P04", mode="mock")
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline and not state.finalized:
        time.sleep(0.02)
    assert state.finalized
    with state.lock:
        state.status = "stopping"
    manager._on_event(
        state,
        Event(
            id="E9001",
            run_id=state.id,
            task_id="P04",
            event="run_start",
            agent="controller",
        ),
    )
    # A stop request racing with thread start must not be overwritten.
    assert state.status == "stopping"
    with state.lock:
        state.tool_calls = 10
    manager._on_event(
        state,
        Event(
            id="E9002",
            run_id=state.id,
            task_id="P04",
            event="tool_call",
            agent="executor",
            tool="run_shell",
        ),
    )
    # Incremental counter (the old implementation rescanned every event).
    assert state.tool_calls == 11


# --------------------------------------------------------------------------- deletion / detach


class _AliveThread:
    def is_alive(self) -> bool:
        return True

    def join(self, timeout=None) -> None:
        return None


def test_delete_session_refuses_while_runner_thread_is_alive(tmp_path):
    manager, _app, client = _setup(tmp_path)
    with client:
        created = client.post("/api/sessions", json={"mode": "mock", "task_id": "P04"})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        state = _wait_finalized(manager, sid)
        state.thread = _AliveThread()  # type: ignore[assignment]
        blocked = client.delete(f"/api/sessions/{sid}")
        assert blocked.status_code == 409, blocked.text
        assert "still finishing" in blocked.json()["detail"]
        # Nothing was removed while the runner could still write.
        assert manager.get(sid) is state
        assert (tmp_path / "workspace" / "sessions" / f"{sid}.json").is_file()
        state.thread = None
        deleted = client.delete(f"/api/sessions/{sid}")
        assert deleted.status_code == 200, deleted.text
        assert client.get(f"/api/sessions/{sid}").status_code == 404


def test_delete_project_data_refuses_while_runner_thread_is_alive(tmp_path):
    manager, _app, client = _setup(tmp_path)
    with client:
        project = client.post("/api/projects", json={"name": "Busy Project"}).json()
        pid = project["id"]
        created = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        state = _wait_finalized(manager, sid)
        state.thread = _AliveThread()  # type: ignore[assignment]
        blocked = client.delete(f"/api/projects/{pid}", params={"delete_data": "true"})
        assert blocked.status_code == 409, blocked.text
        assert "still finishing" in blocked.json()["detail"]
        assert (tmp_path / "projects" / pid).is_dir()
        assert manager.get(sid) is state
        state.thread = None


def test_detach_project_merges_events_appended_to_new_log(tmp_path):
    manager, _app, client = _setup(tmp_path)
    with client:
        project = client.post("/api/projects", json={"name": "Detach Project"}).json()
        pid = project["id"]
        created = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        state = _wait_finalized(manager, sid)
        old_log = tmp_path / "projects" / pid / "sessions" / f"{sid}.jsonl"
        new_log = tmp_path / "sessions" / f"{sid}.jsonl"
        old_lines = old_log.read_text(encoding="utf-8").splitlines()
        assert old_lines
        # Simulate the logger switching to the legacy path and emitting one
        # event there before the old log is relocated.
        new_log.parent.mkdir(parents=True, exist_ok=True)
        late = json.dumps({"id": "E-late", "event": "operator_message"})
        new_log.write_text(late + "\n", encoding="utf-8")
        response = client.delete(f"/api/projects/{pid}")
        assert response.status_code == 200, response.text
        merged = new_log.read_text(encoding="utf-8").splitlines()
        # Late events are kept after the relocated history, never unlinked.
        assert merged[: len(old_lines)] == old_lines
        assert merged[-1] == late
        assert len(merged) == len(old_lines) + 1
        assert not old_log.exists()
        assert state.project_id is None
        assert (tmp_path / "workspace" / "sessions" / f"{sid}.json").is_file()


# --------------------------------------------------------------------------- approvals


def test_approval_decision_maps_are_cleaned_up_after_allow(tmp_path):
    manager, _app, _client = _setup(tmp_path, approval_timeout_s=5.0)
    state = _bare_state(tmp_path, "s-approval-1")
    callback = manager._make_confirmation_callback(state)
    results: list[tuple[bool, str]] = []
    thread = threading.Thread(
        target=lambda: results.append(
            callback("run_shell", {"command": "id"}, "id")
        )
    )
    thread.start()
    deadline = time.monotonic() + 3.0
    approval_id = None
    while time.monotonic() < deadline:
        with state.lock:
            pending = [item for item in state.approvals if item["status"] == "pending"]
        if pending:
            approval_id = pending[0]["id"]
            break
        time.sleep(0.01)
    assert approval_id
    decided = manager.decide_approval(state, approval_id, "allow", "ok")
    assert decided["status"] == "allowed"
    thread.join(3.0)
    assert not thread.is_alive()
    assert results == [(True, "ok")]
    with state.lock:
        assert state.approval_decisions == {}
        assert state.approval_waiters == {}


def test_approval_timeout_cleans_up_waiters_and_decisions(tmp_path):
    manager, _app, _client = _setup(tmp_path, approval_timeout_s=0.05)
    state = _bare_state(tmp_path, "s-approval-2")
    callback = manager._make_confirmation_callback(state)
    assert callback("run_shell", {"command": "id"}, "id") == (False, "timeout")
    with state.lock:
        assert state.approval_decisions == {}
        assert state.approval_waiters == {}
        assert state.approvals[0]["status"] == "denied"
        assert state.approvals[0]["reason"] == "timeout"


# --------------------------------------------------------------------------- tools


def test_registry_rejects_nonfinite_timeout_and_non_dict_params(tmp_path):
    runner = _FakeRunner()
    registry = ToolRegistry(
        runner=runner,
        workspace_dir=tmp_path / "ws",
        scope=["example.test:80", "http://example.test/"],
    )
    for bad in (float("nan"), float("inf"), float("-inf")):
        shell = registry.call("run_shell", {"command": "ls", "timeout_s": bad})
        assert shell.ok is False and "timeout_s" in (shell.error or "")
        http = registry.call(
            "http_request",
            {"method": "GET", "url": "http://example.test/", "timeout_s": bad},
        )
        assert http.ok is False and "timeout_s" in (http.error or "")
    assert runner.calls == []
    # Falsy non-dict values used to be silently ignored.
    params = registry.call(
        "http_request", {"method": "GET", "url": "http://example.test/", "params": []}
    )
    assert params.ok is False and "params must be a dictionary" in (params.error or "")
    headers = registry.call(
        "http_request", {"method": "GET", "url": "http://example.test/", "headers": []}
    )
    assert headers.ok is False and "headers must be a dictionary" in (headers.error or "")
    assert runner.calls == []


class _BoomRunner:
    def run(self, args, *, timeout_s=120, cwd=None):
        raise RuntimeError("runner exploded")


def test_registry_call_converts_unexpected_exceptions_to_tool_result(tmp_path):
    registry = ToolRegistry(runner=_BoomRunner(), workspace_dir=tmp_path / "ws")
    result = registry.call("run_shell", {"command": "ls"})
    assert result.ok is False
    assert "tool execution failed: RuntimeError: runner exploded" in (result.error or "")


def test_read_file_streaming_matches_text_slicing(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # > 64 KiB of decoded text with CRLF and multi-byte characters, so the
    # streaming implementation crosses its read-chunk boundary.
    raw = (("中文abc\r\n" * 12000) + "tail-结束").encode("utf-8")
    (workspace / "big.txt").write_bytes(raw)
    expected_text = (workspace / "big.txt").read_text(encoding="utf-8")
    registry = ToolRegistry(runner=_FakeRunner(), workspace_dir=workspace)
    cases = [
        (0, 100),
        (100, 7),
        (65530, 200),
        (70000, 500),
        (len(expected_text) - 3, 100),
        (len(expected_text) + 10, 100),
    ]
    for offset, limit in cases:
        result = registry.call(
            "read_file", {"path": "big.txt", "offset": offset, "limit": limit}
        )
        assert result.ok is True, result.error
        output = result.output
        raw_slice = expected_text[offset : offset + min(limit, 20000)]
        # ToolResult/ToolCall keep arbitrary JSON strings intact.
        assert output["content"] == raw_slice
        assert output["total_chars"] == len(expected_text)
        assert output["truncated"] == (offset + len(raw_slice) < len(expected_text))

    # A CRLF pair straddling the 65536-char read boundary, plus lone CR / CRCRLF.
    edge_raw = ("a" * 65535 + "\r\n" + "b\rc\r\r\n").encode("utf-8")
    (workspace / "edge.txt").write_bytes(edge_raw)
    edge_text = (workspace / "edge.txt").read_text(encoding="utf-8")
    assert "\r" not in edge_text and len(edge_text) == 65535 + 1 + 5
    for offset, limit in [(0, 10), (65530, 20), (65534, 10), (65535, 10), (65538, 50)]:
        result = registry.call(
            "read_file", {"path": "edge.txt", "offset": offset, "limit": limit}
        )
        assert result.ok is True, result.error
        output = result.output
        assert output["content"] == edge_text[offset : offset + limit]
        assert output["total_chars"] == len(edge_text)


# --------------------------------------------------------------------------- executor / controller


class _ExplodingTools:
    available_tools = ["read_file"]
    workspace_root = "/workspace"

    def call(self, tool, args):
        raise RuntimeError("kaput")


def test_executor_reports_tool_exceptions_as_tool_results(tmp_path):
    task = load_task("P01")
    spec = PlannerTaskSpec(
        goal="g",
        hypothesis="h",
        allowed_tools=["read_file"],
        max_executor_steps=2,
        success_criteria="c",
    )
    responses = iter(
        [
            json.dumps({"tool": "read_file", "args": {"path": "a.txt"}}),
            json.dumps({"tool": "read_file", "args": {"path": "a.txt"}}),
        ]
    )

    def completion_fn(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=next(responses)))],
            usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1, total_tokens=3),
            _hidden_params={"response_cost": 0.0},
        )

    client = LLMClient(
        config=LLMConfig(executor_model="fake", api_key="sk-test"),
        mock=False,
        completion_fn=completion_fn,
    )
    kb = KnowledgeBase(run_id="run-explode", task_id="P01")
    logger = EventLogger(tmp_path / "explode.jsonl", "run-explode", "P01")
    executor = Executor(
        client=client,
        tools=_ExplodingTools(),  # type: ignore[arg-type]
        task=task,
        kb=kb,
        logger=logger,
    )
    result = executor.execute(spec, max_steps=2)
    assert result.status == "failed"
    assert "retry after tool error must change tool arguments" in result.summary
    assert len(result.attempts) == 1
    assert result.attempts[0].ok is False
    assert "tool execution failed: RuntimeError: kaput" in (
        result.attempts[0].error or ""
    )


def test_live_session_executor_config_error_maps_to_config_error(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("EXECUTOR_MODEL", raising=False)
    monkeypatch.delenv("COMPRESSOR_MODEL", raising=False)

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        if "Mini Cochise Planner" in system:
            text = json.dumps(
                {
                    "goal": "g",
                    "hypothesis": "h",
                    "allowed_tools": ["read_file", "submit_proof"],
                    "max_executor_steps": 1,
                    "success_criteria": "c",
                }
            )
        else:
            text = "{}"
        return {
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "_hidden_params": {"response_cost": 0.01},
        }

    _manager, _app, client = _setup(tmp_path, completion_fn=completion)
    with client:
        created = client.post("/api/sessions", json={"task_id": "P01", "mode": "live"})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        final = _wait_terminal(client, sid)
        assert final["status"] == "failed", final
        assert final["stop_reason"] == "config_error", final
        assert final["summary"]
        assert final["events"][-1]["event"] == "run_end"


class _UsagePlanner:
    def __init__(self, spec: PlannerTaskSpec):
        self.spec = spec

    def plan(self, task, *, kb_summary="", budget=None):
        return PlannerResult(
            status="ok",
            task_spec=self.spec,
            model="stub/planner",
            usage=LLMUsage(
                prompt_tokens=11,
                completion_tokens=7,
                total_tokens=18,
                cost=0.5,
            ),
        )


class _IncompleteExecutor:
    def execute(self, spec, *, max_steps=None):
        return ExecutionResult(status="incomplete", summary="nothing more", needs_planner=True)


def test_controller_run_end_payload_includes_usage_and_tool_calls(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    spec = PlannerTaskSpec(
        goal="goal",
        hypothesis="hypothesis",
        allowed_tools=["run_shell", "submit_proof"],
        max_executor_steps=1,
        success_criteria="criteria",
    )
    log_path = tmp_path / "usage.jsonl"
    controller = Controller(
        task=task,
        config=RunConfig(max_planner_rounds=1, max_executor_steps=1, max_total_steps=5),
        client=LLMClient(mock=True),
        tools=ToolRegistry.for_task(
            task,
            workspace_dir=SYNTHETIC_TASKS_DIR / "T00" / "workspace",
            tasks_dir=SYNTHETIC_TASKS_DIR,
        ),
        logger=EventLogger(log_path, "run-usage", task.id),
        kb=KnowledgeBase(run_id="run-usage", task_id=task.id),
        planner=_UsagePlanner(spec),  # type: ignore[arg-type]
        executor=_IncompleteExecutor(),  # type: ignore[arg-type]
    )
    report = controller.run()
    assert report.total_tokens == 18
    events = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    run_end = next(event for event in events if event["event"] == "run_end")
    payload = json.loads(run_end["result_summary"])
    assert payload["prompt_tokens"] == 11
    assert payload["completion_tokens"] == 7
    assert payload["total_tokens"] == 18
    assert payload["cost"] == 0.5
    assert payload["tool_calls"] == 0


class _FailSecondPlannerClient:
    mock = False
    reasoning_effort = "auto"

    def __init__(self):
        self.calls = 0

    def complete(self, role, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return SimpleNamespace(
                text="not json",
                model="fake/planner",
                usage=LLMUsage(
                    prompt_tokens=1, completion_tokens=1, total_tokens=2
                ),
            )
        raise LLMClientError("second call failed")


def test_planner_llm_error_keeps_last_model_and_attempt_usage():
    planner = Planner(_FailSecondPlannerClient())  # type: ignore[arg-type]
    result = planner.plan(load_task("P01"))
    assert result.status == "llm_error"
    assert result.model == "fake/planner"
    assert result.attempts == 2
    assert result.usage.total_tokens == 2
    assert "second call failed" in (result.error or "")


# --------------------------------------------------------------------------- compressor / LLM client


class _BadOutputClient:
    mock = False

    def complete(self, role, messages, **kwargs):
        return LLMResponse(
            text="not json at all",
            model="fake/compressor",
            usage=LLMUsage(
                prompt_tokens=11,
                completion_tokens=4,
                total_tokens=15,
                cost=0.25,
            ),
        )


class _RaisingCompressorClient:
    mock = False

    def complete(self, role, messages, **kwargs):
        raise LLMClientError("provider down")


def test_compressor_fallback_keeps_usage_after_invalid_output():
    kb = KnowledgeBase(run_id="run-comp", task_id="T00")
    kb.add_fact(type="artifact", value={"path": "a"}, evidence_event="E1")
    compressor = Compressor(_BadOutputClient())  # type: ignore[arg-type]
    result = compressor.compress(kb, goal="g")
    assert result.fallback_used is True
    assert len(result.output.facts) == 1
    # The provider response arrived and was billed even though parsing failed.
    assert result.usage.prompt_tokens == 11
    assert result.usage.completion_tokens == 4
    assert result.usage.total_tokens == 15
    assert result.usage.cost == 0.25
    assert result.model == "fake/compressor"

    failed = Compressor(_RaisingCompressorClient()).compress(kb, goal="g")  # type: ignore[arg-type]
    assert failed.fallback_used is True
    assert failed.usage.total_tokens == 0
    assert failed.model is None
    assert "provider down" in (failed.error or "")


def test_llm_client_usage_hardening_and_broken_log_path(tmp_path):
    def completion_fn(**kwargs):
        return {
            "choices": [{"message": {"content": "hello"}}],
            "usage": {
                "prompt_tokens": -5,
                "completion_tokens": "7",
                "total_tokens": "not-a-number",
            },
            "_hidden_params": {"response_cost": float("inf")},
        }

    client = LLMClient(
        config=LLMConfig(executor_model="fake/model", api_key="sk-test-key"),
        mock=False,
        log_path=tmp_path,  # a directory: opening it for append raises OSError
        completion_fn=completion_fn,
    )
    response = client.complete("executor", [{"role": "user", "content": "hi"}])
    assert response.text == "hello"
    assert response.usage.prompt_tokens == 0
    assert response.usage.completion_tokens == 7
    assert response.usage.total_tokens == 7
    assert response.usage.cost == 0.0
