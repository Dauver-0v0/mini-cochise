"""0.6.3 §2 MCP transport tests: persistent stdio/container and Streamable HTTP."""

from __future__ import annotations

import json
import io
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from mini_cochise import mcp_transport as transport_mod
from mini_cochise.mcp_transport import (
    PROTOCOL_VERSION,
    McpTransportError,
    StdioTransport,
    StreamableHttpTransport,
)

SESSION_ID = "session-test-12345"

# --------------------------------------------------------------------------- fake stdio server

FAKE_STDIO_SERVER = r'''
import json
import os
import sys
import threading
import time

_write_lock = threading.Lock()
_events_lock = threading.Lock()
_state_lock = threading.Lock()
_state = {"initialize": 0}


def send(obj):
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    with _write_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def record(obj):
    path = os.environ.get("FAKE_EVENTS_FILE", "")
    if not path:
        return
    with _events_lock:
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
        except OSError:
            pass


# More lines than the client's 500-line ring buffer.
for i in range(520):
    sys.stderr.write("stderr-line-%d\n" % i)
sys.stderr.write("stderr-marker\n")
sys.stderr.flush()


def respond_later(mid, delay, result=None, error=None):
    def run():
        time.sleep(delay)
        msg = {"jsonrpc": "2.0", "id": mid}
        if error is not None:
            msg["error"] = error
        else:
            msg["result"] = result
        send(msg)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        with _state_lock:
            _state["initialize"] += 1
            count = _state["initialize"]
        record({
            "event": "initialize",
            "count": count,
            "protocolVersion": params.get("protocolVersion"),
            "clientInfo": params.get("clientInfo"),
        })
        send({
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-stdio", "version": "1.2"},
            },
        })
    elif method == "notifications/initialized":
        record({"event": "initialized"})
    elif method == "notifications/cancelled":
        record({"event": "cancelled", "params": params})
    elif method == "tools/list":
        send({
            "jsonrpc": "2.0",
            "id": mid,
            "result": {"tools": [
                {"name": "echo", "description": "Echo", "inputSchema": {"type": "object"}},
                {"name": "env", "description": "Env", "inputSchema": {"type": "object"}},
            ]},
        })
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            delay = float(args.get("delay") or 0)
            text = str(args.get("text", ""))
            result = {
                "content": [{"type": "text", "text": "echo:" + text}],
                "isError": False,
            }
            if delay > 0:
                respond_later(mid, delay, result=result)
            else:
                send({"jsonrpc": "2.0", "id": mid, "result": result})
        elif name == "env":
            keys = args.get("keys") or ["TEST_TOKEN"]
            values = {}
            for key in keys:
                values[key] = {"present": key in os.environ, "value": os.environ.get(key, "")}
            send({
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"content": [{"type": "text", "text": json.dumps(values)}]},
            })
        elif name == "init_count":
            with _state_lock:
                count = _state["initialize"]
            send({
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"content": [{"type": "text", "text": str(count)}]},
            })
        elif name == "slow":
            respond_later(
                mid,
                float(args.get("delay") or 3.0),
                result={"content": [{"type": "text", "text": "slow done"}]},
            )
        elif name == "rpc_error":
            send({
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": "tool exploded"},
            })
        elif name == "server_request":
            record({"event": "server_request_sent", "id": 777})
            send({
                "jsonrpc": "2.0",
                "id": 777,
                "method": "sampling/createMessage",
                "params": {},
            })
            send({
                "jsonrpc": "2.0",
                "method": "notifications/message",
                "params": {"level": "info", "data": "hello"},
            })
            respond_later(
                mid,
                0.15,
                result={"content": [{"type": "text", "text": "server-request-ok"}]},
            )
        else:
            send({
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": "unknown tool " + str(name)},
            })
    elif method is None:
        if mid == 777:
            record({"event": "server_reply", "msg": msg})
    else:
        record({"event": "notification", "method": method, "params": params})
        if mid is not None:
            send({
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32601, "message": "Method not found"},
            })


for raw in sys.stdin.buffer:
    line = raw.decode("utf-8", errors="replace").strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    if not isinstance(msg, dict):
        continue
    threading.Thread(target=handle, args=(msg,), daemon=True).start()
'''


def _write_fake_server(tmp_path):
    script = tmp_path / "fake_stdio_mcp.py"
    script.write_text(FAKE_STDIO_SERVER, encoding="utf-8")
    return script


def _read_events(path):
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def _wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return bool(predicate())


# --------------------------------------------------------------------------- stdio (host)


