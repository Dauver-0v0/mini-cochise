"""0.6.3 MCP core: pool, recovery, policy, schema, audit, import, HTTP probe."""

from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from mini_cochise.mcp_service import (
    MCPManager,
    McpContext,
    McpValidationError,
    PROTOCOL_VERSION,
    mcp_tool_full_name,
)

TEST_SECRET = "tok-core-secret-1234"
HEADER_SECRET = "hdr-core-secret-9876"

FAKE_SERVER = r'''
import json
import os
import sys
import time

PIDFILE = None
args = sys.argv[1:]
if "--pidfile" in args:
    PIDFILE = args[args.index("--pidfile") + 1]

if PIDFILE:
    try:
        with open(PIDFILE, "a", encoding="utf-8") as fh:
            fh.write(str(os.getpid()) + "\n")
    except OSError:
        pass

sys.stderr.write("fake-mcp-stderr-line\n")
tok = os.environ.get("TEST_TOKEN", "")
if tok:
    sys.stderr.write("boot-token:" + tok + "\n")
sys.stderr.flush()

if os.environ.get("FAKE_MCP_BOOT_FAIL") == "1":
    sys.exit(9)


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


TOOLS = [
    {"name": "echo", "description": "Echo text back", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "read_data", "description": "Read some data", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_items", "description": "List items", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "do_work", "description": "Perform a task", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "write_file", "description": "Write a file", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "exec_shell", "description": "Execute a shell command", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "schema_tool", "description": "Needs an integer count", "inputSchema": {"type": "object", "properties": {"count": {"type": "integer"}, "text": {"type": "string"}}, "required": ["count"]}},
    {"name": "bad_schema", "description": "Broken schema on server side", "inputSchema": {"type": "no-such-type"}},
    {"name": "big_secret", "description": "Large output containing a secret", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "err_secret", "description": "Error containing a secret", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "slow", "description": "Sleeps for a while", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "die", "description": "Exit the process", "inputSchema": {"type": "object", "properties": {}}},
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
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-mcp", "version": "1.0"}}})
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        call_args = params.get("arguments") or {}
        secret = os.environ.get("TEST_TOKEN", "")
        if name == "echo":
            text = str(call_args.get("text", ""))
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "echo:" + text}], "isError": False}})
        elif name == "read_data":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "read-ok"}]}})
        elif name == "list_items":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "items-ok"}]}})
        elif name == "do_work":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "work-done"}]}})
        elif name == "write_file":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "written"}]}})
        elif name == "exec_shell":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "executed"}]}})
        elif name == "schema_tool":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "schema:%s:%s" % (call_args.get("count"), call_args.get("text", ""))}]}})
        elif name == "bad_schema":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "bad_schema-ok"}]}})
        elif name == "big_secret":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "prefix:" + secret + ":" + ("B" * 20000)}]}})
        elif name == "err_secret":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "failed with " + secret}], "isError": True}})
        elif name == "slow":
            time.sleep(3)
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "slow done"}]}})
        elif name == "die":
            os._exit(7)
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool " + str(name)}})
'''


@pytest.fixture
def make_manager(tmp_path):
    managers: list[MCPManager] = []

    def _make(subdir: str = "data") -> MCPManager:
        manager = MCPManager(tmp_path / subdir)
        manager.restart_backoff_s = 0.01
        managers.append(manager)
        return manager

    yield _make
    for manager in managers:
        try:
            manager.close_all()
        except Exception:
            pass


def _write_script(tmp_path) -> Path:
    script = tmp_path / "fake_mcp_core_server.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    return script


def _create_fake(mgr: MCPManager, script: Path, pidfile: Path, **overrides):
    payload = {
        "name": "Fake MCP",
        "runtime": "host",
        "command": sys.executable,
        "args": [str(script), "--pidfile", str(pidfile)],
        "env": {"TEST_TOKEN": TEST_SECRET},
        "timeout_s": 5,
    }
    payload.update(overrides)
    return mgr.create_server(**payload)


def _full(server_id: str, tool: str) -> str:
    return mcp_tool_full_name(server_id, tool)


def _tool(view, name):
    return next(tool for tool in view["tools"] if tool["name"] == name)


def _pid_lines(pidfile: Path) -> list[str]:
    if not pidfile.exists():
        return []
    return [line for line in pidfile.read_text(encoding="utf-8").splitlines() if line.strip()]


# --------------------------------------------------------------------------- pool / recovery / cancel


