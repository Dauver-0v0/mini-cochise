"""0.6.2 §6 MCP servers: real stdio JSON-RPC, secrets, ToolRegistry, sessions."""

from __future__ import annotations

import json
import re
import sys
import time

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.models import ToolResult
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools import ToolRegistry

FAKE_SERVER = r'''
import json
import os
import sys
import time

def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()

args = sys.argv[1:]
if "--dump" in args:
    path = args[args.index("--dump") + 1]
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "TEST_TOKEN": os.environ.get("TEST_TOKEN", ""),
                    "FAKE_MCP_MARKER": os.environ.get("FAKE_MCP_MARKER", ""),
                    "HAS_PATH": bool(os.environ.get("PATH")),
                    "NEW_KEY": os.environ.get("NEW_KEY", ""),
                },
                fh,
            )
    except OSError:
        pass

TOOLS = [
    {"name": "echo", "description": "Echo text back", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "env.get", "description": "Read env var summary", "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}}},
    {"name": "env_value", "description": "Read raw env var", "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}}},
    {"name": "fail", "description": "Always fails", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "rpc_error", "description": "JSON-RPC error", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "slow", "description": "Sleeps for a while", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "big", "description": "Large output", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "structured", "description": "Structured content", "inputSchema": {"type": "object", "properties": {}}},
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
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-mcp", "version": "1.0"}}})
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        if os.environ.get("FAKE_MCP_BAD") == "1":
            sys.exit(3)
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        call_args = params.get("arguments") or {}
        if name == "echo":
            text = str(call_args.get("text", ""))
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "echo:" + text}], "isError": False}})
        elif name == "env.get":
            key = str(call_args.get("key") or "TEST_TOKEN")
            value = os.environ.get(key, "")
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "len=%d;upper=%s" % (len(value), value.upper())}]}})
        elif name == "env_value":
            key = str(call_args.get("key") or "TEST_TOKEN")
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": os.environ.get(key, "MISSING")}]}})
        elif name == "fail":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "boom failure text"}], "isError": True}})
        elif name == "rpc_error":
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "tool exploded"}})
        elif name == "slow":
            time.sleep(8)
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "slow done"}]}})
        elif name == "big":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "y" * 20000}]}})
        elif name == "structured":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "structured text"}], "structuredContent": {"alpha": 1, "items": [1, 2, 3]}}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool " + str(name)}})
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


def _write_fake_server(tmp_path):
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    return script


def _setup(tmp_path, completion=None):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=completion,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def _resp(text):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def _wait_terminal(client, session_id, timeout=12.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/sessions/{session_id}").json()
        if payload["status"] in {"completed", "failed", "stopped"}:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


def _create_fake(client, script, tmp_path, **overrides):
    payload = {
        "name": "Fake MCP",
        "runtime": "host",
        "command": sys.executable,
        "args": [str(script), "--dump", str(tmp_path / "env_dump.json")],
        "env": {"TEST_TOKEN": "tok-secret-1234", "FAKE_MCP_MARKER": "marker-value"},
        "timeout_s": 10,
    }
    payload.update(overrides)
    response = client.post("/api/mcp/servers", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _full_name(server_id, tool_name):
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", tool_name)
    return f"mcp__{server_id}__{safe}"


# --------------------------------------------------------------------------- CRUD / probe / secrets


def test_mcp_server_crud_probe_and_env_secrecy(tmp_path):
    script = _write_fake_server(tmp_path)
    manager, client = _setup(tmp_path)
    secret = "tok-secret-1234"
    with client:
        assert client.get("/api/mcp/servers").json() == {"servers": []}

        dump_path = tmp_path / "env_dump.json"
        created = _create_fake(client, script, tmp_path)
        sid = created["id"]
        assert re.fullmatch(r"mcp-[0-9a-f]{8}", sid)
        assert set(created) == {
            "id",
            "name",
            "transport",
            "runtime",
            "command",
            "args",
            "env_keys",
            "url",
            "header_keys",
            "image",
            "enabled",
            "timeout_s",
            "status",
            "last_error",
            "protocol_version",
            "server_info",
            "connection",
            "tools",
            "created_at",
            "updated_at",
        }
        assert created["status"] == "ready", created
        assert created["last_error"] == ""
        assert created["transport"] == "stdio"
        assert created["runtime"] == "host"
        assert created["url"] == ""
        assert created["header_keys"] == []
        assert created["image"] == ""
        assert created["protocol_version"] == "2024-11-05"
        assert created["server_info"] == {"name": "fake-mcp", "version": "1.0"}
        assert set(created["connection"]) == {
            "state",
            "restarts",
            "last_error",
            "latency_ms",
            "active_connections",
        }
        assert created["env_keys"] == ["FAKE_MCP_MARKER", "TEST_TOKEN"]
        assert created["timeout_s"] == 10
        assert created["enabled"] is True
        assert created["args"] == [str(script), "--dump", str(dump_path)]
        tool_names = {tool["name"] for tool in created["tools"]}
        assert {"echo", "env.get", "env_value", "fail", "rpc_error", "slow", "big", "structured"} <= tool_names
        for tool in created["tools"]:
            assert set(tool) == {
                "name",
                "full_name",
                "description",
                "input_schema",
                "enabled",
                "risk",
                "approval",
            }
            assert isinstance(tool["input_schema"], dict)
            assert tool["full_name"].startswith(f"mcp__{sid}__")
            assert tool["approval"] == "inherit"
        echo_tool = next(tool for tool in created["tools"] if tool["name"] == "echo")
        assert echo_tool["description"] == "Echo text back"
        assert echo_tool["input_schema"]["properties"]["text"]["type"] == "string"
        assert echo_tool["enabled"] is True
        assert echo_tool["risk"] == "read"
        assert echo_tool["full_name"] == f"mcp__{sid}__echo"

        # Env values are never echoed back and never written to mcp_servers.json.
        assert secret not in json.dumps(created)
        listing = client.get("/api/mcp/servers")
        assert set(listing.json()) == {"servers"}
        assert secret not in listing.text
        stored_text = (tmp_path / "mcp_servers.json").read_text(encoding="utf-8")
        assert secret not in stored_text
        assert "env_keys" in stored_text

        # Env values live in the shared secrets store under mcp:<id>:<KEY>.
        assert manager.settings_store.get_secret(f"mcp:{sid}:TEST_TOKEN") == secret
        secrets_path = manager.settings_store.secrets_path
        stored_secrets = json.loads(secrets_path.read_text(encoding="utf-8"))
        assert stored_secrets[f"mcp:{sid}:TEST_TOKEN"] == secret

        # Child process received the configured env + system environment.
        dump = json.loads(dump_path.read_text(encoding="utf-8"))
        assert dump["TEST_TOKEN"] == secret
        assert dump["FAKE_MCP_MARKER"] == "marker-value"
        assert dump["HAS_PATH"] is True

    # Reload keeps the server configuration and secret reference.
    reloaded = SessionManager(log_dir=tmp_path / "sessions")
    servers = reloaded.mcp_service.list_servers()
    assert len(servers) == 1
    assert servers[0]["id"] == sid
    assert servers[0]["tools"]


def test_mcp_update_toggle_refresh_delete_failure_and_validation(tmp_path):
    script = _write_fake_server(tmp_path)
    manager, client = _setup(tmp_path)
    secret = "tok-secret-1234"
    with client:
        # Missing command: still created, status failed with a clear error.
        bad = client.post(
            "/api/mcp/servers",
            json={
                "name": "Broken",
                "runtime": "host",
                "command": str(tmp_path / "no-such-mcp-command.exe"),
                "env": {"TEST_TOKEN": secret},
                "timeout_s": 5,
            },
        )
        assert bad.status_code == 201, bad.text
        bad_body = bad.json()
        bad_id = bad_body["id"]
        assert bad_body["status"] == "failed"
        assert bad_body["last_error"]
        assert "no-such-mcp-command" in bad_body["last_error"] or "not found" in bad_body["last_error"]
        assert bad_body["tools"] == []
        assert bad_body["env_keys"] == ["TEST_TOKEN"]
        assert secret not in bad.text

        # Server that crashes while listing tools: failed, error redacted.
        crashed = client.post(
            "/api/mcp/servers",
            json={
                "name": "Crashy",
                "runtime": "host",
                "command": sys.executable,
                "args": [str(script)],
                "env": {"TEST_TOKEN": secret, "FAKE_MCP_BAD": "1"},
                "timeout_s": 5,
            },
        )
        assert crashed.status_code == 201, crashed.text
        crashed_body = crashed.json()
        assert crashed_body["status"] == "failed"
        assert crashed_body["last_error"]
        assert secret not in crashed_body["last_error"]

        # PUT re-probes: fix the command, keep env when env is omitted.
        fixed = client.put(
            f"/api/mcp/servers/{bad_id}",
            json={"command": sys.executable, "args": [str(script), "--dump", str(tmp_path / "d.json")]},
        )
        assert fixed.status_code == 200, fixed.text
        fixed_body = fixed.json()
        assert fixed_body["status"] == "ready", fixed_body
        assert {tool["name"] for tool in fixed_body["tools"]} >= {"echo", "fail"}
        assert fixed_body["env_keys"] == ["TEST_TOKEN"]
        assert manager.settings_store.get_secret(f"mcp:{bad_id}:TEST_TOKEN") == secret

        # timout_s validation on update and create.
        assert (
            client.put(f"/api/mcp/servers/{bad_id}", json={"timeout_s": 0}).status_code
            == 400
        )
        assert (
            client.put(f"/api/mcp/servers/{bad_id}", json={"timeout_s": 301}).status_code
            == 400
        )
        assert (
            client.put(f"/api/mcp/servers/{bad_id}", json={"name": " "}).status_code == 400
        )
        assert (
            client.put(f"/api/mcp/servers/{bad_id}", json={"command": " "}).status_code
            == 400
        )
        assert (
            client.post(
                "/api/mcp/servers",
                json={"name": "x", "runtime": "host", "command": "x", "timeout_s": 0},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/mcp/servers",
                json={"name": "x", "runtime": "host", "command": "x", "env": {"BAD-KEY": "v"}},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/mcp/servers",
                json={"name": "x", "runtime": "host", "command": "x", "args": [1, 2]},
            ).status_code
            == 422
        )

        # env={} clears stored values; env={"NEW_KEY": ...} replaces them.
        cleared = client.put(f"/api/mcp/servers/{bad_id}", json={"env": {}})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["env_keys"] == []
        assert manager.settings_store.get_secret(f"mcp:{bad_id}:TEST_TOKEN") == ""
        assert cleared.json()["status"] == "ready"

        replaced = client.put(
            f"/api/mcp/servers/{bad_id}",
            json={"env": {"NEW_KEY": "new-value"}, "timeout_s": 6, "name": "Renamed"},
        )
        assert replaced.status_code == 200, replaced.text
        assert replaced.json()["env_keys"] == ["NEW_KEY"]
        assert replaced.json()["timeout_s"] == 6
        assert replaced.json()["name"] == "Renamed"
        assert manager.settings_store.get_secret(f"mcp:{bad_id}:NEW_KEY") == "new-value"
        assert replaced.json()["status"] == "ready"

        # Refresh re-probes and keeps ready status.
        refreshed = client.post(f"/api/mcp/servers/{bad_id}/refresh")
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["status"] == "ready"
        assert refreshed.json()["tools"]

        # Toggle off: server stays listed, tools are no longer mapped.
        off = client.post(f"/api/mcp/servers/{bad_id}/toggle", json={"enabled": False})
        assert off.status_code == 200, off.text
        assert off.json()["enabled"] is False
        assert manager.mcp_service.enabled_tool_specs() == []
        assert manager.mcp_service.enabled_tool_names() == []
        assert (
            client.post(
                f"/api/mcp/servers/{bad_id}/toggle", json={"enabled": "no"}
            ).status_code
            == 422
        )
        on = client.post(f"/api/mcp/servers/{bad_id}/toggle", json={"enabled": True})
        assert on.json()["enabled"] is True
        names = manager.mcp_service.enabled_tool_names()
        assert _full_name(bad_id, "echo") in names
        assert _full_name(bad_id, "env.get") in names

        # Delete removes the server and its secrets.
        deleted = client.delete(f"/api/mcp/servers/{bad_id}")
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True}
        assert manager.settings_store.get_secret(f"mcp:{bad_id}:NEW_KEY") == ""
        assert all(item["id"] != bad_id for item in client.get("/api/mcp/servers").json()["servers"])
        assert client.delete(f"/api/mcp/servers/{bad_id}").status_code == 404
        assert client.post(f"/api/mcp/servers/{bad_id}/refresh").status_code == 404
        assert (
            client.post(
                f"/api/mcp/servers/{bad_id}/toggle", json={"enabled": True}
            ).status_code
            == 404
        )
        assert (
            client.put(f"/api/mcp/servers/{bad_id}", json={"name": "x"}).status_code
            == 404
        )

        stored_text = (tmp_path / "mcp_servers.json").read_text(encoding="utf-8")
        assert secret not in stored_text
        assert "new-value" not in stored_text


# --------------------------------------------------------------------------- ToolRegistry


def test_mcp_registry_call_args_redaction_truncation_errors_and_timeout(tmp_path):
    script = _write_fake_server(tmp_path)
    manager, client = _setup(tmp_path)
    secret = "tok-secret-1234"
    with client:
        created = _create_fake(client, script, tmp_path, timeout_s=2)
    sid = created["id"]
    registry = ToolRegistry(
        workspace_dir=tmp_path / "ws",
        mcp_service=manager.mcp_service,
    )
    echo = _full_name(sid, "echo")
    env_get = _full_name(sid, "env.get")
    env_value = _full_name(sid, "env_value")
    fail = _full_name(sid, "fail")
    rpc_error = _full_name(sid, "rpc_error")
    big = _full_name(sid, "big")
    structured = _full_name(sid, "structured")
    slow = _full_name(sid, "slow")

    available = registry.available_tools
    assert echo in available and env_get in available
    capabilities = registry.external_capabilities()
    assert len(capabilities) == 8
    cap = next(item for item in capabilities if item["name"] == echo)
    assert cap["kind"] == "mcp"
    assert cap["server"] == sid
    assert cap["description"] == "Echo text back"
    assert cap["args_schema"]["properties"]["text"]["type"] == "string"
    assert cap["timeout_s"] == 2
    assert isinstance(cap["capabilities"], list)

    # Direct args.
    result = registry.call(echo, {"text": "hello"})
    assert result.ok is True and result.tool == echo
    assert result.output["text"] == "echo:hello"
    assert result.output["truncated"] is False
    assert isinstance(result.output["content"], list)

    # {"arguments": {...}} wrapper is accepted.
    wrapped = registry.call(echo, {"arguments": {"text": "wrapped"}})
    assert wrapped.ok is True
    assert wrapped.output["text"] == "echo:wrapped"

    # Env was passed to the child process (derived output, no plaintext secret).
    env_summary = registry.call(env_get, {"key": "TEST_TOKEN"})
    assert env_summary.ok is True
    assert f"len={len(secret)}" in env_summary.output["text"]
    assert secret.upper() in env_summary.output["text"]
    assert secret not in json.dumps(env_summary.output, ensure_ascii=False)

    # Secret output is redacted.
    raw = registry.call(env_value, {"key": "TEST_TOKEN"})
    assert raw.ok is True
    assert raw.output["text"] == "[REDACTED]"
    assert secret not in json.dumps(raw.output, ensure_ascii=False)

    # isError result → ok=False with error text.
    failed = registry.call(fail, {})
    assert failed.ok is False
    assert "boom failure text" in (failed.error or "")
    assert failed.output["text"] == "boom failure text"

    # JSON-RPC error → ok=False.
    rpc_failed = registry.call(rpc_error, {})
    assert rpc_failed.ok is False
    assert "tool exploded" in (rpc_failed.error or "")

    # Big output is truncated.
    large = registry.call(big, {})
    assert large.ok is True
    assert large.output["truncated"] is True
    assert len(large.output["text"]) <= 8000

    # structuredContent is preserved.
    structured_result = registry.call(structured, {})
    assert structured_result.ok is True
    assert structured_result.output["structured"] == {"alpha": 1, "items": [1, 2, 3]}

    # Timeout kills the child process well before the tool's 8s sleep.
    started = time.monotonic()
    timed_out = registry.call(slow, {})
    elapsed = time.monotonic() - started
    assert timed_out.ok is False
    assert "timeout" in (timed_out.error or "").lower()
    assert elapsed < 6.0

    # Unknown tool name.
    unknown = registry.call(_full_name(sid, "nope"), {})
    assert unknown.ok is False
    assert "not" in (unknown.error or "").lower()
    bad_args = manager.mcp_service.call(echo, ["not", "a", "dict"])  # type: ignore[arg-type]
    assert bad_args.ok is False
    assert "dictionary" in (bad_args.error or "")

    # Whitelist is a hard bound for calls, available_tools and capabilities.
    limited = ToolRegistry(
        workspace_dir=tmp_path / "ws",
        mcp_service=manager.mcp_service,
        allowed_tools=["run_shell", echo],
    )
    assert limited.available_tools == ["run_shell", echo]
    assert [item["name"] for item in limited.external_capabilities()] == [echo]
    denied = limited.call(env_get, {})
    assert denied.ok is False
    assert "not allowed" in (denied.error or "")
    assert limited.call(echo, {"text": "ok"}).ok is True

    # Disabled server → tools disappear from mapping and calls fail.
    manager.mcp_service.set_enabled(sid, False)
    disabled = registry.call(echo, {"text": "x"})
    assert disabled.ok is False
    disabled_spec = manager.mcp_service.resolve(echo)
    assert disabled_spec is not None
    assert disabled_spec["enabled"] is False
    assert echo not in registry.available_tools
    assert registry.external_capabilities() == []


# --------------------------------------------------------------------------- sessions / planner / approval


def test_mcp_session_allowlist_planner_approval_and_api_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api._attacker_health", lambda: (True, "test attacker")
    )
    script = _write_fake_server(tmp_path)
    captured = []
    role_state = {"planner": 0, "executor": 0}
    plans = []
    actions = []

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        user = kwargs["messages"][-1]["content"]
        if "Mini Cochise Planner" in system:
            captured.append(("planner", user))
            index = role_state["planner"]
            role_state["planner"] += 1
            return _resp(json.dumps(plans[min(index, len(plans) - 1)]))
        if "Mini Cochise Executor" in system:
            captured.append(("executor", user))
            index = role_state["executor"]
            role_state["executor"] += 1
            return _resp(json.dumps(actions[min(index, len(actions) - 1)]))
        raise RuntimeError("skip compressor")

    manager, client = _setup(tmp_path, completion=completion)
    with client:
        created = _create_fake(client, script, tmp_path, timeout_s=10)
        sid = created["id"]
        echo = _full_name(sid, "echo")
        env_get = _full_name(sid, "env.get")

        tools_payload = client.get("/api/tools").json()
        assert tools_payload["unsupported"] == []
        assert set(tools_payload["groups"]) >= {"builtin", "plugins", "mcp"}
        assert [server["id"] for server in tools_payload["groups"]["mcp"]] == [sid]
        assert echo in tools_payload["agent_tools"]
        assert env_get in tools_payload["agent_tools"]
        assert set(tools_payload["agent_tools"]) >= {
            "run_shell",
            "read_file",
            "http_request",
            "submit_proof",
        }
        assert len(tools_payload["agent_tools"]) == len(set(tools_payload["agent_tools"]))

        # Session A (full): explicitly allowed MCP tool works end to end.
        plans[:] = [
            {
                "goal": "call mcp echo",
                "hypothesis": "mcp tool echoes",
                "allowed_tools": [echo],
                "max_executor_steps": 2,
                "success_criteria": "echo observed",
            },
            {
                "goal": "summarize",
                "hypothesis": "done",
                "allowed_tools": ["finish_task"],
                "max_executor_steps": 1,
                "success_criteria": "summary",
            },
        ]
        actions[:] = [
            {"tool": echo, "args": {"text": "from-executor"}},
            {"tool": "finish_task", "args": {"summary": "MCP 调用完成。"}},
        ]
        role_state.update({"planner": 0, "executor": 0})
        captured.clear()
        session_a = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "使用 MCP echo 工具。",
                "allowed_tools": ["read_file", echo],
                "recon": False,
                "max_steps": 4,
            },
        )
        assert session_a.status_code == 201, session_a.text
        state_a = manager.get(session_a.json()["id"])
        assert state_a.task_manifest is not None
        assert echo in state_a.task_manifest.allowed_tools
        final_a = _wait_terminal(client, session_a.json()["id"])
        assert final_a["status"] == "completed", final_a
        events_a = final_a["events"]
        names_a = [event["event"] for event in events_a]
        assert "approval_required" not in names_a
        assert any(
            event["event"] == "tool_call" and event.get("tool") == echo
            for event in events_a
        )
        assert any(
            event["event"] == "tool_result"
            and event.get("tool") == echo
            and "echo:from-executor" in str(event.get("result_summary") or "")
            for event in events_a
        )
        planner_prompts = [text for role, text in captured if role == "planner"]
        executor_prompts = [text for role, text in captured if role == "executor"]
        assert echo in planner_prompts[0]
        assert '"kind": "mcp"' in executor_prompts[0]
        assert echo in executor_prompts[0]
        assert env_get not in planner_prompts[0]

        # Session B: Planner cannot select an MCP tool outside the manifest.
        plans[:] = [
            {
                "goal": "try mcp",
                "hypothesis": "should be rejected",
                "allowed_tools": [echo],
                "max_executor_steps": 1,
                "success_criteria": "observed",
            }
        ]
        actions[:] = [
            {"tool": echo, "args": {"text": "should-not-run"}},
            {"tool": "finish_task", "args": {"summary": "nope"}},
        ]
        role_state.update({"planner": 0, "executor": 0})
        captured.clear()
        session_b = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "只允许 read_file。",
                "allowed_tools": ["read_file"],
                "recon": False,
                "max_steps": 3,
            },
        )
        assert session_b.status_code == 201, session_b.text
        final_b = _wait_terminal(client, session_b.json()["id"])
        assert final_b["status"] == "failed"
        assert final_b["stop_reason"] == "format_error"
        planner_b = [text for role, text in captured if role == "planner"]
        assert echo not in planner_b[0]
        assert not any(
            event["event"] == "tool_result" and event.get("tool") == echo
            for event in final_b["events"]
        )

        # Unknown / disabled MCP tools cannot be granted by allowed_tools.
        unknown_req = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "x",
                "allowed_tools": ["mcp__mcp-deadbeef__echo"],
                "recon": False,
            },
        )
        assert unknown_req.status_code == 400, unknown_req.text
        client.post(f"/api/mcp/servers/{sid}/toggle", json={"enabled": False})
        disabled_req = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "full",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "x",
                "allowed_tools": [echo],
                "recon": False,
            },
        )
        assert disabled_req.status_code == 400, disabled_req.text
        # A mixed request silently drops the unknown/disabled MCP tool, like plugins.
        from mini_cochise.api import CreateSessionRequest, _custom_task_from_request

        mixed = _custom_task_from_request(
            CreateSessionRequest(
                mode="live",
                target_url="http://127.0.0.1:18080/",
                instructions="x",
                allowed_tools=["read_file", echo],
            ),
            manager.external_tool_service,
            mcp_service=manager.mcp_service,
        )
        assert mixed.allowed_tools == [
            "read_file",
            "search_github_plugins",
            "request_plugin_install",
            "pivot_open",
            "pivot_close",
            "pivot_status",
        ]
        disabled_tools = client.get("/api/tools").json()
        assert disabled_tools["agent_tools"] == [
            "run_shell",
            "read_file",
            "http_request",
            "submit_proof",
        ]
        assert disabled_tools["groups"]["mcp"][0]["enabled"] is False
        client.post(f"/api/mcp/servers/{sid}/toggle", json={"enabled": True})

        # Session C (sandbox): force approval for echo explicitly. Echo is a
        # read-risk/inherit tool by default, which sandbox auto-allows; setting
        # approval=always keeps the sandbox approval path covered here.
        policy = client.put(
            f"/api/mcp/servers/{sid}/tools/echo",
            json={"approval": "always"},
        )
        assert policy.status_code == 200, policy.text
        echo_policy = next(
            tool for tool in policy.json()["tools"] if tool["name"] == "echo"
        )
        assert echo_policy["approval"] == "always"
        assert echo_policy["risk"] == "read"
        plans[:] = [
            {
                "goal": "call mcp echo",
                "hypothesis": "mcp tool echoes",
                "allowed_tools": [echo],
                "max_executor_steps": 2,
                "success_criteria": "echo observed",
            },
            {
                "goal": "summarize",
                "hypothesis": "done",
                "allowed_tools": ["finish_task"],
                "max_executor_steps": 1,
                "success_criteria": "summary",
            },
        ]
        actions[:] = [
            {"tool": echo, "args": {"text": "sandbox-call"}},
            {"tool": "finish_task", "args": {"summary": "审批后完成。"}},
        ]
        role_state.update({"planner": 0, "executor": 0})
        session_c = client.post(
            "/api/sessions",
            json={
                "mode": "live",
                "permission_mode": "sandbox",
                "target_url": "http://127.0.0.1:18080/",
                "instructions": "使用 MCP echo 工具。",
                "allowed_tools": ["read_file", echo],
                "recon": False,
                "max_steps": 4,
            },
        )
        assert session_c.status_code == 201, session_c.text
        session_c_id = session_c.json()["id"]
        deadline = time.monotonic() + 8.0
        pending = None
        while time.monotonic() < deadline:
            approvals = client.get(
                f"/api/sessions/{session_c_id}/approvals"
            ).json()["approvals"]
            pending = [item for item in approvals if item["status"] == "pending"]
            if pending:
                break
            time.sleep(0.05)
        assert pending, "sandbox should require approval for MCP tool calls"
        assert pending[0]["tool"] == echo
        assert not any(
            event.event == "tool_result" and event.tool == echo
            for event in manager.get(session_c_id).events
        )
        allowed = client.post(
            f"/api/sessions/{session_c_id}/approvals/{pending[0]['id']}",
            json={"decision": "allow", "reason": "ok"},
        )
        assert allowed.status_code == 200, allowed.text
        final_c = _wait_terminal(client, session_c_id)
        assert final_c["status"] == "completed", final_c
        assert any(
            event["event"] == "approval_required"
            and event.get("tool") == echo
            for event in final_c["events"]
        )
        assert any(
            event["event"] == "tool_result"
            and event.get("tool") == echo
            and "echo:sandbox-call" in str(event.get("result_summary") or "")
            for event in final_c["events"]
        )

    # Direct confirmation matrix: sandbox forces MCP approvals, full skips, qa denies.
    from mini_cochise.sessions import SessionState

    manager.approval_timeout_s = 0.05

    def make_state(permission_mode):
        return SessionState(
            id=f"s-{permission_mode}",
            task_id="P01",
            task_title="t",
            mode="live",
            log_file=tmp_path / f"{permission_mode}.jsonl",
            permission_mode=permission_mode,
            roe={
                "require_confirmation": False,
                "confirm_tools": ["run_shell"],
                "notes": "",
            },
        )

    sandbox_cb = manager._make_confirmation_callback(make_state("sandbox"))
    assert sandbox_cb(echo, {"text": "x"}, "x") == (False, "timeout")
    full_cb = manager._make_confirmation_callback(make_state("full"))
    assert full_cb(echo, {"text": "x"}, "x") == (True, "")
    qa_cb = manager._make_confirmation_callback(make_state("qa"))
    assert qa_cb(echo, {"text": "x"}, "x")[0] is False