def test_stdio_persistent_initialize_env_concurrency_and_stderr(tmp_path):
    script = _write_fake_server(tmp_path)
    events_file = tmp_path / "events.jsonl"
    transport = StdioTransport(
        sys.executable,
        [str(script)],
        env={
            "TEST_TOKEN": "tok-secret-1234",
            "EMPTY_MARKER": "",
            "FAKE_EVENTS_FILE": str(events_file),
        },
        timeout_s=10.0,
        runtime="host",
    )
    try:
        assert transport.is_alive is False
        first = transport.start()
        assert first["protocolVersion"] == "2025-03-26"
        # Accepts the server-negotiated version instead of forcing the client's.
        assert transport.protocol_version == "2025-03-26"
        assert transport.server_info == {"name": "fake-stdio", "version": "1.2"}
        assert transport.is_alive is True

        # Calling start() again reuses the connection: no second initialize.
        assert transport.start()["protocolVersion"] == "2025-03-26"

        # Configured env is injected on top of os.environ; empty string survives.
        env_result = transport.request(
            "tools/call",
            {
                "name": "env",
                "arguments": {"keys": ["TEST_TOKEN", "EMPTY_MARKER", "PATH"]},
            },
        )
        env_values = json.loads(env_result["content"][0]["text"])
        assert env_values["TEST_TOKEN"] == {
            "present": True,
            "value": "tok-secret-1234",
        }
        assert env_values["EMPTY_MARKER"] == {"present": True, "value": ""}
        assert env_values["PATH"]["present"] is True

        count_result = transport.request(
            "tools/call", {"name": "init_count", "arguments": {}}
        )
        assert count_result["content"][0]["text"] == "1"

        # Sequential request.
        sequential = transport.request(
            "tools/call", {"name": "echo", "arguments": {"text": "one"}}
        )
        assert sequential["content"][0]["text"] == "echo:one"

        # Concurrent requests are dispatched by id and overlap on the server.
        texts = [f"c{i}" for i in range(6)]
        results = {}

        def call(text):
            results[text] = transport.request(
                "tools/call",
                {"name": "echo", "arguments": {"text": text, "delay": 0.4}},
            )

        workers = [threading.Thread(target=call, args=(text,)) for text in texts]
        started = time.monotonic()
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=6.0)
        elapsed = time.monotonic() - started
        assert elapsed < 2.2
        for text in texts:
            assert results[text]["content"][0]["text"] == "echo:" + text

        # Server-initiated request gets a -32601 reply; server notifications are queued.
        server_req = transport.request(
            "tools/call", {"name": "server_request", "arguments": {}}
        )
        assert server_req["content"][0]["text"] == "server-request-ok"
        assert _wait_until(
            lambda: any(e.get("event") == "server_reply" for e in _read_events(events_file))
        )
        reply = next(
            e["msg"]
            for e in _read_events(events_file)
            if e.get("event") == "server_reply"
        )
        assert reply["id"] == 777
        assert reply["error"]["code"] == -32601
        assert any(
            note.get("method") == "notifications/message"
            for note in transport.notifications
        )

        # JSON-RPC error becomes McpTransportError with the contract format.
        with pytest.raises(McpTransportError) as excinfo:
            transport.request("tools/call", {"name": "rpc_error", "arguments": {}})
        assert str(excinfo.value) == "tools/call failed: [-32601] tool exploded"

        # stderr ring buffer keeps the most recent 500 lines.
        assert _wait_until(lambda: "stderr-marker" in transport.stderr_text)
        lines = transport.stderr_text.split("\n")
        assert len(lines) == 500
        assert lines[-1] == "stderr-marker"
        assert "stderr-line-0" not in lines
        assert "stderr-line-519" in lines

        events = _read_events(events_file)
        init_events = [e for e in events if e.get("event") == "initialize"]
        assert len(init_events) == 1
        assert init_events[0]["protocolVersion"] == PROTOCOL_VERSION
        assert any(e.get("event") == "initialized" for e in events)
    finally:
        transport.close()
    assert transport.is_alive is False


def test_stdio_timeout_sends_cancellation_and_close_cleans_process(tmp_path):
    script = _write_fake_server(tmp_path)
    events_file = tmp_path / "events.jsonl"
    transport = StdioTransport(
        sys.executable,
        [str(script)],
        env={"FAKE_EVENTS_FILE": str(events_file)},
        timeout_s=5.0,
        runtime="host",
    )
    try:
        transport.start()
        proc = transport._proc
        assert proc is not None and proc.poll() is None

        started = time.monotonic()
        with pytest.raises(McpTransportError) as excinfo:
            transport.request(
                "tools/call",
                {"name": "slow", "arguments": {"delay": 3.0}},
                timeout_s=0.3,
            )
        elapsed = time.monotonic() - started
        assert "timeout" in str(excinfo.value).lower()
        assert elapsed < 2.0

        # The timed-out request id was cancelled via notifications/cancelled.
        assert _wait_until(
            lambda: any(e.get("event") == "cancelled" for e in _read_events(events_file))
        )
        cancelled = [
            e for e in _read_events(events_file) if e.get("event") == "cancelled"
        ]
        # initialize used id 1, the slow tools/call used id 2.
        assert cancelled[-1]["params"]["requestId"] == 2
        assert cancelled[-1]["params"]["reason"] == "timeout"

        # The connection stays usable; the late response for id 2 is ignored.
        after = transport.request(
            "tools/call",
            {"name": "echo", "arguments": {"text": "still-up"}},
            timeout_s=3.0,
        )
        assert after["content"][0]["text"] == "echo:still-up"
    finally:
        transport.close()
        transport.close()
    assert transport.is_alive is False
    assert proc.poll() is not None


def test_stdio_stop_event_cancels_pending_request(tmp_path):
    script = _write_fake_server(tmp_path)
    events_file = tmp_path / "events.jsonl"
    transport = StdioTransport(
        sys.executable,
        [str(script)],
        env={"FAKE_EVENTS_FILE": str(events_file)},
        timeout_s=5.0,
        runtime="host",
    )
    try:
        transport.start()
        stop_event = threading.Event()
        timer = threading.Timer(0.15, stop_event.set)
        timer.start()
        started = time.monotonic()
        with pytest.raises(McpTransportError) as excinfo:
            transport.request(
                "tools/call",
                {"name": "slow", "arguments": {"delay": 3.0}},
                stop_event=stop_event,
            )
        timer.cancel()
        assert str(excinfo.value) == "stopped"
        assert time.monotonic() - started < 2.0
        assert _wait_until(
            lambda: any(
                e.get("event") == "cancelled"
                and e["params"].get("reason") == "cancelled"
                for e in _read_events(events_file)
            )
        )
        # The connection remains usable after a stopped request.
        again = transport.request(
            "tools/call", {"name": "echo", "arguments": {"text": "after-stop"}}
        )
        assert again["content"][0]["text"] == "echo:after-stop"
    finally:
        transport.close()


# --------------------------------------------------------------------------- container command construction