def test_persistent_connection_recovery_concurrency_timeout_cancel(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    pidfile = tmp_path / "pid.txt"
    created = _create_fake(mgr, script, pidfile)
    sid = created["id"]
    echo = _full(sid, "echo")
    die = _full(sid, "die")
    slow = _full(sid, "slow")

    assert created["status"] == "ready"
    assert created["protocol_version"] == PROTOCOL_VERSION
    assert created["server_info"] == {"name": "fake-mcp", "version": "1.0"}
    assert created["connection"] == {
        "state": "stopped",
        "restarts": 0,
        "last_error": "",
        "latency_ms": None,
        "active_connections": 0,
    }
    baseline = len(_pid_lines(pidfile))
    assert baseline >= 1  # the one-shot probe spawned a process

    ctx = McpContext(session_id="sess-1")
    first = mgr.call(echo, {"text": "one"}, context=ctx)
    assert first.ok is True, first.error
    assert first.output["text"] == "echo:one"
    assert len(_pid_lines(pidfile)) == baseline + 1
    pid_one = _pid_lines(pidfile)[-1]

    view = mgr.get_server(sid)
    conn = view["connection"]
    assert conn["state"] == "ready"
    assert conn["active_connections"] == 1
    assert conn["restarts"] == 0
    assert conn["latency_ms"] is not None and conn["latency_ms"] >= 0

    # Second call reuses the same child process (no new pid line).
    second = mgr.call(echo, {"text": "two"}, context=ctx)
    assert second.ok is True and second.output["text"] == "echo:two"
    assert len(_pid_lines(pidfile)) == baseline + 1
    assert _pid_lines(pidfile)[-1] == pid_one

    # Crash: the process exits mid-call; the next call rebuilds transparently.
    crashed = mgr.call(die, {}, context=ctx)
    assert crashed.ok is False
    assert TEST_SECRET not in json.dumps(crashed.model_dump(), ensure_ascii=False, default=str)
    recovered = mgr.call(echo, {"text": "recovered"}, context=ctx)
    assert recovered.ok is True, recovered.error
    assert recovered.output["text"] == "echo:recovered"
    assert len(_pid_lines(pidfile)) == baseline + 2
    pid_two = _pid_lines(pidfile)[-1]
    assert pid_two != pid_one
    view = mgr.get_server(sid)
    assert view["connection"]["state"] == "ready"
    assert view["connection"]["restarts"] == 0

    # Concurrent calls in another session share one persistent connection.
    ctx2 = McpContext(session_id="sess-2")
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(mgr.call, echo, {"text": str(index)}, context=ctx2)
            for index in range(6)
        ]
        results = [future.result(timeout=20) for future in futures]
    assert all(result.ok for result in results), [r.error for r in results if not r.ok]
    assert {result.output["text"] for result in results} == {
        f"echo:{index}" for index in range(6)
    }
    assert len(_pid_lines(pidfile)) == baseline + 3  # only one new process for sess-2

    # Cancellation via stop_event aborts a slow call and drops the connection.
    event = threading.Event()
    holder: dict[str, object] = {}

    def _slow_call():
        holder["result"] = mgr.call(slow, {}, stop_event=event, context=ctx)

    started = time.monotonic()
    thread = threading.Thread(target=_slow_call, daemon=True)
    thread.start()
    time.sleep(0.2)
    event.set()
    thread.join(timeout=6)
    cancelled = holder.get("result")
    elapsed = time.monotonic() - started
    assert cancelled is not None and cancelled.ok is False
    assert elapsed < 3.0
    assert any(
        word in (cancelled.error or "").lower()
        for word in ("stopped", "cancel", "timeout")
    )
    after_cancel = mgr.call(echo, {"text": "fresh"}, context=ctx)
    assert after_cancel.ok is True, after_cancel.error
    assert after_cancel.output["text"] == "echo:fresh"
    assert len(_pid_lines(pidfile)) == baseline + 4  # rebuilt after cancel

    # A pre-cancelled call returns immediately without touching the server.
    pre = threading.Event()
    pre.set()
    lines_before = len(_pid_lines(pidfile))
    pre_result = mgr.call(echo, {"text": "never"}, stop_event=pre, context=ctx)
    assert pre_result.ok is False
    assert "cancel" in (pre_result.error or "").lower()
    assert len(_pid_lines(pidfile)) == lines_before

    # Timeout: shrink timeout_s, slow tool sleeps 3s, call fails around 1s.
    mgr.update_server(sid, timeout_s=1, probe=False)
    started = time.monotonic()
    timed_out = mgr.call(slow, {}, context=ctx)
    elapsed = time.monotonic() - started
    assert timed_out.ok is False
    assert "timeout" in (timed_out.error or "").lower()
    assert elapsed < 2.8
    after_timeout = mgr.call(echo, {"text": "after-timeout"}, context=ctx)
    assert after_timeout.ok is True, after_timeout.error
    assert after_timeout.output["text"] == "echo:after-timeout"


