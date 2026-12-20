"""Stdio MCP server manager (0.6.2 §6).

Non-secret server configuration lives in ``<data_dir>/mcp_servers.json``.
Environment variable values are stored in the shared secrets store under
``mcp:<server_id>:<ENV_KEY>`` and are never echoed back through the API.

Each probe / tool call spawns the configured command (``shell=False``), speaks
newline-delimited JSON-RPC 2.0 over stdio (``initialize`` ->
``notifications/initialized`` -> ``tools/list`` / ``tools/call``), enforces the
configured timeout and tears the child process down afterwards.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .layout import is_safe_id
from .models import ToolResult
from .settings_store import SettingsStore
from .storage import (
    atomic_write_json,
    read_json,
    redact_text,
    redact_value,
    utc_now_iso,
)

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "mini-cochise", "version": "0.6.2"}
DEFAULT_TIMEOUT_S = 30
MIN_TIMEOUT_S = 1
MAX_TIMEOUT_S = 300
MAX_SERVERS = 100
MAX_ARGS = 100
MAX_ARG_CHARS = 2000
MAX_ENV_KEYS = 50
ENV_KEY_MAX = 128
ENV_VALUE_MAX = 4000
MAX_NAME_CHARS = 120
MAX_COMMAND_CHARS = 500
MAX_TOOLS = 200
MAX_STDERR_CHARS = 4000
MAX_MCP_OUTPUT_CHARS = 8000
MAX_MCP_CONTENT_CHARS = 4000
MAX_MCP_STRUCTURED_CHARS = 4000
MAX_TOOL_DESCRIPTION_CHARS = 2000
MAX_LAST_ERROR_CHARS = 1000
MAX_SCHEMA_CHARS = 20000

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SAFE_PART_RE = re.compile(r"[^A-Za-z0-9_-]")
_UNSET = object()


class McpError(RuntimeError):
    """Transport/protocol failure while talking to an MCP server."""


class McpValidationError(ValueError):
    """Invalid MCP server configuration payload (mapped to HTTP 400)."""


def sanitize_mcp_part(value: str) -> str:
    """Only ``[A-Za-z0-9_-]`` survives; everything else becomes ``_``."""

    return _SAFE_PART_RE.sub("_", str(value))


def mcp_tool_full_name(server_id: str, tool_name: str) -> str:
    return f"mcp__{sanitize_mcp_part(server_id)}__{sanitize_mcp_part(tool_name)}"


def _bound_text(text: str, limit: int, marker: str = "...[truncated]") -> str:
    if not isinstance(text, str):
        text = str(text or "")
    if len(text) <= limit:
        return text
    if limit <= len(marker):
        return text[:limit]
    return text[: limit - len(marker)] + marker


def _creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


def _jsonrpc_error_text(error: Any) -> str:
    if isinstance(error, dict):
        message = error.get("message")
        code = error.get("code")
        if message is not None and code is not None:
            return f"[{code}] {message}"
        if message is not None:
            return str(message)
    return str(error)


# --------------------------------------------------------------------------- stdio JSON-RPC client


class StdioJsonRpcClient:
    """Minimal newline-delimited JSON-RPC 2.0 client for one child process."""

    def __init__(
        self,
        command: str,
        args: list[str],
        env: dict[str, str],
        timeout_s: float,
        *,
        stop_event: Any = None,
    ) -> None:
        self.command = command
        self.args = list(args)
        self.env = env
        self.timeout_s = float(timeout_s)
        self.stop_event = stop_event
        self._queue: "queue.Queue[str | None]" = queue.Queue()
        self._stderr_parts: list[str] = []
        self._stderr_len = 0
        self._stderr_lock = threading.Lock()
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        try:
            self.proc = subprocess.Popen(
                [command, *self.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                shell=False,
                creationflags=_creation_flags(),
            )
        except FileNotFoundError as exc:
            raise McpError(f"MCP server command not found: {command}") from exc
        except PermissionError as exc:
            raise McpError(f"MCP server command is not executable: {command}") from exc
        except OSError as exc:
            raise McpError(f"failed to start MCP server '{command}': {exc}") from exc
        self._stdout_thread = threading.Thread(
            target=self._read_stdout, name="mcp-stdout", daemon=True
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, name="mcp-stderr", daemon=True
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    # ------------------------------------------------------------------ readers
    def _read_stdout(self) -> None:
        stream = self.proc.stdout
        try:
            if stream is not None:
                while True:
                    raw = stream.readline()
                    if not raw:
                        break
                    self._queue.put(raw.decode("utf-8", errors="replace"))
        except Exception:
            pass
        finally:
            self._queue.put(None)

    def _read_stderr(self) -> None:
        stream = self.proc.stderr
        try:
            if stream is not None:
                while True:
                    raw = stream.readline()
                    if not raw:
                        break
                    with self._stderr_lock:
                        if self._stderr_len >= MAX_STDERR_CHARS:
                            continue
                        text = raw.decode("utf-8", errors="replace")
                        take = text[: MAX_STDERR_CHARS - self._stderr_len]
                        self._stderr_parts.append(take)
                        self._stderr_len += len(take)
        except Exception:
            pass

    @property
    def stderr_text(self) -> str:
        with self._stderr_lock:
            return "".join(self._stderr_parts).strip()

    # ------------------------------------------------------------------ io
    def _detail(self) -> str:
        stderr = self.stderr_text
        if stderr:
            return f" (stderr: {_bound_text(stderr, 600)})"
        code = self.proc.poll()
        if code is not None:
            return f" (exit code {code})"
        return ""

    def _send(self, payload: dict[str, Any]) -> None:
        if self.proc.poll() is not None:
            raise McpError("MCP server process exited before request" + self._detail())
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise McpError(f"MCP server stdin is closed: {exc}" + self._detail()) from exc

    def _wait_response(self, msg_id: int, deadline: float) -> dict[str, Any]:
        while True:
            if self.stop_event is not None and self.stop_event.is_set():
                raise McpError("stopped")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpError(
                    f"timeout after {self.timeout_s:g}s waiting for response"
                    + self._detail()
                )
            try:
                line = self._queue.get(timeout=min(0.1, remaining))
            except queue.Empty:
                continue
            if line is None:
                raise McpError("MCP server closed stdout" + self._detail())
            stripped = line.strip()
            if not stripped:
                continue
            try:
                message = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if (
                "id" in message
                and message.get("id") == msg_id
                and ("result" in message or "error" in message)
            ):
                return message

    def start(self, deadline: float) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": CLIENT_INFO,
                },
            }
        )
        response = self._wait_response(1, deadline)
        if "error" in response:
            raise McpError(
                "initialize failed: " + _jsonrpc_error_text(response["error"])
            )
        # Notification: no response expected.
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def request(
        self, msg_id: int, method: str, params: dict[str, Any], deadline: float
    ) -> Any:
        self._send(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "method": method,
                "params": params,
            }
        )
        response = self._wait_response(msg_id, deadline)
        if "error" in response:
            raise McpError(f"{method} failed: " + _jsonrpc_error_text(response["error"]))
        return response.get("result")

    def close(self) -> None:
        proc = self.proc
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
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
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass
        for thread in (self._stdout_thread, self._stderr_thread):
            if thread is None:
                continue
            try:
                thread.join(timeout=1.0)
            except Exception:
                pass


# --------------------------------------------------------------------------- helpers


def _normalize_tool_entry(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    raw_name = item.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    name = raw_name.strip()[:200]
    description = item.get("description")
    if not isinstance(description, str):
        description = "" if description is None else str(description)
    schema = item.get("inputSchema")
    if not isinstance(schema, dict):
        schema = item.get("input_schema")
    if not isinstance(schema, dict):
        schema = {}
    try:
        if len(json.dumps(schema, ensure_ascii=False, default=str)) > MAX_SCHEMA_CHARS:
            schema = {"type": "object"}
    except (TypeError, ValueError):
        schema = {"type": "object"}
    return {
        "name": name,
        "description": description[:MAX_TOOL_DESCRIPTION_CHARS],
        "input_schema": schema,
    }


def _normalize_tools(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict):
        raw = raw.get("tools")
    if not isinstance(raw, list):
        return []
    tools: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        tool = _normalize_tool_entry(item)
        if tool is None or tool["name"] in seen:
            continue
        seen.add(tool["name"])
        tools.append(tool)
        if len(tools) >= MAX_TOOLS:
            break
    return tools


def _clean_name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise McpValidationError("name is required")
    text = value.strip()
    if len(text) > MAX_NAME_CHARS:
        raise McpValidationError(f"name must be at most {MAX_NAME_CHARS} characters")
    return text


def _clean_command(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise McpValidationError("command is required")
    text = value.strip()
    if len(text) > MAX_COMMAND_CHARS:
        raise McpValidationError(f"command must be at most {MAX_COMMAND_CHARS} characters")
    if any(ch in text for ch in ("\x00", "\r", "\n")):
        raise McpValidationError("command must not contain control characters")
    return text


def _clean_args(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise McpValidationError("args must be a list of strings")
    if len(value) > MAX_ARGS:
        raise McpValidationError(f"args must contain at most {MAX_ARGS} items")
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise McpValidationError("args items must be strings")
        if "\x00" in item:
            raise McpValidationError("args must not contain NUL bytes")
        if len(item) > MAX_ARG_CHARS:
            raise McpValidationError(
                f"args items must be at most {MAX_ARG_CHARS} characters"
            )
        cleaned.append(item)
    return cleaned


def _clean_timeout(value: Any) -> int:
    if value is None:
        return DEFAULT_TIMEOUT_S
    if isinstance(value, bool) or not isinstance(value, int):
        raise McpValidationError("timeout_s must be an integer between 1 and 300")
    if value < MIN_TIMEOUT_S or value > MAX_TIMEOUT_S:
        raise McpValidationError("timeout_s must be between 1 and 300")
    return int(value)


def _clean_env(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise McpValidationError("env must be an object of string values")
    if len(value) > MAX_ENV_KEYS:
        raise McpValidationError(f"env must contain at most {MAX_ENV_KEYS} keys")
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        key = str(raw_key).strip()
        if not key or len(key) > ENV_KEY_MAX or not _ENV_KEY_RE.fullmatch(key):
            raise McpValidationError(f"invalid env key: {raw_key!r}")
        if not isinstance(raw_value, str):
            raise McpValidationError(f"env value for {key} must be a string")
        if "\x00" in raw_value:
            raise McpValidationError(f"env value for {key} must not contain NUL bytes")
        if len(raw_value) > ENV_VALUE_MAX:
            raise McpValidationError(
                f"env value for {key} must be at most {ENV_VALUE_MAX} characters"
            )
        cleaned[key] = raw_value
    return cleaned


def _clean_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise McpValidationError(f"{name} must be a boolean")
    return value


# --------------------------------------------------------------------------- manager


class MCPManager:
    """CRUD + probe + invocation for stdio MCP servers."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        settings_store: SettingsStore | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings = settings_store or SettingsStore(self.data_dir)
        self.path = self.data_dir / "mcp_servers.json"
        self._lock = threading.RLock()
        self._servers: list[dict[str, Any]] = self._read_servers()
        if not self.path.exists():
            self._save()

    # ------------------------------------------------------------------ persistence
    def _read_servers(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        raw = read_json(self.path, None)
        if isinstance(raw, dict):
            raw = raw.get("servers")
        if not isinstance(raw, list):
            return []
        servers: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            server = self._normalize_stored(item)
            if server is None or server["id"] in seen:
                continue
            seen.add(server["id"])
            servers.append(server)
        return servers

    @staticmethod
    def _normalize_stored(item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        server_id = item.get("id")
        if (
            not isinstance(server_id, str)
            or not server_id.startswith("mcp-")
            or not is_safe_id(server_id)
        ):
            return None
        try:
            name = _clean_name(item.get("name"))
            command = _clean_command(item.get("command"))
            args = _clean_args(item.get("args") or [])
            timeout_s = _clean_timeout(item.get("timeout_s", DEFAULT_TIMEOUT_S))
        except McpValidationError:
            return None
        env_keys_raw = item.get("env_keys")
        env_keys: list[str] = []
        if isinstance(env_keys_raw, list):
            for raw_key in env_keys_raw:
                if isinstance(raw_key, str) and _ENV_KEY_RE.fullmatch(raw_key):
                    if raw_key not in env_keys:
                        env_keys.append(raw_key)
        status = str(item.get("status") or "unknown")
        if status not in {"ready", "failed", "unknown"}:
            status = "unknown"
        now = utc_now_iso()
        return {
            "id": server_id,
            "name": name,
            "command": command,
            "args": args,
            "env_keys": env_keys,
            "enabled": bool(item.get("enabled", True)),
            "timeout_s": timeout_s,
            "status": status,
            "last_error": str(item.get("last_error") or "")[:MAX_LAST_ERROR_CHARS],
            "tools": _normalize_tools(item.get("tools")),
            "created_at": str(item.get("created_at") or now),
            "updated_at": str(item.get("updated_at") or now),
        }

    def _save(self) -> None:
        atomic_write_json(
            self.path,
            {
                "servers": [
                    {
                        "id": server["id"],
                        "name": server["name"],
                        "command": server["command"],
                        "args": list(server["args"]),
                        "env_keys": list(server["env_keys"]),
                        "enabled": bool(server["enabled"]),
                        "timeout_s": int(server["timeout_s"]),
                        "status": server["status"],
                        "last_error": server["last_error"],
                        "tools": list(server["tools"]),
                        "created_at": server["created_at"],
                        "updated_at": server["updated_at"],
                    }
                    for server in self._servers
                ]
            },
        )

    # ------------------------------------------------------------------ views
    @staticmethod
    def public_view(server: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": server["id"],
            "name": server["name"],
            "command": server["command"],
            "args": list(server.get("args") or []),
            "env_keys": list(server.get("env_keys") or []),
            "enabled": bool(server.get("enabled", True)),
            "timeout_s": int(server.get("timeout_s") or DEFAULT_TIMEOUT_S),
            "status": server.get("status") or "unknown",
            "last_error": str(server.get("last_error") or ""),
            "tools": [
                {
                    "name": tool.get("name", ""),
                    "description": tool.get("description", ""),
                    "input_schema": tool.get("input_schema") or {},
                }
                for tool in (server.get("tools") or [])
                if isinstance(tool, dict)
            ],
            "created_at": server.get("created_at"),
            "updated_at": server.get("updated_at"),
        }

    def list_servers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.public_view(server) for server in self._servers]

    def get_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            return self.public_view(self._find(server_id))

    def _find(self, server_id: str) -> dict[str, Any]:
        if not isinstance(server_id, str) or not server_id.startswith("mcp-"):
            raise KeyError(server_id)
        if not is_safe_id(server_id):
            raise KeyError(server_id)
        for server in self._servers:
            if server["id"] == server_id:
                return server
        raise KeyError(server_id)

    # ------------------------------------------------------------------ secrets / env
    @staticmethod
    def _secret_prefix(server_id: str) -> str:
        return f"mcp:{server_id}:"

    def _secret_values(self) -> list[str]:
        values: list[str] = []
        try:
            values.extend(self.settings.secret_values())
        except Exception:
            pass
        # Include every stored MCP env value (even short ones below the
        # generic secret redaction threshold).
        try:
            with self._lock:
                server_ids = [server["id"] for server in self._servers]
            for server_id in server_ids:
                prefix = self._secret_prefix(server_id)
                for value in self.settings.secrets_with_prefix(prefix).values():
                    if isinstance(value, str) and value:
                        values.append(value)
        except Exception:
            pass
        return list(dict.fromkeys(values))

    def _child_env(self, server: dict[str, Any]) -> dict[str, str]:
        env = dict(os.environ)
        prefix = self._secret_prefix(server["id"])
        stored = self.settings.secrets_with_prefix(prefix)
        for key in server.get("env_keys") or []:
            value = stored.get(f"{prefix}{key}")
            if isinstance(value, str) and value != "":
                env[key] = value
        return env

    # ------------------------------------------------------------------ probe
    def _probe(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            current = self._find(server_id)
            config = {
                "id": current["id"],
                "command": current["command"],
                "args": list(current["args"]),
                "timeout_s": int(current["timeout_s"]),
                "env_keys": list(current["env_keys"]),
            }
        secrets = self._secret_values()
        env = self._child_env(config)
        timeout = float(config["timeout_s"])
        status = "failed"
        last_error = ""
        tools: list[dict[str, Any]] = []
        client: StdioJsonRpcClient | None = None
        try:
            client = StdioJsonRpcClient(
                config["command"], config["args"], env, timeout
            )
            deadline = time.monotonic() + timeout
            client.start(deadline)
            result = client.request(2, "tools/list", {}, deadline)
            tools = _normalize_tools(result)
            status = "ready"
        except McpError as exc:
            last_error = _bound_text(redact_text(str(exc), secrets), MAX_LAST_ERROR_CHARS)
        except Exception as exc:  # noqa: BLE001 - probe failures become server state
            last_error = _bound_text(
                redact_text(f"MCP probe failed: {exc}", secrets), MAX_LAST_ERROR_CHARS
            )
        finally:
            if client is not None:
                client.close()
        with self._lock:
            server = self._find(server_id)
            server["status"] = status
            server["last_error"] = last_error
            server["tools"] = tools if status == "ready" else []
            server["updated_at"] = utc_now_iso()
            self._save()
            return dict(server)

    # ------------------------------------------------------------------ CRUD
    def create_server(
        self,
        *,
        name: Any,
        command: Any,
        args: Any = None,
        env: Any = None,
        timeout_s: Any = None,
        enabled: Any = True,
    ) -> dict[str, Any]:
        clean_name = _clean_name(name)
        clean_command = _clean_command(command)
        clean_args = _clean_args(args)
        clean_timeout = _clean_timeout(timeout_s)
        clean_enabled = _clean_bool("enabled", enabled) if enabled is not None else True
        clean_env = _clean_env(env)
        with self._lock:
            if len(self._servers) >= MAX_SERVERS:
                raise McpValidationError(
                    f"at most {MAX_SERVERS} MCP servers can be configured"
                )
            existing = {server["id"] for server in self._servers}
            server_id = f"mcp-{uuid.uuid4().hex[:8]}"
            while server_id in existing:
                server_id = f"mcp-{uuid.uuid4().hex[:8]}"
            now = utc_now_iso()
            server = {
                "id": server_id,
                "name": clean_name,
                "command": clean_command,
                "args": clean_args,
                "env_keys": sorted(clean_env.keys()),
                "enabled": clean_enabled,
                "timeout_s": clean_timeout,
                "status": "unknown",
                "last_error": "",
                "tools": [],
                "created_at": now,
                "updated_at": now,
            }
            self._servers.append(server)
            self.settings.replace_secrets_with_prefix(
                self._secret_prefix(server_id), clean_env
            )
            self._save()
        probed = self._probe(server_id)
        return self.public_view(probed)

    def update_server(
        self,
        server_id: str,
        *,
        name: Any = None,
        command: Any = None,
        args: Any = None,
        env: Any = _UNSET,
        timeout_s: Any = None,
        enabled: Any = None,
    ) -> dict[str, Any]:
        provided_env: dict[str, str] | None = None
        with self._lock:
            server = self._find(server_id)
            if name is not None:
                server["name"] = _clean_name(name)
            if command is not None:
                server["command"] = _clean_command(command)
            if args is not None:
                server["args"] = _clean_args(args)
            if timeout_s is not None:
                server["timeout_s"] = _clean_timeout(timeout_s)
            if enabled is not None:
                server["enabled"] = _clean_bool("enabled", enabled)
            if env is not _UNSET and env is not None:
                provided_env = _clean_env(env)
                server["env_keys"] = sorted(provided_env.keys())
            server["updated_at"] = utc_now_iso()
            if provided_env is not None:
                self.settings.replace_secrets_with_prefix(
                    self._secret_prefix(server_id), provided_env
                )
            self._save()
        probed = self._probe(server_id)
        return self.public_view(probed)

    def delete_server(self, server_id: str) -> bool:
        with self._lock:
            server = self._find(server_id)
            self._servers = [item for item in self._servers if item is not server]
            self.settings.replace_secrets_with_prefix(
                self._secret_prefix(server_id), {}
            )
            self._save()
        return True

    def set_enabled(self, server_id: str, enabled: Any) -> dict[str, Any]:
        clean_enabled = _clean_bool("enabled", enabled)
        with self._lock:
            server = self._find(server_id)
            server["enabled"] = clean_enabled
            server["updated_at"] = utc_now_iso()
            needs_probe = clean_enabled and server.get("status") == "unknown"
            self._save()
        if needs_probe:
            server = self._probe(server_id)
            return self.public_view(server)
        with self._lock:
            return self.public_view(self._find(server_id))

    def refresh_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            self._find(server_id)
        probed = self._probe(server_id)
        return self.public_view(probed)

    # ------------------------------------------------------------------ tool mapping
    def _enabled_servers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "id": server["id"],
                    "name": server["name"],
                    "enabled": bool(server["enabled"]),
                    "timeout_s": int(server["timeout_s"]),
                    "tools": [dict(tool) for tool in server.get("tools") or []],
                }
                for server in self._servers
                if server.get("enabled")
            ]

    def _tool_mapping(self) -> dict[str, dict[str, Any]]:
        mapping: dict[str, dict[str, Any]] = {}
        duplicates: set[str] = set()
        for server in self._enabled_servers():
            for tool in server["tools"]:
                raw_name = str(tool.get("name") or "")
                if not raw_name.strip():
                    continue
                full_name = mcp_tool_full_name(server["id"], raw_name)
                if full_name in mapping:
                    duplicates.add(full_name)
                    continue
                mapping[full_name] = {
                    "name": full_name,
                    "kind": "mcp",
                    "server_id": server["id"],
                    "server": server["id"],
                    "server_name": server["name"],
                    "tool": raw_name,
                    "tool_name": raw_name,
                    "description": str(tool.get("description") or ""),
                    "input_schema": (
                        dict(tool.get("input_schema"))
                        if isinstance(tool.get("input_schema"), dict)
                        else {}
                    ),
                    "timeout_s": server["timeout_s"],
                }
        for full_name in duplicates:
            mapping.pop(full_name, None)
        return mapping

    def enabled_tool_specs(self) -> list[dict[str, Any]]:
        """All uniquely mapped tools of enabled servers (raw names preserved)."""

        return list(self._tool_mapping().values())

    def enabled_tool_names(self) -> list[str]:
        return list(self._tool_mapping().keys())

    def resolve(self, full_name: str) -> dict[str, Any] | None:
        if not isinstance(full_name, str) or not full_name:
            return None
        spec = self._tool_mapping().get(full_name)
        return dict(spec) if spec is not None else None

    # ------------------------------------------------------------------ tools/call
    def _parse_call_result(
        self, result: Any, secrets: list[str]
    ) -> tuple[dict[str, Any], bool, str | None]:
        if not isinstance(result, dict):
            return (
                {"text": "", "content": [], "truncated": False},
                False,
                "invalid MCP tools/call result",
            )
        is_error = bool(result.get("isError") or result.get("is_error"))
        raw_content = result.get("content")
        content = raw_content if isinstance(raw_content, list) else []
        texts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    texts.append(item["text"])
                elif "type" not in item and isinstance(item.get("text"), str):
                    texts.append(item["text"])
                else:
                    texts.append(
                        json.dumps(
                            redact_value(item, secrets),
                            ensure_ascii=False,
                            default=str,
                        )
                    )
            elif isinstance(item, str):
                texts.append(item)
        safe_text = redact_text("\n".join(texts), secrets)
        truncated = False
        if len(safe_text) > MAX_MCP_OUTPUT_CHARS:
            safe_text = _bound_text(safe_text, MAX_MCP_OUTPUT_CHARS)
            truncated = True

        structured_raw = result.get("structuredContent")
        if structured_raw is None:
            structured_raw = result.get("structured_content")
        safe_structured: Any = None
        has_structured = structured_raw is not None
        if has_structured:
            safe_structured = redact_value(structured_raw, secrets)
            try:
                serialized = json.dumps(safe_structured, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                serialized = str(safe_structured)
            if len(serialized) > MAX_MCP_STRUCTURED_CHARS:
                safe_structured = {
                    "_truncated": True,
                    "preview": _bound_text(serialized, MAX_MCP_STRUCTURED_CHARS - 100),
                }
                truncated = True

        safe_content = redact_value(content, secrets)
        try:
            content_size = len(json.dumps(safe_content, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            content_size = MAX_MCP_CONTENT_CHARS + 1
        if content_size > MAX_MCP_CONTENT_CHARS:
            safe_content = []
            truncated = True

        output: dict[str, Any] = {
            "text": safe_text,
            "content": safe_content,
            "truncated": truncated,
        }
        if has_structured:
            output["structured"] = safe_structured
        if is_error:
            error_text = _bound_text(safe_text.strip(), 500) or "MCP tool returned an error"
            return output, False, error_text
        return output, True, None

    def call(
        self,
        full_name: str,
        args: dict[str, Any] | None = None,
        *,
        stop_event: Any = None,
    ) -> ToolResult:
        spec = self.resolve(full_name)
        if spec is None:
            return ToolResult(
                tool=full_name,
                ok=False,
                error=f"MCP tool is not available or not uniquely mapped: {full_name}",
            )
        with self._lock:
            try:
                server = self._find(spec["server_id"])
            except KeyError:
                server = None
            config = (
                {
                    "id": server["id"],
                    "command": server["command"],
                    "args": list(server["args"]),
                    "timeout_s": int(server["timeout_s"]),
                    "env_keys": list(server["env_keys"]),
                    "enabled": bool(server["enabled"]),
                }
                if server is not None
                else None
            )
        if config is None or not config["enabled"]:
            return ToolResult(
                tool=full_name,
                ok=False,
                error=f"MCP server is disabled or missing for tool: {full_name}",
            )
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return ToolResult(
                tool=full_name, ok=False, error="tool arguments must be a dictionary"
            )
        # Compatibility: accept {"arguments": {...}} wrappers.
        if set(args.keys()) == {"arguments"} and isinstance(args.get("arguments"), dict):
            args = args["arguments"]

        secrets = self._secret_values()
        timeout = float(config["timeout_s"])
        env = self._child_env(config)
        client: StdioJsonRpcClient | None = None
        try:
            client = StdioJsonRpcClient(
                config["command"],
                config["args"],
                env,
                timeout,
                stop_event=stop_event,
            )
            deadline = time.monotonic() + timeout
            client.start(deadline)
            result = client.request(
                2,
                "tools/call",
                {"name": spec["tool_name"], "arguments": args},
                deadline,
            )
        except McpError as exc:
            error = _bound_text(redact_text(str(exc), secrets), 800)
            stderr_text = client.stderr_text if client is not None else ""
            output: dict[str, Any] | None = None
            if stderr_text:
                output = {"stderr": _bound_text(redact_text(stderr_text, secrets), 1000)}
            return ToolResult(
                tool=full_name,
                ok=False,
                error=error or "MCP call failed",
                output=output,
            )
        except Exception as exc:  # noqa: BLE001 - tool failures are reported as data
            message = _bound_text(redact_text(f"MCP call failed: {exc}", secrets), 800)
            return ToolResult(tool=full_name, ok=False, error=message)
        finally:
            if client is not None:
                client.close()

        output, ok, error = self._parse_call_result(result, secrets)
        return ToolResult(tool=full_name, ok=ok, output=output, error=error)
