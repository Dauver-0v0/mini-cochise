"""0.6.2 project-scoped layout and legacy migration API."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.layout import DataLayout, is_safe_id, safe_remove
from mini_cochise.migration import migrate_data, migration_status
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)


def _setup(tmp_path, **manager_kwargs):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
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


def _event_line(event_id: str, run_id: str, name: str, summary: str = "") -> str:
    payload = {
        "id": event_id,
        "run_id": run_id,
        "task_id": "P01",
        "event": name,
        "agent": "controller",
    }
    if summary:
        payload["result_summary"] = summary
    return json.dumps(payload, ensure_ascii=False)


def _write_legacy_fixture(root: Path) -> None:
    workspace = root / "workspace"
    (workspace / "projects").mkdir(parents=True, exist_ok=True)
    (workspace / "sessions").mkdir(parents=True, exist_ok=True)
    (workspace / "reports").mkdir(parents=True, exist_ok=True)
    (root / "sessions").mkdir(parents=True, exist_ok=True)

    project = {
        "id": "proj-legacy",
        "name": "Legacy Project",
        "description": "0.6.1 project",
        "target_url": "",
        "scope": [],
        "instructions": "",
        "roe": {"require_confirmation": False, "confirm_tools": ["run_shell"], "notes": ""},
        "memory": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    (workspace / "projects" / "proj-legacy.json").write_text(
        json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    meta = {
        "id": "sess-legacy",
        "task_id": "P01",
        "task_title": "legacy task",
        "mode": "mock",
        "project_id": "proj-legacy",
        "project_name": "Legacy Project",
        "status": "completed",
        "success": True,
        "stop_reason": "verifier_accepted",
        "created_at": "2026-01-01T00:00:01+00:00",
        "updated_at": "2026-01-01T00:00:02+00:00",
    }
    (workspace / "sessions" / "sess-legacy.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (root / "sessions" / "sess-legacy.jsonl").write_text(
        _event_line("E1", "sess-legacy", "run_start", "system=B2 task=P01 mode=mock")
        + "\n"
        + _event_line(
            "E2",
            "sess-legacy",
            "run_end",
            json.dumps({"success": True, "stop_reason": "verifier_accepted", "steps_used": 1}),
        )
        + "\n",
        encoding="utf-8",
    )
    run_dir = root / "sessions" / "sess-legacy"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "kb.json").write_text(
        json.dumps({"run_id": "sess-legacy", "task_id": "P01", "facts": []}),
        encoding="utf-8",
    )
    for name in (
        "sess-legacy.json",
        "sess-legacy.md",
        "project-proj-legacy.json",
        "project-proj-legacy.md",
    ):
        (workspace / "reports" / name).write_text(
            json.dumps({"name": name}) if name.endswith(".json") else f"# {name}\n",
            encoding="utf-8",
        )
    # Unattributable report stays untouched and is reported as skipped.
    (workspace / "reports" / "orphan.md").write_text("# orphan\n", encoding="utf-8")


# --------------------------------------------------------------------------- layout


def test_new_layout_paths_and_legacy_fallback(tmp_path):
    manager, client = _setup(tmp_path)
    with client:
        created = client.post("/api/projects", json={"name": "Scoped Project"})
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        project_file = tmp_path / "projects" / pid / "project.json"
        assert project_file.is_file()
        assert not (tmp_path / "workspace" / "projects" / f"{pid}.json").exists()

        # Project session → project-scoped meta, JSONL and report paths.
        session = client.post(
            "/api/sessions", json={"project_id": pid, "mode": "mock"}
        )
        assert session.status_code == 201, session.text
        sid = session.json()["id"]
        final = _wait_terminal(client, sid)
        assert final["status"] == "completed"
        assert final["log_file"].endswith(f"projects/{pid}/sessions/{sid}.jsonl")
        meta_file = tmp_path / "projects" / pid / "sessions" / f"{sid}.json"
        log_file = tmp_path / "projects" / pid / "sessions" / f"{sid}.jsonl"
        assert meta_file.is_file()
        assert log_file.is_file()
        assert not (tmp_path / "workspace" / "sessions" / f"{sid}.json").exists()
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        assert meta["project_id"] == pid
        assert meta["log_file"] == f"{sid}.jsonl"

        report = client.get(f"/api/sessions/{sid}/report")
        assert report.status_code == 200
        assert (tmp_path / "projects" / pid / "reports" / f"{sid}.json").is_file()
        assert (tmp_path / "projects" / pid / "reports" / f"{sid}.md").is_file()
        project_report = client.get(f"/api/projects/{pid}/report")
        assert project_report.status_code == 200
        assert (tmp_path / "projects" / pid / "reports" / f"project-{pid}.md").is_file()

        # Sessions without a project keep the legacy locations.
        plain = client.post("/api/sessions", json={"mode": "mock"})
        plain_id = plain.json()["id"]
        _wait_terminal(client, plain_id)
        assert (tmp_path / "workspace" / "sessions" / f"{plain_id}.json").is_file()
        assert (tmp_path / "sessions" / f"{plain_id}.jsonl").is_file()
        plain_report = client.get(f"/api/sessions/{plain_id}/report")
        assert plain_report.status_code == 200
        assert (tmp_path / "workspace" / "reports" / f"{plain_id}.md").is_file()

    # ---- legacy project/session files are still readable, new writes go new.
    legacy_root = tmp_path / "legacy_case"
    _write_legacy_fixture(legacy_root)
    reloaded = SessionManager(log_dir=legacy_root / "sessions")
    project = reloaded.projects.get("proj-legacy")
    assert project["name"] == "Legacy Project"
    assert project["budget_tokens"] == 0
    assert project["budget_cost"] == 0.0
    state = reloaded.get("sess-legacy")
    assert state.project_id == "proj-legacy"
    assert state.log_file == (legacy_root / "sessions" / "sess-legacy.jsonl").resolve()
    assert [event.event for event in state.events] == ["run_start", "run_end"]
    snapshot = reloaded.snapshot(state, include_events=False)
    assert snapshot["status"] == "completed"

    # Updating a legacy project session writes the new-layout metadata file.
    reloaded.update("sess-legacy", {"title": "migrated on write"})
    assert (
        legacy_root / "projects" / "proj-legacy" / "sessions" / "sess-legacy.json"
    ).is_file()
    # Project update also writes the new project file (legacy stays as fallback).
    reloaded.projects.update("proj-legacy", {"budget_tokens": 42})
    new_project = legacy_root / "projects" / "proj-legacy" / "project.json"
    assert new_project.is_file()
    assert json.loads(new_project.read_text(encoding="utf-8"))["budget_tokens"] == 42
    assert reloaded.projects.get("proj-legacy")["budget_tokens"] == 42


def test_layout_path_safety_helpers(tmp_path):
    layout = DataLayout(tmp_path)
    assert layout.project_file("proj-abc") == tmp_path.resolve() / "projects" / "proj-abc" / "project.json"
    with pytest.raises(ValueError):
        layout.project_file("../escape")
    with pytest.raises(ValueError):
        layout.session_meta_path("sess-1", "proj/../x")
    assert is_safe_id("sess-20260101-000000-abcdef")
    assert not is_safe_id("../x")
    assert not is_safe_id("a/b")
    assert not is_safe_id("")

    # safe_remove refuses paths outside its root and the root itself.
    outside = tmp_path / "outside"
    outside.mkdir()
    precious = outside / "keep.txt"
    precious.write_text("keep", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    link = root / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        link = None
    assert safe_remove(outside, root) is False
    assert safe_remove(root, root) is False
    assert precious.is_file()
    if link is not None:
        assert safe_remove(link, root) is False
        assert precious.is_file()


# --------------------------------------------------------------------------- migration


def test_storage_migration_dry_run_copy_move_and_report(tmp_path):
    _write_legacy_fixture(tmp_path)
    manager, client = _setup(tmp_path)
    with client:
        status = client.get("/api/storage").json()
        assert status["layout"] == "project-scoped"
        assert status["migration"] == {
            "available": True,
            "legacy_projects": 1,
            "legacy_sessions": 1,
            "legacy_logs": 1,
            "legacy_reports": 5,
        }

        # Default dry_run=True writes nothing and reports the plan.
        dry = client.post("/api/storage/migrate")
        assert dry.status_code == 200, dry.text
        dry_body = dry.json()
        assert dry_body["dry_run"] is True
        assert dry_body["mode"] == "copy"
        assert dry_body["restart_required"] is True
        assert "workspace/projects/proj-legacy.json" in dry_body["copied"]
        assert "workspace/sessions/sess-legacy.json" in dry_body["copied"]
        assert "sessions/sess-legacy.jsonl" in dry_body["copied"]
        assert "sessions/sess-legacy" in dry_body["copied"]
        assert "workspace/reports/orphan.md" in dry_body["skipped"]
        assert "workspace/reports/project-proj-legacy.md" in dry_body["copied"]
        assert dry_body["conflicts"] == []
        assert dry_body["errors"] == []
        assert isinstance(dry_body["scanned"], int) and dry_body["scanned"] >= 8
        assert not (tmp_path / "projects" / "proj-legacy").exists()
        assert not (tmp_path / "migration-report.json").exists()
        assert (tmp_path / "workspace" / "projects" / "proj-legacy.json").is_file()

        # Pre-create a differing target: copy must report a conflict and keep it.
        conflicting = tmp_path / "projects" / "proj-legacy" / "project.json"
        conflicting.parent.mkdir(parents=True, exist_ok=True)
        conflicting.write_text(
            json.dumps({"id": "proj-legacy", "name": "Newer local copy"}),
            encoding="utf-8",
        )

        copied = client.post(
            "/api/storage/migrate", json={"dry_run": False, "mode": "copy"}
        )
        assert copied.status_code == 200, copied.text
        copy_body = copied.json()
        assert copy_body["dry_run"] is False
        assert "workspace/projects/proj-legacy.json" in copy_body["conflicts"]
        assert json.loads(conflicting.read_text(encoding="utf-8"))["name"] == "Newer local copy"
        assert "workspace/sessions/sess-legacy.json" in copy_body["copied"]
        # Legacy sources remain after copy.
        assert (tmp_path / "workspace" / "sessions" / "sess-legacy.json").is_file()
        assert (tmp_path / "projects" / "proj-legacy" / "sessions" / "sess-legacy.json").is_file()
        assert (tmp_path / "projects" / "proj-legacy" / "sessions" / "sess-legacy.jsonl").is_file()
        assert (tmp_path / "projects" / "proj-legacy" / "sessions" / "sess-legacy" / "kb.json").is_file()
        assert (tmp_path / "projects" / "proj-legacy" / "reports" / "sess-legacy.md").is_file()
        report_file = tmp_path / "migration-report.json"
        assert report_file.is_file()
        saved_report = json.loads(report_file.read_text(encoding="utf-8"))
        assert saved_report["mode"] == "copy"
        assert saved_report["restart_required"] is True
        assert "generated_at" in saved_report

        # Identical targets are skipped on re-run; conflict still recorded.
        again = client.post(
            "/api/storage/migrate", json={"dry_run": True, "mode": "copy"}
        ).json()
        assert "workspace/sessions/sess-legacy.json" in again["skipped"]
        assert "workspace/projects/proj-legacy.json" in again["conflicts"]
        assert again["copied"] == []

        # Resolve the project conflict by aligning the target, then move: the
        # legacy sources (including identical ones) are cleaned up.
        conflicting.write_text(
            (tmp_path / "workspace" / "projects" / "proj-legacy.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        moved = client.post(
            "/api/storage/migrate", json={"dry_run": False, "mode": "move"}
        )
        assert moved.status_code == 200, moved.text
        move_body = moved.json()
        assert move_body["mode"] == "move"
        assert move_body["conflicts"] == []
        assert move_body["errors"] == []
        assert not (tmp_path / "workspace" / "projects" / "proj-legacy.json").exists()
        assert not (tmp_path / "workspace" / "sessions" / "sess-legacy.json").exists()
        assert not (tmp_path / "sessions" / "sess-legacy.jsonl").exists()
        assert not (tmp_path / "sessions" / "sess-legacy").exists()
        assert not (tmp_path / "workspace" / "reports" / "sess-legacy.md").exists()
        assert not (tmp_path / "workspace" / "reports" / "project-proj-legacy.md").exists()
        # Unattributable files are never deleted.
        assert (tmp_path / "workspace" / "reports" / "orphan.md").is_file()
        # New-layout data survived.
        assert (tmp_path / "projects" / "proj-legacy" / "project.json").is_file()
        assert (tmp_path / "projects" / "proj-legacy" / "sessions" / "sess-legacy.json").is_file()
        after = client.get("/api/storage").json()["migration"]
        assert after["legacy_projects"] == 0
        assert after["legacy_sessions"] == 0
        assert after["legacy_logs"] == 0
        assert after["legacy_reports"] == 1  # orphan.md remains
        assert after["available"] is False

    # A fresh backend loads the migrated project and session from new layout.
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    assert reloaded.projects.get("proj-legacy")["name"] == "Legacy Project"
    state = reloaded.get("sess-legacy")
    assert state.project_id == "proj-legacy"
    assert state.log_file == (
        tmp_path / "projects" / "proj-legacy" / "sessions" / "sess-legacy.jsonl"
    ).resolve()
    assert [event.event for event in state.events] == ["run_start", "run_end"]


def test_storage_migration_rejects_active_sessions_and_invalid_mode(tmp_path):
    manager, client = _setup(tmp_path)
    with client:
        created = client.post("/api/sessions", json={"mode": "mock"})
        assert created.status_code == 201
        sid = created.json()["id"]
        blocked = client.post("/api/storage/migrate", json={"dry_run": False})
        assert blocked.status_code == 409, blocked.text
        _wait_terminal(client, sid)
        # Once terminal, migration runs fine and dry-run writes no report.
        ok = client.post("/api/storage/migrate", json={"dry_run": True})
        assert ok.status_code == 200, ok.text
        assert not (tmp_path / "migration-report.json").exists()
        invalid = client.post("/api/storage/migrate", json={"mode": "teleport"})
        assert invalid.status_code == 422


def test_migrate_data_rejects_unsafe_sources_and_keeps_outside_files(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    layout = DataLayout(root)
    layout.legacy_projects_dir.mkdir(parents=True, exist_ok=True)
    layout.legacy_meta_dir.mkdir(parents=True, exist_ok=True)
    (layout.legacy_projects_dir / "proj-x.json").write_text(
        json.dumps({"id": "proj-x", "name": "X"}), encoding="utf-8"
    )
    outside = tmp_path / "outside.txt"
    outside.write_text(
        json.dumps(
            {"id": "sess-link", "project_id": "proj-x", "task_id": "P01", "status": "completed"}
        ),
        encoding="utf-8",
    )
    # A symlinked legacy meta pointing outside the data directory is refused.
    try:
        (layout.legacy_meta_dir / "sess-link.json").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")
    result = migrate_data(root, dry_run=False, mode="copy")
    assert any("sess-link.json" in entry["path"] for entry in result["errors"])
    assert outside.is_file()
    assert not (root / "projects" / "proj-x" / "sessions" / "sess-link.json").exists()
    assert (root / "projects" / "proj-x" / "project.json").is_file()