class FakeSubprocess:
    """Minimal subprocess stand-in that records docker invocations.

    ``docker exec`` / ``docker run`` invocations are translated back into the
    real payload command so the fake MCP server still runs over real pipes;
    env passed through ``-e KEY=VALUE`` is applied to the child environment.
    Cleanup ``subprocess.run`` calls are only recorded.
    """

    def __init__(self, probe_image=None):
        real = subprocess
        self.PIPE = real.PIPE
        self.DEVNULL = real.DEVNULL
        self.TimeoutExpired = real.TimeoutExpired
        self.CREATE_NO_WINDOW = getattr(real, "CREATE_NO_WINDOW", 0)
        self._real = real
        self.probe_image = probe_image
        self.popens = []
        self.runs = []
        self.run_kwargs = []
        self.children = []

    def Popen(self, cmd, **kwargs):
        cmd = list(cmd)
        self.popens.append(cmd)
        env_updates = {}
        if cmd[:2] == ["docker", "exec"]:
            i = 2
            while i < len(cmd):
                token = cmd[i]
                if token == "-i":
                    i += 1
                elif token == "-w":
                    i += 2
                elif token == "-e":
                    key, _, value = cmd[i + 1].partition("=")
                    env_updates[key] = value
                    i += 2
                else:
                    break
            # cmd[i] = container, then: sh -c script sh command ...args
            assert cmd[i + 1] == "sh"
            assert cmd[i + 2] == "-c"
            assert cmd[i + 4] == "sh"
            server_argv = [cmd[i + 5], *cmd[i + 6 :]]
        elif cmd[:2] == ["docker", "run"]:
            index = cmd.index(self.probe_image)
            server_argv = cmd[index + 1 :]
        else:
            server_argv = cmd
        child_env = dict(kwargs.get("env") or os.environ)
        child_env.update(env_updates)
        child_kwargs = dict(kwargs)
        child_kwargs["env"] = child_env
        proc = self._real.Popen(server_argv, **child_kwargs)
        self.children.append(proc)
        return proc

    def run(self, cmd, **kwargs):
        self.runs.append(list(cmd))
        self.run_kwargs.append(dict(kwargs))
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")


def test_container_exec_command_env_pidfile_and_cleanup(tmp_path, monkeypatch):
    script = _write_fake_server(tmp_path)
    events_file = tmp_path / "events.jsonl"
    fake = FakeSubprocess()
    monkeypatch.setattr(transport_mod, "subprocess", fake)

    env = {
        "TEST_TOKEN": "tok-secret-1234",
        "EMPTY_MARKER": "",
        "FAKE_EVENTS_FILE": str(events_file),
    }
    transport = StdioTransport(
        sys.executable,
        [str(script)],
        env=env,
        timeout_s=5.0,
        runtime="container",
        container="attacker-session-1",
        workspace="/workspace",
    )
    transport.start()
    proc = fake.children[0]
    try:
        result = transport.request(
            "tools/call",
            {
                "name": "env",
                "arguments": {
                    "keys": ["TEST_TOKEN", "EMPTY_MARKER", "FAKE_EVENTS_FILE"]
                },
            },
        )
        values = json.loads(result["content"][0]["text"])
        assert values["TEST_TOKEN"]["value"] == "tok-secret-1234"
        assert values["EMPTY_MARKER"] == {"present": True, "value": ""}
        assert values["FAKE_EVENTS_FILE"]["value"] == str(events_file)

        cmd = fake.popens[0]
        assert cmd[:4] == ["docker", "exec", "-i", "-w"]
        assert cmd[4] == "/workspace"
        # env is passed as repeated -e KEY=VALUE pairs before the container name.
        index = 5
        pairs = []
        while cmd[index] != "attacker-session-1":
            assert cmd[index] == "-e"
            pairs.append(cmd[index + 1])
            index += 2
        assert pairs == [f"{key}={value}" for key, value in env.items()]

        # container sh -c 'echo $$ > PIDFILE; exec "$@"' sh command ...args
        rest = cmd[index + 1 :]
        assert rest[0:2] == ["sh", "-c"]
        shell_script = rest[2]
        assert rest[3:6] == ["sh", sys.executable, str(script)]
        assert shell_script.endswith('exec "$@"')
        match = re.fullmatch(
            r"echo \$\$ > (/tmp/[A-Za-z0-9._-]+); exec \"\$@\"", shell_script
        )
        assert match, shell_script
        pidfile = match.group(1)
        # Unpredictable random name, only under /tmp.
        assert re.fullmatch(r"/tmp/\.mcp-[0-9a-f]{32}\.pid", pidfile)
    finally:
        transport.close()

    assert proc.poll() is not None
    assert transport.is_alive is False
    assert len(fake.runs) == 1
    cleanup = fake.runs[0]
    assert cleanup[:2] == ["docker", "exec"]
    assert cleanup[2] == "attacker-session-1"
    assert cleanup[3:5] == ["sh", "-c"]
    cleanup_script = cleanup[5]
    assert "kill -TERM" in cleanup_script
    assert "kill -KILL" in cleanup_script
    # Damaged/hostile pid files must not turn into kill -1 / kill 1.
    assert 'case "$p" in ""|*[!0-9]*|0|1) p="";; esac;' in cleanup_script
    assert fake.run_kwargs[0].get("creationflags") == transport_mod._creation_flags()
    assert cleanup[-1] == pidfile
    assert match.group(1) in shell_script


def test_container_probe_without_container_uses_locked_down_docker_run(
    tmp_path, monkeypatch
):
    script = _write_fake_server(tmp_path)
    image = "fake/mcp-probe:1"
    fake = FakeSubprocess(probe_image=image)
    monkeypatch.setattr(transport_mod, "subprocess", fake)

    transport = StdioTransport(
        sys.executable,
        [str(script), "--probe"],
        env={"TEST_TOKEN": "tok-secret-1234", "EMPTY_MARKER": ""},
        timeout_s=5.0,
        runtime="container",
        container=None,
        probe_image=image,
    )
    transport.start()
    try:
        listed = transport.request("tools/list")
        assert {tool["name"] for tool in listed["tools"]} >= {"echo", "env"}
    finally:
        transport.close()

    cmd = fake.popens[0]
    flags = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=64m",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]
    assert cmd[: len(flags)] == flags
    rest = cmd[len(flags) :]
    assert rest[:4] == [
        "-e",
        "TEST_TOKEN=tok-secret-1234",
        "-e",
        "EMPTY_MARKER=",
    ]
    assert rest[4:] == [image, sys.executable, str(script), "--probe"]
    # One-shot docker run probe has no container PIDFILE cleanup.
    assert fake.runs == []


