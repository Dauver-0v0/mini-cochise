"""0.6.3 live policy updates: PATCH permission_mode/scope on running sessions."""

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.lab import CommandResult
from mini_cochise.mcp_service import McpContext
from mini_cochise.models import ToolResult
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


class FakeTools:
    def __init__(self):
        self.available_tools = ["run_shell", "read_file", "http_request", "tool"]
        self.workspace_root = "/workspace"
        self.calls = []
        self.http_requests = []

    def external_capabilities(self):
        return []

    def http_request(self, method, url, timeout_s=10):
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

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool == "http_request":
            return self.http_request(
                args.get("method", "GET"), args.get("url", ""), args.get("timeout_s", 10)
            )
        if tool == "run_shell":
            return ToolResult(
                tool="run_shell",
                ok=True,
                output={"exit_code": 0, "stdout": "ok\n", "stderr": "", "truncated": False},
            )
        if tool == "read_file":
            return ToolResult(tool="read_file", ok=True, output={"path": args.get("path")})
        return ToolResult(
            tool=tool,
            ok=True,
            output={"exit_code": 0, "stdout": "ok\n", "stderr": "", "truncated": False},
        )


class BlockingTools(FakeTools):
    """Real fake tool surface that pauses inside the first run_shell call."""

    def __init__(self, command="id"):
        super().__init__()
        self.command = command
        self.entered = threading.Event()
        self.release = threading.Event()
        self._blocked_once = False

    def call(self, tool, args):
        if (
            tool == "run_shell"
            and args.get("command") == self.command
            and not self._blocked_once
        ):
            self._blocked_once = True
            self.calls.append((tool, args))
            self.entered.set()
            if not self.release.wait(8.0):
                raise RuntimeError("test never released the first run_shell call")
            return ToolResult(
                tool="run_shell",
                ok=True,
                output={"exit_code": 0, "stdout": "uid=0(root)\n", "stderr": "", "truncated": False},
            )
        return super().call(tool, args)


class BlockingRunner:
    """Fake docker runner for a real ToolRegistry; blocks the warmup command."""

    def __init__(self, entered, release):
        self.calls = []
        self._entered = entered
        self._release = release
        self._blocked = False

    def run(self, args, *, timeout_s=120, cwd=None):
        command = [str(item) for item in args]
        self.calls.append(command)
        joined = " ".join(command)
        if not self._blocked and "echo warmup" in joined:
            self._blocked = True
            self._entered.set()
            if not self._release.wait(8.0):
                raise RuntimeError("test never released the warmup command")
        if "curl" in joined:
            return CommandResult(
                exit_code=0,
                stdout="HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok",
                stderr="",
            )
        return CommandResult(exit_code=0, stdout="ok\n", stderr="")


def _resp(text):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _spec(tools, goal="goal", steps=1):
    return {
        "goal": goal,
        "hypothesis": "evidence driven",
        "allowed_tools": tools,
        "max_executor_steps": steps,
        "success_criteria": "observation recorded",
    }


def _finish_plan():
    return _spec(["finish_task"], "summarize")


def _finish_action(summary="最终摘要：已完成。"):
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
            return _resp(json.dumps(executor_actions[min(index, len(executor_actions) - 1)]))
        raise RuntimeError("skip compressor")

    return completion


