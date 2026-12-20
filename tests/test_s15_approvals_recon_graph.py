import json
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.models import ToolResult
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)


class FakeTools:
    def __init__(self, *, http_ok=True, headers=None, status_code=200):
        self.available_tools = ["run_shell", "read_file", "http_request"]
        self.workspace_root = "/workspace"
        self.calls = []
        self.http_requests = []
        self.http_ok = http_ok
        self.headers = headers or {"server": "FakeServer/1.0", "x-powered-by": "PHP/8.1"}
        self.status_code = status_code

    def external_capabilities(self):
        return []

    def http_request(self, method, url, timeout_s=10):
        self.http_requests.append((method, url))
        if not self.http_ok:
            return ToolResult(tool="http_request", ok=False, error="connection refused")
        return ToolResult(
            tool="http_request",
            ok=True,
            output={
                "status_code": self.status_code,
                "headers": dict(self.headers),
                "body": "<html>ok</html>",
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
                output={"exit_code": 0, "stdout": "uid=0(root)\n", "stderr": "", "truncated": False},
            )
        if tool == "read_file":
            return ToolResult(tool="read_file", ok=True, output={"path": args.get("path")})
        return ToolResult(tool=tool, ok=False, error="unknown tool")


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


def _finish_action(summary="最终摘要：已完成检测。"):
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
                captured.append(("planner_system", system))
            spec = plan_specs[min(index, len(plan_specs) - 1)]
            return _resp(json.dumps(spec))
        if "Mini Cochise Executor" in system:
            index = state["executor"]
            state["executor"] += 1
            if captured is not None:
                captured.append(("executor", user))
                captured.append(("executor_system", system))
            action = executor_actions[min(index, len(executor_actions) - 1)]
            return _resp(json.dumps(action))
        raise RuntimeError("skip compressor")

    return completion


def _setup(tmp_path, completion, tools, **manager_kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=lambda task: tools,
        **manager_kwargs,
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


def _project_with_roe(client, *, require_confirmation=True, confirm_tools=None, name="Approval Project"):
    roe = {
        "require_confirmation": require_confirmation,
        "confirm_tools": confirm_tools or ["run_shell"],
        "notes": "confirm dangerous tools",
    }
    project = client.post(
        "/api/projects",
        json={
            "name": name,
            "target_url": "http://127.0.0.1:18080/",
            "instructions": "Inspect the target.",
            "roe": roe,
        },
    )
    assert project.status_code == 201, project.text
    return project.json()


def _shell_completion():
    return _make_completion(
        [_spec(["run_shell"], "run id"), _finish_plan()],
        [
            {"tool": "run_shell", "args": {"command": "id"}},
            _finish_action("shell attempt finished"),
        ],
    )


def test_approval_allow_executes_tool_after_decision(tmp_path):
    tools = FakeTools()
    manager, client = _setup(tmp_path, _shell_completion(), tools)
    with client:
        project = _project_with_roe(client)
        created = client.post(
            "/api/sessions",
            json={"project_id": project["id"], "mode": "live", "recon": False, "max_steps": 4},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        pending = _wait_pending_approval(client, session_id)
        assert pending["tool"] == "run_shell"
        assert "id" in pending["args_summary"]
        assert pending["ts"]
        # tool must not execute before approval
        assert tools.calls == []
        mid = client.get(f"/api/sessions/{session_id}").json()
        assert mid["status"] == "running"
        assert any(event["event"] == "approval_required" for event in mid["events"])
        assert any(item["id"] == pending["id"] for item in mid["approvals"])

        decided = client.post(
            f"/api/sessions/{session_id}/approvals/{pending['id']}",
            json={"decision": "allow", "reason": "approved by operator"},
        )
        assert decided.status_code == 200, decided.text
        item = decided.json()
        assert item["status"] == "allowed"
        assert item["reason"] == "approved by operator"

        # second decision is a conflict; unknown approval is 404
        again = client.post(
            f"/api/sessions/{session_id}/approvals/{pending['id']}",
            json={"decision": "deny"},
        )
        assert again.status_code == 409
        unknown = client.post(
            f"/api/sessions/{session_id}/approvals/apr-missing",
            json={"decision": "allow"},
        )
        assert unknown.status_code == 404
        assert (
            client.post(
                "/api/sessions/missing/approvals/apr-missing",
                json={"decision": "allow"},
            ).status_code
            == 404
        )

        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        assert tools.calls == [("run_shell", {"command": "id"})]
        assert final["approvals"][0]["status"] == "allowed"
        names = [event["event"] for event in final["events"]]
        assert "approval_required" in names
        assert "approval_decision" in names
        decision_event = next(
            event for event in final["events"] if event["event"] == "approval_decision"
        )
        assert decision_event["agent"] == "system"
        assert '"decision": "allow"' in decision_event["result_summary"]


def test_approval_deny_fails_tool_without_crashing(tmp_path):
    tools = FakeTools()
    manager, client = _setup(tmp_path, _shell_completion(), tools)
    with client:
        project = _project_with_roe(client)
        session_id = client.post(
            "/api/sessions",
            json={
                "project_id": project["id"],
                "mode": "live",
                "recon": False,
                "max_steps": 4,
            },
        ).json()["id"]
        pending = _wait_pending_approval(client, session_id)
        denied = client.post(
            f"/api/sessions/{session_id}/approvals/{pending['id']}",
            json={"decision": "deny", "reason": "shell not allowed"},
        )
        assert denied.status_code == 200
        assert denied.json()["status"] == "denied"
        assert denied.json()["reason"] == "shell not allowed"

        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        assert tools.calls == []  # run_shell never executed
        tool_results = [
            event
            for event in final["events"]
            if event["event"] == "tool_result" and event.get("tool") == "run_shell"
        ]
        assert tool_results
        assert "approval denied" in tool_results[0]["result_summary"]
        assert "shell not allowed" in tool_results[0]["result_summary"]
        assert final["approvals"][0]["status"] == "denied"
        assert any(event["event"] == "run_end" for event in final["events"])


def test_stop_unblocks_pending_approval(tmp_path):
    tools = FakeTools()
    manager, client = _setup(tmp_path, _shell_completion(), tools)
    with client:
        project = _project_with_roe(client)
        session_id = client.post(
            "/api/sessions",
            json={"project_id": project["id"], "mode": "live", "recon": False, "max_steps": 4},
        ).json()["id"]
        pending = _wait_pending_approval(client, session_id)
        started = time.monotonic()
        stopped = client.post(f"/api/sessions/{session_id}/stop")
        assert stopped.status_code == 200
        final = _wait_terminal(client, session_id, timeout=4.0)
        assert time.monotonic() - started < 4.0
        assert final["status"] == "stopped", final
        assert final["stop_reason"] == "stopped"
        assert tools.calls == []
        item = next(i for i in final["approvals"] if i["id"] == pending["id"])
        assert item["status"] == "denied"
        assert item["reason"] == "stopped"
        decision_event = next(
            event for event in final["events"] if event["event"] == "approval_decision"
        )
        assert "stopped" in decision_event["result_summary"]


def test_approval_timeout_unblocks_and_agent_continues(tmp_path):
    tools = FakeTools()
    manager, client = _setup(
        tmp_path, _shell_completion(), tools, approval_timeout_s=0.2
    )
    with client:
        project = _project_with_roe(client)
        started = time.monotonic()
        session_id = client.post(
            "/api/sessions",
            json={"project_id": project["id"], "mode": "live", "recon": False, "max_steps": 4},
        ).json()["id"]
        final = _wait_terminal(client, session_id, timeout=8.0)
        assert time.monotonic() - started < 8.0
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        assert tools.calls == []
        assert final["approvals"][0]["status"] == "denied"
        assert final["approvals"][0]["reason"] == "timeout"
        decision_event = next(
            event for event in final["events"] if event["event"] == "approval_decision"
        )
        assert "timeout" in decision_event["result_summary"]


def test_default_project_roe_does_not_require_approval(tmp_path):
    tools = FakeTools()
    manager, client = _setup(tmp_path, _shell_completion(), tools)
    with client:
        project = _project_with_roe(client, require_confirmation=False, name="Default RoE")
        assert project["roe"]["require_confirmation"] is False
        session_id = client.post(
            "/api/sessions",
            json={
                "project_id": project["id"],
                "mode": "live",
                "permission_mode": "full",
                "recon": False,
                "max_steps": 4,
            },
        ).json()["id"]
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed"
        assert final["approvals"] == []
        assert tools.calls == [("run_shell", {"command": "id"})]
        names = [event["event"] for event in final["events"]]
        assert "approval_required" not in names


def test_recon_runs_before_planner_feeds_prompts_assets_and_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api.ASSET_REGISTRY_PATH", tmp_path / "assets.sqlite3"
    )
    captured = []
    tools = FakeTools()
    completion = _make_completion(
        [_spec(["http_request"], "HTTP 探测 /admin"), _finish_plan()],
        [
            {
                "tool": "http_request",
                "args": {"method": "GET", "url": "http://127.0.0.1:18080/admin"},
            },
            _finish_action("发现 /admin 返回 200，Server FakeServer/1.0"),
        ],
        captured=captured,
    )
    manager, client = _setup(tmp_path, completion, tools)
    with client:
        project = _project_with_roe(client, require_confirmation=False, name="Recon Project")
        created = client.post(
            "/api/sessions",
            json={"project_id": project["id"], "mode": "live", "max_steps": 6},
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"

        # deterministic recon ran once through scoped http_request before planner
        assert tools.http_requests[0] == ("HEAD", "http://127.0.0.1:18080/")
        names = [event["event"] for event in final["events"]]
        assert names[0] == "run_start"
        assert names.index("recon_start") < names.index("recon_result") < names.index("planner")
        recon_event = next(e for e in final["events"] if e["event"] == "recon_result")
        recon_payload = json.loads(recon_event["result_summary"])
        assert recon_payload["ok"] is True
        assert recon_payload["status_code"] == 200
        assert recon_payload["url"] == "http://127.0.0.1:18080/"
        assert recon_payload["headers"]["server"] == "FakeServer/1.0"

        planner_prompts = [text for role, text in captured if role == "planner"]
        executor_prompts = [text for role, text in captured if role == "executor"]
        assert planner_prompts and executor_prompts
        assert "http://127.0.0.1:18080/" in planner_prompts[0]
        assert "FakeServer/1.0" in planner_prompts[0]
        assert "200" in planner_prompts[0]
        assert "http://127.0.0.1:18080/" in executor_prompts[0]
        assert "FakeServer/1.0" in executor_prompts[0]
        # custom prompt used, not the formal verifier prompt
        planner_systems = [text for role, text in captured if role == "planner_system"]
        assert planner_systems and "自定义授权目标检测模式" in planner_systems[0]
        assert "必须包含 `submit_proof`" not in planner_systems[0]

        # Session graph built from real events
        graph = client.get(f"/api/sessions/{session_id}/graph").json()
        assert set(graph) >= {"nodes", "edges", "stats"}
        nodes = {node["id"]: node for node in graph["nodes"]}
        types = {node["type"] for node in graph["nodes"]}
        assert {"asset", "host", "port", "service", "endpoint", "finding", "evidence", "kb"} <= types
        asset_node = next(node for node in graph["nodes"] if node["type"] == "asset")
        assert "http://127.0.0.1:18080" in asset_node["details"]
        assert "200" in asset_node["details"]
        assert asset_node["evidence_ids"]
        assert asset_node["commands"]
        http_cmd = next(c for c in asset_node["commands"] if c["label"] == "HTTP 探测")
        assert "http://127.0.0.1:18080" in http_cmd["prompt"]
        relations = {edge["relation"] for edge in graph["edges"]}
        assert {"has_host", "has_port", "runs_service", "exposes", "evidenced_by"} <= relations
        for edge in graph["edges"]:
            assert edge["source"] in nodes and edge["target"] in nodes
        stats = graph["stats"]
        for key in (
            "nodes",
            "edges",
            "assets",
            "hosts",
            "ports",
            "services",
            "endpoints",
            "findings",
            "evidence",
            "kb",
            "sessions",
            "events",
            "tool_calls",
        ):
            assert key in stats, key
        assert stats["nodes"] == len(graph["nodes"])
        assert stats["edges"] == len(graph["edges"])
        assert stats["assets"] >= 1 and stats["hosts"] >= 1 and stats["ports"] >= 1
        assert stats["services"] >= 1 and stats["endpoints"] >= 1
        assert stats["findings"] >= 1 and stats["evidence"] >= 1 and stats["kb"] >= 1
        assert stats["sessions"] == 1
        assert stats["events"] == len(final["events"])
        assert stats["tool_calls"] >= 2
        assert any(node["type"] == "endpoint" and "/admin" in node["label"] for node in graph["nodes"])

        # Custom target asset extracted into the asset registry with evidence
        assets_resp = client.get("/api/assets")
        assert assets_resp.status_code == 200
        custom_assets = [
            item
            for item in assets_resp.json()["assets"]
            if item.get("host") == "127.0.0.1" and 18080 in (item.get("ports") or [])
        ]
        assert custom_assets, assets_resp.json()["assets"]
        asset = custom_assets[0]
        assert "FakeServer/1.0" in asset["technologies"]
        assert any(session_id in evidence for evidence in asset["evidence_ids"])
        assert all("#" in evidence for evidence in asset["evidence_ids"] if ".jsonl" in evidence)
        assert any(
            "http://127.0.0.1:18080/admin" in endpoint
            for endpoint in asset["endpoints"]
        )
        assert asset["findings"] == []  # recon/tool observations are not fabricated findings

        # Project graph aggregates sessions and dedupes nodes
        project_graph = client.get(f"/api/projects/{project['id']}/graph").json()
        assert project_graph["stats"]["sessions"] == 1
        assert project_graph["stats"]["assets"] >= 1
        asset_ids = [
            node["id"] for node in project_graph["nodes"] if node["type"] == "asset"
        ]
        assert len(asset_ids) == len(set(asset_ids))

        # Follow-up session in same project aggregates into the project graph
        follow = client.post(
            f"/api/sessions/{session_id}/message", json={"content": "继续检查"}
        )
        assert follow.status_code == 200
        follow_body = follow.json()
        assert follow_body["follow_up"] is True
        new_id = follow_body["session"]["id"]
        assert follow_body["session"]["parent_session_id"] == session_id
        new_final = _wait_terminal(client, new_id)
        assert new_final["status"] == "completed"
        project_graph2 = client.get(f"/api/projects/{project['id']}/graph").json()
        assert project_graph2["stats"]["sessions"] == 2
        asset_ids2 = [
            node["id"] for node in project_graph2["nodes"] if node["type"] == "asset"
        ]
        assert len(asset_ids2) == len(set(asset_ids2))
        assert "asset:127.0.0.1-18080" in asset_ids2


def test_recon_failure_recorded_and_agent_continues(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api.ASSET_REGISTRY_PATH", tmp_path / "assets.sqlite3"
    )
    captured = []
    tools = FakeTools(http_ok=False)
    completion = _make_completion(
        [_finish_plan()],
        [_finish_action("目标不可达，已记录错误并结束。")],
        captured=captured,
    )
    manager, client = _setup(tmp_path, completion, tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Check reachability.",
                "max_steps": 4,
            },
        )
        assert created.status_code == 201
        session_id = created.json()["id"]
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["stop_reason"] == "agent_finished"
        names = [event["event"] for event in final["events"]]
        assert "recon_start" in names and "recon_result" in names
        recon_event = next(e for e in final["events"] if e["event"] == "recon_result")
        payload = json.loads(recon_event["result_summary"])
        assert payload["ok"] is False
        assert "connection refused" in payload["error"]
        # both HEAD and GET were attempted, failure did not abort the agent
        assert [method for method, _ in tools.http_requests] == ["HEAD", "GET"]

        planner_prompts = [text for role, text in captured if role == "planner"]
        assert planner_prompts
        assert "http://127.0.0.1:18080/" in planner_prompts[0]
        assert "connection refused" in planner_prompts[0]
        assert "recon_error" in planner_prompts[0]

        graph = client.get(f"/api/sessions/{session_id}/graph").json()
        finding_nodes = [node for node in graph["nodes"] if node["type"] == "finding"]
        assert any("确定性侦察失败" in node["label"] for node in finding_nodes)
        assert not [node for node in graph["nodes"] if node["type"] == "asset"]

        # custom target asset exists (scope seed) but no fabricated findings
        assets = client.get("/api/assets").json()["assets"]
        custom = [
            item
            for item in assets
            if item.get("host") == "127.0.0.1" and 18080 in (item.get("ports") or [])
        ]
        assert custom
        assert custom[0]["findings"] == []


def test_recon_can_be_disabled(tmp_path):
    captured = []
    tools = FakeTools()
    completion = _make_completion(
        [_finish_plan()],
        [_finish_action("done")],
        captured=captured,
    )
    manager, client = _setup(tmp_path, completion, tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Skip recon.",
                "recon": False,
                "max_steps": 3,
            },
        )
        assert created.status_code == 201
        session_id = created.json()["id"]
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed"
        names = [event["event"] for event in final["events"]]
        assert "recon_start" not in names and "recon_result" not in names
        assert tools.http_requests == []
        planner_prompts = [text for role, text in captured if role == "planner"]
        assert planner_prompts
        assert "recon_error" not in planner_prompts[0]
        assert "connection refused" not in planner_prompts[0]


def test_custom_session_ends_cleanly_on_budget(tmp_path):
    tools = FakeTools()
    completion = _make_completion(
        [_spec(["http_request"], "probe repeatedly")],
        [
            {
                "tool": "http_request",
                "args": {"method": "GET", "url": "http://127.0.0.1:18080/a"},
            }
        ],
    )
    manager, client = _setup(tmp_path, completion, tools)
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Keep probing until budget ends.",
                "recon": False,
                "max_steps": 2,
            },
        )
        assert created.status_code == 201
        session_id = created.json()["id"]
        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed", final
        assert final["success"] is False
        assert final["stop_reason"] in {"budget_exhausted", "planning_loop", "no_progress", "max_planner_rounds"}
        assert final["steps_used"] <= 2
        assert final["messages"][-1]["kind"] == "final"
        assert final["messages"][-1]["content"].strip()