def test_container_probe_requires_probe_image():
    transport = StdioTransport(
        sys.executable,
        [],
        runtime="container",
        container=None,
        probe_image=None,
    )
    with pytest.raises(McpTransportError) as excinfo:
        transport.start()
    assert "probe_image" in str(excinfo.value)
    transport.close()


# --------------------------------------------------------------------------- HTTP fake server


class _HttpState:
    def __init__(self, negotiated_version, fail_initialized=0, fail_initialize=0):
        self.negotiated_version = negotiated_version
        self.fail_initialized = int(fail_initialized)
        self.fail_initialize = int(fail_initialize)
        self.lock = threading.Lock()
        self.requests = []


def _make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def _record(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body = None
            if raw:
                try:
                    body = json.loads(raw.decode("utf-8"))
                except ValueError:
                    body = None
            entry = {
                "method": method,
                "path": urlsplit(self.path).path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
                "raw": raw,
            }
            with state.lock:
                state.requests.append(entry)
            return entry

        def _send_json(self, status, obj=None, extra_headers=None):
            if obj is None:
                body = b""
            else:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)
                self.wfile.flush()

        def _send_sse(self, events, extra_headers=None):
            payload = "".join(events).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-cache")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            # Small chunks split lines arbitrarily to exercise chunked decoding.
            step = 17
            for offset in range(0, len(payload), step):
                chunk = payload[offset : offset + step]
                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

        def do_DELETE(self):
            self._record("DELETE")
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            entry = self._record("POST")
            path = entry["path"]
            if path == "/boom":
                self._send_json(503, {"detail": "backend unavailable " * 60})
                return
            if path == "/redirect":
                self._send_json(302, None, extra_headers={"Location": "/json"})
                return
            body = entry["body"] if isinstance(entry["body"], dict) else {}
            method = body.get("method")
            mid = body.get("id")
            if method == "initialize":
                with state.lock:
                    fail_initialize = state.fail_initialize > 0
                    if fail_initialize:
                        state.fail_initialize -= 1
                if fail_initialize:
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "error": {"code": -32000, "message": "init failed"},
                        },
                        extra_headers={"Mcp-Session-Id": SESSION_ID},
                    )
                    return
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "protocolVersion": state.negotiated_version,
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "fake-http", "version": "2.0"},
                        },
                    },
                    extra_headers={"Mcp-Session-Id": SESSION_ID},
                )
                return
            if method != "initialize" and entry["headers"].get("mcp-session-id") != SESSION_ID:
                self._send_json(400, {"error": "missing or wrong Mcp-Session-Id"})
                return
            if method in {"tools/list", "tools/call"} and (
                entry["headers"].get("mcp-protocol-version")
                != state.negotiated_version
            ):
                self._send_json(400, {"error": "missing MCP-Protocol-Version"})
                return
            if method == "notifications/initialized":
                with state.lock:
                    fail_initialized = state.fail_initialized > 0
                    if fail_initialized:
                        state.fail_initialized -= 1
                if fail_initialized:
                    self._send_json(500, {"error": "initialized transient failure"})
                    return
                self._send_json(
                    202, None, extra_headers={"Mcp-Session-Id": SESSION_ID}
                )
                return
            if method == "tools/list":
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "tools": [
                                {
                                    "name": "echo",
                                    "description": "Echo",
                                    "inputSchema": {"type": "object"},
                                },
                                {
                                    "name": "sse_echo",
                                    "description": "SSE echo",
                                    "inputSchema": {"type": "object"},
                                },
                                {
                                    "name": "rpc_error",
                                    "description": "RPC error",
                                    "inputSchema": {"type": "object"},
                                },
                            ]
                        },
                    },
                )
                return
            if method == "tools/call":
                params = body.get("params") or {}
                name = params.get("name")
                arguments = params.get("arguments") or {}
                if name == "rpc_error":
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "error": {"code": -32601, "message": "tool exploded"},
                        },
                    )
                    return
                text = str(arguments.get("text", ""))
                if path == "/sse":
                    result = {
                        "content": [{"type": "text", "text": "sse:" + text}],
                        "isError": False,
                    }
                    notify = {
                        "jsonrpc": "2.0",
                        "method": "notifications/message",
                        "params": {"level": "info", "data": "progress"},
                    }
                    wrong_id = {
                        "jsonrpc": "2.0",
                        "id": int(mid) + 100000 if isinstance(mid, int) else 999999,
                        "result": {
                            "content": [{"type": "text", "text": "wrong-id"}],
                            "isError": False,
                        },
                    }
                    full = json.dumps(
                        {"jsonrpc": "2.0", "id": mid, "result": result},
                        ensure_ascii=False,
                    )
                    split_at = full.index('"result"')
                    part1, part2 = full[:split_at], full[split_at:]
                    events = [
                        ": keep-alive comment\n\n",
                        "event: message\ndata: "
                        + json.dumps(notify, ensure_ascii=False)
                        + "\n\n",
                        "event: message\ndata: "
                        + json.dumps(wrong_id, ensure_ascii=False)
                        + "\n\n",
                        # Matching response split across two data lines.
                        "event: message\ndata: "
                        + part1
                        + "\ndata: "
                        + part2
                        + "\n\n",
                    ]
                    self._send_sse(
                        events, extra_headers={"Mcp-Session-Id": SESSION_ID}
                    )
                    return
                result = {
                    "content": [{"type": "text", "text": "json:" + text}],
                    "isError": False,
                }
                self._send_json(
                    200, {"jsonrpc": "2.0", "id": mid, "result": result}
                )
                return
            if mid is not None:
                self._send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "error": {"code": -32601, "message": "Method not found"},
                    },
                )
            else:
                self._send_json(202, None)

    return Handler