def _setup(tmp_path, completion=None, tools=None, tools_factory=None, **manager_kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    if tools_factory is None and tools is not None:
        tools_factory = lambda task: tools  # noqa: E731
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=tools_factory,
        **manager_kwargs,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def _wait_terminal(client, session_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


def _wait_pending_approval(client, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        approvals = client.get(f"/api/sessions/{session_id}/approvals").json()["approvals"]
        pending = [item for item in approvals if item["status"] == "pending"]
        if pending:
            return pending[0]
        time.sleep(0.05)
    raise AssertionError("no pending approval appeared")


def _policy_events(payload):
    return [
        json.loads(event["result_summary"])
        for event in payload.get("events", [])
        if event["event"] == "session_policy_updated"
    ]


# --------------------------------------------------------------------------- permission_mode


def test_running_sandbox_patch_to_full_persists_and_auto_allows_pending_approval(tmp_path):
    tools = FakeTools()
    completion = _make_completion(
        [_spec(["run_shell"], "run id"), _finish_plan()],
        [
            {"tool": "run_shell", "args": {"command": "id"}},
            _finish_action("shell attempt finished"),
        ],
    )
    manager, client = _setup(tmp_path, completion=completion, tools=tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Run id.",
                "permission_mode": "sandbox",
                "recon": False,
                "max_steps": 6,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        initial_scope = created.json()["scope"]
        pending = _wait_pending_approval(client, sid)
        assert pending["tool"] == "run_shell"
        assert tools.calls == []

        patched = client.patch(
            f"/api/sessions/{sid}", json={"permission_mode": "full"}
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["permission_mode"] == "full"
        assert patched.json()["status"] in {"pending", "running"}

        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert final["permission_mode"] == "full"
        assert final["scope"] == initial_scope
        assert final["roe"]["require_confirmation"] is False
        assert tools.calls == [("run_shell", {"command": "id"})]
        approvals = final["approvals"]
        assert len(approvals) == 1
        assert approvals[0]["id"] == pending["id"]
        assert approvals[0]["status"] == "allowed"
        assert approvals[0]["reason"] == "permission switched to full"

        events = final["events"]
        names = [event["event"] for event in events]
        assert names.count("approval_required") == 1
        assert names.count("approval_decision") == 1
        assert names.count("session_policy_updated") == 1
        assert names.index("approval_required") < names.index("session_policy_updated")
        assert names.index("session_policy_updated") < names.index("approval_decision")
        decision_event = next(
            event for event in events if event["event"] == "approval_decision"
        )
        decision_payload = json.loads(decision_event["result_summary"])
        assert decision_payload["approval_id"] == pending["id"]
        assert decision_payload["decision"] == "allow"
        assert decision_payload["reason"] == "permission switched to full"
        assert decision_payload["tool"] == "run_shell"

        policy = _policy_events(final)
        assert policy == [
            {
                "previous_permission_mode": "sandbox",
                "permission_mode": "full",
                "previous_scope": initial_scope,
                "scope": initial_scope,
            }
        ]

    stored = json.loads(
        (tmp_path / "workspace" / "sessions" / f"{sid}.json").read_text(
            encoding="utf-8"
        )
    )
    assert stored["permission_mode"] == "full"
    assert stored["approvals"][0]["status"] == "allowed"
    assert stored["approvals"][0]["reason"] == "permission switched to full"

    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    snap = reloaded.snapshot(reloaded.get(sid), include_events=False)
    assert snap["permission_mode"] == "full"
    assert snap["scope"] == initial_scope
    assert snap["roe"]["require_confirmation"] is False
    assert snap["approvals"][0]["status"] == "allowed"
    reloaded_events = reloaded.snapshot(reloaded.get(sid), include_events=True)["events"]
    assert [event["event"] for event in reloaded_events].count(
        "session_policy_updated"
    ) == 1


def test_running_full_to_sandbox_starts_requiring_approval_for_subsequent_tool(tmp_path):
    tools = BlockingTools(command="id")
    completion = _make_completion(
        [
            _spec(["run_shell"], "first shell in full", steps=1),
            _spec(["run_shell"], "second shell after downgrade", steps=1),
            _finish_plan(),
        ],
        [
            {"tool": "run_shell", "args": {"command": "id"}},
            {"tool": "run_shell", "args": {"command": "whoami"}},
            _finish_action("both shells handled"),
        ],
    )
    manager, client = _setup(tmp_path, completion=completion, tools=tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Run two shells.",
                "permission_mode": "full",
                "recon": False,
                "max_steps": 8,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        assert tools.entered.wait(8.0), "first run_shell never started"
        assert tools.calls == [("run_shell", {"command": "id"})]
        assert client.get(f"/api/sessions/{sid}/approvals").json()["approvals"] == []

        patched = client.patch(
            f"/api/sessions/{sid}", json={"permission_mode": "sandbox"}
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["permission_mode"] == "sandbox"
        tools.release.set()

        pending = _wait_pending_approval(client, sid)
        assert pending["tool"] == "run_shell"
        assert "whoami" in pending["args_summary"]
        # The second call is held at the approval gate, not executed.
        assert tools.calls == [("run_shell", {"command": "id"})]
        allowed = client.post(
            f"/api/sessions/{sid}/approvals/{pending['id']}",
            json={"decision": "allow", "reason": "approved in sandbox"},
        )
        assert allowed.status_code == 200, allowed.text

        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert tools.calls == [
            ("run_shell", {"command": "id"}),
            ("run_shell", {"command": "whoami"}),
        ]
        names = [event["event"] for event in final["events"]]
        assert names.count("approval_required") == 1
        assert names.count("approval_decision") == 1
        assert final["approvals"][0]["id"] == pending["id"]
        assert final["approvals"][0]["status"] == "allowed"
        assert final["approvals"][0]["reason"] == "approved in sandbox"
        policy = _policy_events(final)
        assert len(policy) == 1
        assert policy[0]["previous_permission_mode"] == "full"
        assert policy[0]["permission_mode"] == "sandbox"


# --------------------------------------------------------------------------- scope


def test_scope_patch_updates_live_registry_and_mcp_context_and_enforces_calls(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    runner = BlockingRunner(entered, release)
    original_context = McpContext(session_id="live-scope", scope=("old.example",))
    registry = ToolRegistry(
        runner=runner,
        workspace_dir=tmp_path / "registry_ws",
        scope=["old.example"],
        mcp_context=original_context,
    )
    completion = _make_completion(
        [
            _spec(["run_shell", "http_request"], "warmup and probe", steps=2),
            _spec(["run_shell", "http_request"], "probe updated scope", steps=4),
        ],
        [
            {"tool": "run_shell", "args": {"command": "echo warmup"}},
            {"tool": "http_request", "args": {"method": "GET", "url": "http://old.example/"}},
            {"tool": "run_shell", "args": {"command": "curl http://old.example/"}},
            {"tool": "run_shell", "args": {"command": "curl http://new.example/"}},
            {"tool": "http_request", "args": {"method": "GET", "url": "http://new.example/"}},
            _finish_action("scope updated live"),
        ],
    )
    manager, client = _setup(
        tmp_path, completion=completion, tools_factory=lambda task: registry
    )
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://old.example/",
                "instructions": "Warm up then probe.",
                "permission_mode": "full",
                "recon": False,
                "max_steps": 10,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        assert entered.wait(8.0), "warmup command never reached the runner"
        state = manager.get(sid)
        initial_scope = list(state.scope)
        assert "old.example:80" in initial_scope
        assert registry.scope == initial_scope
        assert original_context.scope == ("old.example",)
        assert state.active_tools is registry
        initial_live_context = registry.mcp_context
        assert initial_live_context is not original_context
        assert initial_live_context.scope == tuple(initial_scope)
        assert state.active_mcp_context is initial_live_context

        patched = client.patch(
            f"/api/sessions/{sid}",
            json={"scope": ["  new.example  ", "", "new.example", "   "]},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["scope"] == ["new.example"]
        assert patched.json()["permission_mode"] == "full"
        assert state.scope == ["new.example"]
        assert state.request_meta["scope"] == ["new.example"]
        assert registry.scope == ["new.example"]
        live_context = registry.mcp_context
        assert live_context is not initial_live_context
        assert live_context is not original_context
        assert live_context.scope == ("new.example",)
        assert original_context.scope == ("old.example",)
        assert state.active_mcp_context is live_context

        release.set()
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert final["scope"] == ["new.example"]

    assert state.active_tools is None
    assert state.active_mcp_context is None
    assert registry.scope == ["new.example"]

    joined_calls = [" ".join(call) for call in runner.calls]
    assert len(joined_calls) == 3, joined_calls
    assert not any("old.example" in call for call in joined_calls)
    assert sum("new.example" in call for call in joined_calls) == 2

    tool_results = [
        event["result_summary"]
        for event in final["events"]
        if event["event"] == "tool_result"
    ]
    assert any(
        summary.startswith(
            "error: scope guard rejected command: command URL is not within the "
            "allowed scope: http://old.example/"
        )
        for summary in tool_results
    ), tool_results
    assert any(
        summary.startswith("error: URL is not within the allowed scope")
        for summary in tool_results
    ), tool_results
    assert any(
        '"status_code": 200' in summary and "http://new.example/" in summary
        for summary in tool_results
    ), tool_results
    policy = _policy_events(final)
    assert policy == [
        {
            "previous_permission_mode": "full",
            "permission_mode": "full",
            "previous_scope": initial_scope,
            "scope": ["new.example"],
        }
    ]


# --------------------------------------------------------------------------- validation


def test_qa_and_invalid_policy_patches_are_rejected_without_mutating(tmp_path):
    manager, client = _setup(tmp_path, tools=FakeTools())
    with client:
        created = client.post(
            "/api/sessions",
            json={"permission_mode": "qa", "title": "只读会话", "instructions": "说明"},
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]

        for mode in ("sandbox", "full"):
            rejected = client.patch(
                f"/api/sessions/{sid}", json={"permission_mode": mode}
            )
            assert rejected.status_code == 400, (mode, rejected.text)
            assert "qa" in rejected.json()["detail"]
            assert manager.get(sid).permission_mode == "qa"

        same = client.patch(f"/api/sessions/{sid}", json={"permission_mode": "qa"})
        assert same.status_code == 200, same.text
        assert same.json()["permission_mode"] == "qa"

        renamed = client.patch(
            f"/api/sessions/{sid}",
            json={
                "title": "新标题",
                "pinned": True,
                "reasoning_effort": "low",
                "permission_mode": "qa",
                "scope": None,
            },
        )
        assert renamed.status_code == 200, renamed.text
        body = renamed.json()
        assert body["title"] == "新标题"
        assert body["pinned"] is True
        assert body["reasoning_effort"] == "low"
        assert body["permission_mode"] == "qa"

        for bad in ("root", "Full", 1, ["full"]):
            invalid = client.patch(
                f"/api/sessions/{sid}", json={"permission_mode": bad}
            )
            assert invalid.status_code == 422, (bad, invalid.text)
        for bad_scope in ("example.com", [1], [None], {"host": "example.com"}):
            invalid_scope = client.patch(
                f"/api/sessions/{sid}", json={"scope": bad_scope}
            )
            assert invalid_scope.status_code == 422, (bad_scope, invalid_scope.text)
        assert manager.get(sid).permission_mode == "qa"
        assert manager.get(sid).scope == []

        # Regular sessions can never enter qa through PATCH.
        regular = client.post(
            "/api/sessions", json={"mode": "mock", "task_id": "P04"}
        )
        assert regular.status_code == 201, regular.text
        rid = regular.json()["id"]
        _wait_terminal(client, rid)
        entered_qa = client.patch(
            f"/api/sessions/{rid}", json={"permission_mode": "qa", "title": "不生效"}
        )
        assert entered_qa.status_code == 400, entered_qa.text
        assert manager.get(rid).permission_mode == "sandbox"
        assert manager.get(rid).title is None
        stayed = client.patch(
            f"/api/sessions/{rid}", json={"permission_mode": "sandbox"}
        )
        assert stayed.status_code == 200
        assert stayed.json()["permission_mode"] == "sandbox"
        regular_events = client.get(f"/api/sessions/{rid}").json()["events"]
        assert [
            event
            for event in regular_events
            if event["event"] == "session_policy_updated"
        ] == []

        qa_events = client.get(f"/api/sessions/{sid}").json()["events"]
        assert [event for event in qa_events if event["event"] == "session_policy_updated"] == []


def test_scope_cleaning_idempotency_ended_session_persistence_and_fork(tmp_path):
    manager, client = _setup(tmp_path)
    with client:
        created = client.post(
            "/api/sessions",
            json={"mode": "mock", "task_id": "P04", "title": "policy meta"},
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        initial = created.json()
        initial_scope = initial["scope"]
        initial_roe = initial["roe"]
        assert initial["permission_mode"] == "sandbox"
        assert initial_roe["confirm_tools"] == ["run_shell"]
        _wait_terminal(client, sid)

        # Switching policy on an already-finished non-qa session is allowed.
        switched = client.patch(
            f"/api/sessions/{sid}", json={"permission_mode": "full"}
        )
        assert switched.status_code == 200, switched.text
        assert switched.json()["permission_mode"] == "full"
        assert switched.json()["status"] == "completed"
        assert switched.json()["roe"] == initial_roe
        events = client.get(f"/api/sessions/{sid}").json()["events"]
        policy = _policy_events({"events": events})
        assert policy == [
            {
                "previous_permission_mode": "sandbox",
                "permission_mode": "full",
                "previous_scope": initial_scope,
                "scope": initial_scope,
            }
        ]

        # No-op patches are safe and do not append audit events.
        noop = client.patch(f"/api/sessions/{sid}", json={"permission_mode": "full"})
        assert noop.status_code == 200
        assert noop.json()["permission_mode"] == "full"
        null_noop = client.patch(
            f"/api/sessions/{sid}", json={"permission_mode": None, "scope": None}
        )
        assert null_noop.status_code == 200
        assert null_noop.json()["permission_mode"] == "full"
        assert null_noop.json()["scope"] == initial_scope
        assert len(_policy_events(client.get(f"/api/sessions/{sid}").json())) == 1

        # Scope is stripped, de-duplicated and blank entries are ignored.
        cleaned = client.patch(
            f"/api/sessions/{sid}",
            json={
                "scope": [
                    "  example.com  ",
                    "",
                    "   ",
                    "example.com",
                    "http://127.0.0.1:18080/",
                ]
            },
        )
        assert cleaned.status_code == 200, cleaned.text
        expected_scope = ["example.com", "http://127.0.0.1:18080/"]
        assert cleaned.json()["scope"] == expected_scope
        assert cleaned.json()["permission_mode"] == "full"
        assert manager.get(sid).request_meta["scope"] == expected_scope
        policy = _policy_events(client.get(f"/api/sessions/{sid}").json())
        assert policy[-1] == {
            "previous_permission_mode": "full",
            "permission_mode": "full",
            "previous_scope": initial_scope,
            "scope": expected_scope,
        }
        assert len(policy) == 2

        # Empty list is accepted and means "no allowed targets".
        emptied = client.patch(f"/api/sessions/{sid}", json={"scope": []})
        assert emptied.status_code == 200, emptied.text
        assert emptied.json()["scope"] == []
        policy = _policy_events(client.get(f"/api/sessions/{sid}").json())
        assert policy[-1]["previous_scope"] == expected_scope
        assert policy[-1]["scope"] == []
        assert len(policy) == 3

        # Metadata-only patches do not emit policy events.
        renamed = client.patch(
            f"/api/sessions/{sid}",
            json={"title": "改标题", "scope": ["api.example.com", "api.example.com"]},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["title"] == "改标题"
        assert renamed.json()["scope"] == ["api.example.com"]
        policy = _policy_events(client.get(f"/api/sessions/{sid}").json())
        assert len(policy) == 4
        assert policy[-1]["previous_scope"] == []
        assert policy[-1]["scope"] == ["api.example.com"]
        title_only = client.patch(f"/api/sessions/{sid}", json={"title": "只改标题"})
        assert title_only.status_code == 200
        assert len(_policy_events(client.get(f"/api/sessions/{sid}").json())) == 4

        # Follow-up / fork inherits the patched permission mode and scope.
        forked = client.post(
            f"/api/sessions/{sid}/fork", json={"content": "继续检查"}
        )
        assert forked.status_code == 201, forked.text
        branch = forked.json()
        assert branch["permission_mode"] == "full"
        assert branch["scope"] == ["api.example.com"]
        assert branch["roe"] == initial_roe
        _wait_terminal(client, branch["id"])

    stored = json.loads(
        (tmp_path / "workspace" / "sessions" / f"{sid}.json").read_text(
            encoding="utf-8"
        )
    )
    assert stored["permission_mode"] == "full"
    assert stored["scope"] == ["api.example.com"]
    assert stored["request_meta"]["scope"] == ["api.example.com"]
    assert stored["roe"] == initial_roe

    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    snap = reloaded.snapshot(reloaded.get(sid), include_events=False)
    assert snap["permission_mode"] == "full"
    assert snap["scope"] == ["api.example.com"]
    assert snap["roe"] == initial_roe
    assert snap["title"] == "只改标题"
    assert snap["status"] == "completed"


def test_runner_failure_before_operator_drain_does_not_spawn_endless_followups(tmp_path):
    """A failed follow-up must not treat its inherited seed message as a new orphan."""

    attempts = []

    def failing_tools_factory(task):
        attempts.append(task.id)
        raise RuntimeError("docker unavailable")

    manager, client = _setup(tmp_path, tools_factory=failing_tools_factory)
    with client:
        first = client.post("/api/sessions", json={"mode": "live", "permission_mode": "sandbox"})
        assert first.status_code == 201, first.text
        first_done = _wait_terminal(client, first.json()["id"])
        assert first_done["status"] == "failed"

        reply = client.post(
            f"/api/sessions/{first.json()['id']}/message",
            json={"content": "请继续完成刚才的检测"},
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["follow_up"] is True
        child_id = body["session"]["id"]
        child_done = _wait_terminal(client, child_id)
        assert child_done["status"] == "failed"

        # Give any (buggy) recursive follow-up thread time to appear.
        time.sleep(0.4)
        states = manager.all_states()
        assert len(states) == 2, [state.id for state in states]
        child = manager.get(child_id)
        assert child.pending_operator == []
        assert child.follow_up_session_id is None
        assert len(attempts) == 2