def test_restart_limit_and_recovery_after_start_failures(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    pidfile = tmp_path / "pid.txt"
    created = _create_fake(mgr, script, pidfile)
    sid = created["id"]
    echo = _full(sid, "echo")

    # Break the server so every new start fails, keeping the stored tool list.
    broken = mgr.update_server(
        sid,
        env={"TEST_TOKEN": TEST_SECRET, "FAKE_MCP_BOOT_FAIL": "1"},
        probe=False,
    )
    assert broken["status"] == "ready"
    assert {tool["name"] for tool in broken["tools"]} >= {"echo", "die"}
    mgr.restart_backoff_s = 0.01

    started = time.monotonic()
    result = mgr.call(echo, {"text": "x"}, context=McpContext(session_id="rf"))
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert "restart limit" in (result.error or "")
    assert elapsed < 4.0

    view = mgr.get_server(sid)
    conn = view["connection"]
    assert conn["state"] == "error"
    assert conn["restarts"] == 3
    assert "restart limit" in conn["last_error"]
    assert conn["active_connections"] == 0

    # Restore the config: the same connection entry is retried and recovers.
    mgr.update_server(sid, env={"TEST_TOKEN": TEST_SECRET}, probe=False)
    recovered = mgr.call(echo, {"text": "back"}, context=McpContext(session_id="rf"))
    assert recovered.ok is True, recovered.error
    assert recovered.output["text"] == "echo:back"
    view = mgr.get_server(sid)
    assert view["connection"]["state"] == "ready"
    assert view["connection"]["restarts"] == 0


def test_idle_reap_connection_limits_logs_and_close(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    pidfile = tmp_path / "pid.txt"
    created = _create_fake(mgr, script, pidfile)
    sid = created["id"]
    echo = _full(sid, "echo")

    # No live connection yet → empty logs, stopped summary.
    empty_logs = mgr.get_logs(sid)
    assert empty_logs["server_id"] == sid
    assert empty_logs["connection"]["state"] == "stopped"
    assert empty_logs["stderr"] == ""
    assert empty_logs["logs"] == []
    with pytest.raises(KeyError):
        mgr.get_logs("mcp-deadbeef")

    baseline = len(_pid_lines(pidfile))
    ctx = McpContext(session_id="log-session")
    result = mgr.call(echo, {"text": "hi"}, context=ctx)
    assert result.ok is True, result.error
    logs = mgr.get_logs(sid, limit=50)
    assert set(logs) == {"server_id", "connection", "stderr", "logs"}
    assert logs["connection"]["state"] == "ready"
    assert "fake-mcp-stderr-line" in logs["stderr"]
    assert any("fake-mcp-stderr-line" in line for line in logs["logs"])
    assert TEST_SECRET not in logs["stderr"]
    assert TEST_SECRET not in json.dumps(logs, ensure_ascii=False)
    limited = mgr.get_logs(sid, limit=1)
    assert len(limited["stderr"].splitlines()) <= 1

    # Idle reaping: an expired idle connection is closed on the next inspection.
    mgr.idle_timeout_s = 0.05
    time.sleep(0.15)
    reaped = mgr.get_server(sid)
    assert reaped["connection"]["state"] == "stopped"
    assert reaped["connection"]["active_connections"] == 0
    mgr.idle_timeout_s = 600.0
    again = mgr.call(echo, {"text": "again"}, context=ctx)
    assert again.ok is True, again.error
    assert len(_pid_lines(pidfile)) == baseline + 2

    # Capacity: a second session evicts the oldest idle connection.
    mgr.max_connections_per_server = 1
    other = mgr.call(echo, {"text": "other"}, context=McpContext(session_id="sess-b"))
    assert other.ok is True, other.error
    view = mgr.get_server(sid)
    assert view["connection"]["active_connections"] == 1
    assert view["connection"]["state"] == "ready"

    # close_session and close_all tear pooled connections down.
    mgr.close_session("sess-b")
    assert mgr.get_server(sid)["connection"]["state"] == "stopped"
    mgr.call(echo, {"text": "x"}, context=McpContext(session_id="sess-c"))
    assert mgr.get_server(sid)["connection"]["active_connections"] == 1
    mgr.close_all()
    final = mgr.get_server(sid)
    assert final["connection"]["state"] == "stopped"
    assert final["connection"]["active_connections"] == 0


def test_legacy_mcp_servers_json_loads_with_defaults(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    legacy = {
        "servers": [
            {
                "id": "mcp-12345678",
                "name": "Legacy",
                "command": sys.executable,
                "args": [],
                "env_keys": [],
                "enabled": True,
                "timeout_s": 30,
                "status": "ready",
                "last_error": "",
                "tools": [
                    {
                        "name": "echo",
                        "description": "Echo text back",
                        "input_schema": {"type": "object", "properties": {}},
                    },
                    {
                        "name": "write_file",
                        "description": "Write a file",
                        "input_schema": {},
                    },
                ],
                "created_at": "2025-01-01T00:00:00+00:00",
                "updated_at": "2025-01-01T00:00:00+00:00",
            }
        ]
    }
    (data_dir / "mcp_servers.json").write_text(
        json.dumps(legacy), encoding="utf-8"
    )
    mgr = MCPManager(data_dir)
    try:
        views = mgr.list_servers()
        assert len(views) == 1
        view = views[0]
        assert view["transport"] == "stdio"
        assert view["runtime"] == "container"
        assert view["url"] == ""
        assert view["header_keys"] == []
        assert view["image"] == ""
        assert view["protocol_version"] == ""
        assert view["server_info"] == {}
        assert view["connection"]["state"] == "stopped"
        tools = {tool["name"]: tool for tool in view["tools"]}
        assert tools["echo"]["enabled"] is True
        assert tools["echo"]["risk"] == "read"
        assert tools["echo"]["approval"] == "inherit"
        assert tools["echo"]["full_name"] == "mcp__mcp-12345678__echo"
        assert tools["write_file"]["enabled"] is False
        assert tools["write_file"]["risk"] == "exploit"
        assert tools["write_file"]["approval"] == "inherit"
        assert tools["write_file"]["input_schema"] == {"type": "object"}

        # Legacy servers default to container runtime: no implicit host fallback.
        refused = mgr.call(
            "mcp__mcp-12345678__echo",
            {"text": "x"},
            context=McpContext(session_id="legacy-session"),
        )
        assert refused.ok is False
        assert "container" in (refused.error or "").lower()
    finally:
        mgr.close_all()


# --------------------------------------------------------------------------- schema / output / audit


def test_schema_validation_truncated_artifact_and_audit_redaction(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    pidfile = tmp_path / "pid.txt"
    created = _create_fake(mgr, script, pidfile)
    sid = created["id"]
    spec = mgr.resolve(_full(sid, "schema_tool"))
    assert spec is not None
    schema_tool = spec["full_name"]
    bad_schema = _full(sid, "bad_schema")
    big = _full(sid, "big_secret")
    err_tool = _full(sid, "err_secret")
    echo = _full(sid, "echo")
    ctx = McpContext(session_id="sess-art", artifact_dir=tmp_path / "session" / "mcp")

    # Schema failures never reach the server.
    missing = mgr.call(schema_tool, {}, context=ctx)
    assert missing.ok is False
    assert (missing.error or "").startswith(f"invalid arguments for {schema_tool}:")
    wrong_type = mgr.call(schema_tool, {"count": "not-an-integer"}, context=ctx)
    assert wrong_type.ok is False
    assert (wrong_type.error or "").startswith(f"invalid arguments for {schema_tool}:")
    good = mgr.call(schema_tool, {"count": 2, "text": "ok"}, context=ctx)
    assert good.ok is True, good.error
    assert good.output["text"] == "schema:2:ok"
    wrapped = mgr.call(schema_tool, {"arguments": {"count": 3}}, context=ctx)
    assert wrapped.ok is True
    assert wrapped.output["text"] == "schema:3:"
    # Invalid server-side schema is skipped instead of crashing.
    skipped = mgr.call(bad_schema, {}, context=ctx)
    assert skipped.ok is True, skipped.error
    assert skipped.output["text"] == "bad_schema-ok"
    non_dict = mgr.call(echo, ["not", "a", "dict"], context=ctx)  # type: ignore[arg-type]
    assert non_dict.ok is False
    assert "dictionary" in (non_dict.error or "")

    # Big output is truncated, fully redacted, and persisted as an artifact.
    large = mgr.call(big, {}, context=ctx)
    assert large.ok is True, large.error
    output = large.output
    assert output["truncated"] is True
    assert len(output["text"]) <= 8000
    assert TEST_SECRET not in output["text"]
    artifact = Path(output["artifact"])
    assert artifact.is_file()
    artifact_text = artifact.read_text(encoding="utf-8")
    assert TEST_SECRET not in artifact_text
    assert "[REDACTED]" in artifact_text
    assert len(artifact_text) == 20000 + len("prefix:") + len("[REDACTED]") + 1
    assert output["total_bytes"] == len(artifact_text.encode("utf-8"))

    # Argument summaries and error messages in the audit log are redacted.
    arg_call = mgr.call(
        echo,
        {"text": TEST_SECRET, "password": "hunter2-arg-pass"},
        context=ctx,
    )
    assert arg_call.ok is True
    assert TEST_SECRET not in json.dumps(arg_call.output, ensure_ascii=False)
    failed = mgr.call(err_tool, {}, context=ctx)
    assert failed.ok is False
    assert TEST_SECRET not in (failed.error or "")
    assert "[REDACTED]" in (failed.error or "")

    audit_path = ctx.artifact_dir / "audit.jsonl"
    assert audit_path.is_file()
    raw_audit = audit_path.read_text(encoding="utf-8")
    assert TEST_SECRET not in raw_audit
    assert "hunter2-arg-pass" not in raw_audit
    records = [json.loads(line) for line in raw_audit.splitlines() if line.strip()]
    expected_keys = {
        "ts",
        "session_id",
        "server_id",
        "server_name",
        "tool",
        "full_name",
        "risk",
        "approval",
        "transport",
        "args_summary",
        "ok",
        "error",
        "duration_ms",
        "output_chars",
        "artifact",
        "ctx_container",
    }
    for record in records:
        assert set(record) == expected_keys
        assert record["session_id"] == "sess-art"
        assert len(record["args_summary"]) <= 1000
        assert len(record["error"]) <= 500
    big_record = next(
        record for record in records if record["tool"] == "big_secret"
    )
    assert big_record["server_id"] == sid
    assert big_record["server_name"] == "Fake MCP"
    assert big_record["full_name"] == big
    assert big_record["transport"] == "stdio"
    assert big_record["risk"] == "active"
    assert big_record["approval"] == "inherit"
    assert big_record["ok"] is True
    assert big_record["error"] == ""
    assert big_record["artifact"] == str(artifact)
    assert big_record["output_chars"] == len(output["text"])
    assert isinstance(big_record["duration_ms"], int)
    assert big_record["ctx_container"] == ""
    failed_record = next(
        record for record in records if record["tool"] == "err_secret"
    )
    assert failed_record["ok"] is False
    assert "[REDACTED]" in failed_record["error"]
    assert failed_record["error"] == (failed.error or "")[:500]
    schema_record = next(
        record for record in records if record["tool"] == "schema_tool" and not record["ok"]
    )
    assert schema_record["error"].startswith(f"invalid arguments for {schema_tool}:")

    # Default locations: data_dir/mcp_audit.jsonl and data_dir/mcp_artifacts/<sid>/.
    default_large = mgr.call(big, {}, context=McpContext(session_id="sess-default"))
    assert default_large.ok is True
    default_artifact = Path(default_large.output["artifact"])
    assert default_artifact.is_file()
    assert default_artifact.parent == (mgr.data_dir / "mcp_artifacts" / sid).resolve()
    default_audit = mgr.data_dir / "mcp_audit.jsonl"
    assert default_audit.is_file()
    default_records = [
        json.loads(line)
        for line in default_audit.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert default_records[-1]["session_id"] == "sess-default"
    assert default_records[-1]["artifact"] == str(default_artifact)
    assert TEST_SECRET not in default_audit.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- policy / approval matrix


def test_tool_policy_defaults_update_refresh_and_persistence(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    created = _create_fake(mgr, script, tmp_path / "pid.txt")
    sid = created["id"]
    tools = {tool["name"]: tool for tool in created["tools"]}

    # Default policy heuristics.
    assert tools["echo"]["risk"] == "read"
    assert tools["read_data"]["risk"] == "read"
    assert tools["list_items"]["risk"] == "read"
    assert tools["do_work"]["risk"] == "active"
    assert tools["schema_tool"]["risk"] == "active"
    for name in ("echo", "read_data", "do_work", "schema_tool", "slow"):
        assert tools[name]["enabled"] is True
        assert tools[name]["approval"] == "inherit"
    for name in ("write_file", "exec_shell"):
        assert tools[name]["enabled"] is False
        assert tools[name]["risk"] == "exploit"
        assert tools[name]["approval"] == "inherit"
    assert tools["echo"]["full_name"] == _full(sid, "echo")

    specs = mgr.enabled_tool_specs()
    names = {spec["full_name"] for spec in specs}
    assert _full(sid, "echo") in names
    assert _full(sid, "do_work") in names
    assert _full(sid, "write_file") not in names
    assert _full(sid, "exec_shell") not in names
    expected_spec_keys = {
        "name",
        "kind",
        "server_id",
        "server",
        "server_name",
        "tool",
        "tool_name",
        "description",
        "input_schema",
        "timeout_s",
        "risk",
        "approval",
        "transport",
        "full_name",
        "enabled",
    }
    for spec in specs:
        assert set(spec) == expected_spec_keys
        assert spec["kind"] == "mcp"
        assert spec["server_id"] == sid
        assert spec["enabled"] is True
    assert set(mgr.enabled_tool_names()) == names

    # resolve returns disabled tools too, flagged enabled=False.
    disabled_spec = mgr.resolve(_full(sid, "write_file"))
    assert disabled_spec is not None
    assert disabled_spec["enabled"] is False
    assert disabled_spec["risk"] == "exploit"
    assert mgr.resolve("mcp__mcp-deadbeef__echo") is None
    assert mgr.resolve("") is None

    # update_tool_policy validation and persistence.
    updated = mgr.update_tool_policy(
        sid, "echo", enabled=False, risk="active", approval="always"
    )
    echo_tool = _tool(updated, "echo")
    assert echo_tool["enabled"] is False
    assert echo_tool["risk"] == "active"
    assert echo_tool["approval"] == "always"
    assert _full(sid, "echo") not in set(mgr.enabled_tool_names())
    resolved = mgr.resolve(_full(sid, "echo"))
    assert resolved is not None and resolved["enabled"] is False
    assert resolved["risk"] == "active" and resolved["approval"] == "always"

    with pytest.raises(KeyError):
        mgr.update_tool_policy("mcp-deadbeef", "echo", enabled=True)
    with pytest.raises(KeyError):
        mgr.update_tool_policy(sid, "no_such_tool", enabled=True)
    with pytest.raises(McpValidationError):
        mgr.update_tool_policy(sid, "echo", risk="danger")
    with pytest.raises(McpValidationError):
        mgr.update_tool_policy(sid, "echo", approval="sometimes")
    with pytest.raises(McpValidationError):
        mgr.update_tool_policy(sid, "echo", enabled="yes")

    # Calling a disabled tool fails before touching any connection.
    disabled_call = mgr.call(_full(sid, "echo"), {"text": "x"})
    assert disabled_call.ok is False
    assert "disabled" in (disabled_call.error or "")

    # refresh_server re-lists tools and keeps the stored policy by tool name.
    refreshed = mgr.refresh_server(sid)
    echo_tool = _tool(refreshed, "echo")
    assert echo_tool["enabled"] is False
    assert echo_tool["risk"] == "active"
    assert echo_tool["approval"] == "always"
    assert _tool(refreshed, "write_file")["enabled"] is False

    # Reload from disk preserves policy and legacy servers get defaults.
    reloaded = make_manager("data")
    reloaded_view = reloaded.get_server(sid)
    echo_tool = _tool(reloaded_view, "echo")
    assert echo_tool["enabled"] is False
    assert echo_tool["risk"] == "active"
    assert echo_tool["approval"] == "always"
    assert _tool(reloaded_view, "do_work")["risk"] == "active"

    # Server-level toggle hides every tool but resolve still returns specs.
    off = mgr.set_enabled(sid, False)
    assert off["enabled"] is False
    assert mgr.enabled_tool_specs() == []
    assert mgr.enabled_tool_names() == []
    off_spec = mgr.resolve(_full(sid, "do_work"))
    assert off_spec is not None and off_spec["enabled"] is False
    on = mgr.set_enabled(sid, True)
    assert on["enabled"] is True
    assert _full(sid, "do_work") in mgr.enabled_tool_names()


def test_sandbox_approval_matrix_uses_tool_policy(tmp_path, monkeypatch):
    from mini_cochise.sessions import SessionManager, SessionState

    script = _write_script(tmp_path)
    manager = SessionManager(log_dir=tmp_path / "sessions")
    service = manager.mcp_service
    created = service.create_server(
        name="Fake MCP",
        runtime="host",
        command=sys.executable,
        args=[str(script), "--pidfile", str(tmp_path / "pid-approval.txt")],
        env={"TEST_TOKEN": TEST_SECRET},
        timeout_s=5,
    )
    sid = created["id"]
    echo = _full(sid, "echo")
    do_work = _full(sid, "do_work")
    write_file = _full(sid, "write_file")
    manager.approval_timeout_s = 0.05

    def make_state(permission_mode: str) -> SessionState:
        state = SessionState(
            id=f"s-{permission_mode}-{id(object())}",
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
        return state

    try:
        # read + inherit → auto-allowed in sandbox (no approval wait).
        sandbox = manager._make_confirmation_callback(make_state("sandbox"))
        started = time.monotonic()
        assert sandbox(echo, {"text": "x"}, "x") == (True, "")
        assert time.monotonic() - started < 0.5

        # active + inherit → requires approval (times out in this test).
        started = time.monotonic()
        assert sandbox(do_work, {}, "x") == (False, "timeout")
        assert time.monotonic() - started >= 0.03

        # exploit + inherit (even for a disabled tool) → requires approval.
        assert sandbox(write_file, {}, "x") == (False, "timeout")

        # approval=always overrides read; approval=never overrides active.
        service.update_tool_policy(sid, "echo", approval="always")
        service.update_tool_policy(sid, "do_work", approval="never")
        assert sandbox(echo, {"text": "x"}, "x") == (False, "timeout")
        assert sandbox(do_work, {}, "x") == (True, "")

        # full skips approval, qa always denies.
        full = manager._make_confirmation_callback(make_state("full"))
        assert full(echo, {}, "x") == (True, "")
        qa = manager._make_confirmation_callback(make_state("qa"))
        assert qa(echo, {}, "x")[0] is False
        assert qa(do_work, {}, "x")[0] is False
    finally:
        service.close_all()


# --------------------------------------------------------------------------- import / templates / secrets


def test_import_templates_and_secret_isolation(tmp_path, make_manager, monkeypatch):
    script = _write_script(tmp_path)
    mgr = make_manager()
    monkeypatch.setenv("IMPORT_TOKEN", "imported-secret-value-777")
    monkeypatch.delenv("MISSING_IMPORT_VAR_XYZ", raising=False)

    payload = {
        "mcpServers": {
            "fs": {
                "command": sys.executable,
                "args": [str(script)],
                "env": {"TEST_TOKEN": "${IMPORT_TOKEN}"},
            },
            "web": {
                "url": "http://example.com/mcp#frag",
                "headers": {"Authorization": "Bearer hdr-web-1111"},
            },
            "missing_env": {
                "command": "x",
                "env": {"A": "${MISSING_IMPORT_VAR_XYZ}"},
            },
            "empty_cmd": {"args": [], "env": {}},
            "sse": {"type": "sse", "url": "http://example.com/sse"},
        }
    }
    result = mgr.import_servers(payload, runtime="host", timeout_s=12, probe=False)
    assert set(result) == {"servers", "errors"}
    by_name = {server["name"]: server for server in result["servers"]}
    assert set(by_name) == {"fs", "web"}

    fs = by_name["fs"]
    assert fs["transport"] == "stdio"
    assert fs["runtime"] == "host"
    assert fs["status"] == "unknown"
    assert fs["timeout_s"] == 12
    assert fs["env_keys"] == ["TEST_TOKEN"]
    assert mgr.settings.get_secret(f"mcp:{fs['id']}:TEST_TOKEN") == "imported-secret-value-777"
    fs_ready = mgr.refresh_server(fs["id"])
    assert fs_ready["status"] == "ready", fs_ready["last_error"]
    fs_call = mgr.call(_full(fs["id"], "echo"), {"text": "x"})
    assert fs_call.ok is True, fs_call.error
    assert TEST_SECRET not in json.dumps(result, ensure_ascii=False)
    assert "imported-secret-value-777" not in json.dumps(result, ensure_ascii=False)

    web = by_name["web"]
    assert web["transport"] == "http"
    assert web["url"] == "http://example.com/mcp"
    assert web["header_keys"] == ["authorization"]
    assert web["command"] == ""
    assert mgr.settings.get_secret(f"mcp:{web['id']}:header:authorization") == "Bearer hdr-web-1111"

    error_by_name = {item["name"]: item["error"] for item in result["errors"]}
    assert set(error_by_name) == {"missing_env", "empty_cmd", "sse"}
    assert "MISSING_IMPORT_VAR_XYZ" in error_by_name["missing_env"]
    assert "imported-secret-value-777" not in json.dumps(result["errors"])
    assert all(error_by_name.values())

    # Pure map payload (no mcpServers wrapper) and default timeout handling.
    pure = mgr.import_servers(
        {
            "plain-http": {"url": "http://example.com/plain"},
            "plain-stdio": {"command": "x", "args": []},
        },
        runtime="host",
        timeout_s=None,
        probe=False,
    )
    assert pure["errors"] == []
    pure_by_name = {server["name"]: server for server in pure["servers"]}
    assert pure_by_name["plain-http"]["transport"] == "http"
    assert pure_by_name["plain-stdio"]["transport"] == "stdio"
    assert pure_by_name["plain-stdio"]["timeout_s"] == 30

    # Templates are static and contain editable placeholders.
    templates = mgr.list_templates()
    ids = {template["id"] for template in templates}
    assert {"filesystem", "fetch", "http"} <= ids
    for template in templates:
        assert {"id", "name", "description", "config"} <= set(template)
        assert isinstance(template["config"], dict)
        json.dumps(template)
    filesystem = next(item for item in templates if item["id"] == "filesystem")
    http_template = next(item for item in templates if item["id"] == "http")
    assert "[ALLOWED_DIR]" in json.dumps(filesystem)
    assert "[API_BASE_URL]" in json.dumps(http_template)

    # Env and header secrets are isolated on update; delete clears both.
    split = mgr.create_server(
        name="Split",
        transport="http",
        url="http://example.com/split",
        headers={
            "Authorization": "Bearer hdr-iso-secret-1111",
            "X-Trace": "trace-iso-secret-2222",
        },
        env={"ENV_KEY": "env-iso-secret-3333"},
        probe=False,
    )
    split_id = split["id"]
    assert split["header_keys"] == ["authorization", "x-trace"]
    assert split["env_keys"] == ["ENV_KEY"]
    assert split["status"] == "unknown"
    assert split["connection"]["state"] == "stopped"
    for secret in ("hdr-iso-secret-1111", "trace-iso-secret-2222", "env-iso-secret-3333"):
        assert secret not in json.dumps(split, ensure_ascii=False)
        assert secret not in (mgr.data_dir / "mcp_servers.json").read_text(encoding="utf-8")

    clear_env = mgr.update_server(split_id, env={}, probe=False)
    assert clear_env["env_keys"] == []
    assert clear_env["header_keys"] == ["authorization", "x-trace"]
    assert mgr.settings.get_secret(f"mcp:{split_id}:ENV_KEY") == ""
    assert mgr.settings.get_secret(f"mcp:{split_id}:header:authorization") == "Bearer hdr-iso-secret-1111"
    assert mgr.settings.get_secret(f"mcp:{split_id}:header:x-trace") == "trace-iso-secret-2222"

    new_env = mgr.update_server(
        split_id, env={"NEW_KEY": "env-iso-secret-4444"}, probe=False
    )
    assert new_env["env_keys"] == ["NEW_KEY"]
    assert new_env["header_keys"] == ["authorization", "x-trace"]
    assert mgr.settings.get_secret(f"mcp:{split_id}:header:authorization") == "Bearer hdr-iso-secret-1111"
    assert mgr.settings.get_secret(f"mcp:{split_id}:NEW_KEY") == "env-iso-secret-4444"

    new_headers = mgr.update_server(
        split_id, headers={"X-Test": "test-iso-secret-5555"}, probe=False
    )
    assert new_headers["header_keys"] == ["x-test"]
    assert new_headers["env_keys"] == ["NEW_KEY"]
    assert mgr.settings.get_secret(f"mcp:{split_id}:NEW_KEY") == "env-iso-secret-4444"
    assert mgr.settings.get_secret(f"mcp:{split_id}:header:authorization") == ""
    assert mgr.settings.get_secret(f"mcp:{split_id}:header:x-test") == "test-iso-secret-5555"

    cleared_headers = mgr.update_server(split_id, headers={}, probe=False)
    assert cleared_headers["header_keys"] == []
    assert cleared_headers["env_keys"] == ["NEW_KEY"]

    assert mgr.delete_server(split_id) is True
    assert mgr.settings.secrets_with_prefix(f"mcp:{split_id}:") == {}

    # Validation rules for URL, header, image and transport fields.
    with pytest.raises(McpValidationError):
        mgr.create_server(
            name="BadCreds",
            transport="http",
            url="http://user:pass@example.com/mcp",
            probe=False,
        )
    with pytest.raises(McpValidationError):
        mgr.create_server(
            name="BadScheme",
            transport="http",
            url="ftp://example.com/mcp",
            probe=False,
        )
    with pytest.raises(McpValidationError):
        mgr.create_server(
            name="BadHeader",
            transport="http",
            url="http://example.com/mcp",
            headers={"X-Bad": "line1\r\nline2"},
            probe=False,
        )
    with pytest.raises(McpValidationError):
        mgr.create_server(
            name="BadImage",
            transport="http",
            url="http://example.com/mcp",
            image="not an image!",
            probe=False,
        )
    with pytest.raises(McpValidationError):
        mgr.create_server(
            name="StdioWithUrl",
            transport="stdio",
            runtime="host",
            command="x",
            url="http://example.com/mcp",
            probe=False,
        )
    with pytest.raises(McpValidationError):
        mgr.create_server(
            name="BadTransport",
            transport="sse",
            url="http://example.com/mcp",
            probe=False,
        )

    # Container runtime without a session container refuses host fallback.
    container_server = _create_fake(
        mgr,
        script,
        tmp_path / "pid-container.txt",
        name="Container MCP",
        runtime="container",
        probe=False,
    )
    # Give it a stored tool list so call reaches the container guard.
    with mgr._lock:
        mgr._find(container_server["id"])["tools"] = [
            {
                "name": "echo",
                "description": "Echo text back",
                "input_schema": {"type": "object"},
                "enabled": True,
                "risk": "read",
                "approval": "inherit",
            }
        ]
    refused = mgr.call(
        _full(container_server["id"], "echo"),
        {"text": "x"},
        context=McpContext(session_id="no-container", container=None),
    )
    assert refused.ok is False
    assert "container" in (refused.error or "").lower()
    assert "refus" in (refused.error or "").lower() or "host" in (refused.error or "").lower()


# --------------------------------------------------------------------------- HTTP probe + scope


def _start_http_mcp_server():
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # noqa: D401 - silence test server
            return

        def _read_body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return {}

        def _send(self, status: int, body: bytes = b"", content_type: str = "application/json", extra=None):
            self.send_response(status)
            if content_type:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_POST(self):
            message = self._read_body()
            received.append(
                {
                    "method": message.get("method"),
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "body": message,
                }
            )
            method = message.get("method")
            msg_id = message.get("id")
            if msg_id is None:
                self._send(202, b"")
                return
            if method == "initialize":
                result = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake-http", "version": "2.0"},
                }
                self._send(
                    200,
                    json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}).encode(),
                    extra={"Mcp-Session-Id": "http-sess-abc123"},
                )
                return
            if method == "tools/list":
                tools = [
                    {
                        "name": "echo",
                        "description": "Echo HTTP text back",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                        },
                    }
                ]
                self._send(
                    200,
                    json.dumps(
                        {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tools}}
                    ).encode(),
                )
                return
            if method == "tools/call":
                params = message.get("params") or {}
                arguments = params.get("arguments") or {}
                text = str(arguments.get("text", ""))
                payload = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": "http-echo:" + text}],
                        "isError": False,
                    },
                }
                body = (
                    "event: message\ndata: "
                    + json.dumps(payload, ensure_ascii=False)
                    + "\n\n"
                ).encode("utf-8")
                self._send(200, body, content_type="text/event-stream")
                return
            self._send(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32601, "message": "unknown method"},
                    }
                ).encode(),
            )

        def do_DELETE(self):
            received.append(
                {
                    "method": "DELETE",
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                }
            )
            self._send(200, b"")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, received