class _HttpHandle:
    def __init__(self, server, thread, state):
        self.server = server
        self.thread = thread
        self.state = state
        self.port = server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"

    @property
    def requests(self):
        with self.state.lock:
            return [dict(item) for item in self.state.requests]

    def stop(self):
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass
        try:
            self.thread.join(timeout=2.0)
        except Exception:
            pass


@pytest.fixture
def make_http_server():
    handles = []

    def _make(negotiated_version="2025-03-26", fail_initialized=0, fail_initialize=0):
        state = _HttpState(
            negotiated_version,
            fail_initialized=fail_initialized,
            fail_initialize=fail_initialize,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        thread.start()
        handle = _HttpHandle(server, thread, state)
        handles.append(handle)
        return handle

    yield _make
    for handle in handles:
        handle.stop()


# --------------------------------------------------------------------------- HTTP tests


def test_http_json_session_protocol_headers_and_tools_call(make_http_server):
    handle = make_http_server(negotiated_version="2025-03-26")
    url = handle.base_url + "/json"
    transport = StreamableHttpTransport(
        url,
        headers={"X-Test-Header": "dummy-value"},
        timeout_s=5.0,
        scope_entries=[f"127.0.0.1:{handle.port}"],
        allow_unscoped=False,
    )
    try:
        assert transport.is_alive is False
        assert transport.stderr_text == ""
        first = transport.start()
        assert first["protocolVersion"] == "2025-03-26"
        assert transport.protocol_version == "2025-03-26"
        assert transport.server_info == {"name": "fake-http", "version": "2.0"}
        assert transport.is_alive is True

        # start() caches initialization: no second initialize request.
        assert transport.start()["protocolVersion"] == "2025-03-26"

        listed = transport.request("tools/list")
        assert {tool["name"] for tool in listed["tools"]} >= {
            "echo",
            "sse_echo",
            "rpc_error",
        }
        called = transport.request(
            "tools/call", {"name": "echo", "arguments": {"text": "hello"}}
        )
        assert called["content"][0]["text"] == "json:hello"

        # notify accepts a 202/empty response.
        transport.notify("notifications/custom", {"k": "v"})

        with pytest.raises(McpTransportError) as excinfo:
            transport.request("tools/call", {"name": "rpc_error", "arguments": {}})
        assert str(excinfo.value) == "tools/call failed: [-32601] tool exploded"
    finally:
        transport.close()
    assert transport.is_alive is False

    requests = handle.requests
    posts = [r for r in requests if r["method"] == "POST" and isinstance(r["body"], dict)]
    assert [r["body"].get("method") for r in posts].count("initialize") == 1

    init_req = next(r for r in posts if r["body"].get("method") == "initialize")
    assert init_req["headers"].get("accept") == "application/json, text/event-stream"
    assert init_req["headers"].get("content-type") == "application/json"
    assert init_req["headers"].get("x-test-header") == "dummy-value"
    assert init_req["body"]["params"]["protocolVersion"] == PROTOCOL_VERSION
    assert init_req["body"]["params"]["clientInfo"]["name"] == "mini-cochise"

    # After initialize: negotiated protocol version and captured session id.
    post_init = [
        r
        for r in posts
        if r["body"].get("method")
        in {
            "notifications/initialized",
            "notifications/custom",
            "tools/list",
            "tools/call",
        }
    ]
    assert {r["body"].get("method") for r in post_init} >= {
        "notifications/initialized",
        "notifications/custom",
        "tools/list",
        "tools/call",
    }
    for record in post_init:
        headers = record["headers"]
        assert headers.get("accept") == "application/json, text/event-stream"
        assert headers.get("content-type") == "application/json"
        assert headers.get("mcp-protocol-version") == "2025-03-26"
        assert headers.get("mcp-session-id") == SESSION_ID
        assert headers.get("x-test-header") == "dummy-value"

    initialized = next(
        r for r in posts if r["body"].get("method") == "notifications/initialized"
    )
    assert "id" not in initialized["body"]

    deletes = [r for r in requests if r["method"] == "DELETE"]
    assert len(deletes) == 1
    assert deletes[0]["path"] == "/json"
    assert deletes[0]["headers"].get("mcp-session-id") == SESSION_ID


def test_http_sse_multiline_chunked_response(make_http_server):
    handle = make_http_server(negotiated_version="2025-06-18")
    transport = StreamableHttpTransport(
        handle.base_url + "/sse",
        timeout_s=5.0,
        scope_entries=["127.0.0.1"],
        allow_unscoped=False,
    )
    try:
        transport.start()
        result = transport.request(
            "tools/call", {"name": "sse_echo", "arguments": {"text": "chunked"}}
        )
        assert result == {
            "content": [{"type": "text", "text": "sse:chunked"}],
            "isError": False,
        }
        listed = transport.request("tools/list")
        assert any(tool["name"] == "echo" for tool in listed["tools"])
    finally:
        transport.close()

    posts = [r for r in handle.requests if r["method"] == "POST" and isinstance(r["body"], dict)]
    calls = [r for r in posts if r["body"].get("method") == "tools/call"]
    assert calls and calls[0]["body"]["params"]["name"] == "sse_echo"
    post_init = [r for r in posts if r["body"].get("method") != "initialize"]
    assert post_init
    for record in post_init:
        assert record["headers"].get("mcp-protocol-version") == "2025-06-18"
        assert record["headers"].get("mcp-session-id") == SESSION_ID


def test_http_scope_enforcement_and_allow_unscoped(make_http_server):
    handle = make_http_server()
    url = handle.base_url + "/json"

    blocked = StreamableHttpTransport(
        url, timeout_s=5.0, scope_entries=None, allow_unscoped=False
    )
    with pytest.raises(McpTransportError) as excinfo:
        blocked.start()
    assert str(excinfo.value) == "MCP URL is outside the session scope"
    blocked.close()
    assert handle.requests == []

    blocked_other = StreamableHttpTransport(
        url, timeout_s=5.0, scope_entries=["198.51.100.7"], allow_unscoped=False
    )
    with pytest.raises(McpTransportError) as excinfo2:
        blocked_other.start()
    assert str(excinfo2.value) == "MCP URL is outside the session scope"
    blocked_other.close()
    assert handle.requests == []

    allowed = StreamableHttpTransport(
        url, timeout_s=5.0, scope_entries=None, allow_unscoped=True
    )
    try:
        allowed.start()
        out = allowed.request(
            "tools/call", {"name": "echo", "arguments": {"text": "unscoped"}}
        )
        assert out["content"][0]["text"] == "json:unscoped"
    finally:
        allowed.close()

    in_scope = StreamableHttpTransport(
        url,
        timeout_s=5.0,
        scope_entries=[f"127.0.0.1:{handle.port}"],
        allow_unscoped=False,
    )
    try:
        in_scope.start()
        out = in_scope.request(
            "tools/call", {"name": "echo", "arguments": {"text": "scoped"}}
        )
        assert out["content"][0]["text"] == "json:scoped"
    finally:
        in_scope.close()


def test_http_non_2xx_and_redirect_errors(make_http_server):
    handle = make_http_server()
    boom = StreamableHttpTransport(
        handle.base_url + "/boom", timeout_s=5.0, allow_unscoped=True
    )
    with pytest.raises(McpTransportError) as excinfo:
        boom.start()
    message = str(excinfo.value)
    assert "503" in message
    assert "backend unavailable" in message
    assert "truncated" in message
    assert len(message) < 600
    boom.close()

    redirect = StreamableHttpTransport(
        handle.base_url + "/redirect", timeout_s=5.0, allow_unscoped=True
    )
    with pytest.raises(McpTransportError) as excinfo2:
        redirect.start()
    assert "302" in str(excinfo2.value)
    redirect.close()
    paths = [r["path"] for r in handle.requests]
    assert "/redirect" in paths
    assert "/json" not in paths


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://127.0.0.1/mcp",
        "http://user:pass@127.0.0.1/mcp",
        "http://127.0.0.1/mcp#frag",
        "not-a-url",
        "",
    ],
)
def test_http_url_validation_rejects_bad_urls(bad_url):
    with pytest.raises(McpTransportError) as excinfo:
        StreamableHttpTransport(bad_url, allow_unscoped=True)
    assert "pass" not in str(excinfo.value)


