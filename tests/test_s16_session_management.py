"""0.6.0 session management: metadata fields, PATCH, list order, archive, fork."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)


def _resp(text):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _finish_completion(captured=None):
    team_roles = ("scout", "pentester", "reviewer")

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise 智能体团队" in system:
            role = next((r for r in team_roles if f"专家成员 {r}" in system), "scout")
            return _resp(
                json.dumps(
                    {
                        "assessment": f"{role} assessment",
                        "findings": [f"{role} finding"],
                        "recommended_actions": [f"{role} action"],
                        "evidence_gaps": [f"{role} gap"],
                    }
                )
            )
        if "Mini Cochise Planner" in system:
            if captured is not None:
                captured.append(("planner", user))
            return _resp(
                json.dumps(
                    {
                        "goal": "summarize findings",
                        "hypothesis": "evidence is sufficient",
                        "allowed_tools": ["finish_task"],
                        "max_executor_steps": 1,
                        "success_criteria": "summary emitted",
                    }
                )
            )
        if "Mini Cochise Executor" in system:
            return _resp(
                json.dumps(
                    {"tool": "finish_task", "args": {"summary": "已完成检查并总结。"}}
                )
            )
        raise RuntimeError("skip compressor")

    return completion


def _setup(tmp_path, completion=None, tools_factory=None):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=tools_factory,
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


def _stop_all(client, ids):
    for session_id in ids:
        client.post(f"/api/sessions/{session_id}/stop")


def test_session_metadata_create_patch_persistence_and_reload(tmp_path):
    manager, client = _setup(tmp_path, _finish_completion())
    with client:
        created = client.post(
            "/api/sessions",
            json={
                "mode": "mock",
                "task_id": "P01",
                "title": "  我的会话  ",
                "team_enabled": True,
                "reasoning_effort": "high",
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        sid = body["id"]
        assert body["title"] == "我的会话"
        assert body["display_title"] == "我的会话"
        assert body["task_title"]
        assert body["pinned"] is False
        assert body["archived"] is False
        assert body["forked_from"] is None
        assert body["updated_at"] is not None
        assert body["team_enabled"] is True
        assert body["reasoning_effort"] == "high"
        completed = _wait_terminal(client, sid)
        assert completed["status"] == "completed"
        mock_events = [event["event"] for event in completed["events"]]
        assert "team_start" in mock_events
        assert mock_events.count("team_result") == 3
        assert "team_synthesis" in mock_events
        assert mock_events.index("team_synthesis") < mock_events.index("planner")

        # PATCH title (including null/empty clear and 120-char limit)
        renamed = client.patch(f"/api/sessions/{sid}", json={"title": "新标题"})
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["title"] == "新标题"
        assert renamed.json()["display_title"] == "新标题"
        too_long = client.patch(f"/api/sessions/{sid}", json={"title": "x" * 121})
        assert too_long.status_code == 400
        cleared = client.patch(f"/api/sessions/{sid}", json={"title": ""})
        assert cleared.status_code == 200
        assert cleared.json()["title"] is None
        assert cleared.json()["display_title"] == cleared.json()["task_title"]
        renamed_again = client.patch(f"/api/sessions/{sid}", json={"title": "持久标题"})
        assert renamed_again.json()["title"] == "持久标题"
        nulled = client.patch(f"/api/sessions/{sid}", json={"title": None})
        assert nulled.status_code == 200
        assert nulled.json()["title"] is None
        client.patch(f"/api/sessions/{sid}", json={"title": "持久标题"})

        patch = client.patch(
            f"/api/sessions/{sid}",
            json={
                "pinned": True,
                "archived": True,
                "team_enabled": False,
                "reasoning_effort": "low",
            },
        )
        assert patch.status_code == 200, patch.text
        patched = patch.json()
        assert patched["pinned"] is True
        assert patched["archived"] is True
        assert patched["team_enabled"] is False
        assert patched["reasoning_effort"] == "low"
        assert patched["title"] == "持久标题"

        # Validation and 404
        assert (
            client.patch(f"/api/sessions/{sid}", json={"bogus": 1}).status_code == 422
        )
        assert (
            client.patch(
                f"/api/sessions/{sid}", json={"reasoning_effort": "extreme"}
            ).status_code
            == 422
        )
        assert (
            client.patch(f"/api/sessions/{sid}", json={"pinned": "yes"}).status_code
            == 422
        )
        assert (
            client.patch("/api/sessions/missing", json={"pinned": True}).status_code
            == 404
        )

        # Follow-up sessions inherit team/reasoning configuration
        follow = client.post(
            f"/api/sessions/{sid}/message", json={"content": "继续检查"}
        )
        assert follow.status_code == 200, follow.text
        follow_session = follow.json()["session"]
        assert follow_session["team_enabled"] is False
        assert follow_session["reasoning_effort"] == "low"
        assert follow_session["parent_session_id"] == sid
        _wait_terminal(client, follow_session["id"])

    # Reload from disk: new fields survive history persistence.
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    snapshot = reloaded.snapshot(reloaded.get(sid), include_events=False)
    assert snapshot["title"] == "持久标题"
    assert snapshot["display_title"] == "持久标题"
    assert snapshot["pinned"] is True
    assert snapshot["archived"] is True
    assert snapshot["team_enabled"] is False
    assert snapshot["reasoning_effort"] == "low"
    assert snapshot["updated_at"] is not None
    assert snapshot["forked_from"] is None


def test_session_list_sorting_pinned_then_updated_at_and_archive(tmp_path):
    manager, client = _setup(tmp_path, _finish_completion())
    with client:
        created = []
        for name in ("A", "B", "C"):
            response = client.post(
                "/api/sessions",
                json={"mode": "mock", "task_id": "P01", "title": name},
            )
            assert response.status_code == 201
            created.append(response.json()["id"])
            time.sleep(0.02)
        a, b, c = created

        listed = client.get("/api/sessions").json()["sessions"]
        assert [item["id"] for item in listed] == [c, b, a]

        # Pinned session jumps ahead of newer sessions.
        pinned = client.patch(f"/api/sessions/{a}", json={"pinned": True})
        assert pinned.status_code == 200
        listed = client.get("/api/sessions").json()["sessions"]
        assert [item["id"] for item in listed] == [a, c, b]

        # Updating B bumps it above C among non-pinned sessions.
        time.sleep(0.02)
        client.patch(f"/api/sessions/{b}", json={"title": "B renamed"})
        listed = client.get("/api/sessions").json()["sessions"]
        assert [item["id"] for item in listed] == [a, b, c]

        # Archived sessions are still returned with archived=True; PATCH bumps
        # updated_at so C moves ahead of B among the non-pinned sessions.
        archived = client.patch(f"/api/sessions/{c}", json={"archived": True})
        assert archived.status_code == 200
        listed = client.get("/api/sessions").json()["sessions"]
        assert [item["id"] for item in listed] == [a, c, b]
        by_id = {item["id"]: item for item in listed}
        assert by_id[c]["archived"] is True
        assert by_id[a]["pinned"] is True

        # Unpinning A keeps it first because its updated_at is now the newest.
        client.patch(f"/api/sessions/{a}", json={"pinned": False})
        listed = client.get("/api/sessions").json()["sessions"]
        assert [item["id"] for item in listed] == [a, c, b]
        # Pinning B puts it ahead of the more recently updated unpinned sessions.
        client.patch(f"/api/sessions/{b}", json={"pinned": True})
        listed = client.get("/api/sessions").json()["sessions"]
        assert [item["id"] for item in listed][0] == b
        _stop_all(client, created)


def test_fork_copies_config_and_chat_history_and_runs_new_instruction(tmp_path):
    captured = []
    manager, client = _setup(tmp_path, _finish_completion(captured))
    with client:
        project = client.post("/api/projects", json={"name": "Fork Project"}).json()
        pid = project["id"]
        created = client.post(
            "/api/sessions",
            json={
                "project_id": pid,
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "初始指令：检查首页。",
                "recon": False,
                "max_steps": 3,
                "title": "源会话",
                "team_enabled": True,
                "reasoning_effort": "medium",
            },
        )
        assert created.status_code == 201, created.text
        source_id = created.json()["id"]
        source = _wait_terminal(client, source_id)
        assert source["status"] == "completed", source
        source_messages = source["messages"]
        assert len(source_messages) >= 2
        assert source_messages[-1]["role"] == "assistant"
        source_scope = source["scope"]
        assert len(captured) == 1
        assert "初始指令：检查首页。" in captured[0][1]

        forked = client.post(
            f"/api/sessions/{source_id}/fork",
            json={"content": "继续检查 /admin 路径"},
        )
        assert forked.status_code == 201, forked.text
        branch = forked.json()
        new_id = branch["id"]
        assert new_id != source_id
        assert branch["parent_session_id"] == source_id
        assert branch["forked_from"] == source_id
        assert branch["title"] == "继续检查 /admin 路径"
        assert branch["display_title"] == "继续检查 /admin 路径"
        assert branch["project_id"] == pid
        assert branch["mode"] == "live"
        assert branch["custom"] is True
        assert branch["team_enabled"] is True
        assert branch["reasoning_effort"] == "medium"
        assert branch["scope"] == source_scope
        assert branch["target"] == source["target"]
        # Chat history copied from source, followed by the new instruction.
        assert branch["messages"][: len(source_messages)] == source_messages
        assert any(
            message["role"] == "user" and message["content"] == "继续检查 /admin 路径"
            for message in branch["messages"]
        )

        branch_final = _wait_terminal(client, new_id)
        assert branch_final["status"] == "completed", branch_final
        assert branch_final["stop_reason"] == "agent_finished"
        # The new run used the fork content as its instruction.
        assert len(captured) >= 2
        assert "继续检查 /admin 路径" in captured[-1][1]
        assert "team_briefing" in captured[-1][1]
        branch_events = [event["event"] for event in branch_final["events"]]
        assert "team_start" in branch_events
        assert "team_result" in branch_events
        assert "team_synthesis" in branch_events
        assert "operator_message" in branch_events

        # Explicit title and validation errors
        explicit = client.post(
            f"/api/sessions/{source_id}/fork",
            json={"content": "再检查一次", "title": "自定义分叉"},
        )
        assert explicit.status_code == 201, explicit.text
        assert explicit.json()["title"] == "自定义分叉"
        assert explicit.json()["display_title"] == "自定义分叉"
        empty = client.post(f"/api/sessions/{source_id}/fork", json={"content": "  "})
        assert empty.status_code == 400
        too_long = client.post(
            f"/api/sessions/{source_id}/fork",
            json={"content": "x", "title": "t" * 121},
        )
        assert too_long.status_code == 400
        assert (
            client.post("/api/sessions/missing/fork", json={"content": "x"}).status_code
            == 404
        )
        assert (
            client.post(f"/api/sessions/{source_id}/fork", json={}).status_code == 422
        )
        _stop_all(client, [explicit.json()["id"]])


def test_fork_of_mock_session_keeps_task_and_mode(tmp_path):
    manager, client = _setup(tmp_path, _finish_completion())
    with client:
        created = client.post(
            "/api/sessions", json={"mode": "mock", "task_id": "P01"}
        ).json()
        sid = created["id"]
        _wait_terminal(client, sid)
        forked = client.post(
            f"/api/sessions/{sid}/fork",
            json={"content": "重新检查一遍", "title": None},
        )
        assert forked.status_code == 201, forked.text
        body = forked.json()
        assert body["mode"] == "mock"
        assert body["task_id"] == "P01"
        assert body["parent_session_id"] == sid
        assert body["forked_from"] == sid
        assert body["title"] == "重新检查一遍"
        final = _wait_terminal(client, body["id"])
        assert final["status"] == "completed"
