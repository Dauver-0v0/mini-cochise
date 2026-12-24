"""MCP 0.6.3 transports: persistent stdio (host/container) and Streamable HTTP.

The module is deliberately self-contained.  It knows nothing about MCP server
configuration persistence, secret storage, tool policy or result truncation:
callers create one transport per logical connection, call :meth:`start` once
(``initialize`` + ``notifications/initialized``), then issue ``request`` /
``notify`` calls and finally :meth:`close`.

Never log or print request headers / environment values from this module.
Error strings are redacted by the caller where needed.
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import subprocess
import threading
import time
from collections import deque
from typing import Any, Iterator, Sequence
from urllib.parse import urlsplit

import httpx

from .tools.scope import is_url_in_scope

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "mini-cochise", "version": "0.6.4"}

STDERR_MAX_LINES = 500
STDERR_MAX_LINE_CHARS = 4000
STDERR_MAX_LINE_BYTES = 16 * 1024
STDOUT_MAX_LINE_BYTES = 16 * 1024 * 1024
NOTIFICATION_QUEUE_MAX = 200
NOTIFICATION_MAX_CHARS = 4000
HTTP_MAX_RESPONSE_BYTES = 8 * 1024 * 1024

_ERROR_BODY_LIMIT = 400
_DETAIL_LIMIT = 600
_POLL_INTERVAL_S = 0.05
_CONTAINER_STDIN_GRACE_S = 0.5
_CONTAINER_CLEANUP_TIMEOUT_S = 5.0

_CONTROLLED_HTTP_HEADERS = frozenset(
    {"accept", "content-type", "mcp-protocol-version", "mcp-session-id"}
)
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTAINER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_SSE_LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")

# Host MCP servers get only operating-system essentials plus their explicitly
# configured env.  Provider keys, GITHUB_TOKEN, MINI_COCHISE_* and other
# backend secrets must not leak into a third-party host process.
_HOST_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "COMSPEC",
        "WINDIR",
        "SYSTEMDRIVE",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "HOMEDRIVE",
        "HOMEPATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TERM",
        "USERNAME",
        "USERDOMAIN",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "OS",
    }
)


def _host_child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    inherited: dict[str, str] = {}
    for key, value in os.environ.items():
        if key.upper() in _HOST_ENV_ALLOWLIST:
            inherited[key] = value
    inherited.update(extra or {})
    return inherited


class McpTransportError(RuntimeError):
    """Transport or JSON-RPC protocol failure while talking to an MCP server."""


class _BoundedHttpResponse:
    """Minimal response view used by ``_extract_response`` after bounded read."""

    __slots__ = ("status_code", "headers", "text")

    def __init__(self, status_code: int, headers: Any, text: str) -> None:
        self.status_code = status_code
        self.headers = headers
        self.text = text


def _truncate_text(text: str, limit: int) -> str:
    if not isinstance(text, str):
        text = str(text or "")
    if len(text) <= limit:
        return text
    marker = "...[truncated]"
    if limit <= len(marker):
        return text[:limit]
    return text[: limit - len(marker)] + marker


def _jsonrpc_error_text(error: Any) -> str:
    if isinstance(error, dict):
        message = error.get("message")
        code = error.get("code")
        if message is not None and code is not None:
            return f"[{code}] {message}"
        if message is not None:
            return str(message)
        if code is not None:
            return f"[{code}]"
    return str(error)


def _is_stopped(stop_event: Any) -> bool:
    if stop_event is None:
        return False
    checker = getattr(stop_event, "is_set", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            return False
    if callable(stop_event):
        try:
            return bool(stop_event())
        except Exception:
            return False
    return False


def _clean_protocol_version(value: Any) -> str:
    """Accept only a printable token-like protocol version from the server."""

    if isinstance(value, str):
        text = value.strip()
        if _VERSION_RE.fullmatch(text):
            return text
    return PROTOCOL_VERSION


def _is_jsonrpc_id(value: Any) -> bool:
    """JSON-RPC ids are integers here; ``True`` must not match id ``1``."""

    return isinstance(value, int) and not isinstance(value, bool)


def _id_matches(value: Any, expected: int) -> bool:
    return _is_jsonrpc_id(value) and value == expected


def _read_bounded_line(stream: Any, limit: int) -> tuple[bytes, bool] | None:
    """Read one newline-terminated line without letting it grow past ``limit``.

    Returns ``None`` on EOF, otherwise ``(raw_without_newline, truncated)``.
    Overlong lines are drained up to the next newline/EOF and reported as
    truncated so callers can drop or shrink them instead of buffering
    unbounded untrusted output in memory.
    """

    limit = max(1, int(limit))
    raw = stream.readline(limit + 1)
    if not raw:
        return None
    if len(raw) <= limit or raw.endswith(b"\n"):
        if raw.endswith(b"\n"):
            raw = raw[:-1]
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        return raw, False
    # The line is longer than ``limit``; discard the remainder of the line.
    while True:
        extra = stream.readline(limit + 1)
        if not extra or extra.endswith(b"\n"):
            break
    return raw, True


def _bound_notification(message: dict[str, Any], limit: int) -> dict[str, Any]:
    """Keep the in-memory notification queue bounded in bytes as well as count."""

    try:
        serialized = json.dumps(message, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        serialized = str(message)
    if len(serialized) <= limit:
        return dict(message)
    preview_limit = max(200, limit - 200)
    return {
        "jsonrpc": "2.0",
        "method": str(message.get("method") or "")[:200],
        "_truncated": True,
        "preview": _truncate_text(serialized, preview_limit),
    }


def _creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def _iter_sse_data(text: str) -> Iterator[str]:
    """Yield decoded ``data`` payloads from a ``text/event-stream`` body.

    Consecutive ``data:`` lines in one event are joined with ``\\n``; comments
    and non-data fields are ignored.  Works for chunked HTTP responses because
    the caller decodes the complete body first.
    """

    data_lines: list[str] = []
    if text.startswith("\ufeff"):
        text = text[1:]
    # Split strictly on SSE line endings; str.splitlines() would also split on
    # characters such as U+2028 that may legally appear inside JSON strings.
    for raw_line in _SSE_LINE_SPLIT_RE.split(text):
        if raw_line == "":
            if data_lines:
                yield "\n".join(data_lines)
                data_lines = []
            continue
        if raw_line.startswith(":"):
            continue
        field, sep, value = raw_line.partition(":")
        if not sep:
            field, value = raw_line, ""
        elif value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
    if data_lines:
        yield "\n".join(data_lines)


def _iter_json_messages(data: str) -> Iterator[dict[str, Any]]:
    try:
        parsed = json.loads(data)
    except (TypeError, ValueError):
        return
    items = parsed if isinstance(parsed, list) else [parsed]
    for item in items:
        if isinstance(item, dict):
            yield item


def _validate_http_url(url: Any) -> str:
    if not isinstance(url, str):
        raise McpTransportError("MCP URL must be an http(s) URL")
    text = url.strip()
    if not text or any(ch.isspace() for ch in text):
        raise McpTransportError("MCP URL must be an http(s) URL without whitespace")
    if any(ord(ch) < 32 for ch in text) or "\\" in text:
        raise McpTransportError("MCP URL contains invalid characters")
    if "#" in text:
        raise McpTransportError("MCP URL must not contain a fragment")
    try:
        parts = urlsplit(text)
        hostname = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise McpTransportError("MCP URL is not valid") from exc
    if parts.scheme.lower() not in {"http", "https"} or not hostname:
        raise McpTransportError("MCP URL must use http or https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise McpTransportError("MCP URL must not contain credentials")
    return text


# --------------------------------------------------------------------------- stdio / container


class _Pending:
    __slots__ = ("event", "response", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.response: dict[str, Any] | None = None
        self.error: str | None = None


class StdioTransport:
    """Persistent newline-delimited JSON-RPC 2.0 transport over stdio.

    ``runtime="host"`` runs ``[command, *args]`` directly with the configured
    environment overlaid on a minimal allowlisted host environment (system
    PATH/temp/locale variables only; backend secrets are not inherited).
    ``runtime="container"`` either
    joins a live session container with ``docker exec -i`` (persistent, with a
    PIDFILE based TERM/KILL cleanup on close) or, when no container is given,
    runs a locked-down one-shot ``docker run`` probe using ``probe_image``.
    """

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
        timeout_s: float = 30.0,
        runtime: str = "host",
        container: str | None = None,
        workspace: str = "/workspace",
        probe_image: str | None = None,
        probe_host_workspace: str | None = None,
    ) -> None:
        if runtime not in {"host", "container"}:
            raise ValueError("runtime must be 'host' or 'container'")
        if not isinstance(command, str) or not command:
            raise ValueError("command is required")
        try:
            timeout_value = float(timeout_s)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout_s must be a positive number") from exc
        if not math.isfinite(timeout_value) or timeout_value <= 0:
            raise ValueError("timeout_s must be a positive number")
        clean_env: dict[str, str] = {}
        for raw_key, raw_value in (env or {}).items():
            key = str(raw_key)
            if not _ENV_KEY_RE.fullmatch(key):
                raise ValueError(f"invalid env key: {raw_key!r}")
            value = str(raw_value)
            if "\x00" in value:
                raise ValueError(f"env value for {key} must not contain NUL bytes")
            clean_env[key] = value
        clean_container = str(container) if container else None
        if clean_container and not _CONTAINER_NAME_RE.fullmatch(clean_container):
            raise ValueError("container must be a valid container name")
        clean_workspace = str(workspace or "/workspace")
        if any(ch in clean_workspace for ch in ("\x00", "\r", "\n")):
            raise ValueError("workspace contains invalid control characters")
        clean_probe_image = str(probe_image) if probe_image else None
        if clean_probe_image and not _IMAGE_RE.fullmatch(clean_probe_image):
            raise ValueError("probe_image must be a valid image reference")
        clean_probe_workspace: str | None = None
        if probe_host_workspace:
            raw_workspace = str(probe_host_workspace)
            if any(ch in raw_workspace for ch in ("\x00", "\r", "\n")):
                raise ValueError("probe_host_workspace contains invalid characters")
            clean_probe_workspace = os.path.abspath(os.path.expanduser(raw_workspace))
        self.command = command
        self.args = [str(item) for item in (args or [])]
        self.env = clean_env
        self.timeout_s = timeout_value
        self.runtime = runtime
        self.container = clean_container
        self.workspace = clean_workspace
        self.probe_image = clean_probe_image
        self.probe_host_workspace = clean_probe_workspace

        # Memory bounds for untrusted server output (tests may shrink these).
        self.max_stdout_line_bytes = STDOUT_MAX_LINE_BYTES
        self.max_stderr_line_bytes = STDERR_MAX_LINE_BYTES
        self.max_notification_chars = NOTIFICATION_MAX_CHARS

        self._proc: subprocess.Popen | None = None
        self._pidfile: str | None = None
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stdout_closed = False

        self._state_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stderr_lock = threading.Lock()
        self._notifications_lock = threading.Lock()

        self._pending: dict[Any, _Pending] = {}
        self._stderr_lines: deque[str] = deque(maxlen=STDERR_MAX_LINES)
        self._notifications: deque[dict[str, Any]] = deque(
            maxlen=NOTIFICATION_QUEUE_MAX
        )
        self._next_id = 0
        self._started = False
        self._closed = False
        self._initialize_result: dict[str, Any] = {}
        self._protocol_version = PROTOCOL_VERSION
        self._server_info: dict[str, Any] = {}

    # ------------------------------------------------------------------ properties
    @property
    def pid(self) -> int | None:
        proc = self._proc
        return proc.pid if proc is not None else None

    @property
    def is_alive(self) -> bool:
        proc = self._proc
        return bool(
            not self._closed
            and not self._stdout_closed
            and proc is not None
            and proc.poll() is None
        )

    @property
    def stderr_text(self) -> str:
        with self._stderr_lock:
            return "\n".join(self._stderr_lines)

    @property
    def notifications(self) -> list[dict[str, Any]]:
        with self._notifications_lock:
            return [dict(item) for item in self._notifications]

    def drain_notifications(self) -> list[dict[str, Any]]:
        with self._notifications_lock:
            items = [dict(item) for item in self._notifications]
            self._notifications.clear()
            return items

    @property
    def protocol_version(self) -> str:
        return self._protocol_version

    @property
    def server_info(self) -> dict[str, Any]:
        return dict(self._server_info)

    # ------------------------------------------------------------------ command construction
    def _build_command(self) -> tuple[list[str], str | None]:
        if self.runtime == "host":
            return [self.command, *self.args], None

        env_args: list[str] = []
        for key, value in self.env.items():
            env_args.extend(["-e", f"{key}={value}"])

        if self.container:
            # Unpredictable, /tmp-only PID file; generated fresh for every spawn.
            pidfile = f"/tmp/.mcp-{secrets.token_hex(16)}.pid"
            script = f'echo $$ > {pidfile}; exec "$@"'
            cmd = [
                "docker",
                "exec",
                "-i",
                "-w",
                self.workspace,
                *env_args,
                self.container,
                "sh",
                "-c",
                script,
                "sh",
                self.command,
                *self.args,
            ]
            return cmd, pidfile

        if not self.probe_image:
            raise McpTransportError(
                "probe_image is required for runtime='container' without a session container"
            )
        cmd = [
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
            *(
                [
                    "-v",
                    f"{self.probe_host_workspace}:/workspace:ro",
                    "-w",
                    "/workspace",
                ]
                if self.probe_host_workspace
                else []
            ),
            *env_args,
            self.probe_image,
            self.command,
            *self.args,
        ]
        return cmd, None

    # ------------------------------------------------------------------ process lifecycle
    def _spawn_locked(self) -> None:
        cmd, pidfile = self._build_command()
        proc_env = _host_child_env(self.env) if self.runtime == "host" else dict(os.environ)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=proc_env,
                shell=False,
                creationflags=_creation_flags(),
            )
        except FileNotFoundError as exc:
            raise McpTransportError(
                f"MCP server command not found: {cmd[0]}"
            ) from exc
        except PermissionError as exc:
            raise McpTransportError(
                f"MCP server command is not executable: {cmd[0]}"
            ) from exc
        except OSError as exc:
            raise McpTransportError(
                f"failed to start MCP server '{cmd[0]}': {exc}"
            ) from exc
        self._proc = proc
        self._pidfile = pidfile
        self._stdout_thread = threading.Thread(
            target=self._stdout_loop,
            args=(proc,),
            name="mcp-stdio-stdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._stderr_loop,
            args=(proc,),
            name="mcp-stdio-stderr",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    # ------------------------------------------------------------------ reader threads
    def _stdout_loop(self, proc: Any) -> None:
        stream = proc.stdout
        limit = max(1024, int(self.max_stdout_line_bytes))
        try:
            if stream is not None:
                while True:
                    line_info = _read_bounded_line(stream, limit)
                    if line_info is None:
                        break
                    raw, truncated = line_info
                    if truncated:
                        # Untrusted overlong message: drop it instead of
                        # buffering an unbounded line in memory.
                        continue
                    text = raw.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        message = json.loads(text)
                    except ValueError:
                        continue
                    if not isinstance(message, dict):
                        continue
                    if "method" in message:
                        if "id" in message and message.get("id") is not None:
                            # Server-initiated request: we support no client methods.
                            self._write_payload(
                                {
                                    "jsonrpc": "2.0",
                                    "id": message.get("id"),
                                    "error": {
                                        "code": -32601,
                                        "message": "Method not found",
                                    },
                                },
                                best_effort=True,
                            )
                        else:
                            self._append_notification(message)
                        continue
                    if "id" in message and (
                        "result" in message or "error" in message
                    ):
                        msg_id = message.get("id")
                        if not _is_jsonrpc_id(msg_id):
                            continue
                        with self._pending_lock:
                            pending = self._pending.pop(msg_id, None)
                        if pending is not None:
                            pending.response = message
                            pending.event.set()
        except Exception:
            pass
        finally:
            exit_detail = ""
            try:
                code = proc.poll()
                if code is not None:
                    exit_detail = f" (exit code {code})"
            except Exception:
                pass
            self._stdout_closed = True
            self._fail_pending("MCP server closed stdout" + exit_detail)

    def _stderr_loop(self, proc: Any) -> None:
        stream = proc.stderr
        limit = max(1024, int(self.max_stderr_line_bytes))
        try:
            if stream is not None:
                while True:
                    line_info = _read_bounded_line(stream, limit)
                    if line_info is None:
                        break
                    raw, _truncated = line_info
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    line = _truncate_text(line, STDERR_MAX_LINE_CHARS)
                    with self._stderr_lock:
                        self._stderr_lines.append(line)
        except Exception:
            pass

    def _append_notification(self, message: dict[str, Any]) -> None:
        item = _bound_notification(message, max(200, int(self.max_notification_chars)))
        with self._notifications_lock:
            self._notifications.append(item)

    # ------------------------------------------------------------------ pending helpers
    def _fail_pending(self, message: str) -> None:
        with self._pending_lock:
            entries = list(self._pending.values())
            self._pending.clear()
        for entry in entries:
            if not entry.event.is_set():
                entry.error = message
                entry.event.set()

    def _detail(self) -> str:
        stderr = self.stderr_text
        if stderr:
            return f" (stderr: {_truncate_text(stderr, _DETAIL_LIMIT)})"
        proc = self._proc
        if proc is not None:
            try:
                code = proc.poll()
            except Exception:
                code = None
            if code is not None:
                return f" (exit code {code})"
        return ""

    # ------------------------------------------------------------------ io
    def _write_locked(self, payload: dict[str, Any]) -> None:
        if self._closed:
            raise McpTransportError("MCP transport is closed")
        if self._stdout_closed:
            raise McpTransportError("MCP server closed stdout" + self._detail())
        proc = self._proc
        if proc is None or proc.poll() is not None:
            raise McpTransportError(
                "MCP server process exited before request" + self._detail()
            )
        data = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        try:
            stdin = proc.stdin
            if stdin is None:
                raise ValueError("stdin is unavailable")
            stdin.write(data)
            stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise McpTransportError(
                f"MCP server stdin is closed: {exc}" + self._detail()
            ) from exc

    def _write_payload(
        self, payload: dict[str, Any], *, best_effort: bool = False
    ) -> None:
        try:
            with self._write_lock:
                self._write_locked(payload)
        except McpTransportError:
            if not best_effort:
                raise

    def _cancel_request(self, msg_id: Any, reason: str) -> None:
        self._write_payload(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": msg_id, "reason": reason},
            },
            best_effort=True,
        )

    # ------------------------------------------------------------------ public api
    def start(self, timeout_s: float | None = None) -> dict[str, Any]:
        with self._start_lock:
            with self._state_lock:
                if self._closed:
                    raise McpTransportError("MCP transport is closed")
                if self._started:
                    return dict(self._initialize_result)
                if self._proc is None:
                    self._spawn_locked()
                elif self._proc.poll() is not None:
                    raise McpTransportError(
                        "MCP server process exited before initialize" + self._detail()
                    )
            result = self._rpc(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": dict(CLIENT_INFO),
                },
                timeout_s=timeout_s,
            )
            if not isinstance(result, dict):
                raise McpTransportError("initialize failed: invalid result")
            version = result.get("protocolVersion")
            info = result.get("serverInfo")
            self._protocol_version = _clean_protocol_version(version)
            self._server_info = dict(info) if isinstance(info, dict) else {}
            self._initialize_result = dict(result)
            self._write_payload(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
            self._started = True
            return dict(result)

    def notify(self, method: str, params: dict | None = None) -> None:
        if self._closed:
            raise McpTransportError("MCP transport is closed")
        if not self._started:
            raise McpTransportError("MCP transport is not initialized")
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write_payload(payload)

    def request(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout_s: float | None = None,
        stop_event: Any = None,
    ) -> Any:
        if self._closed:
            raise McpTransportError("MCP transport is closed")
        if not self._started:
            raise McpTransportError("MCP transport is not initialized")
        return self._rpc(
            method, params, timeout_s=timeout_s, stop_event=stop_event
        )

    def _rpc(
        self,
        method: str,
        params: dict | None,
        *,
        timeout_s: float | None = None,
        stop_event: Any = None,
    ) -> Any:
        if _is_stopped(stop_event):
            raise McpTransportError("stopped")
        timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        with self._pending_lock:
            self._next_id += 1
            msg_id = self._next_id
            pending = _Pending()
            self._pending[msg_id] = pending
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        try:
            self._write_payload(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(msg_id, None)
            raise

        timeout_message = (
            f"timeout after {timeout:g}s waiting for {method} response"
            + self._detail()
        )
        deadline = time.monotonic() + timeout
        while True:
            if _is_stopped(stop_event):
                with self._pending_lock:
                    still_pending = self._pending.pop(msg_id, None)
                if still_pending is not None:
                    self._cancel_request(msg_id, "cancelled")
                raise McpTransportError("stopped")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Tiny grace period for a response the reader is dispatching now.
                if pending.event.wait(timeout=0.02):
                    break
                with self._pending_lock:
                    still_pending = self._pending.pop(msg_id, None)
                if still_pending is not None:
                    self._cancel_request(msg_id, "timeout")
                raise McpTransportError(timeout_message)
            if pending.event.wait(timeout=min(_POLL_INTERVAL_S, remaining)):
                break

        if pending.error is not None:
            raise McpTransportError(pending.error)
        response = pending.response or {}
        if "error" in response:
            raise McpTransportError(
                f"{method} failed: {_jsonrpc_error_text(response.get('error'))}"
            )
        return response.get("result")

    # ------------------------------------------------------------------ close
    def _cleanup_container_process(self, pidfile: str) -> None:
        container = self.container
        if not container:
            return
        # Only trust a plain positive PID > 1 from the pid file; a corrupted or
        # hostile file (e.g. "-1", "0", "1", multiline) must never turn into a
        # kill of unrelated container processes.
        script = (
            'p=$(tr -d "[:space:]" < "$1" 2>/dev/null || true); '
            'case "$p" in ""|*[!0-9]*|0|1) p="";; esac; '
            'if [ -n "$p" ]; then kill -TERM "$p" 2>/dev/null || true; sleep 0.2; '
            'kill -KILL "$p" 2>/dev/null || true; fi; rm -f "$1"'
        )
        cmd = ["docker", "exec", container, "sh", "-c", script, "sh", pidfile]
        try:
            subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_CONTAINER_CLEANUP_TIMEOUT_S,
                check=False,
                creationflags=_creation_flags(),
            )
        except Exception:
            pass

    def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            self._started = False
            proc = self._proc
            pidfile = self._pidfile
            self._pidfile = None
            container_session = (
                self.runtime == "container" and bool(self.container) and proc is not None
            )
        self._fail_pending("MCP transport closed")
        if proc is None:
            return
        # 1) Close stdin and give the server a brief chance to exit on EOF.
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=_CONTAINER_STDIN_GRACE_S)
            except Exception:
                pass
        # 2) In container sessions, TERM then KILL by PIDFILE, then remove it.
        if container_session and pidfile:
            self._cleanup_container_process(pidfile)
        # 3) Tear down the docker CLI / host child process itself.
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        # 4) Close pipes and join background readers.
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except Exception:
                pass
        current = threading.current_thread()
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread is None or thread is current:
                continue
            try:
                thread.join(timeout=1.0)
            except Exception:
                pass


# --------------------------------------------------------------------------- Streamable HTTP


class StreamableHttpTransport:
    """Streamable HTTP MCP transport (JSON and SSE responses, session id)."""

    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        timeout_s: float = 30.0,
        scope_entries: Sequence[str] | None = None,
        allow_unscoped: bool = False,
    ) -> None:
        self.url = _validate_http_url(url)
        clean_headers: dict[str, str] = {}
        for raw_key, raw_value in (headers or {}).items():
            key = str(raw_key)
            value = str(raw_value)
            if not _HEADER_NAME_RE.fullmatch(key):
                raise ValueError(f"invalid header name: {raw_key!r}")
            if any(ch in value for ch in ("\r", "\n", "\x00")):
                raise ValueError(
                    f"header value for {key} must not contain CR, LF or NUL characters"
                )
            clean_headers[key] = value
        self.headers = clean_headers
        try:
            timeout_value = float(timeout_s)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout_s must be a positive number") from exc
        if not math.isfinite(timeout_value) or timeout_value <= 0:
            raise ValueError("timeout_s must be a positive number")
        self.timeout_s = timeout_value
        self.scope_entries = tuple(scope_entries or ())
        self.allow_unscoped = bool(allow_unscoped)

        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        # trust_env=False: environment proxies must not reroute requests that
        # already passed the URL scope check (and malformed NO_PROXY values
        # such as "[::1]" can otherwise crash httpx.Client construction).
        self._client: httpx.Client | None = httpx.Client(
            timeout=self.timeout_s, follow_redirects=False, trust_env=False
        )
        self._session_id: str | None = None
        self._protocol_version = PROTOCOL_VERSION
        self._server_info: dict[str, Any] = {}
        self._initialize_result: dict[str, Any] = {}
        self._initialized = False
        self._started = False
        self._closed = False
        self._next_id = 0

    # ------------------------------------------------------------------ properties
    @property
    def pid(self) -> int | None:
        return None

    @property
    def is_alive(self) -> bool:
        return bool(not self._closed and self._started)

    @property
    def stderr_text(self) -> str:
        return ""

    @property
    def notifications(self) -> list[dict[str, Any]]:
        return []

    def drain_notifications(self) -> list[dict[str, Any]]:
        return []

    @property
    def protocol_version(self) -> str:
        return self._protocol_version

    @property
    def server_info(self) -> dict[str, Any]:
        return dict(self._server_info)

    @property
    def session_id(self) -> str | None:
        return self._session_id

    # ------------------------------------------------------------------ scope
    def _scope_allows(self) -> bool:
        if self.allow_unscoped:
            return True
        if not self.scope_entries:
            return False
        try:
            return bool(is_url_in_scope(self.url, self.scope_entries))
        except Exception:
            return False

    def _check_scope(self) -> None:
        if not self._scope_allows():
            raise McpTransportError("MCP URL is outside the session scope")

    # ------------------------------------------------------------------ http plumbing
    def _build_headers(self) -> dict[str, str]:
        with self._lock:
            session_id = self._session_id
            protocol_version = (
                self._protocol_version if self._initialized else None
            )
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in _CONTROLLED_HTTP_HEADERS
        }
        headers["Accept"] = "application/json, text/event-stream"
        headers["Content-Type"] = "application/json"
        if protocol_version:
            headers["MCP-Protocol-Version"] = protocol_version
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        return headers

    def _post(
        self,
        payload: dict[str, Any],
        *,
        method: str,
        timeout_s: float | None = None,
        stop_event: Any = None,
    ) -> Any:
        with self._lock:
            if self._closed or self._client is None:
                raise McpTransportError("MCP transport is closed")
            client = self._client
        # Scope is re-checked before every POST.
        self._check_scope()
        timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        if not math.isfinite(timeout) or timeout <= 0:
            raise McpTransportError(
                f"{method} timeout must be a positive number"
            )
        headers = self._build_headers()
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        deadline = time.monotonic() + timeout
        try:
            with client.stream(
                "POST",
                self.url,
                content=body,
                headers=headers,
                timeout=timeout,
                follow_redirects=False,
            ) as response:
                status_code = response.status_code
                response_headers = response.headers
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    if _is_stopped(stop_event):
                        raise McpTransportError("stopped")
                    if time.monotonic() > deadline:
                        raise McpTransportError(
                            f"{method} timeout after {timeout:g}s"
                        )
                    total += len(chunk)
                    if total > HTTP_MAX_RESPONSE_BYTES:
                        raise McpTransportError(
                            f"{method} failed: response exceeds "
                            f"{HTTP_MAX_RESPONSE_BYTES} bytes"
                        )
                    chunks.append(chunk)
                response_text = b"".join(chunks).decode("utf-8", errors="replace")
        except McpTransportError:
            raise
        except httpx.TimeoutException as exc:
            raise McpTransportError(
                f"{method} timeout after {timeout:g}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise McpTransportError(
                f"{method} request failed: {exc}"
            ) from exc
        except Exception as exc:
            raise McpTransportError(
                f"{method} request failed: {type(exc).__name__}: {exc}"
            ) from exc

        response = _BoundedHttpResponse(status_code, response_headers, response_text)
        if not (200 <= response.status_code < 300):
            snippet = _truncate_text(
                (response.text or "").strip().replace("\r", " ").replace("\n", " "),
                _ERROR_BODY_LIMIT,
            )
            message = f"{method} failed: HTTP {response.status_code}"
            if snippet:
                message += f": {snippet}"
            raise McpTransportError(message)

        new_session = response.headers.get("mcp-session-id")
        if new_session and new_session.strip():
            with self._lock:
                self._session_id = new_session.strip()
        return response

    def _extract_response(
        self, response: Any, msg_id: int, method: str
    ) -> dict[str, Any]:
        content_type = (response.headers.get("content-type") or "").lower()
        text = response.text or ""
        if "text/event-stream" in content_type:
            for event_data in _iter_sse_data(text):
                for message in _iter_json_messages(event_data):
                    if (
                        _id_matches(message.get("id"), msg_id)
                        and ("result" in message or "error" in message)
                    ):
                        return message
            raise McpTransportError(
                f"{method} failed: SSE stream ended without a response for id {msg_id}"
            )
        if not text.strip():
            raise McpTransportError(f"{method} failed: empty response")
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise McpTransportError(f"{method} failed: invalid JSON response") from exc
        candidates = parsed if isinstance(parsed, list) else [parsed]
        for message in candidates:
            if (
                isinstance(message, dict)
                and _id_matches(message.get("id"), msg_id)
                and ("result" in message or "error" in message)
            ):
                return message
        if isinstance(parsed, dict) and (
            "result" in parsed or "error" in parsed
        ):
            raise McpTransportError(
                f"{method} failed: response id does not match request"
            )
        raise McpTransportError(f"{method} failed: invalid JSON-RPC response")

    def _rpc(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout_s: float | None = None,
        stop_event: Any = None,
    ) -> Any:
        if _is_stopped(stop_event):
            raise McpTransportError("stopped")
        with self._lock:
            self._next_id += 1
            msg_id = self._next_id
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        response = self._post(
            payload,
            method=method,
            timeout_s=timeout_s,
            stop_event=stop_event,
        )
        if _is_stopped(stop_event):
            raise McpTransportError("stopped")
        message = self._extract_response(response, msg_id, method)
        if "error" in message:
            raise McpTransportError(
                f"{method} failed: {_jsonrpc_error_text(message.get('error'))}"
            )
        return message.get("result")

    # ------------------------------------------------------------------ public api
    def start(self, timeout_s: float | None = None) -> dict[str, Any]:
        with self._start_lock:
            with self._lock:
                if self._closed:
                    raise McpTransportError("MCP transport is closed")
                if self._started:
                    return dict(self._initialize_result)
            try:
                result = self._rpc(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": dict(CLIENT_INFO),
                    },
                    timeout_s=timeout_s,
                )
            except Exception:
                with self._lock:
                    self._session_id = None
                raise
            if not isinstance(result, dict):
                with self._lock:
                    self._session_id = None
                raise McpTransportError("initialize failed: invalid result")
            version = result.get("protocolVersion")
            negotiated = _clean_protocol_version(version)
            info = result.get("serverInfo")
            with self._lock:
                if self._closed:
                    raise McpTransportError("MCP transport is closed")
                self._protocol_version = negotiated
                self._server_info = dict(info) if isinstance(info, dict) else {}
                self._initialize_result = dict(result)
                self._initialized = True
            try:
                self.notify("notifications/initialized")
            except Exception:
                with self._lock:
                    self._initialized = False
                    self._session_id = None
                    self._protocol_version = PROTOCOL_VERSION
                    self._server_info = {}
                    self._initialize_result = {}
                raise
            with self._lock:
                self._started = True
            return dict(result)

    def notify(self, method: str, params: dict | None = None) -> None:
        with self._lock:
            if self._closed:
                raise McpTransportError("MCP transport is closed")
            if not self._initialized:
                raise McpTransportError("MCP transport is not initialized")
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._post(payload, method=method)

    def request(
        self,
        method: str,
        params: dict | None = None,
        *,
        timeout_s: float | None = None,
        stop_event: Any = None,
    ) -> Any:
        with self._lock:
            if self._closed:
                raise McpTransportError("MCP transport is closed")
            if not self._initialized:
                raise McpTransportError("MCP transport is not initialized")
        return self._rpc(
            method, params, timeout_s=timeout_s, stop_event=stop_event
        )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._initialized = False
            self._started = False
            session_id = self._session_id
            client = self._client
            self._client = None
        if client is None:
            return
        if session_id:
            try:
                if self._scope_allows():
                    headers = {
                        key: value
                        for key, value in self.headers.items()
                        if key.lower() not in _CONTROLLED_HTTP_HEADERS
                    }
                    headers["Mcp-Session-Id"] = session_id
                    headers["MCP-Protocol-Version"] = self._protocol_version
                    client.delete(
                        self.url,
                        headers=headers,
                        timeout=min(self.timeout_s, 5.0),
                        follow_redirects=False,
                    )
            except Exception:
                pass
        try:
            client.close()
        except Exception:
            pass