# --------------------------------------------------------------------------- hardening regressions


def test_sse_parser_keeps_unicode_line_separators_and_strips_bom():
    payload = json.dumps({"value": "a\u2028b\u2029c"}, ensure_ascii=False)
    events = list(transport_mod._iter_sse_data("\ufeffdata: " + payload + "\n\n"))
    assert len(events) == 1
    assert json.loads(events[0]) == {"value": "a\u2028b\u2029c"}
    assert list(transport_mod._iter_sse_data("data: a\r\ndata: b\r\n\r\n")) == ["a\nb"]
    assert list(transport_mod._iter_sse_data("data: x\r\rdata: y\r\r")) == ["x", "y"]


def test_http_sse_echo_preserves_unicode_line_separators(make_http_server):
    handle = make_http_server(negotiated_version="2025-06-18")
    transport = StreamableHttpTransport(
        handle.base_url + "/sse", timeout_s=5.0, allow_unscoped=True
    )
    try:
        transport.start()
        text = "head\u2028mid\u2029tail"
        result = transport.request(
            "tools/call", {"name": "sse_echo", "arguments": {"text": text}}
        )
        assert result["content"][0]["text"] == "sse:" + text
    finally:
        transport.close()


class _FakeHttpResponse:
    def __init__(self, content_type, text):
        self.headers = {"content-type": content_type}
        self.text = text


def test_http_response_id_matching_rejects_bool_and_float_ids():
    transport = StreamableHttpTransport(
        "http://127.0.0.1:1/json", timeout_s=2.0, allow_unscoped=True
    )
    try:
        bodies = [
            (
                "application/json",
                json.dumps({"jsonrpc": "2.0", "id": True, "result": {"ok": True}}),
                "does not match",
            ),
            (
                "application/json",
                json.dumps({"jsonrpc": "2.0", "id": 1.0, "result": {"ok": True}}),
                "does not match",
            ),
            (
                "text/event-stream",
                "data: "
                + json.dumps({"jsonrpc": "2.0", "id": True, "result": {"ok": True}})
                + "\n\n",
                "without a response",
            ),
        ]
        for content_type, body, expected in bodies:
            with pytest.raises(McpTransportError) as excinfo:
                transport._extract_response(
                    _FakeHttpResponse(content_type, body), 1, "tools/call"
                )
            assert expected in str(excinfo.value)
        # A proper integer id still matches.
        message = transport._extract_response(
            _FakeHttpResponse(
                "application/json",
                json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}),
            ),
            1,
            "tools/call",
        )
        assert message["result"] == {"ok": True}
    finally:
        transport.close()


