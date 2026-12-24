"""0.6.3 MCP HTTP API: import/templates/policy/logs/transport switching."""

from __future__ import annotations

import re
import sys

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.tool_onboarding import GitHubToolService

FAKE_SERVER = r'''
import json
import sys
import time

def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

TOOLS = [
    {"name": "echo", "description": "Echo text", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "do_work", "description": "Do active work", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "run_command", "description": "Run a shell command", "inputSchema": {"type": "object", "properties": {"cmd": {"type": "string"}}}},
]

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-api-mcp", "version": "1.0"}}})
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "echo:" + str(args.get("text", ""))}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "done"}]}})
    elif method == "notifications/cancelled":
        continue
'''


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("PLANNER_MODEL", "env/planner")
    monkeypatch.setenv("EXECUTOR_MODEL", "env/executor")
    monkeypatch.setenv("COMPRESSOR_MODEL", "env/compressor")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key-1234")
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_DATA_DIR", raising=False)
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)


def _setup(tmp_path):
    script = tmp_path / "fake_mcp_api.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
    )
    return manager, TestClient(create_app(manager, tool_service=service)), script


def test_templates_import_and_secret_redaction(tmp_path):
    manager, client, _script = _setup(tmp_path)
    with client:
        templates = client.get("/api/mcp/templates")
        assert templates.status_code == 200
        ids = {item["id"] for item in templates.json()["templates"]}
        assert {"filesystem", "fetch", "http"} <= ids
        assert all(item["config"] for item in templates.json()["templates"])

        secret = "bearer-super-secret-9876"
        imported = client.post(
            "/api/mcp/import",
            json={
                "mcpServers": {
                    "Local": {
                        "command": sys.executable,
                        "args": ["local.py"],
                        "env": {"LOCAL_KEY": "local-secret-1234"},
                    },
                    "Remote": {
                        "type": "http",
                        "url": "http://127.0.0.1:9/mcp",
                        "headers": {"Authorization": f"Bearer {secret}"},
                    },
                    "Broken": {"type": "http"},
                },
                "runtime": "host",
                "timeout_s": 10,
                "probe": False,
                "enabled": True,
            },
        )
        assert imported.status_code == 201, imported.text
        body = imported.json()
        assert len(body["servers"]) == 2
        assert len(body["errors"]) == 1 and body["errors"][0]["name"] == "Broken"
        assert secret not in imported.text
        assert "local-secret-1234" not in imported.text

        by_name = {item["name"]: item for item in body["servers"]}
        local = by_name["Local"]
        remote = by_name["Remote"]
        assert local["transport"] == "stdio"
        assert local["runtime"] == "host"
        assert local["status"] == "unknown"
        assert local["env_keys"] == ["LOCAL_KEY"]
        assert local["connection"]["state"] == "stopped"
        assert remote["transport"] == "http"
        assert remote["url"] == "http://127.0.0.1:9/mcp"
        assert remote["header_keys"] == ["authorization"]
        assert secret not in client.get("/api/mcp/servers").text
        assert manager.settings_store.get_secret(
            f"mcp:{remote['id']}:header:authorization"
        ) == f"Bearer {secret}"

        # Imported env value is stored in the secrets store, not in the config.
        stored = (manager.mcp_service.path).read_text(encoding="utf-8")
        assert "local-secret-1234" not in stored
        assert secret not in stored


def test_tool_policy_endpoint_defaults_and_validation(tmp_path):
    manager, client, script = _setup(tmp_path)
    with client:
        created = client.post(
            "/api/mcp/servers",
            json={
                "name": "Policy",
                "transport": "stdio",
                "runtime": "host",
                "command": sys.executable,
                "args": [str(script)],
                "timeout_s": 10,
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        sid = body["id"]
        assert body["status"] == "ready", body
        tools = {item["name"]: item for item in body["tools"]}
        assert tools["echo"]["risk"] == "read"
        assert tools["echo"]["enabled"] is True
        assert tools["echo"]["approval"] == "inherit"
        assert tools["do_work"]["risk"] == "active"
        # Dangerous tools start disabled.
        assert tools["run_command"]["risk"] == "exploit"
        assert tools["run_command"]["enabled"] is False
        enabled = set(manager.mcp_service.enabled_tool_names())
        assert any(name.endswith("__echo") for name in enabled)
        assert not any(name.endswith("__run_command") for name in enabled)

        epoch = body["updated_at"]
        updated = client.put(
            f"/api/mcp/servers/{sid}/tools/echo",
            json={"risk": "active", "approval": "always", "enabled": False},
        )
        assert updated.status_code == 200, updated.text
        # The update must return the refreshed server view with the policy applied.
        echo_now = next(t for t in updated.json()["tools"] if t["name"] == "echo")
        assert echo_now["risk"] == "active"
        assert echo_now["approval"] == "always"
        assert echo_now["enabled"] is False
        assert updated.json()["updated_at"] >= epoch
        assert not any(
            name.endswith("__echo")
            for name in manager.mcp_service.enabled_tool_names()
        )

        # Invalid policy values map to 400, empty patch maps to 400.
        assert (
            client.put(
                f"/api/mcp/servers/{sid}/tools/echo", json={"risk": "root"}
            ).status_code
            == 400
        )
        assert (
            client.put(
                f"/api/mcp/servers/{sid}/tools/echo", json={"approval": "sometimes"}
            ).status_code
            == 400
        )
        assert (
            client.put(f"/api/mcp/servers/{sid}/tools/echo", json={}).status_code
            == 400
        )
        assert (
            client.put(
                f"/api/mcp/servers/{sid}/tools/no_such_tool", json={"enabled": True}
            ).status_code
            == 404
        )

        # Re-enable and check tool name with dot is accepted by the path route.
        assert (
            client.put(
                f"/api/mcp/servers/{sid}/tools/do_work", json={"enabled": True}
            ).status_code
            == 200
        )


def test_logs_test_connection_and_transport_switch(tmp_path):
    manager, client, script = _setup(tmp_path)
    with client:
        # HTTP server whose endpoint is unreachable: created with failed status.
        created = client.post(
            "/api/mcp/servers",
            json={
                "name": "Switcher",
                "transport": "http",
                "runtime": "host",
                "url": "http://127.0.0.1:1/mcp",
                "timeout_s": 1,
            },
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        assert created.json()["transport"] == "http"
        assert created.json()["status"] == "failed"

        # Switching back to stdio without re-sending url clears the old URL.
        switched = client.put(
            f"/api/mcp/servers/{sid}",
            json={
                "transport": "stdio",
                "runtime": "host",
                "command": sys.executable,
                "args": [str(script)],
                "timeout_s": 10,
            },
        )
        assert switched.status_code == 200, switched.text
        assert switched.json()["transport"] == "stdio"
        assert switched.json()["url"] == ""
        assert switched.json()["status"] == "ready", switched.json()

        # /test behaves like refresh and /logs returns redacted connection data.
        tested = client.post(f"/api/mcp/servers/{sid}/test")
        assert tested.status_code == 200, tested.text
        assert tested.json()["status"] == "ready"
        logs = client.get(f"/api/mcp/servers/{sid}/logs?limit=50")
        assert logs.status_code == 200, logs.text
        payload = logs.json()
        assert payload["server_id"] == sid
        assert set(payload) == {"server_id", "connection", "stderr", "logs"}
        assert client.post("/api/mcp/servers/mcp-nope/test").status_code == 404
        assert client.get("/api/mcp/servers/mcp-nope/logs").status_code == 404