def test_http_probe_headers_scope_and_tool_call(tmp_path, make_manager):
    server, thread, received = _start_http_mcp_server()
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        mgr = make_manager()
        created = mgr.create_server(
            name="Remote HTTP",
            transport="http",
            url="  " + url + "#frag  ",
            headers={
                "Authorization": "Bearer " + HEADER_SECRET,
                "X-Api-Key": "key-http-5555",
            },
            timeout_s=5,
            probe=True,
        )
        sid = created["id"]
        assert created["transport"] == "http"
        assert created["runtime"] == "container"
        assert created["url"] == url
        assert created["command"] == ""
        assert created["status"] == "ready", created["last_error"]
        assert created["protocol_version"] == PROTOCOL_VERSION
        assert created["server_info"] == {"name": "fake-http", "version": "2.0"}
        assert created["header_keys"] == ["authorization", "x-api-key"]
        assert created["connection"]["state"] == "stopped"
        echo_tool = _tool(created, "echo")
        assert echo_tool["risk"] == "read"
        assert echo_tool["full_name"] == _full(sid, "echo")
        assert HEADER_SECRET not in json.dumps(created, ensure_ascii=False)
        assert HEADER_SECRET not in (mgr.data_dir / "mcp_servers.json").read_text(encoding="utf-8")
        assert mgr.settings.get_secret(f"mcp:{sid}:header:authorization") == "Bearer " + HEADER_SECRET

        # The probe sent the configured header and used a session id.
        init_requests = [item for item in received if item["method"] == "initialize"]
        assert init_requests
        assert init_requests[0]["headers"]["authorization"] == "Bearer " + HEADER_SECRET
        list_requests = [item for item in received if item["method"] == "tools/list"]
        assert list_requests
        assert list_requests[0]["headers"].get("mcp-session-id") == "http-sess-abc123"
        assert any(item["method"] == "DELETE" for item in received)

        # Session call without a matching scope is rejected by the transport.
        echo = _full(sid, "echo")
        unscoped = mgr.call(echo, {"text": "blocked"}, context=McpContext(session_id="s-http"))
        assert unscoped.ok is False
        assert "outside the session scope" in (unscoped.error or "")
        assert not any(item["method"] == "tools/call" for item in received)

        # Session call with the task scope succeeds; arguments flow through SSE.
        scoped = mgr.call(
            echo,
            {"text": "scoped"},
            context=McpContext(session_id="s-http", scope=(f"http://127.0.0.1:{port}",)),
        )
        assert scoped.ok is True, scoped.error
        assert scoped.output["text"] == "http-echo:scoped"
        call_requests = [item for item in received if item["method"] == "tools/call"]
        assert len(call_requests) == 1
        assert call_requests[0]["headers"].get("mcp-session-id") == "http-sess-abc123"
        assert call_requests[0]["headers"].get("mcp-protocol-version") == "2025-06-18"
        assert call_requests[0]["body"]["params"]["arguments"] == {"text": "scoped"}

        # Explicit admin bypass works too.
        bypass = mgr.call(
            echo,
            {"text": "unscoped-admin"},
            context=McpContext(session_id="s-http-admin", allow_unscoped=True),
        )
        assert bypass.ok is True, bypass.error
        assert bypass.output["text"] == "http-echo:unscoped-admin"

        # The connection summary and logs work for HTTP transports too.
        view = mgr.get_server(sid)
        assert view["connection"]["state"] == "ready"
        assert view["connection"]["active_connections"] >= 1
        logs = mgr.get_logs(sid)
        assert logs["connection"]["state"] == "ready"
        assert logs["stderr"] == ""

        # Close sends a best-effort DELETE for the live session.
        mgr.close_all()
        assert mgr.get_server(sid)["connection"]["state"] == "stopped"
        assert len([item for item in received if item["method"] == "DELETE"]) >= 2

        # Secret never lands in the default audit log.
        audit = mgr.data_dir / "mcp_audit.jsonl"
        assert audit.is_file()
        audit_text = audit.read_text(encoding="utf-8")
        assert HEADER_SECRET not in audit_text
        assert "key-http-5555" not in audit_text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# --------------------------------------------------------------------------- hardening regressions


