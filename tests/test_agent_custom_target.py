from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import (
    CreateSessionRequest,
    SessionManager,
    _custom_task_from_request,
    create_app,
)
from mini_cochise.tool_onboarding import GitHubToolService


def _service(tmp_path):
    return GitHubToolService(tmp_path / "tools_cache")


def test_custom_target_task_builds_scope_and_filters_proof(tmp_path):
    task = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://192.168.132.11:8080/",
            instructions="Identify the web service and login entry.",
            allowed_tools=["run_shell", "http_request", "submit_proof"],
            max_steps=4,
        ),
        _service(tmp_path),
    )
    assert task.target is not None
    assert task.target.host == "192.168.132.11"
    assert task.target.web_port == 8080
    assert task.target.base_url == "http://192.168.132.11:8080"
    assert "192.168.132.11:8080" in task.scope
    assert task.allowed_tools == [
        "run_shell",
        "http_request",
        "search_github_plugins",
        "request_plugin_install",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]
    assert task.max_steps == 4
    assert task.verifier.type == "behavior"
    assert task.category == "custom-red-team"


def test_custom_target_requires_live_mode_and_covering_scope(tmp_path):
    service = _service(tmp_path)
    request = CreateSessionRequest(
        mode="mock",
        target_url="http://192.168.132.11:8080/",
    )
    with pytest.raises(ValueError, match="mode=live"):
        _custom_task_from_request(request, service)

    out_of_scope = CreateSessionRequest(
        mode="live",
        target_url="http://192.168.132.11:8080/",
        scope=["http://intranet:8000/"],
    )
    with pytest.raises(ValueError, match="scope"):
        _custom_task_from_request(out_of_scope, service)


def test_custom_target_api_validation_and_tasks_endpoint(tmp_path):
    service = _service(tmp_path)
    manager = SessionManager(
        log_dir=tmp_path / "sessions", external_tool_service=service
    )
    with TestClient(create_app(manager, tool_service=service)) as client:
        tasks = client.get("/api/tasks")
        assert tasks.status_code == 200
        assert any(item["id"] == "P01" for item in tasks.json()["tasks"])

        rejected = client.post(
            "/api/sessions",
            json={
                "mode": "mock",
                "target_url": "http://192.168.132.11:8080/",
            },
        )
        assert rejected.status_code == 400

        bad_target = client.post(
            "/api/sessions",
            json={"mode": "live", "target_url": "not-a-url"},
        )
        assert bad_target.status_code == 400