def test_http_start_retry_drops_stale_session_id_after_initialized_failure(
    make_http_server,
):
    handle = make_http_server(fail_initialized=1)
    url = handle.base_url + "/json"
    transport = StreamableHttpTransport(url, timeout_s=5.0, allow_unscoped=True)
    try:
        with pytest.raises(McpTransportError) as excinfo:
            transport.start()
        assert "500" in str(excinfo.value)
        assert transport.is_alive is False
        # The session id issued by initialize must not leak into the retry.
        assert transport.session_id is None
        result = transport.start()
        assert result["protocolVersion"] == "2025-03-26"
        assert transport.session_id == SESSION_ID
        out = transport.request(
            "tools/call", {"name": "echo", "arguments": {"text": "retry"}}
        )
        assert out["content"][0]["text"] == "json:retry"
    finally:
        transport.close()
    posts = [
        r
        for r in handle.requests
        if r["method"] == "POST" and isinstance(r["body"], dict)
    ]
    inits = [r for r in posts if r["body"].get("method") == "initialize"]
    assert len(inits) == 2
    assert all("mcp-session-id" not in r["headers"] for r in inits)


def test_http_close_idempotent_post_close_errors_and_pre_cancelled_request(
    make_http_server,
):
    handle = make_http_server()
    transport = StreamableHttpTransport(
        handle.base_url + "/json", timeout_s=5.0, allow_unscoped=True
    )
    transport.start()
    stop = threading.Event()
    stop.set()
    with pytest.raises(McpTransportError) as excinfo:
        transport.request("tools/list", stop_event=stop)
    assert str(excinfo.value) == "stopped"
    transport.close()
    transport.close()
    assert transport._client is None
    with pytest.raises(McpTransportError) as excinfo2:
        transport.request("tools/list")
    assert "closed" in str(excinfo2.value)
    deletes = [r for r in handle.requests if r["method"] == "DELETE"]
    assert len(deletes) == 1


def test_http_failed_initialize_drops_session_id_and_retries_clean(make_http_server):
    handle = make_http_server(fail_initialize=1)
    transport = StreamableHttpTransport(
        handle.base_url + "/json", timeout_s=5.0, allow_unscoped=True
    )
    try:
        with pytest.raises(McpTransportError) as excinfo:
            transport.start()
        assert "initialize failed" in str(excinfo.value)
        assert "init failed" in str(excinfo.value)
        # The session id from the failed initialize response must not leak
        # into the retried initialize request.
        assert transport.session_id is None
        assert transport.is_alive is False
        result = transport.start()
        assert result["protocolVersion"] == "2025-03-26"
        out = transport.request(
            "tools/call", {"name": "echo", "arguments": {"text": "clean"}}
        )
        assert out["content"][0]["text"] == "json:clean"
    finally:
        transport.close()
    posts = [
        r
        for r in handle.requests
        if r["method"] == "POST" and isinstance(r["body"], dict)
    ]
    inits = [r for r in posts if r["body"].get("method") == "initialize"]
    assert len(inits) == 2
    assert all("mcp-session-id" not in r["headers"] for r in inits)


def test_protocol_version_from_server_is_sanitized():
    assert transport_mod._clean_protocol_version("2025-11-25") == "2025-11-25"
    assert transport_mod._clean_protocol_version("2025-06-18\r\nX: y") == PROTOCOL_VERSION
    assert transport_mod._clean_protocol_version("has space") == PROTOCOL_VERSION
    assert transport_mod._clean_protocol_version(None) == PROTOCOL_VERSION
    assert transport_mod._clean_protocol_version("9" * 100) == PROTOCOL_VERSION


def test_container_command_does_not_interpolate_args_or_env_into_shell():
    args = ["a b", "$(touch /tmp/pwned)", "it's", 'q"uote', "; rm -rf /"]
    env_value = "v; echo hacked $(id)"
    transport = StdioTransport(
        "python3",
        args,
        env={"TOKEN": env_value},
        runtime="container",
        container="attacker-session-1",
        workspace="/workspace",
    )
    cmd, _pidfile = transport._build_command()
    assert cmd[:5] == ["docker", "exec", "-i", "-w", "/workspace"]
    assert cmd[5:7] == ["-e", f"TOKEN={env_value}"]
    assert cmd[7] == "attacker-session-1"
    assert cmd[8:10] == ["sh", "-c"]
    script = cmd[10]
    assert cmd[11] == "sh"
    assert cmd[12:] == ["python3", *args]
    assert re.fullmatch(
        r'echo \$\$ > /tmp/\.mcp-[0-9a-f]{32}\.pid; exec "\$@"', script
    )
    assert "pwned" not in script and "TOKEN" not in script and env_value not in script
    transport.close()


def test_container_probe_mounts_workspace_read_only_and_resolves_relative_path(
    tmp_path, monkeypatch
):
    workspace = tmp_path / "probe ws"
    workspace.mkdir()
    transport = StdioTransport(
        "python3",
        ["/workspace/server.py"],
        env={"EMPTY": ""},
        runtime="container",
        container=None,
        probe_image="img:1",
        probe_host_workspace=str(workspace),
    )
    cmd, pidfile = transport._build_command()
    assert pidfile is None
    flags = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=64m",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]
    assert cmd[:13] == flags
    assert cmd[13:17] == [
        "-v",
        f"{workspace}:/workspace:ro",
        "-w",
        "/workspace",
    ]
    assert cmd[17:] == [
        "-e",
        "EMPTY=",
        "img:1",
        "python3",
        "/workspace/server.py",
    ]
    transport.close()

    monkeypatch.chdir(tmp_path)
    relative = StdioTransport(
        "python3",
        ["server.py"],
        runtime="container",
        container=None,
        probe_image="img:1",
        probe_host_workspace="probe ws",
    )
    cmd2, _ = relative._build_command()
    mount = cmd2[cmd2.index("-v") + 1]
    assert mount.endswith(":/workspace:ro")
    assert Path(mount[: -len(":/workspace:ro")]).resolve() == workspace.resolve()
    relative.close()


