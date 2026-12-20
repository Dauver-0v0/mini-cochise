import time

from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app


def _wait_terminal(client: TestClient, session_id: str, timeout: float = 6.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/sessions/{session_id}")
        assert response.status_code == 200
        payload = response.json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not reach a terminal state")


def test_mock_session_lifecycle_sse_and_jsonl(tmp_path):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    app = create_app(manager)
    with TestClient(app) as client:
        created = client.post(
            "/api/sessions", json={"task_id": "P01", "mode": "mock"}
        )
        assert created.status_code == 201
        session_id = created.json()["id"]

        snapshot = _wait_terminal(client, session_id)
        assert snapshot["status"] == "completed"
        assert snapshot["success"] is True
        assert snapshot["stop_reason"] == "verifier_accepted"
        event_types = [event["event"] for event in snapshot["events"]]
        assert event_types[0] == "run_start"
        assert event_types[-1] == "run_end"
        for required in (
            "planner",
            "task_start",
            "tool_call",
            "tool_result",
            "verifier",
            "kb_update",
        ):
            assert required in event_types
        ids = [event["id"] for event in snapshot["events"]]
        assert len(ids) == len(set(ids))

        log_file = tmp_path / "sessions" / f"{session_id}.jsonl"
        assert log_file.is_file()
        assert len(log_file.read_text(encoding="utf-8").splitlines()) == len(ids)

        sse = client.get(f"/api/sessions/{session_id}/events")
        assert sse.status_code == 200
        assert sse.headers["content-type"].startswith("text/event-stream")
        assert "data: " in sse.text
        assert '"event": "run_start"' in sse.text
        assert '"event": "run_end"' in sse.text

        history = client.get("/api/sessions")
        assert history.status_code == 200
        assert any(item["id"] == session_id for item in history.json()["sessions"])


def test_stop_then_retry_creates_new_session(tmp_path):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    app = create_app(manager)
    with TestClient(app) as client:
        session_id = client.post(
            "/api/sessions", json={"task_id": "P04", "mode": "mock"}
        ).json()["id"]
        stopped = client.post(f"/api/sessions/{session_id}/stop")
        assert stopped.status_code == 200
        assert stopped.json()["status"] in {"stopping", "stopped"}
        snapshot = _wait_terminal(client, session_id)
        assert snapshot["status"] == "stopped"
        assert snapshot["success"] is False
        assert snapshot["stop_reason"] == "stopped"

        retried = client.post(f"/api/sessions/{session_id}/retry")
        assert retried.status_code == 201
        new_session = retried.json()
        assert new_session["id"] != session_id
        assert new_session["task_id"] == "P04"
        assert new_session["mode"] == "mock"
        client.post(f"/api/sessions/{new_session['id']}/stop")


def test_live_session_without_llm_config_fails_cleanly(
    tmp_path, monkeypatch
):
    for name in (
        "LITELLM_API_KEY",
        "PLANNER_MODEL",
        "EXECUTOR_MODEL",
        "COMPRESSOR_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    manager = SessionManager(log_dir=tmp_path / "sessions")
    app = create_app(manager)
    with TestClient(app) as client:
        created = client.post(
            "/api/sessions", json={"task_id": "P01", "mode": "live"}
        )
        assert created.status_code == 201
        snapshot = _wait_terminal(client, created.json()["id"], timeout=8.0)
        assert snapshot["status"] == "failed"
        assert snapshot["success"] is False
        assert snapshot["stop_reason"] == "config_error"
        assert any(event["event"] == "run_end" for event in snapshot["events"])


def test_auxiliary_endpoints_and_unknown_session(tmp_path):
    manager = SessionManager(log_dir=tmp_path / "sessions")
    app = create_app(manager)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        tools = client.get("/api/tools").json()["tools"]
        assert {item["name"] for item in tools} == {
            "run_shell",
            "read_file",
            "http_request",
            "submit_proof",
        }
        assert "artifacts" in client.get("/api/artifacts").json()
        failures = client.get("/api/failures").json()["failures"]
        assert isinstance(failures, list)
        notes = client.get("/api/knowledge").json()["notes"]
        assert isinstance(notes, list)
        settings = client.get("/api/settings").json()
        assert settings["mock_available"] is True
        assert "models" in settings
        assert "LITELLM_API_KEY" not in str(settings)

        assert client.get("/api/sessions/missing").status_code == 404
        assert client.post("/api/sessions/missing/stop").status_code == 404
        assert client.post("/api/sessions/missing/retry").status_code == 404
        assert client.get("/api/sessions/missing/events").status_code == 404
        assert client.post("/api/sessions", json={"task_id": "NOPE", "mode": "mock"}).status_code == 404
