"""0.6.2 session/project deletion and project cumulative budgets."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.controller import RunReport
from mini_cochise.projects import ProjectBudgetExceeded
from mini_cochise.run_config import RunConfig
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)


def _dummy_completion(**kwargs):
    return {
        "choices": [{"message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _setup(tmp_path, **manager_kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=manager_kwargs.pop("completion_fn", _dummy_completion),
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


def _wait_finalized(manager, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = manager.get(session_id)
        if state.status in {"completed", "failed", "stopped"} and state.finalized:
            return state
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finalize")


# --------------------------------------------------------------------------- session delete


def test_delete_session_cleans_files_runtime_workspace_and_memory(tmp_path, monkeypatch):
    attacker = tmp_path / "attacker_ws"
    monkeypatch.setattr("mini_cochise.sessions.ATTACKER_WORKSPACE", attacker)
    manager, client = _setup(tmp_path)
    with client:
        project = client.post("/api/projects", json={"name": "Delete Session"}).json()
        pid = project["id"]
        created = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]

        # Active sessions cannot be deleted.
        active = client.delete(f"/api/sessions/{sid}")
        assert active.status_code == 409, active.text

        state = _wait_finalized(manager, sid)
        assert state.status == "completed"

        # Artifacts: project meta/log, run dir (KB), report, attacker workspace.
        meta_file = tmp_path / "projects" / pid / "sessions" / f"{sid}.json"
        log_file = tmp_path / "projects" / pid / "sessions" / f"{sid}.jsonl"
        assert meta_file.is_file() and log_file.is_file()
        run_dir = tmp_path / "projects" / pid / "sessions" / sid
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "kb.json").write_text("{}", encoding="utf-8")
        report = client.get(f"/api/sessions/{sid}/report")
        assert report.status_code == 200
        report_md = tmp_path / "projects" / pid / "reports" / f"{sid}.md"
        assert report_md.is_file()
        attacker_session = attacker / "sessions" / sid
        attacker_session.mkdir(parents=True, exist_ok=True)
        (attacker_session / "notes.txt").write_text("x", encoding="utf-8")
        # Attacker workspace sibling must never be touched.
        sibling = attacker / "sessions" / "keep-me"
        sibling.mkdir(parents=True, exist_ok=True)
        (sibling / "keep.txt").write_text("keep", encoding="utf-8")

        # Project memory includes the finalize entry sourced from this session.
        memory = manager.projects.list_memory(pid)
        assert any(item.get("source_session_id") == sid for item in memory)
        manual = manager.projects.add_memory(pid, text="manual")
        assert manual["source_session_id"] is None

        deleted = client.delete(f"/api/sessions/{sid}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"deleted": True, "id": sid}

        assert client.get(f"/api/sessions/{sid}").status_code == 404
        assert client.delete(f"/api/sessions/{sid}").status_code == 404
        assert not meta_file.exists()
        assert not log_file.exists()
        assert not run_dir.exists()
        assert not report_md.exists()
        assert not (tmp_path / "projects" / pid / "reports" / f"{sid}.json").exists()
        assert not attacker_session.exists()
        assert (sibling / "keep.txt").is_file()
        # Memory entries sourced from the deleted session are purged.
        remaining = client.get(f"/api/projects/{pid}/memory").json()["memory"]
        assert all(item.get("source_session_id") != sid for item in remaining)
        # Project itself survives.
        assert client.get(f"/api/projects/{pid}").status_code == 200


def test_delete_legacy_no_project_session_cleans_old_layout(tmp_path):
    manager, _client = _setup(tmp_path)
    with _client as client:
        created = client.post("/api/sessions", json={"mode": "mock"}).json()
        sid = created["id"]
        _wait_finalized(manager, sid)
        assert (tmp_path / "workspace" / "sessions" / f"{sid}.json").is_file()
        assert (tmp_path / "sessions" / f"{sid}.jsonl").is_file()
        run_dir = tmp_path / "sessions" / sid
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "kb.json").write_text("{}", encoding="utf-8")
        report = client.get(f"/api/sessions/{sid}/report")
        assert report.status_code == 200
        assert (tmp_path / "workspace" / "reports" / f"{sid}.md").is_file()
        deleted = client.delete(f"/api/sessions/{sid}")
        assert deleted.status_code == 200, deleted.text
        assert not (tmp_path / "workspace" / "sessions" / f"{sid}.json").exists()
        assert not (tmp_path / "sessions" / f"{sid}.jsonl").exists()
        assert not run_dir.exists()
        assert not (tmp_path / "workspace" / "reports" / f"{sid}.md").exists()
        assert client.delete("/api/sessions/missing").status_code == 404


# --------------------------------------------------------------------------- project delete


def test_delete_project_default_detaches_into_legacy_and_delete_data_moves_to_trash(
    tmp_path,
):
    manager, client = _setup(tmp_path)
    with client:
        # ---- delete_data=false keeps 0.6.1 behavior: sessions detach & survive.
        project = client.post("/api/projects", json={"name": "Keep Sessions"}).json()
        pid = project["id"]
        session = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        ).json()
        sid = session["id"]
        _wait_finalized(manager, sid)
        response = client.delete(f"/api/projects/{pid}")
        assert response.status_code == 200
        assert response.json() == {"deleted": True}
        assert client.get(f"/api/projects/{pid}").status_code == 404
        still = client.get(f"/api/sessions/{sid}")
        assert still.status_code == 200
        assert still.json()["project_id"] is None
        # Metadata/log moved to the legacy no-project locations.
        assert (tmp_path / "workspace" / "sessions" / f"{sid}.json").is_file()
        assert (tmp_path / "sessions" / f"{sid}.jsonl").is_file()
        assert not (tmp_path / "projects" / pid / "sessions" / f"{sid}.json").exists()
        reloaded = SessionManager(log_dir=tmp_path / "sessions")
        loaded = reloaded.get(sid)
        assert loaded.project_id is None
        assert [event.event for event in loaded.events][0] == "run_start"
        assert loaded.events[-1].event == "run_end"

        # ---- delete_data=true: active sessions block with 409.
        project2 = client.post("/api/projects", json={"name": "Trash Me"}).json()
        pid2 = project2["id"]
        session2 = client.post(
            "/api/sessions", json={"project_id": pid2, "mode": "mock"}
        ).json()
        sid2 = session2["id"]
        blocked = client.delete(f"/api/projects/{pid2}", params={"delete_data": "true"})
        assert blocked.status_code == 409, blocked.text
        _wait_finalized(manager, sid2)

        # Also write artifacts in the new and legacy layouts.
        run_dir = tmp_path / "projects" / pid2 / "sessions" / sid2
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "kb.json").write_text("{}", encoding="utf-8")
        legacy_project = tmp_path / "workspace" / "projects" / f"{pid2}.json"
        legacy_project.parent.mkdir(parents=True, exist_ok=True)
        legacy_project.write_text(json.dumps({"id": pid2, "name": "legacy copy"}), encoding="utf-8")

        deleted = client.delete(f"/api/projects/{pid2}", params={"delete_data": "true"})
        assert deleted.status_code == 200, deleted.text
        body = deleted.json()
        assert body["deleted"] is True
        assert body["deleted_sessions"] == [sid2]
        moved_to = Path(body["moved_to"])
        assert moved_to.is_dir()
        assert moved_to.resolve().parent == (tmp_path / "_trash" / "projects").resolve()
        assert moved_to.name.startswith(f"{pid2}-")
        assert (moved_to / "sessions" / f"{sid2}.json").is_file()
        assert not (tmp_path / "projects" / pid2).exists()
        assert not legacy_project.exists()
        trashed_legacy = tmp_path / "_trash" / "legacy" / "workspace" / "projects" / f"{pid2}.json"
        assert trashed_legacy.is_file()
        # Sessions are gone from memory and disk.
        assert client.get(f"/api/sessions/{sid2}").status_code == 404
        assert client.get(f"/api/projects/{pid2}").status_code == 404
        reloaded2 = SessionManager(log_dir=tmp_path / "sessions")
        with pytest.raises(KeyError):
            reloaded2.get(sid2)


def test_delete_legacy_only_project_moves_legacy_files_to_trash(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "projects").mkdir(parents=True)
    (workspace / "sessions").mkdir(parents=True)
    (tmp_path / "sessions").mkdir(parents=True)
    pid = "proj-legacy-del"
    sid = "sess-legacy-del"
    (workspace / "projects" / f"{pid}.json").write_text(
        json.dumps({"id": pid, "name": "Legacy Only"}), encoding="utf-8"
    )
    (workspace / "sessions" / f"{sid}.json").write_text(
        json.dumps(
            {
                "id": sid,
                "task_id": "P01",
                "mode": "mock",
                "project_id": pid,
                "status": "completed",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "sessions" / f"{sid}.jsonl").write_text("", encoding="utf-8")
    manager, client = _setup(tmp_path)
    with client:
        assert client.get(f"/api/projects/{pid}").status_code == 200
        response = client.delete(f"/api/projects/{pid}", params={"delete_data": "true"})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["deleted"] is True
        assert body["deleted_sessions"] == [sid]
        assert not (workspace / "projects" / f"{pid}.json").exists()
        assert not (workspace / "sessions" / f"{sid}.json").exists()
        assert not (tmp_path / "sessions" / f"{sid}.jsonl").exists()
        assert (
            tmp_path / "_trash" / "legacy" / "workspace" / "projects" / f"{pid}.json"
        ).is_file()
        assert (
            tmp_path / "_trash" / "legacy" / "workspace" / "sessions" / f"{sid}.json"
        ).is_file()
        assert (
            tmp_path / "_trash" / "legacy" / "sessions" / f"{sid}.jsonl"
        ).is_file()
        assert client.get(f"/api/sessions/{sid}").status_code == 404


# --------------------------------------------------------------------------- project budget


def test_project_budget_fields_usage_and_409_for_create_retry_message(tmp_path):
    manager, client = _setup(tmp_path)
    with client:
        created = client.post(
            "/api/projects",
            json={"name": "Budgeted", "budget_tokens": 10, "budget_cost": 5.0},
        )
        assert created.status_code == 201, created.text
        body = created.json()
        pid = body["id"]
        assert body["budget_tokens"] == 10
        assert body["budget_cost"] == 5.0
        assert body["usage"] == {
            "total_tokens": 0,
            "total_cost": 0.0,
            "session_count": 0,
            "running_sessions": 0,
        }

        updated = client.put(
            f"/api/projects/{pid}", json={"budget_tokens": 20, "budget_cost": 2.5}
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["budget_tokens"] == 20
        assert updated.json()["budget_cost"] == 2.5
        assert client.put(f"/api/projects/{pid}", json={"budget_tokens": -1}).status_code == 400
        assert client.put(f"/api/projects/{pid}", json={"budget_cost": -0.5}).status_code == 400
        assert (
            client.post(
                "/api/projects", json={"name": "Bad", "budget_tokens": -3}
            ).status_code
            == 400
        )

        session = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert session.status_code == 201, session.text
        sid = session.json()["id"]
        state = _wait_finalized(manager, sid)
        # Simulate accumulated usage (persisted session totals).
        state.total_tokens = 20
        state.cost = 0.5
        manager._persist_session(state)

        view = client.get(f"/api/projects/{pid}").json()
        assert view["usage"]["total_tokens"] == 20
        assert view["usage"]["total_cost"] == 0.5
        assert view["usage"]["session_count"] == 1
        assert view["usage"]["running_sessions"] == 0

        # New executable sessions are rejected once the token cap is reached.
        blocked = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["detail"].startswith("project budget exhausted")
        assert "tokens 20/20" in blocked.json()["detail"]

        # qa sessions are exempt.
        qa = client.post(
            "/api/sessions",
            json={"project_id": pid, "mode": "mock", "permission_mode": "qa"},
        )
        assert qa.status_code == 201, qa.text

        # retry and terminal /message resume are rejected as well.
        retried = client.post(f"/api/sessions/{sid}/retry")
        assert retried.status_code == 409, retried.text
        assert retried.json()["detail"].startswith("project budget exhausted")
        followed = client.post(
            f"/api/sessions/{sid}/message", json={"content": "continue"}
        )
        assert followed.status_code == 409, followed.text
        assert followed.json()["detail"].startswith("project budget exhausted")

        # Reloaded usage comes from persisted session metadata.
        reloaded = SessionManager(log_dir=tmp_path / "sessions")
        usage = reloaded.project_usage(pid)
        assert usage["total_tokens"] == 20
        assert usage["total_cost"] == 0.5

        # Cost-only budget likewise rejects.
        proj2 = client.post(
            "/api/projects", json={"name": "Cost Budget", "budget_cost": 1.0}
        ).json()
        pid2 = proj2["id"]
        s2 = client.post(
            "/api/sessions", json={"project_id": pid2, "mode": "mock"}
        ).json()
        state2 = _wait_finalized(manager, s2["id"])
        state2.cost = 1.0
        manager._persist_session(state2)
        blocked_cost = client.post(
            "/api/sessions", json={"project_id": pid2, "mode": "mock"}
        )
        assert blocked_cost.status_code == 409
        assert "cost" in blocked_cost.json()["detail"]


def test_project_budget_converges_max_run_tokens_and_blocks_start(tmp_path, monkeypatch):
    captured: list[dict] = []

    def fake_run_task(task, config, client, tools, **kwargs):
        captured.append({"config": config, "tools": tools, "kwargs": kwargs})
        return RunReport(
            run_id="run-fake",
            task_id=task.id,
            success=True,
            stop_reason="agent_finished",
            total_tokens=1,
            log_file=str(tmp_path / "unused.jsonl"),
        )

    monkeypatch.setattr("mini_cochise.sessions.run_task", fake_run_task)
    tools_obj = object()
    manager, client = _setup(
        tmp_path, tools_factory=lambda task: tools_obj
    )
    with client:
        project = client.post(
            "/api/projects", json={"name": "Capped", "budget_tokens": 100}
        ).json()
        pid = project["id"]
        # Seed usage from a completed session (70 tokens).
        seed = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        ).json()
        state_seed = _wait_finalized(manager, seed["id"])
        state_seed.total_tokens = 70
        manager._persist_session(state_seed)

        created = client.post(
            "/api/sessions",
            json={"project_id": pid, "mode": "live", "task_id": "P01"},
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed", final
        assert captured, "run_task should have been called once"
        cfg = captured[0]["config"]
        assert isinstance(cfg, RunConfig)
        # 100 - 70 = 30 remaining, tighter than the configured 120000 default.
        assert cfg.max_run_tokens == 30
        assert captured[0]["tools"] is tools_obj

        # When the remaining budget is <= 0 the run refuses to start.
        state_seed.total_tokens = 100
        manager._persist_session(state_seed)
        state_new = manager.get(sid)
        state_new.project_id = pid
        with pytest.raises(ProjectBudgetExceeded, match="project budget exhausted"):
            manager._apply_project_token_budget(RunConfig(), state_new)

        # Unbounded projects (budget 0) keep the configured value.
        project2 = client.post("/api/projects", json={"name": "Unbounded"}).json()
        pid2 = project2["id"]
        state_new.project_id = pid2
        assert (
            manager._apply_project_token_budget(RunConfig(), state_new).max_run_tokens
            == RunConfig().max_run_tokens
        )
