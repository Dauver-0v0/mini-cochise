"""0.6.0 configurable data directory and builtin/external tool management."""

import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise import storage_paths
from mini_cochise.api import (
    CreateSessionRequest,
    SessionManager,
    _custom_task_from_request,
    create_app,
)
from mini_cochise.tool_onboarding import GitHubToolService, ToolManifest
from mini_cochise.tools import ToolRegistry


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)


def _resp(text):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _finish_completion(**kwargs):
    system = kwargs["messages"][0]["content"]
    if "Mini Cochise Planner" in system:
        return _resp(
            json.dumps(
                {
                    "goal": "summarize",
                    "hypothesis": "done",
                    "allowed_tools": ["finish_task"],
                    "max_executor_steps": 1,
                    "success_criteria": "summary",
                }
            )
        )
    if "Mini Cochise Executor" in system:
        return _resp(json.dumps({"tool": "finish_task", "args": {"summary": "done"}}))
    raise RuntimeError("skip compressor")


def _manager_client(tmp_path, completion=None, service=None):
    service = service or GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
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


def _ready_manifest(**overrides):
    payload = dict(
        id="demo__tool",
        name="tool",
        repo_url="https://github.com/demo/tool",
        commit="abc1234567890abc1234567890abc1234567890a",
        license="MIT",
        adapter_type="go_cli",
        capabilities=["cli"],
        entrypoint="tool",
        args_schema={"type": "object", "properties": {}},
        healthcheck="--help",
        network="none",
        timeout_s=5,
        status="ready",
        enabled=True,
        healthcheck_passed=True,
        ready_to_enable=True,
        runtime_image="alpine:latest",
    )
    payload.update(overrides)
    return ToolManifest(**payload)


# --------------------------------------------------------------------------- storage


def test_storage_resolution_order_default_config_env_and_relative(tmp_path):
    config_path = tmp_path / "configs" / "storage.json"

    default = storage_paths.resolve_storage_config(
        env={}, config_path=config_path, root=tmp_path
    )
    assert default["source"] == "default"
    assert default["data_dir"] == "logs"
    assert default["resolved_path"] == (tmp_path / "logs").resolve()
    assert default["default_path"] == (tmp_path / "logs").resolve()

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps({"data_dir": "data-local"}), encoding="utf-8")
    relative = storage_paths.resolve_storage_config(
        env={}, config_path=config_path, root=tmp_path
    )
    assert relative["source"] == "config"
    assert relative["data_dir"] == "data-local"
    assert relative["resolved_path"] == (tmp_path / "data-local").resolve()

    absolute_dir = tmp_path / "abs-data"
    config_path.write_text(
        json.dumps({"data_dir": str(absolute_dir)}), encoding="utf-8"
    )
    absolute = storage_paths.resolve_storage_config(
        env={}, config_path=config_path, root=tmp_path
    )
    assert absolute["source"] == "config"
    assert absolute["resolved_path"] == absolute_dir.resolve()

    env_override = storage_paths.resolve_storage_config(
        env={"MINI_COCHISE_DATA_DIR": "env-data"},
        config_path=config_path,
        root=tmp_path,
    )
    assert env_override["source"] == "env"
    assert env_override["data_dir"] == "env-data"
    assert env_override["resolved_path"] == (tmp_path / "env-data").resolve()

    blank_env = storage_paths.resolve_storage_config(
        env={"MINI_COCHISE_DATA_DIR": "   "},
        config_path=config_path,
        root=tmp_path,
    )
    assert blank_env["source"] == "config"

    # Invalid config payloads are ignored.
    config_path.write_text("{not json", encoding="utf-8")
    assert storage_paths.read_config_data_dir(config_path) is None
    config_path.write_text(json.dumps({"data_dir": 42}), encoding="utf-8")
    assert storage_paths.read_config_data_dir(config_path) is None
    config_path.write_text(json.dumps({"data_dir": "  "}), encoding="utf-8")
    assert storage_paths.read_config_data_dir(config_path) is None


