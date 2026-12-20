"""0.6.2 onboarding job persistence, recovery, dedupe and list API."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.tool_onboarding import GitHubToolService, OnboardingJob


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)


def _job_payload(job_id: str, *, status: str, started_at: str, repo: str = "ffuf/ffuf"):
    owner, name = repo.split("/")
    return {
        "id": job_id,
        "repo_url": f"https://github.com/{owner}/{name}",
        "owner": owner,
        "repo": name,
        "status": status,
        "stage": "queued" if status in {"queued", "running"} else "ready",
        "progress": 10,
        "elapsed_s": 0.0,
        "logs": [],
        "error": "",
        "manifest": None,
        "tool_id": None,
        "started_at": started_at,
        "finished_at": None,
    }


def _write_job(cache: Path, payload: dict) -> Path:
    jobs_dir = cache / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"{payload['id']}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_startup_loads_jobs_and_marks_stale_queued_running_failed(tmp_path):
    cache = tmp_path / "tools_cache"
    queued = _write_job(
        cache,
        _job_payload("job-queued", status="queued", started_at="2026-01-01T00:00:01+00:00"),
    )
    running = _write_job(
        cache,
        _job_payload("job-running", status="running", started_at="2026-01-01T00:00:02+00:00", repo="owner/other"),
    )
    done = _write_job(
        cache,
        _job_payload("job-done", status="completed", started_at="2026-01-01T00:00:03+00:00", repo="owner/third"),
    )
    # Corrupt job files are ignored without breaking startup.
    (cache / "jobs" / "job-broken.json").write_text("{not json", encoding="utf-8")

    service = GitHubToolService(cache)
    jobs = {job.id: job for job in service.list_jobs()}
    assert set(jobs) == {"job-queued", "job-running", "job-done"}
    for job_id in ("job-queued", "job-running"):
        job = jobs[job_id]
        assert job.status == "failed"
        assert job.stage == "failed"
        assert job.error == "backend restarted; retry onboarding"
        persisted = json.loads((cache / "jobs" / f"{job_id}.json").read_text(encoding="utf-8"))
        assert persisted["status"] == "failed"
        assert persisted["error"] == "backend restarted; retry onboarding"
    assert jobs["job-done"].status == "completed"
    assert jobs["job-done"].error == ""

    # Restarting again keeps failed jobs failed (no further changes).
    service2 = GitHubToolService(cache)
    assert service2.get_job("job-running").status == "failed"
    # get_job still supports unknown ids via KeyError / 404.
    with pytest.raises(KeyError):
        service2.get_job("job-missing")


def test_list_jobs_sorted_desc_limited_and_api_before_job_id_route(tmp_path):
    cache = tmp_path / "tools_cache"
    for index in range(60):
        _write_job(
            cache,
            _job_payload(
                f"job-{index:03d}",
                status="completed",
                started_at=f"2026-01-01T00:00:{index:02d}+00:00",
                repo=f"owner/repo{index}",
            ),
        )
    service = GitHubToolService(cache)
    listed = service.list_jobs()
    assert len(listed) == 50
    assert listed[0].id == "job-059"
    assert [job.id for job in listed[:3]] == ["job-059", "job-058", "job-057"]
    assert [job.id for job in service.list_jobs(limit=5)] == [
        "job-059",
        "job-058",
        "job-057",
        "job-056",
        "job-055",
    ]
    assert service.list_jobs(limit=0) == []

    manager = SessionManager(
        log_dir=tmp_path / "sessions", external_tool_service=service
    )
    with TestClient(create_app(manager, tool_service=service)) as client:
        response = client.get("/api/tools/onboarding")
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"jobs"}
        assert len(body["jobs"]) == 50
        assert body["jobs"][0]["id"] == "job-059"
        # The /{job_id} route still resolves individual jobs.
        single = client.get("/api/tools/onboarding/job-000")
        assert single.status_code == 200
        assert single.json()["id"] == "job-000"
        assert client.get("/api/tools/onboarding/job-missing").status_code == 404


def test_start_onboarding_dedupes_active_job_for_same_repo(tmp_path, monkeypatch):
    cache = tmp_path / "tools_cache"
    service = GitHubToolService(cache)
    launched: list[str] = []

    def fake_run_job(job, owner, repo):
        launched.append(job.id)

    monkeypatch.setattr(service, "_run_job", fake_run_job)
    first = service.start_onboarding("https://github.com/ffuf/ffuf")
    second = service.start_onboarding("https://github.com/ffuf/ffuf.git")
    assert second.id == first.id
    # The job stays queued with the fake runner; only one thread was started.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not launched:
        time.sleep(0.02)
    assert launched == [first.id]
    assert service.get_job(first.id).status == "queued"

    other = service.start_onboarding("https://github.com/demo/other")
    assert other.id != first.id
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and len(launched) < 2:
        time.sleep(0.02)
    assert set(launched) == {first.id, other.id}

    # A running existing job (e.g. loaded from disk as failed is not active,
    # but a manually queued/running one is) is also returned instead of a new one.
    service._jobs["job-active"] = OnboardingJob(
        id="job-active",
        repo_url="https://github.com/active/repo",
        owner="active",
        repo="repo",
        status="running",
        stage="building",
        started_at="2026-02-01T00:00:00+00:00",
    )
    again = service.start_onboarding("https://github.com/active/repo")
    assert again.id == "job-active"