def test_transport_constructor_validation():
    with pytest.raises(ValueError):
        StdioTransport("python3", [], env={"BAD-KEY": "x"}, runtime="host")
    with pytest.raises(ValueError):
        StdioTransport("python3", [], env={"A": "x", "B": "a\x00b"}, runtime="host")
    with pytest.raises(ValueError):
        StdioTransport("python3", [], timeout_s=0, runtime="host")
    with pytest.raises(ValueError):
        StdioTransport("python3", [], timeout_s=float("nan"), runtime="host")
    with pytest.raises(ValueError):
        StdioTransport(
            "python3",
            [],
            runtime="container",
            container="--privileged",
            probe_image="img:1",
        )
    with pytest.raises(ValueError):
        StdioTransport("python3", [], runtime="container", probe_image="--privileged")
    with pytest.raises(ValueError):
        StreamableHttpTransport(
            "http://127.0.0.1:1/mcp", headers={"X-Test": "a\r\nb"}, allow_unscoped=True
        )
    with pytest.raises(ValueError):
        StreamableHttpTransport(
            "http://127.0.0.1:1/mcp", headers={"Bad Name": "v"}, allow_unscoped=True
        )
    with pytest.raises(ValueError):
        StreamableHttpTransport(
            "http://127.0.0.1:1/mcp", timeout_s=float("nan"), allow_unscoped=True
        )


BOUNDED_STDIO_SERVER = r'''
import json
import sys


def send_raw(data):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def send(obj):
    send_raw((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))


for raw in sys.stdin.buffer:
    line = raw.decode("utf-8", errors="replace").strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "serverInfo": {"name": "bounded", "version": "1"},
        }})
    elif method == "tools/call":
        name = (msg.get("params") or {}).get("name")
        if name == "flood":
            send({"jsonrpc": "2.0", "method": "notifications/progress",
                  "params": {"blob": "A" * 2000}})
            big = "B" * 9000
            send_raw(('{"jsonrpc": "2.0", "id": 999999, "result": {"content": '
                      '[{"type": "text", "text": "' + big + '"}]}}\n').encode("utf-8"))
            sys.stderr.write("E" * 50000 + "\n")
            sys.stderr.write("stderr-tail\n")
            sys.stderr.flush()
            send({"jsonrpc": "2.0", "id": mid,
                  "result": {"content": [{"type": "text", "text": "flood-ok"}]}})
        elif name == "many":
            for index in range(260):
                send({"jsonrpc": "2.0", "method": "notifications/message",
                      "params": {"i": index}})
            send({"jsonrpc": "2.0", "id": mid,
                  "result": {"content": [{"type": "text", "text": "many-ok"}]}})
'''


def test_stdio_bounds_stderr_notifications_and_overlong_lines(tmp_path):
    script = tmp_path / "bounded_stdio_mcp.py"
    script.write_text(BOUNDED_STDIO_SERVER, encoding="utf-8")
    transport = StdioTransport(
        sys.executable, [str(script)], timeout_s=5.0, runtime="host"
    )
    transport.max_stdout_line_bytes = 4096
    transport.max_stderr_line_bytes = 8192
    transport.max_notification_chars = 1000
    try:
        transport.start()
        out = transport.request("tools/call", {"name": "flood", "arguments": {}})
        assert out["content"][0]["text"] == "flood-ok"
        assert _wait_until(lambda: "stderr-tail" in transport.stderr_text)
        lines = transport.stderr_text.split("\n")
        assert all(len(line) <= transport_mod.STDERR_MAX_LINE_CHARS for line in lines)
        assert any("truncated" in line for line in lines)
        notes = transport.notifications
        assert notes and notes[0]["method"] == "notifications/progress"
        assert notes[0].get("_truncated") is True
        assert len(json.dumps(notes[0], ensure_ascii=False)) <= 1000

        many = transport.request("tools/call", {"name": "many", "arguments": {}})
        assert many["content"][0]["text"] == "many-ok"
        queued = transport.notifications
        assert len(queued) == transport_mod.NOTIFICATION_QUEUE_MAX
        assert queued[-1]["params"]["i"] == 259
        drained = transport.drain_notifications()
        assert len(drained) == transport_mod.NOTIFICATION_QUEUE_MAX
        assert transport.notifications == []
    finally:
        transport.close()


class _FakePipeProc:
    """Process stand-in whose stdout reaches EOF while poll() stays alive."""

    def __init__(self, stdout_bytes):
        self.stdout = io.BytesIO(stdout_bytes)
        self.stderr = io.BytesIO(b"")
        self.stdin = io.BytesIO()
        self.pid = 4242

    def poll(self):
        return None


def test_stdio_stdout_eof_marks_dead_and_fails_pending_fast():
    response = (
        json.dumps({"jsonrpc": "2.0", "id": 5, "result": {"ok": True}}) + "\n"
    ).encode("utf-8")
    proc = _FakePipeProc(response)
    transport = StdioTransport(
        "python3", [], timeout_s=6.0, runtime="host"
    )
    pending = transport_mod._Pending()
    with transport._pending_lock:
        transport._pending[5] = pending
    transport._proc = proc
    transport._started = True
    try:
        # Before the reader finishes the process looks alive.
        assert transport.is_alive is True
        transport._stdout_loop(proc)
        # The pending response was dispatched before EOF...
        assert pending.event.is_set()
        assert pending.response == {"jsonrpc": "2.0", "id": 5, "result": {"ok": True}}
        assert pending.error is None
        # ...but a closed stdout means no further response can ever arrive.
        assert transport.is_alive is False
        started = time.monotonic()
        with pytest.raises(McpTransportError) as excinfo:
            transport.request("tools/list")
        assert time.monotonic() - started < 1.0
        assert "stdout" in str(excinfo.value).lower()
        leftover = transport_mod._Pending()
        with transport._pending_lock:
            transport._pending[6] = leftover
        transport._stdout_loop(_FakePipeProc(b""))
        assert leftover.event.is_set()
        assert leftover.error == "MCP server closed stdout"
    finally:
        transport._proc = None
        transport.close()