def test_storage_api_get_put_restore_and_env_override(tmp_path, monkeypatch):
    config_path = tmp_path / "configs" / "storage.json"
    monkeypatch.setattr(storage_paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(storage_paths, "DEFAULT_DATA_DIR", tmp_path / "logs")
    monkeypatch.setattr(storage_paths, "DEFAULT_RESOLVED", tmp_path / "logs")
    monkeypatch.setattr(storage_paths, "STORAGE_CONFIG_PATH", config_path)
    monkeypatch.setattr(storage_paths, "DATA_DIR", tmp_path / "logs")
    monkeypatch.setattr(storage_paths, "DATA_DIR_SETTING", "logs")
    monkeypatch.setattr(storage_paths, "DATA_DIR_SOURCE", "default")

    manager, client = _manager_client(tmp_path, _finish_completion)
    with client:
        info = client.get("/api/storage")
        assert info.status_code == 200, info.text
        payload = info.json()
        assert set(payload) == {
            "data_dir",
            "resolved_path",
            "default_path",
            "source",
            "pending_data_dir",
            "pending_resolved_path",
            "pending_source",
            "config_path",
            "executable",
            "restart_required",
            "layout",
            "migration",
        }
        assert payload["layout"] == "project-scoped"
        assert set(payload["migration"]) == {
            "available",
            "legacy_projects",
            "legacy_sessions",
            "legacy_logs",
            "legacy_reports",
        }
        assert payload["data_dir"] == "logs"
        assert payload["resolved_path"] == str(tmp_path / "logs")
        assert payload["default_path"] == str(tmp_path / "logs")
        assert payload["source"] == "default"
        assert payload["pending_data_dir"] == "logs"
        assert payload["pending_resolved_path"] == str(tmp_path / "logs")
        assert payload["pending_source"] == "default"
        assert payload["config_path"] == "configs/storage.json"
        assert payload["executable"] == sys.executable
        assert payload["restart_required"] is False

        settings_before = client.get("/api/settings").json()
        assert settings_before["data_dir"] == "logs"
        assert settings_before["data_dir_resolved"] == str(tmp_path / "logs")
        assert settings_before["data_dir_source"] == "default"

        saved = client.put("/api/storage", json={"data_dir": "alt-data"})
        assert saved.status_code == 200, saved.text
        saved_body = saved.json()
        assert saved_body["data_dir"] == "alt-data"
        assert saved_body["resolved_path"] == str(tmp_path / "alt-data")
        assert saved_body["source"] == "config"
        assert saved_body["config_path"] == "configs/storage.json"
        assert saved_body["restart_required"] is True
        assert saved_body["message"]
        stored = json.loads(config_path.read_text(encoding="utf-8"))
        assert stored == {"data_dir": "alt-data"}
        # Atomic write leaves no temporary files behind.
        assert [p.name for p in config_path.parent.iterdir()] == ["storage.json"]

        # Restart required until the backend reloads; GET keeps loaded values.
        after_save = client.get("/api/storage").json()
        assert after_save["data_dir"] == "logs"
        assert after_save["source"] == "default"
        assert after_save["restart_required"] is True
        assert after_save["pending_data_dir"] == "alt-data"
        assert after_save["pending_resolved_path"] == str(tmp_path / "alt-data")
        assert after_save["pending_source"] == "config"

        # Empty string restores default and removes the config file.
        restored = client.put("/api/storage", json={"data_dir": ""})
        assert restored.status_code == 200, restored.text
        restored_body = restored.json()
        assert restored_body["data_dir"] == "logs"
        assert restored_body["resolved_path"] == str(tmp_path / "logs")
        assert restored_body["source"] == "default"
        assert restored_body["restart_required"] is True
        assert not config_path.exists()

        # Blank string is treated as restore-default, whitespace is trimmed.
        assert (
            client.put("/api/storage", json={"data_dir": "  dir-two  "}).json()[
                "data_dir"
            ]
            == "dir-two"
        )
        assert json.loads(config_path.read_text(encoding="utf-8")) == {
            "data_dir": "dir-two"
        }
        assert (
            client.put("/api/storage", json={"data_dir": "   "}).json()["source"]
            == "default"
        )
        assert not config_path.exists()

        # Environment override blocks PUT with 409 env_override.
        monkeypatch.setenv("MINI_COCHISE_DATA_DIR", str(tmp_path / "env-data"))
        blocked = client.put("/api/storage", json={"data_dir": "ignored"})
        assert blocked.status_code == 409, blocked.text
        assert "env_override" in str(blocked.json()["detail"])
        assert not config_path.exists()

        # Invalid payloads
        assert client.put("/api/storage", json={"data_dir": 123}).status_code == 422
        assert (
            client.put(
                "/api/storage", json={"data_dir": "x", "extra": True}
            ).status_code
            == 422
        )


# --------------------------------------------------------------------------- builtin tools


def test_builtin_tools_toggle_settings_and_custom_session_tool_filter(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "mini_cochise.api._attacker_health", lambda: (True, "test attacker container")
    )
    manager, client = _manager_client(tmp_path, _finish_completion)
    with client:
        assert client.get("/api/settings").json()["disabled_builtin_tools"] == []
        tools = {tool["name"]: tool for tool in client.get("/api/tools").json()["tools"]}
        assert all(tool["enabled"] is True for tool in tools.values())

        disabled = client.post(
            "/api/tools/run_shell/toggle", json={"enabled": False}
        )
        assert disabled.status_code == 200, disabled.text
        assert disabled.json() == {
            "id": "run_shell",
            "kind": "builtin",
            "enabled": False,
        }
        tools = {tool["name"]: tool for tool in client.get("/api/tools").json()["tools"]}
        assert tools["run_shell"]["enabled"] is False
        assert tools["read_file"]["enabled"] is True
        assert tools["http_request"]["enabled"] is True
        assert tools["submit_proof"]["enabled"] is True
        settings = client.get("/api/settings").json()
        assert settings["disabled_builtin_tools"] == ["run_shell"]
        stored = json.loads(
            (tmp_path / "workspace" / "settings.json").read_text(encoding="utf-8")
        )
        assert stored["disabled_builtin_tools"] == ["run_shell"]

        # PUT /api/settings accepts the field and normalizes order/dedupes.
        updated = client.put(
            "/api/settings",
            json={
                "disabled_builtin_tools": [
                    "http_request",
                    "run_shell",
                    "http_request",
                ]
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["disabled_builtin_tools"] == [
            "run_shell",
            "http_request",
        ]
        assert (
            client.put(
                "/api/settings", json={"disabled_builtin_tools": ["not_a_tool"]}
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/settings", json={"disabled_builtin_tools": "run_shell"}
            ).status_code
            == 422
        )

        # Re-enabling one tool updates settings.
        enabled = client.post(
            "/api/tools/run_shell/toggle", json={"enabled": True}
        )
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True
        assert client.get("/api/settings").json()["disabled_builtin_tools"] == [
            "http_request"
        ]
        assert (
            client.post("/api/tools/nope/toggle", json={"enabled": True}).status_code
            == 404
        )
        assert client.post("/api/tools/run_shell/toggle", json={}).status_code == 422
        # Reset for the custom-session checks below.
        client.put("/api/settings", json={"disabled_builtin_tools": []})

    # _custom_task_from_request respects disabled builtins.
    service = GitHubToolService(tmp_path / "tools_cache")
    request = CreateSessionRequest(
        mode="live",
        target_url="http://127.0.0.1:18080/",
        instructions="检查入口。",
        allowed_tools=["run_shell", "http_request"],
    )
    task = _custom_task_from_request(
        request, service, disabled_builtin_tools=["run_shell"]
    )
    assert task.allowed_tools == [
        "http_request",
        "search_github_plugins",
        "request_plugin_install",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]
    defaults = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://127.0.0.1:18080/",
            instructions="检查入口。",
        ),
        service,
        disabled_builtin_tools=["run_shell"],
    )
    assert defaults.allowed_tools == [
        "read_file",
        "http_request",
        "search_github_plugins",
        "request_plugin_install",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]
    with pytest.raises(ValueError):
        _custom_task_from_request(
            CreateSessionRequest(
                mode="live",
                target_url="http://127.0.0.1:18080/",
                instructions="检查入口。",
            ),
            service,
            disabled_builtin_tools=["run_shell", "read_file", "http_request"],
        )

    # API-level custom session excludes disabled builtins from the manifest.
    with client:
        client.put(
            "/api/settings", json={"disabled_builtin_tools": ["run_shell"]}
        )
        created = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "检查入口。",
                "allowed_tools": ["run_shell", "http_request"],
                "recon": False,
                "max_steps": 2,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        state = manager.get(sid)
        assert state.task_manifest is not None
        assert state.task_manifest.allowed_tools == [
            "http_request",
            "search_github_plugins",
            "request_plugin_install",
            "pivot_open",
            "pivot_close",
            "pivot_status",
        ]
        _wait_terminal(client, sid)
        # Only a disabled tool requested: rejected with 400.
        assert (
            client.post(
                "/api/sessions",
                json={
                    "mode": "live",
                    "target_url": "http://127.0.0.1:18080/",
                    "instructions": "只允许被停用的工具。",
                    "allowed_tools": ["run_shell"],
                    "recon": False,
                },
            ).status_code
            == 400
        )

    # ToolRegistry excludes disabled builtins and refuses calls to them.
    registry_task = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://127.0.0.1:18080/",
            instructions="检查入口。",
            allowed_tools=["run_shell", "read_file"],
        ),
        service,
    )
    registry = ToolRegistry.for_task(
        registry_task,
        workspace_dir=tmp_path / "ws",
        disabled_builtin_tools=["run_shell"],
    )
    assert "run_shell" not in registry.available_tools
    assert "read_file" in registry.available_tools
    # Effective whitelist: http_request is not in the task's allowed_tools.
    assert "http_request" not in registry.available_tools
    refused = registry.call("run_shell", {"command": "id"})
    assert refused.ok is False
    assert "disabled" in str(refused.error).lower()
    missing = registry.call("read_file", {"path": "missing.txt"})
    assert missing.ok is False
    assert "not found" in str(missing.error).lower()


