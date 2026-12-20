"""0.6.1 unified tool policy: whitelist, Planner, recon gate, shell scope guard."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.controller import Controller
from mini_cochise.executor import Executor
from mini_cochise.kb import KnowledgeBase
from mini_cochise.lab import CommandResult
from mini_cochise.llm_client import LLMClient, LLMConfig
from mini_cochise.logger import EventLogger
from mini_cochise.models import PlannerTaskSpec, ToolCall, ToolResult
from mini_cochise.planner import Planner
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import TASKS_DIR, load_task
from mini_cochise.tool_onboarding import GitHubToolService, ToolManifest
from mini_cochise.tools import ToolRegistry
from mini_cochise.tools.scope import shell_scope_violation


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)


class FakeRunner:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def run(self, args, *, timeout_s=120, cwd=None):
        command = [str(item) for item in args]
        self.calls.append((command, timeout_s))
        if self.handler is not None:
            return self.handler(command, timeout_s)
        return CommandResult(exit_code=0, stdout="ok", stderr="")


class FakeTools:
    def __init__(self, available=None):
        self.available_tools = available or [
            "run_shell",
            "read_file",
            "http_request",
            "tool",
        ]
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


def _make_completion(plan_specs, executor_actions, captured=None):
    state = {"planner": 0, "executor": 0}

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise Planner" in system:
            index = state["planner"]
            state["planner"] += 1
            if captured is not None:
                captured.append(("planner", user))
            return _resp(json.dumps(plan_specs[min(index, len(plan_specs) - 1)]))
        if "Mini Cochise Executor" in system:
            index = state["executor"]
            state["executor"] += 1
            if captured is not None:
                captured.append(("executor", user))
            return _resp(json.dumps(executor_actions[min(index, len(executor_actions) - 1)]))
        raise RuntimeError("skip compressor")

    return completion


def _ready_manifest(**overrides):
    payload = dict(
        id="ffuf__ffuf",
        name="ffuf",
        repo_url="https://github.com/ffuf/ffuf",
        commit="8d65e0373e5f223530174e5694285af849770078",
        license="MIT",
        adapter_type="go_cli",
        capabilities=["cli", "web-fuzzing"],
        entrypoint="ffuf",
        args_schema={"type": "object", "properties": {}},
        healthcheck="--help",
        network="none",
        timeout_s=5,
        status="ready",
        enabled=True,
        healthcheck_passed=True,
        ready_to_enable=True,
        runtime_image="alpine:latest",
        artifact_path="tools_cache/builds/ffuf__ffuf-8d65e037",
    )
    payload.update(overrides)
    return ToolManifest(**payload)


def _setup(tmp_path, completion=None, tools=None, service=None):
    service = service or GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=(lambda task: tools) if tools is not None else None,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def _wait_terminal(client, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


def _wait_pending_approval(client, session_id, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        approvals = client.get(f"/api/sessions/{session_id}/approvals").json()["approvals"]
        pending = [item for item in approvals if item["status"] == "pending"]
        if pending:
            return pending[0]
        time.sleep(0.05)
    raise AssertionError("no pending approval appeared")


# --------------------------------------------------------------------------- planner / controller


def test_planner_cannot_expand_task_manifest_with_external_tools():
    task = load_task("P01")
    spec = PlannerTaskSpec(
        goal="use ffuf",
        hypothesis="enabled plugin would enumerate paths",
        allowed_tools=["ffuf", "submit_proof"],
        max_executor_steps=2,
        success_criteria="a path is observed",
    )
    with pytest.raises(ValueError, match="outside the task manifest"):
        Planner._validate_spec_tools(spec, task, {"ffuf"})
    granted = task.model_copy(
        update={"allowed_tools": [*task.allowed_tools, "ffuf"]}
    )
    Planner._validate_spec_tools(spec, granted, {"ffuf"})


def test_controller_only_passes_external_capabilities_inside_task_allowlist(tmp_path):
    task = load_task("P01")
    tools = FakeTools()
    tools.external_capabilities = lambda: [
        {"id": "ffuf__ffuf", "name": "ffuf"},
        {"id": "http_request", "name": "http_request"},
    ]
    controller = Controller(
        task=task,
        config=RunConfig(),
        client=LLMClient(mock=True),
        tools=tools,
        logger=EventLogger(tmp_path / "c.jsonl", "run-c", task.id),
        kb=KnowledgeBase(run_id="run-c", task_id=task.id),
    )
    # P01 does not allow ffuf -> only the capability already inside the manifest.
    filtered = controller._allowed_external_capabilities()
    assert [item["id"] for item in filtered] == ["http_request"]


def test_session_planner_cannot_use_enabled_plugin_outside_allowlist(tmp_path):
    captured = []
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest())
    tools = FakeTools(available=["http_request", "ffuf"])
    # Planner keeps asking for ffuf, which the session never enabled.
    completion = _make_completion(
        [_spec(["ffuf"], "try plugin")],
        [_finish_action("should not run")],
        captured=captured,
    )
    manager, client = _setup(tmp_path, completion=completion, tools=tools, service=service)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Inspect the entry page.",
                "allowed_tools": ["http_request"],
                "recon": False,
                "max_steps": 3,
            },
        )
        assert created.status_code == 201, created.text
        state = manager.get(created.json()["id"])
        assert state.task_manifest is not None
        assert "ffuf" not in state.task_manifest.allowed_tools
        final = _wait_terminal(client, created.json()["id"])
        assert final["status"] == "failed"
        assert final["stop_reason"] == "format_error"
        assert final["tool_calls"] == 0
        assert tools.calls == []
        planner_prompts = [text for role, text in captured if role == "planner"]
        assert planner_prompts
        # First planning context never advertises the disallowed plugin.
        assert "ffuf" not in planner_prompts[0]
        assert any("outside the task manifest" in prompt for prompt in planner_prompts)


def test_executor_rejects_tool_outside_task_manifest(tmp_path):
    task = load_task("P01")
    tools = FakeTools(available=["run_shell", "read_file", "http_request", "ffuf"])
    call = json.dumps({"tool": "ffuf", "args": {"arguments": ["-h"]}})

    def completion(**kwargs):
        return _resp(call)

    client = LLMClient(
        LLMConfig(planner_model="fake", executor_model="fake", api_key="fake"),
        mock=False,
        completion_fn=completion,
    )
    executor = Executor(
        client=client,
        tools=tools,
        task=task,
        kb=KnowledgeBase(run_id="run-x", task_id=task.id),
        logger=EventLogger(tmp_path / "x.jsonl", "run-x", task.id),
    )
    spec = PlannerTaskSpec(
        goal="use plugin",
        hypothesis="try it",
        allowed_tools=["ffuf"],
        max_executor_steps=2,
        success_criteria="observed",
    )
    result = executor.execute(spec, max_steps=2)
    assert result.status in {"failed", "error"}
    assert "task manifest" in result.summary
    assert tools.calls == []


# --------------------------------------------------------------------------- registry / scope


@pytest.mark.parametrize(
    "command,scope,blocked",
    [
        ("ls", [], False),
        ("id", [], False),
        ("echo hi", ["127.0.0.1:8080"], False),
        ("cat /etc/passwd", [], False),
        ("python3 exploit.py", ["127.0.0.1:8080"], False),
        ("curl http://example.com/", ["127.0.0.1:8080"], True),
        ("curl http://127.0.0.1:8080/admin", ["127.0.0.1:8080"], False),
        ("curl http://127.0.0.1:9999/", ["127.0.0.1:8080"], True),
        ("curl http://169.254.169.254/latest/meta-data/", ["169.254.169.254"], True),
        ("curl http://host.docker.internal:8080/", ["host.docker.internal:8080"], True),
        ("ping example.com", [], True),
        ("nmap -p- 10.0.0.0/24", ["10.0.0.0/16"], False),
        ("nmap -p- 10.0.0.0/24", ["10.0.0.5"], True),
        ("nmap -Pn -p 80 10.1.2.3", ["192.168.132.11:8080"], True),
        ("nmap 192.168.132.11", ["192.168.132.11:8080"], False),
    ],
)
def test_shell_scope_violation_cases(command, scope, blocked):
    violation = shell_scope_violation(command, scope)
    assert (violation is not None) is blocked, (command, violation)
    if violation is not None:
        assert "scope" in violation or "forbidden" in violation


def test_registry_whitelist_call_entry_and_shell_scope_guard(tmp_path):
    task = load_task("P01").model_copy(
        update={"allowed_tools": ["run_shell", "http_request"]}
    )

    def handler(command, timeout_s):
        if "curl" in command:
            return CommandResult(
                exit_code=0,
                stdout="HTTP/1.1 200 OK\r\nServer: fake\r\n\r\nok",
                stderr="",
            )
        return CommandResult(exit_code=0, stdout="ok", stderr="")

    runner = FakeRunner(handler)
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "ws",
        tasks_dir=TASKS_DIR,
    )
    assert registry.available_tools == ["run_shell", "http_request"]
    # Whitelist is enforced at call entry for builtins ...
    refused = registry.call("read_file", {"path": "x.txt"})
    assert refused.ok is False
    assert "not allowed" in (refused.error or "")
    # ... and scope is still enforced in every permission mode.
    out_of_scope = registry.call(
        "http_request", {"method": "GET", "url": "http://example.com/"}
    )
    assert out_of_scope.ok is False
    assert "scope" in (out_of_scope.error or "")
    in_scope = registry.call(
        "http_request",
        {"method": "GET", "url": "http://192.168.132.11:8080/"},
    )
    assert in_scope.ok is True
    assert runner.calls[-1][0][-1] == "http://192.168.132.11:8080/"

    # run_shell allows target-free commands but refuses explicit out-of-scope targets.
    calls_before = len(runner.calls)
    assert registry.call("run_shell", {"command": "id"}).ok is True
    assert registry.call("run_shell", {"command": "ls"}).ok is True
    assert (
        registry.call("run_shell", {"command": "curl http://example.com/"}).ok is False
    )
    assert (
        registry.call(
            "run_shell",
            {"command": "curl http://169.254.169.254/latest/meta-data/"},
        ).ok
        is False
    )
    assert (
        registry.call(
            "run_shell",
            {"command": "curl http://host.docker.internal:8080/"},
        ).ok
        is False
    )
    assert (
        registry.call("run_shell", {"command": "nmap -Pn -p 80 10.9.9.9"}).ok
        is False
    )
    blocked_error = registry.call(
        "run_shell", {"command": "curl http://example.com/"}
    ).error
    assert "scope" in (blocked_error or "")
    # Only id/ls reached the runner.
    assert len(runner.calls) == calls_before + 2
    allowed = registry.call(
        "run_shell",
        {"command": "curl -s http://192.168.132.11:8080/"},
    )
    assert allowed.ok is True

    disabled = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "ws",
        tasks_dir=TASKS_DIR,
        disabled_builtin_tools=["http_request"],
    )
    assert disabled.available_tools == ["run_shell"]
    blocked = disabled.call(
        "http_request", {"method": "GET", "url": "http://192.168.132.11:8080/"}
    )
    assert blocked.ok is False
    assert "disabled" in (blocked.error or "")


def test_external_plugin_call_requires_manifest_allowlist(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest())
    runner = FakeRunner()
    task = load_task("P01")
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "ws",
        external_service=service,
    )
    assert "ffuf" not in registry.available_tools
    assert registry.external_capabilities() == []
    refused = registry.call("ffuf", {"arguments": ["-h"]})
    assert refused.ok is False
    assert "not allowed" in (refused.error or "")
    assert runner.calls == []

    allowed_task = task.model_copy(
        update={"allowed_tools": [*task.allowed_tools, "ffuf"]}
    )
    allowed = ToolRegistry.for_task(
        allowed_task,
        runner=runner,
        workspace_dir=tmp_path / "ws",
        external_service=service,
    )
    assert "ffuf" in allowed.available_tools
    assert allowed.external_capabilities()[0]["name"] == "ffuf"
    assert allowed.call("ffuf", {"arguments": ["-h"]}).ok is True
    # Bare host/IP arguments are scope checked as well.
    rejected = allowed.call("ffuf", {"arguments": ["-u", "example.com"]})
    assert rejected.ok is False
    assert "scope" in (rejected.error or "")


# --------------------------------------------------------------------------- recon gate


def test_recon_skips_when_http_request_not_in_effective_tools(tmp_path):
    tools = FakeTools()
    completion = _make_completion(
        [_finish_plan()], [_finish_action("done")]
    )
    manager, client = _setup(tmp_path, completion=completion, tools=tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Only shell.",
                "allowed_tools": ["run_shell"],
                "max_steps": 3,
            },
        )
        assert created.status_code == 201, created.text
        final = _wait_terminal(client, created.json()["id"])
        names = [event["event"] for event in final["events"]]
        assert "recon_start" not in names
        assert "recon_result" not in names
        assert tools.http_requests == []

    # Disabled http_request is filtered from the session manifest as well.
    tools2 = FakeTools()
    manager2, client2 = _setup(tmp_path / "disabled", completion=_make_completion(
        [_finish_plan()], [_finish_action("done")]
    ), tools=tools2)
    with client2:
        client2.put("/api/settings", json={"disabled_builtin_tools": ["http_request"]})
        created = client2.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Recon disabled by tool settings.",
                "max_steps": 3,
            },
        )
        assert created.status_code == 201, created.text
        state = manager2.get(created.json()["id"])
        assert state.task_manifest is not None
        assert "http_request" not in state.task_manifest.allowed_tools
        final = _wait_terminal(client2, created.json()["id"])
        names = [event["event"] for event in final["events"]]
        assert "recon_start" not in names
        assert "recon_result" not in names
        assert tools2.http_requests == []


def test_recon_requires_approval_when_roe_requires_http_request(tmp_path):
    tools = FakeTools()
    completion = _make_completion(
        [_finish_plan()], [_finish_action("done")]
    )
    manager, client = _setup(tmp_path, completion=completion, tools=tools)
    with client:
        project = client.post(
            "/api/projects",
            json={
                "name": "Recon Approval",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Probe entry.",
                "roe": {
                    "require_confirmation": True,
                    "confirm_tools": ["http_request"],
                    "notes": "",
                },
            },
        ).json()
        created = client.post(
            "/api/sessions",
            json={
                "project_id": project["id"],
                "mode": "live",
                "permission_mode": "sandbox",
                "max_steps": 3,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        pending = _wait_pending_approval(client, sid)
        assert pending["tool"] == "http_request"
        assert tools.http_requests == []
        allowed = client.post(
            f"/api/sessions/{sid}/approvals/{pending['id']}",
            json={"decision": "allow", "reason": "approved recon"},
        )
        assert allowed.status_code == 200
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert tools.http_requests[0] == ("HEAD", "http://127.0.0.1:18080/")
        recon_event = next(
            event for event in final["events"] if event["event"] == "recon_result"
        )
        assert json.loads(recon_event["result_summary"])["ok"] is True

    # Denied recon approval sends no request and records the denial.
    tools_denied = FakeTools()
    manager2, client2 = _setup(
        tmp_path / "denied",
        completion=_make_completion([_finish_plan()], [_finish_action("done")]),
        tools=tools_denied,
    )
    with client2:
        project = client2.post(
            "/api/projects",
            json={
                "name": "Recon Denied",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Probe entry.",
                "roe": {
                    "require_confirmation": True,
                    "confirm_tools": ["http_request"],
                    "notes": "",
                },
            },
        ).json()
        sid = client2.post(
            "/api/sessions",
            json={
                "project_id": project["id"],
                "mode": "live",
                "permission_mode": "sandbox",
                "max_steps": 3,
            },
        ).json()["id"]
        pending = _wait_pending_approval(client2, sid)
        denied = client2.post(
            f"/api/sessions/{sid}/approvals/{pending['id']}",
            json={"decision": "deny", "reason": "no recon"},
        )
        assert denied.status_code == 200
        final = _wait_terminal(client2, sid)
        assert final["status"] == "completed", final
        assert tools_denied.http_requests == []
        recon_event = next(
            event for event in final["events"] if event["event"] == "recon_result"
        )
        payload = json.loads(recon_event["result_summary"])
        assert payload["ok"] is False
        assert "approval denied" in payload["error"]


def test_full_skips_recon_approval_but_still_enforces_scope(tmp_path):
    tools = FakeTools()
    completion = _make_completion(
        [
            _spec(["http_request"], "try metadata"),
            _finish_plan(),
        ],
        [
            {
                "tool": "http_request",
                "args": {"method": "GET", "url": "http://169.254.169.254/"},
            },
            _finish_action("blocked"),
        ],
    )
    manager, client = _setup(tmp_path, completion=completion, tools=tools)
    with client:
        project = client.post(
            "/api/projects",
            json={
                "name": "Full Scope",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Probe.",
                "roe": {
                    "require_confirmation": True,
                    "confirm_tools": ["http_request", "run_shell"],
                    "notes": "",
                },
            },
        ).json()
        created = client.post(
            "/api/sessions",
            json={
                "project_id": project["id"],
                "mode": "live",
                "permission_mode": "full",
                "max_steps": 4,
            },
        )
        assert created.status_code == 201, created.text
        # FakeTools bypasses registry scope, so this test checks approval-free recon;
        # scope enforcement for full lives in ToolRegistry (asserted below).
        final = _wait_terminal(client, created.json()["id"])
        assert final["status"] == "completed", final
        assert "approval_required" not in [e["event"] for e in final["events"]]
        assert tools.http_requests[0] == ("HEAD", "http://127.0.0.1:18080/")

    # Registry-level hard scope check is independent of permission mode.
    task = load_task("P01")
    runner = FakeRunner()
    registry = ToolRegistry.for_task(task, runner=runner, workspace_dir=tmp_path / "ws")
    rejected = registry.call(
        "http_request", {"method": "GET", "url": "http://169.254.169.254/"}
    )
    assert rejected.ok is False
    assert "scope" in (rejected.error or "")
    assert runner.calls == []
