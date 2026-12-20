"""0.6.1 storage hardening, CORS removal, secret permissions, log redaction, budgets."""

import json
import os
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise import storage, storage_paths
from mini_cochise.api import SessionManager, _budgets, create_app
from mini_cochise.logger import EventLogger
from mini_cochise.settings_store import SettingsStore
from mini_cochise.tool_onboarding import GitHubToolService


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)


def _manager_client(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


# --------------------------------------------------------------------------- CORS


def test_wildcard_cors_is_removed(tmp_path):
    manager, client = _manager_client(tmp_path)
    with client:
        response = client.get(
            "/api/health", headers={"Origin": "http://evil.example"}
        )
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers
        preflight = client.options(
            "/api/sessions",
            headers={
                "Origin": "http://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert "access-control-allow-origin" not in preflight.headers
        assert preflight.status_code != 200 or "access-control" not in preflight.text.lower()

    middleware_names = [
        getattr(item, "cls", item).__name__ for item in create_app(manager).user_middleware
    ]
    assert not any("CORS" in name for name in middleware_names)


# --------------------------------------------------------------------------- storage


def _patch_storage_paths(tmp_path, monkeypatch):
    config_path = tmp_path / "configs" / "storage.json"
    monkeypatch.setattr(storage_paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(storage_paths, "DEFAULT_DATA_DIR", tmp_path / "logs")
    monkeypatch.setattr(storage_paths, "DEFAULT_RESOLVED", tmp_path / "logs")
    monkeypatch.setattr(storage_paths, "STORAGE_CONFIG_PATH", config_path)
    monkeypatch.setattr(storage_paths, "DATA_DIR", tmp_path / "logs")
    monkeypatch.setattr(storage_paths, "DATA_DIR_SETTING", "logs")
    monkeypatch.setattr(storage_paths, "DATA_DIR_SOURCE", "default")
    return config_path


def test_storage_pending_fields_and_validation(tmp_path, monkeypatch):
    config_path = _patch_storage_paths(tmp_path, monkeypatch)
    manager, client = _manager_client(tmp_path)
    with client:
        initial = client.get("/api/storage").json()
        assert initial["pending_data_dir"] == initial["data_dir"] == "logs"
        assert initial["pending_resolved_path"] == initial["resolved_path"]
        assert initial["pending_source"] == initial["source"] == "default"
        assert initial["restart_required"] is False

        # Project source directories, project root, drive roots, system dirs,
        # UNC paths and existing files are rejected.
        (tmp_path / "afile.txt").write_text("x", encoding="utf-8")
        system_drive = os.environ.get("SystemDrive") or "C:"
        invalid = [
            str(tmp_path),
            str(tmp_path / "src"),
            str(tmp_path / "web"),
            str(tmp_path / "tasks"),
            str(tmp_path / "configs"),
            str(tmp_path / "docs"),
            str(tmp_path / ".git"),
            str(tmp_path / "afile.txt"),
            f"{system_drive}\\",
            f"{system_drive}\\Windows\\System32",
            f"{system_drive}\\Program Files\\Demo",
            f"{system_drive}\\Program Files (x86)\\Demo",
            f"{system_drive}\\ProgramData\\Demo",
            f"{system_drive}\\Users",
            "\\\\server\\share\\data",
            "//server/share/data",
            "bad\x00path",
        ]
        for value in invalid:
            response = client.put("/api/storage", json={"data_dir": value})
            assert response.status_code == 400, (value, response.text)
            assert not config_path.exists(), value

        # Relative project subdirectory (non-source) is accepted.
        old_marker = tmp_path / "logs" / "keep.txt"
        old_marker.parent.mkdir(parents=True, exist_ok=True)
        old_marker.write_text("old", encoding="utf-8")
        saved = client.put("/api/storage", json={"data_dir": "data-local"})
        assert saved.status_code == 200, saved.text
        after_save = client.get("/api/storage").json()
        assert after_save["data_dir"] == "logs"
        assert after_save["resolved_path"] == str(tmp_path / "logs")
        assert after_save["pending_data_dir"] == "data-local"
        assert after_save["pending_resolved_path"] == str(tmp_path / "data-local")
        assert after_save["pending_source"] == "config"
        assert after_save["restart_required"] is True
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "data_dir": "data-local"
        }
        # Saving never migrates or deletes old data.
        assert old_marker.read_text(encoding="utf-8") == "old"
        assert not (tmp_path / "data-local").exists()

        # An ordinary absolute path outside the project is accepted.
        outside = Path(tempfile.gettempdir()) / f"mini-cochise-data-{uuid.uuid4().hex[:6]}"
        assert not outside.exists()
        saved_outside = client.put("/api/storage", json={"data_dir": str(outside)})
        assert saved_outside.status_code == 200, saved_outside.text
        pending = client.get("/api/storage").json()
        assert pending["pending_resolved_path"] == str(outside.resolve())
        assert pending["restart_required"] is True

        # Default logs remains allowed and clears the pending override.
        restored = client.put("/api/storage", json={"data_dir": ""})
        assert restored.status_code == 200, restored.text
        final = client.get("/api/storage").json()
        assert final["pending_data_dir"] == "logs"
        assert final["pending_source"] == "default"
        assert not config_path.exists()


# --------------------------------------------------------------------------- secret permissions


def test_secret_file_permissions_are_tightened_best_effort(tmp_path, monkeypatch):
    target = tmp_path / "secret.txt"
    target.write_text("{}", encoding="utf-8")

    # Windows branch uses icacls and never raises on failure.
    calls = []
    monkeypatch.setattr(storage, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        storage.subprocess,
        "run",
        lambda args, **kwargs: calls.append((args, kwargs)) or None,
    )
    storage.restrict_file_permissions(target)
    assert calls and calls[0][0][0] == "icacls"
    assert str(target) in calls[0][0]

    def failing_run(args, **kwargs):
        raise OSError("icacls unavailable")

    monkeypatch.setattr(storage.subprocess, "run", failing_run)
    storage.restrict_file_permissions(target)  # must not raise

    # POSIX branch chmods 0600 and ignores failures.
    chmods = []
    monkeypatch.setattr(storage, "_IS_WINDOWS", False)
    monkeypatch.setattr(
        storage.os,
        "chmod",
        lambda path, mode: chmods.append((str(path), mode)),
    )
    storage.restrict_file_permissions(target)
    assert chmods == [(str(target), 0o600)]

    def failing_chmod(path, mode):
        raise PermissionError("denied")

    monkeypatch.setattr(storage.os, "chmod", failing_chmod)
    storage.restrict_file_permissions(target)  # must not raise


def test_saving_secrets_triggers_permission_tightening(tmp_path, monkeypatch):
    tightened = []
    monkeypatch.setattr(
        "mini_cochise.settings_store.restrict_file_permissions",
        lambda path: tightened.append(Path(path)),
    )
    store = SettingsStore(tmp_path / "data")
    store.create_provider(
        name="Local",
        base_url="http://127.0.0.1:9000/v1",
        api_key="fixture-secret-key-1234",
        models=["model-a"],
    )
    assert tightened == [store.secrets_path]
    assert store.secrets_path.is_file()
    assert "fixture-secret-key-1234" in store.secrets_path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- log redaction


def test_event_logger_redacts_sensitive_fields_before_writing(tmp_path):
    log_path = tmp_path / "events.jsonl"
    logger = EventLogger(log_path, "run-redact", "P01")
    logger.emit(
        "tool_call",
        agent="executor",
        tool="http_request",
        args_summary=json.dumps(
            {
                "method": "GET",
                "url": "http://127.0.0.1:8080/",
                "headers": {
                    "Authorization": "Bearer fixture-auth-secret-1234",
                    "Cookie": "sessionid=fixture-cookie-secret-5678",
                    "X-Api-Key": "fixture-x-api-key-9012",
                },
            }
        ),
    )
    logger.emit(
        "tool_result",
        agent="executor",
        tool="http_request",
        result_summary=(
            '{"password": "fixture-password-secret", "token": "fixture-token-secret", '
            '"api_key": "fixture-api-key-secret", "ok": true}'
        ),
    )
    logger.emit(
        "tool_result",
        agent="executor",
        tool="run_shell",
        result_summary="approval denied: shell not allowed",
    )
    text = log_path.read_text(encoding="utf-8")
    for secret in (
        "fixture-auth-secret-1234",
        "fixture-cookie-secret-5678",
        "fixture-x-api-key-9012",
        "fixture-password-secret",
        "fixture-token-secret",
        "fixture-api-key-secret",
    ):
        assert secret not in text, secret
    assert "<redacted>" in text or "[REDACTED]" in text
    # Non-sensitive legacy text is preserved for existing assertions.
    assert "approval denied: shell not allowed" in text
    lines = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert len(lines) == 3
    assert lines[2]["result_summary"] == "approval denied: shell not allowed"


# --------------------------------------------------------------------------- budgets config source


def test_settings_budgets_read_demo_yaml_and_prefer_overrides(tmp_path, monkeypatch):
    (tmp_path / "configs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "configs" / "demo.yaml").write_text(
        "\n".join(
            [
                "max_planner_rounds: 5",
                "max_executor_steps: 6",
                "max_total_steps: 7",
                "max_run_tokens: 2222",
                "max_run_seconds: 33",
                "compression_token_threshold: 555",
                "compression_interval_rounds: 4",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "configs" / "eval.yaml").write_text(
        "\n".join(
            [
                "max_planner_rounds: 1",
                "max_executor_steps: 1",
                "max_total_steps: 3",
                "max_run_tokens: 999",
                "max_run_seconds: 9",
                "compression_token_threshold: 100",
                "compression_interval_rounds: 1",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("mini_cochise.api.PROJECT_ROOT", tmp_path)
    manager, client = _manager_client(tmp_path)
    with client:
        settings = client.get("/api/settings").json()
        assert settings["config_source"] == "configs/demo.yaml#run"
        assert settings["budgets"]["max_total_steps"] == 7
        assert settings["budgets"]["max_run_tokens"] == 2222
        assert settings["budgets"]["compression_token_threshold"] == 555

        updated = client.put(
            "/api/settings",
            json={
                "budgets": {
                    "max_total_steps": 11,
                    "max_run_tokens": 3333,
                }
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["budgets"]["max_total_steps"] == 11
        assert updated.json()["budgets"]["max_run_tokens"] == 3333
        # Fields without overrides keep demo.yaml values.
        assert updated.json()["budgets"]["max_executor_steps"] == 6
        assert _budgets(manager.settings_store)["max_total_steps"] == 11