# --------------------------------------------------------------------------- external tools


def test_external_tool_toggle_disable_enable_and_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api._attacker_health", lambda: (True, "test attacker container")
    )
    cache = tmp_path / "tools_cache"
    service = GitHubToolService(cache)
    service._remember(_ready_manifest())
    unhealthy = _ready_manifest(
        id="broken__tool",
        name="broken-tool",
        repo_url="https://github.com/broken/tool",
        status="building",
        enabled=False,
        healthcheck_passed=False,
        ready_to_enable=False,
    )
    service._remember(unhealthy)
    manager, client = _manager_client(tmp_path, _finish_completion, service=service)
    with client:
        listed = client.get("/api/tools").json()
        external = {item["id"]: item for item in listed["external_tools"]}
        assert set(external) == {"demo__tool", "broken__tool"}
        assert external["demo__tool"]["enabled"] is True
        names = [item["name"] for item in listed["planner_tools"]]
        assert "tool" in names
        assert "broken-tool" not in names

        # Disable external tool (by id); manifest returned.
        disabled = client.post(
            "/api/tools/demo__tool/toggle", json={"enabled": False}
        )
        assert disabled.status_code == 200, disabled.text
        body = disabled.json()
        assert body["id"] == "demo__tool"
        assert body["kind"] == "external"
        assert body["enabled"] is False
        assert body["manifest"]["id"] == "demo__tool"
        assert body["manifest"]["enabled"] is False
        listed = client.get("/api/tools").json()
        registry = json.loads((cache / "registry.json").read_text(encoding="utf-8"))
        by_id = {item["id"]: item for item in registry}
        assert by_id["demo__tool"]["enabled"] is False
        assert "tool" not in [item["name"] for item in listed["planner_tools"]]

        # Enable again via toggle; healthcheck rules still apply.
        enabled = client.post(
            "/api/tools/demo__tool/toggle", json={"enabled": True}
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["kind"] == "external"
        assert enabled.json()["enabled"] is True
        assert "tool" in [
            item["name"] for item in client.get("/api/tools").json()["planner_tools"]
        ]

        # Toggle by name also resolves; unhealthy enable is 409, disable allowed.
        by_name = client.post("/api/tools/tool/toggle", json={"enabled": False})
        assert by_name.status_code == 200
        assert by_name.json()["id"] == "demo__tool"
        blocked = client.post(
            "/api/tools/broken__tool/toggle", json={"enabled": True}
        )
        assert blocked.status_code == 409
        allowed_disable = client.post(
            "/api/tools/broken__tool/toggle", json={"enabled": False}
        )
        assert allowed_disable.status_code == 200
        assert allowed_disable.json()["enabled"] is False
        assert (
            client.post("/api/tools/missing/toggle", json={"enabled": False}).status_code
            == 404
        )


def test_external_tool_delete_removes_registration_and_safe_cache_files(tmp_path):
    cache = tmp_path / "tools_cache"
    service = GitHubToolService(cache)
    repo_dir = cache / "repos" / "demo__tool-abc12345"
    build_dir = cache / "builds" / "demo__tool-abc12345"
    repo_dir.mkdir(parents=True)
    (repo_dir / "main.go").write_text("package main\n", encoding="utf-8")
    build_dir.mkdir(parents=True)
    (build_dir / "tool").write_text("binary", encoding="utf-8")
    job_file = cache / "jobs" / "job-demo.json"
    job_file.write_text("{}", encoding="utf-8")
    meta_file = service._metadata_path("demo", "tool")
    meta_file.write_text("{}", encoding="utf-8")
    manifest = _ready_manifest(
        clone_path=str(repo_dir),
        artifact_path=str(build_dir),
        log_path=str(job_file),
    )
    service._remember(manifest)

    # A second tool whose manifest points outside the cache must never delete it.
    outside_dir = tmp_path / "outside" / "precious"
    outside_dir.mkdir(parents=True)
    (outside_dir / "keep.txt").write_text("keep", encoding="utf-8")
    manifest_file = tmp_path / "outside" / "precious-artifact.txt"
    manifest_file.write_text("artifact", encoding="utf-8")
    unsafe = _ready_manifest(
        id="unsafe__tool",
        name="unsafe-tool",
        repo_url="https://github.com/unsafe/tool",
        clone_path=str(outside_dir),
        artifact_path=str(manifest_file),
        log_path=str(tmp_path / "outside" / "job.json"),
    )
    service._remember(unsafe)

    manager, client = _manager_client(tmp_path, _finish_completion, service=service)
    with client:
        builtin_delete = client.delete("/api/tools/run_shell")
        assert builtin_delete.status_code == 400
        deleted = client.delete("/api/tools/demo__tool")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"deleted": True}

        listed = client.get("/api/tools").json()
        assert [item["id"] for item in listed["external_tools"]] == ["unsafe__tool"]
        registry = json.loads((cache / "registry.json").read_text(encoding="utf-8"))
        assert [item["id"] for item in registry] == ["unsafe__tool"]
        assert not repo_dir.exists()
        assert not build_dir.exists()
        assert not job_file.exists()
        assert not meta_file.exists()
        assert outside_dir.is_dir()
        assert (outside_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
        assert client.delete("/api/tools/demo__tool").status_code == 404

        # Removing the unsafe manifest deletes only its registration.
        removed = client.delete("/api/tools/unsafe__tool")
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"deleted": True}
        assert outside_dir.is_dir()
        assert (outside_dir / "keep.txt").is_file()
        assert manifest_file.is_file()
        assert client.get("/api/tools").json()["external_tools"] == []
        assert client.delete("/api/tools/unsafe__tool").status_code == 404
        assert client.delete("/api/tools/missing").status_code == 404
