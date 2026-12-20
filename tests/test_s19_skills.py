"""0.6.2 §5 skills: storage/CRUD, session inheritance, context injection."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.kb import KnowledgeBase
from mini_cochise.logger import EventLogger
from mini_cochise.models import ToolResult
from mini_cochise.skills_store import (
    SkillsStore,
    normalize_skill_context,
)
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)


class FakeTools:
    def __init__(self):
        self.available_tools = ["run_shell", "read_file", "http_request"]
        self.workspace_root = "/workspace"
        self.calls = []

    def external_capabilities(self):
        return []

    def call(self, tool, args):
        self.calls.append((tool, args))
        return ToolResult(tool=tool, ok=True, output={"ok": True})


def _resp(text):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _finish_completion(captured=None):
    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if captured is not None:
            captured.append((system, user))
        if "Mini Cochise Planner" in system:
            return _resp(
                json.dumps(
                    {
                        "goal": "summarize",
                        "hypothesis": "context is enough",
                        "allowed_tools": ["finish_task"],
                        "max_executor_steps": 1,
                        "success_criteria": "summary emitted",
                    }
                )
            )
        if "Mini Cochise Executor" in system:
            return _resp(
                json.dumps(
                    {"tool": "finish_task", "args": {"summary": "最终摘要：已完成。"}}
                )
            )
        raise RuntimeError("skip compressor")

    return completion


def _setup(tmp_path, completion=None, tools_factory=None, **kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
        tools_factory=tools_factory,
        **kwargs,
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


def _live_payload(**overrides):
    payload = {
        "mode": "live",
        "permission_mode": "full",
        "target_url": "http://127.0.0.1:18080/",
        "instructions": "检查入口页面并总结。",
        "allowed_tools": ["read_file"],
        "recon": False,
        "max_steps": 3,
    }
    payload.update(overrides)
    return payload


# --------------------------------------------------------------------------- store / CRUD


def test_builtin_skills_are_seeded_and_listed(tmp_path):
    manager, client = _setup(tmp_path)
    # Seeded at the layout root (<data_dir>/skills.json).
    skills_file = tmp_path / "skills.json"
    assert skills_file.is_file()
    with client:
        response = client.get("/api/skills")
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"skills"}
        skills = body["skills"]
        assert len(skills) == 3
        names = {skill["name"] for skill in skills}
        assert {"Web 侦察清单", "证据复核清单", "报告摘要要点"} <= names
        for skill in skills:
            assert set(skill) >= {
                "id",
                "name",
                "description",
                "instructions",
                "tags",
                "enabled",
                "builtin",
                "created_at",
                "updated_at",
            }
            assert skill["builtin"] is True
            assert skill["enabled"] is True
            assert isinstance(skill["tags"], list)
            assert len(skill["instructions"]) > 40
            assert skill["created_at"] and skill["updated_at"]

    # Re-open the store / manager: builtins are not duplicated.
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    assert len(reloaded.skills_store.list_skills()) == 3
    stored = json.loads(skills_file.read_text(encoding="utf-8"))
    assert len(stored["skills"]) == 3


def test_skill_crud_validation_toggle_and_builtin_delete(tmp_path):
    manager, client = _setup(tmp_path)
    with client:
        created = client.post(
            "/api/skills",
            json={
                "name": "自定义清单",
                "description": "说明",
                "instructions": "第一步检查 a；第二步检查 b。",
                "tags": ["alpha", "alpha", " beta ", ""],
            },
        )
        assert created.status_code == 201, created.text
        skill = created.json()
        sid = skill["id"]
        assert skill["builtin"] is False
        assert skill["enabled"] is True
        assert skill["tags"] == ["alpha", "beta"]
        assert skill["name"] == "自定义清单"

        # Validation errors → 400 / 422.
        assert (
            client.post("/api/skills", json={"name": " ", "instructions": "x"}).status_code
            == 400
        )
        assert (
            client.post("/api/skills", json={"name": "x", "instructions": "   "}).status_code
            == 400
        )
        assert (
            client.post(
                "/api/skills", json={"name": "x" * 121, "instructions": "x"}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/skills",
                json={"name": "x", "instructions": "x", "tags": "not-a-list"},
            ).status_code
            == 422
        )
        assert client.post("/api/skills", json={"instructions": "x"}).status_code == 422

        # Partial update keeps other fields.
        updated = client.put(
            f"/api/skills/{sid}",
            json={"name": "改名清单", "tags": ["one", "one", "two"]},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["name"] == "改名清单"
        assert updated.json()["tags"] == ["one", "two"]
        assert updated.json()["instructions"] == skill["instructions"]
        assert (
            client.put(f"/api/skills/{sid}", json={"name": ""}).status_code == 400
        )
        assert (
            client.put(f"/api/skills/{sid}", json={"instructions": " "}).status_code
            == 400
        )
        assert (
            client.put("/api/skills/skill-missing", json={"name": "x"}).status_code
            == 404
        )

        # Toggle.
        toggled = client.post(f"/api/skills/{sid}/toggle", json={"enabled": False})
        assert toggled.status_code == 200, toggled.text
        assert toggled.json()["enabled"] is False
        assert (
            client.post(f"/api/skills/{sid}/toggle", json={"enabled": "no"}).status_code
            == 422
        )
        assert (
            client.post("/api/skills/skill-missing/toggle", json={"enabled": True}).status_code
            == 404
        )

        # Builtin skills can be edited but not deleted.
        builtin = next(
            item for item in client.get("/api/skills").json()["skills"] if item["builtin"]
        )
        edited = client.put(
            f"/api/skills/{builtin['id']}",
            json={"description": "已编辑说明"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["description"] == "已编辑说明"
        assert edited.json()["builtin"] is True
        refused = client.delete(f"/api/skills/{builtin['id']}")
        assert refused.status_code == 400, refused.text
        assert any(
            item["id"] == builtin["id"]
            for item in client.get("/api/skills").json()["skills"]
        )

        # Custom skill deletion.
        deleted = client.delete(f"/api/skills/{sid}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}
        assert sid not in {
            item["id"] for item in client.get("/api/skills").json()["skills"]
        }
        assert client.delete(f"/api/skills/{sid}").status_code == 404


def test_normalize_skill_context_truncates_per_skill_and_total():
    skills = [
        {"name": "A", "description": "a", "instructions": "x" * 5000},
        {"name": "B", "description": "b", "instructions": "y" * 5000},
        {"name": "C", "description": "c", "instructions": "z" * 5000},
    ]
    normalized = normalize_skill_context(skills)
    # A and B fill the 8000-char budget; C is dropped instead of overflowing.
    assert [item["name"] for item in normalized] == ["A", "B"]
    assert len(normalized[0]["instructions"]) == 4000
    assert len(normalized[1]["instructions"]) == 4000
    total = sum(len(item["instructions"]) for item in normalized)
    assert total <= 8000
    assert set(normalized[0]) == {"name", "description", "instructions"}


# --------------------------------------------------------------------------- sessions


def test_session_skill_ids_validation_persistence_and_inheritance(tmp_path):
    captured = []
    tools = FakeTools()
    manager, client = _setup(
        tmp_path,
        completion=_finish_completion(captured),
        tools_factory=lambda task: tools,
    )
    with client:
        skill = client.post(
            "/api/skills",
            json={"name": "会话技能", "instructions": "INSTR-ALPHA：先看响应头。"},
        ).json()
        skill_id = skill["id"]

        # Unknown skill → 400; disabled skill → 409.
        unknown = client.post(
            "/api/sessions", json={**_live_payload(), "skill_ids": ["skill-nope"]}
        )
        assert unknown.status_code == 400, unknown.text
        client.post(f"/api/skills/{skill_id}/toggle", json={"enabled": False})
        disabled = client.post(
            "/api/sessions", json={**_live_payload(), "skill_ids": [skill_id]}
        )
        assert disabled.status_code in {400, 409}, disabled.text
        assert manager.all_states() == []
        client.post(f"/api/skills/{skill_id}/toggle", json={"enabled": True})

        # Create with duplicated ids → deduped and persisted.
        created = client.post(
            "/api/sessions",
            json={**_live_payload(), "skill_ids": [skill_id, skill_id]},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        sid = body["id"]
        assert body["skills"] == [skill_id]
        _wait_terminal(client, sid)
        on_disk = json.loads(
            (tmp_path / "workspace" / "sessions" / f"{sid}.json").read_text(
                encoding="utf-8"
            )
        )
        assert on_disk["skills"] == [skill_id]

        # No skill_ids → empty list.
        plain = client.post("/api/sessions", json=_live_payload())
        assert plain.status_code == 201, plain.text
        assert plain.json()["skills"] == []
        _wait_terminal(client, plain.json()["id"])

        # Retry inherits skills.
        retried = client.post(f"/api/sessions/{sid}/retry")
        assert retried.status_code == 201, retried.text
        retry_id = retried.json()["id"]
        assert retried.json()["skills"] == [skill_id]
        _wait_terminal(client, retry_id)

        # Fork inherits skills.
        forked = client.post(
            f"/api/sessions/{sid}/fork", json={"content": "继续检查 /admin"}
        )
        assert forked.status_code == 201, forked.text
        fork_id = forked.json()["id"]
        assert forked.json()["skills"] == [skill_id]
        _wait_terminal(client, fork_id)

        # Terminal follow-up inherits skills.
        follow = client.post(
            f"/api/sessions/{sid}/message", json={"content": "再检查一次"}
        )
        assert follow.status_code == 200, follow.text
        follow_id = follow.json()["session"]["id"]
        assert follow.json()["session"]["skills"] == [skill_id]
        _wait_terminal(client, follow_id)

        # QA sessions also accept skills and fork inherits them.
        qa = client.post(
            "/api/sessions",
            json={
                "permission_mode": "qa",
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "只读说明",
                "skill_ids": [skill_id],
            },
        )
        assert qa.status_code == 201, qa.text
        assert qa.json()["skills"] == [skill_id]
        qa_fork = client.post(
            f"/api/sessions/{qa.json()['id']}/fork", json={"content": ""}
        )
        assert qa_fork.status_code == 201, qa_fork.text
        assert qa_fork.json()["skills"] == [skill_id]

    # Reload from disk: skills survive.
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    snap = reloaded.snapshot(reloaded.get(sid), include_events=False)
    assert snap["skills"] == [skill_id]

    # Legacy metadata without skills loads as [].
    legacy_dir = tmp_path / "workspace" / "sessions"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "sess-old-skills.json").write_text(
        json.dumps(
            {
                "id": "sess-old-skills",
                "task_id": "P01",
                "mode": "mock",
                "status": "completed",
                "permission_mode": "full",
            }
        ),
        encoding="utf-8",
    )
    legacy = SessionManager(log_dir=tmp_path / "sessions")
    assert legacy.snapshot(legacy.get("sess-old-skills"), include_events=False)[
        "skills"
    ] == []


def test_skills_injected_into_planner_executor_and_qa(tmp_path):
    captured = []
    tools = FakeTools()
    manager, client = _setup(
        tmp_path,
        completion=_finish_completion(captured),
        tools_factory=lambda task: tools,
    )
    token = "SKILL-TOKEN-9F3A：检查每个响应头并记录证据。"
    with client:
        skill = client.post(
            "/api/skills",
            json={
                "name": "注入测试技能",
                "description": "用于验证上下文注入",
                "instructions": token,
            },
        ).json()
        created = client.post(
            "/api/sessions",
            json={**_live_payload(), "skill_ids": [skill["id"]]},
        )
        assert created.status_code == 201, created.text
        final = _wait_terminal(client, created.json()["id"])
        assert final["status"] == "completed", final
        planner_prompts = [user for system, user in captured if "Mini Cochise Planner" in system]
        executor_prompts = [user for system, user in captured if "Mini Cochise Executor" in system]
        assert planner_prompts and executor_prompts
        planner_payload = json.loads(planner_prompts[0].split("Context:\n", 1)[1])
        assert planner_payload["skills"][0]["name"] == "注入测试技能"
        assert planner_payload["skills"][0]["description"] == "用于验证上下文注入"
        assert token in planner_payload["skills"][0]["instructions"]
        # Not duplicated inside kb_summary.
        assert "skills" not in planner_payload["kb_summary"]
        executor_payload = json.loads(executor_prompts[0].split("Context:\n", 1)[1])
        assert executor_payload["skills"][0]["name"] == "注入测试技能"
        assert token in executor_payload["skills"][0]["instructions"]

        # QA /message context includes the selected skills.
        captured.clear()
        qa = client.post(
            "/api/sessions",
            json={
                "permission_mode": "qa",
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "只读问答",
                "skill_ids": [skill["id"]],
            },
        ).json()
        qa_reply = client.post(
            f"/api/sessions/{qa['id']}/message", json={"content": "目标是什么？"}
        )
        assert qa_reply.status_code == 200, qa_reply.text
        assert captured
        qa_user = captured[-1][1]
        assert "注入测试技能" in qa_user
        assert token in qa_user

        # QA /ask also includes the skills.
        captured.clear()
        asked = client.post(
            f"/api/sessions/{qa['id']}/ask", json={"question": "范围是什么？"}
        )
        assert asked.status_code == 200, asked.text
        assert "注入测试技能" in captured[-1][1]
        assert token in captured[-1][1]

        # Non-QA /ask (review assistant) includes the skills in its prompt.
        captured.clear()
        asked_review = client.post(
            f"/api/sessions/{created.json()['id']}/ask",
            json={"question": "有哪些发现？"},
        )
        assert asked_review.status_code == 200, asked_review.text
        assert "注入测试技能" in captured[-1][1]
        assert token in captured[-1][1]


def test_skills_store_rejects_empty_selection_and_bad_ids(tmp_path):
    store = SkillsStore(tmp_path / "data")
    builtin_ids = [skill["id"] for skill in store.list_skills()]
    assert len(builtin_ids) == 3
    assert store.validate_selection(None) == []
    assert store.validate_selection(builtin_ids[:2]) == builtin_ids[:2]
    with pytest.raises(ValueError):
        store.validate_selection("skill-web-recon")
    with pytest.raises(ValueError):
        store.validate_selection([""])
    with pytest.raises(KeyError):
        store.get_skill("skill-missing")
    # Disabled skills resolve to nothing for context injection.
    store.set_enabled(builtin_ids[0], False)
    assert [s["id"] for s in store.resolve(builtin_ids)] == builtin_ids[1:]
