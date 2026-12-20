import json
import time
from pathlib import Path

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


class FakeTools:
    def __init__(self):
        self.available_tools = ["run_shell", "read_file", "http_request"]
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
                "headers": {"server": "FakeServer/1.0", "x-powered-by": "PHP/8.1"},
                "body": "ok",
                "url": url,
                "truncated": False,
            },
        )

    def call(self, tool, args):
        self.calls.append((tool, args))
        if tool == "http_request":
            return self.http_request(args.get("method", "GET"), args.get("url", ""))
        if tool == "run_shell":
            return ToolResult(
                tool="run_shell",
                ok=True,
                output={"exit_code": 0, "stdout": "ok\n", "stderr": "", "truncated": False},
            )
        return ToolResult(tool=tool, ok=False, error="unknown tool")


def _wait_terminal(client, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


def _finish_completion(captured):
    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise Planner" in system:
            captured.append(("planner", user))
            captured.append(("planner_system", system))
            text = json.dumps(
                {
                    "goal": "汇总并结束",
                    "hypothesis": "已获得足够证据",
                    "allowed_tools": ["finish_task"],
                    "max_executor_steps": 1,
                    "success_criteria": "提交最终摘要",
                }
            )
        elif "Mini Cochise Executor" in system:
            captured.append(("executor", user))
            captured.append(("executor_system", system))
            text = json.dumps(
                {"tool": "finish_task", "args": {"summary": "首页返回 200，Server FakeServer/1.0"}}
            )
        else:
            raise RuntimeError("skip compressor")
        return {
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        }

    return completion


def _client(tmp_path, *, completion_fn=None, tools=None, **manager_kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion_fn,
        tools_factory=(lambda task: tools) if tools is not None else None,
        **manager_kwargs,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def test_project_crud_persistence_and_validation(tmp_path):
    manager, client = _client(tmp_path)
    with client:
        created = client.post(
            "/api/projects",
            json={
                "name": "Local Web Audit",
                "description": "authorized fixture",
                "target_url": "http://127.0.0.1:18080/",
                "scope": ["127.0.0.1:18080", "http://127.0.0.1:18080/"],
                "instructions": "Identify the web service and login entry.",
                "roe": {
                    "require_confirmation": True,
                    "confirm_tools": ["run_shell"],
                    "notes": "confirm shell",
                },
            },
        )
        assert created.status_code == 201, created.text
        project = created.json()
        assert project["name"] == "Local Web Audit"
        assert project["target_url"] == "http://127.0.0.1:18080/"
        assert project["scope"] == ["127.0.0.1:18080", "http://127.0.0.1:18080/"]
        assert project["roe"]["require_confirmation"] is True
        assert project["roe"]["confirm_tools"] == ["run_shell"]
        assert project["session_count"] == 0
        assert project["last_session_id"] is None
        assert project["memory_count"] == 0
        assert "memory" not in project
        pid = project["id"]
        project_file = tmp_path / "projects" / pid / "project.json"
        assert project_file.is_file()

        second = client.post("/api/projects", json={"name": "Mock Only Project"})
        assert second.status_code == 201
        assert second.json()["roe"] == {
            "require_confirmation": False,
            "confirm_tools": ["run_shell"],
            "notes": "",
        }
        assert second.json()["target_url"] == ""

        listed = client.get("/api/projects").json()["projects"]
        assert [item["name"] for item in listed][:2] == ["Mock Only Project", "Local Web Audit"]

        updated = client.put(
            f"/api/projects/{pid}",
            json={"name": "Renamed", "instructions": "Check /login", "roe": {"notes": "changed"}},
        )
        assert updated.status_code == 200
        body = updated.json()
        assert body["name"] == "Renamed"
        assert body["instructions"] == "Check /login"
        assert body["roe"]["require_confirmation"] is True  # merged, not reset
        assert body["roe"]["notes"] == "changed"
        listed = client.get("/api/projects").json()["projects"]
        assert listed[0]["id"] == pid

        detail = client.get(f"/api/projects/{pid}").json()
        assert detail["memory"] == []
        assert detail["memory_count"] == 0

        assert client.post("/api/projects", json={"name": "  "}).status_code == 400
        assert (
            client.post(
                "/api/projects", json={"name": "Bad", "target_url": "not-a-url"}
            ).status_code
            == 400
        )
        assert (
            client.put(f"/api/projects/{pid}", json={"roe": {"unknown": 1}}).status_code
            == 400
        )
        assert client.get("/api/projects/proj-missing").status_code == 404
        assert client.put("/api/projects/proj-missing", json={"name": "x"}).status_code == 404
        assert client.delete("/api/projects/proj-missing").status_code == 404
        assert client.get("/api/projects/proj-missing/sessions").status_code == 404
        assert client.get("/api/projects/proj-missing/memory").status_code == 404
        assert client.get("/api/projects/proj-missing/graph").status_code == 404
        assert client.get("/api/projects/proj-missing/report").status_code == 404

        deleted = client.delete(f"/api/projects/{pid}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}
        assert client.get(f"/api/projects/{pid}").status_code == 404
        assert not project_file.exists()

    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    assert reloaded.projects.get(second.json()["id"])["name"] == "Mock Only Project"


def test_project_sessions_memory_and_restart_history(tmp_path):
    manager, client = _client(tmp_path)
    with client:
        project = client.post("/api/projects", json={"name": "Mock Workspace"}).json()
        pid = project["id"]
        created = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert created.status_code == 201, created.text
        snapshot = created.json()
        session_id = snapshot["id"]
        assert snapshot["project_id"] == pid
        assert snapshot["project_name"] == "Mock Workspace"
        assert snapshot["task_id"] == "P01"
        assert snapshot["mode"] == "mock"
        assert snapshot["messages"] == []
        assert snapshot["approvals"] == []
        assert snapshot["review"]["status"] == "pending"
        assert snapshot["parent_session_id"] is None
        assert snapshot["report_available"] in {True, False}

        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed"
        assert final["project_id"] == pid
        assert final["report_available"] is True
        # final assistant message appended after run_end
        assert final["messages"], "final assistant message missing"
        last = final["messages"][-1]
        assert last["role"] == "assistant"
        assert last["kind"] == "final"
        assert last["content"].strip()
        assert "已完成" in last["content"]

        meta_file = tmp_path / "projects" / pid / "sessions" / f"{session_id}.json"
        assert meta_file.is_file()
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        assert meta["project_id"] == pid
        assert meta["messages"] == final["messages"]
        assert meta["status"] == "completed"

        sessions = client.get(f"/api/projects/{pid}/sessions").json()["sessions"]
        assert [item["id"] for item in sessions] == [session_id]
        filtered = client.get("/api/sessions", params={"project_id": pid}).json()["sessions"]
        assert [item["id"] for item in filtered] == [session_id]
        other = client.get("/api/sessions", params={"project_id": "proj-other"}).json()["sessions"]
        assert other == []

        # auto memory written at session end
        memory = client.get(f"/api/projects/{pid}/memory").json()["memory"]
        assert len(memory) >= 1
        auto = memory[0]
        assert auto["source_session_id"] == session_id
        assert "session_summary" in auto["tags"]
        assert 0 < len(auto["text"]) <= 500
        detail = client.get(f"/api/projects/{pid}").json()
        assert detail["memory_count"] == len(memory)
        assert detail["session_count"] == 1
        assert detail["last_session_id"] == session_id

        # manual memory create/delete + truncation/tags dedupe
        added = client.post(
            f"/api/projects/{pid}/memory",
            json={"text": "manual note " + "x" * 800, "tags": ["note", "note", "web"]},
        )
        assert added.status_code == 201, added.text
        item = added.json()
        assert item["tags"] == ["note", "web"]
        assert len(item["text"]) <= 2000
        assert item["source_session_id"] is None
        assert client.post(f"/api/projects/{pid}/memory", json={"text": "  "}).status_code == 400
        removed = client.delete(f"/api/projects/{pid}/memory/{item['id']}")
        assert removed.json() == {"deleted": True}
        assert client.delete(f"/api/projects/{pid}/memory/{item['id']}").status_code == 404

        # store-level dedupe + truncation
        first = manager.projects.add_memory_if_absent(pid, text="duplicate fact", tags=["x"])
        assert first is not None
        again = manager.projects.add_memory_if_absent(pid, text="  duplicate   fact ", tags=["x"])
        assert again is None
        long_item = manager.projects.add_memory_if_absent(
            pid, text="y" * 900, tags=["long"], source_session_id="sess-x"
        )
        assert long_item is not None
        assert len(long_item["text"]) <= 500
        assert long_item["text"].endswith("…")

        # delete project keeps sessions and logs
        assert client.delete(f"/api/projects/{pid}").json() == {"deleted": True}
        assert client.get(f"/api/sessions/{session_id}").status_code == 200

    # Restart: new manager loads history from workspace + JSONL
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    app2 = create_app(reloaded)
    with TestClient(app2) as client2:
        history = client2.get("/api/sessions").json()["sessions"]
        assert any(item["id"] == session_id for item in history)
        loaded = client2.get(f"/api/sessions/{session_id}")
        assert loaded.status_code == 200
        payload = loaded.json()
        assert payload["status"] == "completed"
        # Deleting a project detaches its sessions so /sessions/:id stays usable.
        assert payload["project_id"] is None
        assert payload["project_name"] == "Mock Workspace"
        assert payload["events"], "events should be loaded from JSONL"
        assert payload["events"][0]["event"] == "run_start"
        assert payload["events"][-1]["event"] == "run_end"
        assert payload["messages"][-1]["kind"] == "final"
        assert payload["report_available"] is True
        # SSE replays stored events for a reloaded terminal session
        sse = client2.get(f"/api/sessions/{session_id}/events")
        assert sse.status_code == 200
        assert '"event": "run_start"' in sse.text
        assert '"event": "run_end"' in sse.text
        # report works on restored session
        report = client2.get(f"/api/sessions/{session_id}/report")
        assert report.status_code == 200
        assert report.json()["session_id"] == session_id


def test_project_target_defaults_live_requirement_and_memory_in_prompt(tmp_path):
    captured: list[tuple[str, str]] = []
    tools = FakeTools()
    manager, client = _client(tmp_path, completion_fn=_finish_completion(captured), tools=tools)
    with client:
        project = client.post(
            "/api/projects",
            json={
                "name": "Target Project",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "Inspect the landing page and report headers.",
            },
        ).json()
        pid = project["id"]

        mock = client.post("/api/sessions", json={"project_id": pid, "mode": "mock"})
        assert mock.status_code == 400
        assert "mode=live" in mock.json()["detail"]

        missing_project = client.post(
            "/api/sessions", json={"project_id": "proj-nope", "mode": "live"}
        )
        assert missing_project.status_code == 404

        created = client.post(
            "/api/sessions",
            json={"project_id": pid, "mode": "live", "recon": False},
        )
        assert created.status_code == 201, created.text
        snapshot = created.json()
        session_id = snapshot["id"]
        assert snapshot["project_id"] == pid
        assert snapshot["target"] == "http://127.0.0.1:18080"
        assert snapshot["instructions"] == "Inspect the landing page and report headers."
        assert "127.0.0.1:18080" in snapshot["scope"]
        assert snapshot["messages"][0]["role"] == "user"
        assert snapshot["messages"][0]["content"] == snapshot["instructions"]

        final = _wait_terminal(client, session_id)
        assert final["status"] == "completed"
        assert final["success"] is False
        assert final["stop_reason"] == "agent_finished"
        assert tools.http_requests == []  # recon disabled by request

        planner_prompts = [text for role, text in captured if role == "planner"]
        assert planner_prompts
        assert "Inspect the landing page and report headers." in planner_prompts[0]
        planner_systems = [text for role, text in captured if role == "planner_system"]
        assert planner_systems
        assert "自定义授权目标检测模式" in planner_systems[0]
        assert "finish_task" in planner_systems[0]
        executor_systems = [text for role, text in captured if role == "executor_system"]
        assert executor_systems
        assert "自定义授权目标检测模式" in executor_systems[0]
        assert "finish_task" in executor_systems[0]

        # Second session receives first session's project memory in planner context
        captured.clear()
        second = client.post(
            "/api/sessions",
            json={"project_id": pid, "mode": "live", "recon": False},
        ).json()
        second_final = _wait_terminal(client, second["id"])
        assert second_final["status"] == "completed"
        memory = client.get(f"/api/projects/{pid}/memory").json()["memory"]
        assert len(memory) >= 2
        planner_prompts = [text for role, text in captured if role == "planner"]
        assert planner_prompts
        combined = "\n".join(planner_prompts)
        assert "project_memory" in combined
        assert any(item["text"][:30] in combined for item in memory)

        # project report aggregates sessions
        report = client.get(f"/api/projects/{pid}/report")
        assert report.status_code == 200
        payload = report.json()
        assert payload["project_id"] == pid
        assert payload["title"].startswith("Target Project")
        assert "Target Project" in payload["markdown"]
        assert "http://127.0.0.1:18080" in payload["markdown"]
        assert payload["stats"]["events"] >= 2
        assert payload["session_id"] == second["id"]
        saved = tmp_path / "projects" / pid / "reports" / f"project-{pid}.md"
        assert saved.is_file()