def test_audit_redacts_secret_needing_json_escaping(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    escaped_secret = 'tok-"quoted"\\secret-9876'
    created = _create_fake(
        mgr,
        script,
        tmp_path / "pid.txt",
        env={"TEST_TOKEN": escaped_secret},
    )
    sid = created["id"]
    ctx = McpContext(session_id="sess-escape", artifact_dir=tmp_path / "sess" / "mcp")
    # Unknown tool: the raw full name is echoed into audit fields.
    result = mgr.call(f"mcp__{sid}__missing-{escaped_secret}", {}, context=ctx)
    assert result.ok is False
    assert escaped_secret not in (result.error or "")
    audit_text = (ctx.artifact_dir / "audit.jsonl").read_text(encoding="utf-8")
    assert escaped_secret not in audit_text
    assert "[REDACTED]" in audit_text
    record = json.loads(audit_text.splitlines()[-1])
    assert escaped_secret not in json.dumps(record, ensure_ascii=False)
    assert "[REDACTED]" in record["full_name"]
    assert record["tool"] == ""


def test_callable_stop_event_cancels_call_without_raising(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    created = _create_fake(mgr, script, tmp_path / "pid.txt")
    sid = created["id"]
    echo = _full(sid, "echo")
    result = mgr.call(echo, {"text": "x"}, stop_event=lambda: True)
    assert result.ok is False
    assert "cancel" in (result.error or "").lower()
    # A pre-cancelled call never starts a pooled connection.
    assert mgr.get_server(sid)["connection"]["state"] == "stopped"


def test_connection_summary_reports_most_recent_latency(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    created = _create_fake(mgr, script, tmp_path / "pid.txt")
    sid = created["id"]
    echo = _full(sid, "echo")
    assert mgr.call(echo, {"text": "a"}, context=McpContext(session_id="lat-a")).ok
    assert mgr.call(echo, {"text": "b"}, context=McpContext(session_id="lat-b")).ok
    with mgr._lock:
        conn_a = mgr._connections[(sid, "lat-a")]
        conn_b = mgr._connections[(sid, "lat-b")]
        conn_a.latency_ms = 11.0
        conn_b.latency_ms = 99.0
        now = time.monotonic()
        conn_a.last_used = now - 10
        conn_b.last_used = now - 20
    summary = mgr.get_server(sid)["connection"]
    # The most recently used connection's latency, not max() across sessions.
    assert summary["latency_ms"] == 11.0


def test_stale_probe_result_is_discarded_after_config_change(
    tmp_path, make_manager, monkeypatch
):
    script = _write_script(tmp_path)
    mgr = make_manager()
    sid = _create_fake(mgr, script, tmp_path / "pid-probe.txt")["id"]
    gate = threading.Event()
    entered = threading.Event()
    original = mgr._build_transport
    calls = {"count": 0}
    lock = threading.Lock()

    def build(config, *, probe, context=None):
        transport = original(config, probe=probe, context=context)
        if probe:
            with lock:
                calls["count"] += 1
                index = calls["count"]
            if index == 1:
                real_start = transport.start

                def delayed_start(*args, **kwargs):
                    entered.set()
                    gate.wait(5.0)
                    return real_start(*args, **kwargs)

                transport.start = delayed_start
        return transport

    monkeypatch.setattr(mgr, "_build_transport", build)
    results = {}

    def old_refresh():
        results["old"] = mgr.refresh_server(sid)

    thread = threading.Thread(target=old_refresh)
    thread.start()
    assert entered.wait(5.0)
    # Change the connection config while the old probe is still blocked.
    mgr.update_server(
        sid,
        env={"TEST_TOKEN": TEST_SECRET, "FAKE_MCP_BOOT_FAIL": "1"},
        probe=False,
    )
    fresh = mgr.refresh_server(sid)
    assert fresh["status"] == "failed"
    assert fresh["tools"] == []
    gate.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    final = mgr.get_server(sid)
    assert final["status"] == "failed"
    assert final["tools"] == []
    assert "restart" in final["last_error"].lower() or final["last_error"]
    assert results["old"]["status"] == "failed"


def test_secret_values_reads_store_once_and_includes_short_mcp_values(
    tmp_path, monkeypatch
):
    mgr = MCPManager(tmp_path / "data-secrets")
    try:
        sids = []
        for index in range(4):
            created = mgr.create_server(
                name=f"S{index}",
                transport="stdio",
                runtime="host",
                command="x",
                env={"TOKEN": f"long-secret-{index}-value"},
                probe=False,
            )
            sids.append(created["id"])
        mgr.update_server(
            sids[0],
            env={"TOKEN": "long-secret-0-value", "SHORT": "abc"},
            probe=False,
        )
        settings = mgr.settings
        calls = {"count": 0}
        real = settings.secrets_with_prefix

        def counting(prefix):
            calls["count"] += 1
            return real(prefix)

        def forbidden():
            raise AssertionError("secret_values() should not be called")

        monkeypatch.setattr(settings, "secrets_with_prefix", counting)
        monkeypatch.setattr(settings, "secret_values", forbidden)
        values = mgr._secret_values()
        assert calls["count"] == 1
        assert "long-secret-3-value" in values
        assert "abc" in values
        assert len(values) == len(set(values))
    finally:
        mgr.close_all()


def test_url_validation_rejects_backslashes_and_control_chars(tmp_path):
    mgr = MCPManager(tmp_path / "data-url")
    try:
        for bad in ("http://example.com\\mcp", "http://example.com/mcp\x7f"):
            with pytest.raises(McpValidationError):
                mgr.create_server(
                    name="BadUrl",
                    transport="http",
                    url=bad,
                    probe=False,
                )
    finally:
        mgr.close_all()


def test_probe_image_env_override_is_sanitized(tmp_path, monkeypatch):
    mgr = MCPManager(tmp_path / "data-image")
    config = {"image": "", "id": "mcp-12345678"}
    try:
        monkeypatch.setenv("MINI_COCHISE_MCP_IMAGE", "--privileged")
        assert mgr._resolve_probe_image(config) == "mini-cochise-attacker:local"
        monkeypatch.setenv("MINI_COCHISE_MCP_IMAGE", "my/mcp:1")
        assert mgr._resolve_probe_image(config) == "my/mcp:1"
        assert mgr._resolve_probe_image({"image": "cfg/img:2"}) == "cfg/img:2"
    finally:
        mgr.close_all()


def test_probe_workspace_env_is_absolute_and_disabled_when_empty(tmp_path, monkeypatch):
    workspace = tmp_path / "probe-ws"
    workspace.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MINI_COCHISE_MCP_PROBE_WORKSPACE", "probe-ws")
    assert MCPManager._resolve_probe_workspace() == str(workspace.resolve())
    monkeypatch.setenv("MINI_COCHISE_MCP_PROBE_WORKSPACE", "  ")
    assert MCPManager._resolve_probe_workspace() == ""


def test_active_connection_lease_blocks_capacity_eviction(tmp_path, make_manager):
    script = _write_script(tmp_path)
    mgr = make_manager()
    created = _create_fake(mgr, script, tmp_path / "pid.txt")
    sid = created["id"]
    mgr.max_connections_per_server = 1
    slow = _full(sid, "slow")
    echo = _full(sid, "echo")
    holder: dict[str, object] = {}

    def slow_call():
        holder["result"] = mgr.call(slow, {}, context=McpContext(session_id="lease-a"))

    thread = threading.Thread(target=slow_call, daemon=True)
    thread.start()
    conn = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        with mgr._lock:
            conn = mgr._connections.get((sid, "lease-a"))
            if conn is not None and conn.active == 1:
                break
        time.sleep(0.02)
    assert conn is not None and conn.active == 1
    other = mgr.call(echo, {"text": "x"}, context=McpContext(session_id="lease-b"))
    assert other.ok is False
    assert "too many active MCP connections" in (other.error or "")
    thread.join(timeout=8)
    assert holder["result"].ok is True, holder["result"].error
    assert holder["result"].output["text"] == "slow done"
    with mgr._lock:
        assert conn.active == 0
        assert (sid, "lease-b") not in mgr._connections


def test_stale_call_snapshot_does_not_revive_old_config(
    tmp_path, make_manager, monkeypatch
):
    script = _write_script(tmp_path)
    mgr = make_manager()
    created = _create_fake(mgr, script, tmp_path / "pid.txt")
    sid = created["id"]
    echo = _full(sid, "echo")
    ctx = McpContext(session_id="stale-call")
    original_slot = mgr._acquire_call_slot

    def slot_with_update(stop_event=None):
        ok = original_slot(stop_event)
        if ok:
            # Simulate a config update landing after call() took its snapshot.
            mgr.update_server(
                sid,
                env={"TEST_TOKEN": TEST_SECRET, "NEW_FLAG": "1"},
                probe=False,
            )
        return ok

    monkeypatch.setattr(mgr, "_acquire_call_slot", slot_with_update)
    stale = mgr.call(echo, {"text": "old"}, context=ctx)
    assert stale.ok is False
    assert "configuration changed" in (stale.error or "").lower()
    assert (sid, "stale-call") not in mgr._connections

    monkeypatch.setattr(mgr, "_acquire_call_slot", original_slot)
    fresh = mgr.call(echo, {"text": "new"}, context=ctx)
    assert fresh.ok is True, fresh.error
    assert fresh.output["text"] == "echo:new"


def test_delete_during_connect_closes_new_transport(
    tmp_path, make_manager, monkeypatch
):
    script = _write_script(tmp_path)
    mgr = make_manager()
    created = _create_fake(mgr, script, tmp_path / "pid.txt")
    sid = created["id"]
    echo = _full(sid, "echo")
    gate = threading.Event()
    entered = threading.Event()
    original = mgr._build_transport
    captured: dict[str, object] = {}

    class Wrapper:
        def __init__(self, inner):
            self.inner = inner
            self.close_called = False

        def start(self, timeout_s=None):
            entered.set()
            gate.wait(5.0)
            return self.inner.start(timeout_s=timeout_s)

        def request(self, *args, **kwargs):
            return self.inner.request(*args, **kwargs)

        @property
        def is_alive(self):
            return self.inner.is_alive

        @property
        def stderr_text(self):
            return self.inner.stderr_text

        @property
        def protocol_version(self):
            return self.inner.protocol_version

        @property
        def server_info(self):
            return self.inner.server_info

        def close(self):
            self.close_called = True
            return self.inner.close()

    def build(config, *, probe, context=None):
        inner = original(config, probe=probe, context=context)
        if not probe:
            wrapper = Wrapper(inner)
            captured["wrapper"] = wrapper
            return wrapper
        return inner

    monkeypatch.setattr(mgr, "_build_transport", build)
    results: dict[str, object] = {}

    def run_call():
        results["result"] = mgr.call(
            echo, {"text": "x"}, context=McpContext(session_id="del-race")
        )

    thread = threading.Thread(target=run_call, daemon=True)
    thread.start()
    assert entered.wait(5.0)
    # Delete the server while its pooled connection is still starting.
    mgr.delete_server(sid)
    gate.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    result = results["result"]
    assert result.ok is False
    assert "closed during startup" in (result.error or "")
    wrapper = captured["wrapper"]
    assert wrapper.close_called is True
    assert wrapper.inner.is_alive is False
    assert not any(c.server_id == sid for c in mgr._connections.values())
