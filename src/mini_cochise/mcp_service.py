"""MCP server manager (0.6.3 §3).

Non-secret server configuration lives in ``<data_dir>/mcp_servers.json``.
Environment variable values are stored in the shared secrets store under
``mcp:<server_id>:<ENV_KEY>`` and HTTP header values under
``mcp:<server_id>:header:<normalized-header-name>``; neither is ever echoed
back through the API.

0.6.3 adds:

* stdio (container by default, host explicit) and Streamable HTTP transports
  (see :mod:`mini_cochise.mcp_transport`);
* a persistent connection pool keyed by ``(server_id, session_id)`` with lazy
  startup, automatic reconnection (up to 3 restarts with exponential backoff),
  idle reaping and per-server connection summaries;
* per-tool governance (``enabled`` / ``risk`` / ``approval``) with safe
  defaults, JSON Schema argument validation and structured output handling;
* output truncation to on-disk artifacts and a redacted JSONL audit log;
* ``mcpServers`` JSON import and static templates.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .layout import is_safe_id
from .models import ToolResult
from .settings_store import SettingsStore
from .storage import (
    atomic_write_json,
    atomic_write_text,
    read_json,
    redact_text,
    redact_value,
    secret_values_from_env,
    utc_now_iso,
)

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "mini-cochise", "version": "0.6.4"}
DEFAULT_TIMEOUT_S = 30
MIN_TIMEOUT_S = 1
MAX_TIMEOUT_S = 300
MAX_SERVERS = 100
MAX_ARGS = 100
MAX_ARG_CHARS = 2000
MAX_ENV_KEYS = 50
ENV_KEY_MAX = 128
ENV_VALUE_MAX = 4000
MAX_HEADER_NAME = 128
MAX_URL_CHARS = 2000
MAX_IMAGE_CHARS = 300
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
MAX_AUDIT_ARGS_CHARS = 1000
MAX_AUDIT_ERROR_CHARS = 500
DEFAULT_PROBE_IMAGE = "mini-cochise-attacker:local"

TRANSPORTS = ("stdio", "http")
RUNTIMES = ("container", "host")
RISKS = ("read", "active", "exploit")
APPROVALS = ("inherit", "always", "never")
MAX_RESTARTS = 3

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_SAFE_PART_RE = re.compile(r"[^A-Za-z0-9_-]")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
_DANGEROUS_RE = re.compile(
    r"exec|shell|command|run_|spawn|write|delete|remove|upload|eval|kill",
    re.IGNORECASE,
)
_READ_RE = re.compile(
    r"^(list|read|get|search|query|fetch|status|info|describe|echo)",
    re.IGNORECASE,
)
_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_UNSET = object()


class McpError(RuntimeError):
    """Transport/protocol failure while talking to an MCP server."""


class McpValidationError(ValueError):
    """Invalid MCP server configuration payload (mapped to HTTP 400)."""


@dataclass(frozen=True)
class McpContext:
    """Per-call execution context (session container, scope and artifacts)."""

    session_id: str = "admin"
    container: str | None = None
    workspace: str = "/workspace"
    scope: tuple[str, ...] = ()
    artifact_dir: Path | None = None
    allow_unscoped: bool = False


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


def _redact(text: Any, secrets: list[str]) -> str:
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    return redact_text(text, secrets)


def _stop_requested(stop_event: Any) -> bool:
    """Accept threading.Event-like objects as well as plain callables."""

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


# --------------------------------------------------------------------------- validation helpers


def _clean_name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise McpValidationError("name is required")
    text = value.strip()
    if len(text) > MAX_NAME_CHARS:
        raise McpValidationError(f"name must be at most {MAX_NAME_CHARS} characters")
    if any(ch in text for ch in ("\x00", "\r", "\n")):
        raise McpValidationError("name must not contain control characters")
    return text


def _clean_transport(value: Any) -> str:
    if value is None:
        return "stdio"
    if not isinstance(value, str) or value not in TRANSPORTS:
        raise McpValidationError("transport must be 'stdio' or 'http'")
    return value


def _clean_runtime(value: Any) -> str:
    if value is None:
        return "container"
    if not isinstance(value, str) or value not in RUNTIMES:
        raise McpValidationError("runtime must be 'container' or 'host'")
    return value


def _clean_command(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise McpValidationError("command is required")
    text = value.strip()
    if len(text) > MAX_COMMAND_CHARS:
        raise McpValidationError(f"command must be at most {MAX_COMMAND_CHARS} characters")
    if any(ch in text for ch in ("\x00", "\r", "\n")):
        raise McpValidationError("command must not contain control characters")
    return text


def _clean_optional_command(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise McpValidationError("command must be a string")
    if not value.strip():
        return ""
    return _clean_command(value)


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


def _clean_headers(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise McpValidationError("headers must be an object of string values")
    if len(value) > MAX_ENV_KEYS:
        raise McpValidationError(f"headers must contain at most {MAX_ENV_KEYS} entries")
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        if not isinstance(raw_key, str):
            raise McpValidationError(f"invalid header name: {raw_key!r}")
        original = raw_key.strip()
        if (
            not original
            or len(original) > MAX_HEADER_NAME
            or not _HEADER_NAME_RE.fullmatch(original)
        ):
            raise McpValidationError(f"invalid header name: {raw_key!r}")
        key = original.lower()
        if not isinstance(raw_value, str):
            raise McpValidationError(f"header value for {original} must be a string")
        if any(ch in raw_value for ch in ("\r", "\n", "\x00")):
            raise McpValidationError(
                f"header value for {original} must not contain CR, LF or NUL characters"
            )
        if len(raw_value) > ENV_VALUE_MAX:
            raise McpValidationError(
                f"header value for {original} must be at most {ENV_VALUE_MAX} characters"
            )
        cleaned[key] = raw_value
    return cleaned


def _clean_url(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise McpValidationError("url must be a string")
    text = value.strip()
    if not text:
        return ""
    if len(text) > MAX_URL_CHARS:
        raise McpValidationError(f"url must be at most {MAX_URL_CHARS} characters")
    if (
        any(ord(ch) < 32 or ch.isspace() for ch in text)
        or "\\" in text
        or "\x7f" in text
    ):
        raise McpValidationError(
            "url must not contain whitespace, control characters or backslashes"
        )
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise McpValidationError("url is not a valid URL") from exc
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname:
        raise McpValidationError("url must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise McpValidationError("url must not contain credentials")
    try:
        parts.port
    except ValueError as exc:
        raise McpValidationError("url has an invalid port") from exc
    cleaned = urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))
    if len(cleaned) > MAX_URL_CHARS:
        raise McpValidationError(f"url must be at most {MAX_URL_CHARS} characters")
    return cleaned


def _clean_image(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise McpValidationError("image must be a string")
    text = value.strip()
    if not text:
        return ""
    if len(text) > MAX_IMAGE_CHARS:
        raise McpValidationError(f"image must be at most {MAX_IMAGE_CHARS} characters")
    if not _IMAGE_RE.fullmatch(text):
        raise McpValidationError("image must be a valid image reference")
    return text


def _clean_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise McpValidationError(f"{name} must be a boolean")
    return value


# --------------------------------------------------------------------------- tool normalization / policy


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
        if not schema or len(json.dumps(schema, ensure_ascii=False, default=str)) > MAX_SCHEMA_CHARS:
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


def _default_tool_policy(name: str, description: str = "") -> tuple[bool, str, str]:
    """Return ``(enabled, risk, approval)`` for a newly discovered tool."""

    haystack = f"{name}\n{description or ''}"
    if _DANGEROUS_RE.search(haystack):
        return False, "exploit", "inherit"
    if _READ_RE.match(str(name or "")):
        return True, "read", "inherit"
    return True, "active", "inherit"


def _merge_tools(raw: Any, existing: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Normalize a ``tools/list`` result, preserving stored policy by tool name."""

    existing_by_name: dict[str, dict[str, Any]] = {}
    for item in existing or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            existing_by_name[item["name"]] = item
    merged: list[dict[str, Any]] = []
    for tool in _normalize_tools(raw):
        default_enabled, default_risk, default_approval = _default_tool_policy(
            tool["name"], tool["description"]
        )
        old = existing_by_name.get(tool["name"]) or {}
        enabled = old.get("enabled")
        if not isinstance(enabled, bool):
            enabled = default_enabled
        risk = old.get("risk")
        if risk not in RISKS:
            risk = default_risk
        approval = old.get("approval")
        if approval not in APPROVALS:
            approval = default_approval
        merged.append(
            {
                "name": tool["name"],
                "description": tool["description"],
                "input_schema": tool["input_schema"],
                "enabled": enabled,
                "risk": risk,
                "approval": approval,
            }
        )
    return merged


def _stored_tools(raw: Any) -> list[dict[str, Any]]:
    """Normalize persisted tools, filling policy defaults for legacy entries."""

    if not isinstance(raw, list):
        return []
    normalized = _normalize_tools(raw)
    raw_by_name: dict[str, dict[str, Any]] = {}
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            raw_by_name.setdefault(item["name"].strip()[:200], item)
    tools: list[dict[str, Any]] = []
    for tool in normalized:
        old = raw_by_name.get(tool["name"]) or {}
        default_enabled, default_risk, default_approval = _default_tool_policy(
            tool["name"], tool["description"]
        )
        enabled = old.get("enabled")
        if not isinstance(enabled, bool):
            enabled = default_enabled
        risk = old.get("risk")
        if risk not in RISKS:
            risk = default_risk
        approval = old.get("approval")
        if approval not in APPROVALS:
            approval = default_approval
        tools.append(
            {
                "name": tool["name"],
                "description": tool["description"],
                "input_schema": tool["input_schema"],
                "enabled": enabled,
                "risk": risk,
                "approval": approval,
            }
        )
    return tools


# --------------------------------------------------------------------------- connection pool objects


class _Connection:
    """One pooled transport for a ``(server_id, session_id)`` pair."""

    __slots__ = (
        "server_id",
        "session_id",
        "fingerprint",
        "transport",
        "state",
        "restarts",
        "last_error",
        "latency_ms",
        "last_used",
        "created_at",
        "active",
        "protocol_version",
        "server_info",
    )

    def __init__(
        self,
        server_id: str,
        session_id: str,
        fingerprint: str,
    ) -> None:
        self.server_id = server_id
        self.session_id = session_id
        self.fingerprint = fingerprint
        self.transport: Any = None
        self.state = "starting"
        self.restarts = 0
        self.last_error = ""
        self.latency_ms: float | None = None
        self.last_used = time.monotonic()
        self.created_at = time.time()
        self.active = 0
        self.protocol_version = ""
        self.server_info: dict[str, Any] = {}


# --------------------------------------------------------------------------- manager


class MCPManager:
    """CRUD + probe + persistent invocation for stdio/HTTP MCP servers."""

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

        # Pool tuning (tests may shrink these).
        self.restart_backoff_s = 0.05
        self.idle_timeout_s = 600.0
        self.max_connections_per_server = 8
        self.max_tool_concurrency = 4

        self._connections: dict[tuple[str, str], _Connection] = {}
        self._connect_locks: dict[tuple[str, str], threading.Lock] = {}
        self._concurrency_lock = threading.Lock()
        self._concurrency_cond = threading.Condition(self._concurrency_lock)
        self._inflight_calls = 0
        self._audit_lock = threading.Lock()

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
            transport = _clean_transport(item.get("transport") or "stdio")
            runtime = _clean_runtime(item.get("runtime") or "container")
            timeout_s = _clean_timeout(item.get("timeout_s", DEFAULT_TIMEOUT_S))
            args = _clean_args(item.get("args") or [])
            if transport == "http":
                command = _clean_optional_command(item.get("command"))
                url = _clean_url(item.get("url"))
                if not url:
                    return None
            else:
                command = _clean_command(item.get("command"))
                url = ""
            image = _clean_image(item.get("image"))
        except McpValidationError:
            return None
        env_keys_raw = item.get("env_keys")
        env_keys: list[str] = []
        if isinstance(env_keys_raw, list):
            for raw_key in env_keys_raw:
                if isinstance(raw_key, str) and _ENV_KEY_RE.fullmatch(raw_key):
                    if raw_key not in env_keys:
                        env_keys.append(raw_key)
        header_keys_raw = item.get("header_keys")
        header_keys: list[str] = []
        if isinstance(header_keys_raw, list):
            for raw_key in header_keys_raw:
                if not isinstance(raw_key, str):
                    continue
                key = raw_key.strip().lower()
                if (
                    key
                    and len(key) <= MAX_HEADER_NAME
                    and _HEADER_NAME_RE.fullmatch(key)
                    and key not in header_keys
                ):
                    header_keys.append(key)
        status = str(item.get("status") or "unknown")
        if status not in {"ready", "failed", "unknown"}:
            status = "unknown"
        server_info_raw = item.get("server_info")
        server_info = dict(server_info_raw) if isinstance(server_info_raw, dict) else {}
        now = utc_now_iso()
        return {
            "id": server_id,
            "name": name,
            "transport": transport,
            "runtime": runtime,
            "command": command,
            "args": args,
            "env_keys": sorted(env_keys),
            "url": url,
            "header_keys": sorted(header_keys),
            "image": image,
            "enabled": bool(item.get("enabled", True)),
            "timeout_s": timeout_s,
            "status": status,
            "last_error": str(item.get("last_error") or "")[:MAX_LAST_ERROR_CHARS],
            "tools": _stored_tools(item.get("tools")),
            "protocol_version": str(item.get("protocol_version") or ""),
            "server_info": server_info,
            "created_at": str(item.get("created_at") or now),
            "updated_at": str(item.get("updated_at") or now),
        }

    @staticmethod
    def _persisted(server: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": server["id"],
            "name": server["name"],
            "transport": server["transport"],
            "runtime": server["runtime"],
            "command": server["command"],
            "args": list(server["args"]),
            "env_keys": list(server["env_keys"]),
            "url": server["url"],
            "header_keys": list(server["header_keys"]),
            "image": server["image"],
            "enabled": bool(server["enabled"]),
            "timeout_s": int(server["timeout_s"]),
            "status": server["status"],
            "last_error": server["last_error"],
            "tools": [dict(tool) for tool in server["tools"]],
            "protocol_version": server["protocol_version"],
            "server_info": dict(server["server_info"]),
            "created_at": server["created_at"],
            "updated_at": server["updated_at"],
        }

    def _save(self) -> None:
        atomic_write_json(
            self.path,
            {"servers": [self._persisted(server) for server in self._servers]},
        )

    @staticmethod
    def _snapshot(server: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": server["id"],
            "name": server["name"],
            "transport": server["transport"],
            "runtime": server["runtime"],
            "command": server["command"],
            "args": list(server["args"]),
            "env_keys": list(server["env_keys"]),
            "url": server["url"],
            "header_keys": list(server["header_keys"]),
            "image": server["image"],
            "enabled": bool(server["enabled"]),
            "timeout_s": int(server["timeout_s"]),
        }

    @staticmethod
    def _fingerprint(config: dict[str, Any]) -> str:
        # Only fields that affect how a transport is built/used belong in the
        # fingerprint; renaming or toggling a server must not invalidate a
        # healthy pooled connection (and a stale probe must not win a race
        # merely because the display name changed).
        relevant = {
            key: config.get(key)
            for key in (
                "transport",
                "runtime",
                "command",
                "args",
                "env_keys",
                "url",
                "header_keys",
                "image",
                "timeout_s",
            )
        }
        return json.dumps(relevant, ensure_ascii=False, sort_keys=True, default=str)

    # ------------------------------------------------------------------ views
    def _connection_summary(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            conns = [
                conn
                for conn in self._connections.values()
                if conn.server_id == server_id
            ]
        if not conns:
            return {
                "state": "stopped",
                "restarts": 0,
                "last_error": "",
                "latency_ms": None,
                "active_connections": 0,
            }
        states: list[str] = []
        restarts = 0
        active = 0
        last_error = ""
        latest_used = float("-inf")
        latest_latency: float | None = None
        latest_latency_used = float("-inf")
        for conn in conns:
            states.append(conn.state)
            restarts += int(conn.restarts or 0)
            if conn.state in {"ready", "starting", "restarting"}:
                active += 1
            if conn.last_error and conn.last_used >= latest_used:
                latest_used = conn.last_used
                last_error = conn.last_error
            if conn.latency_ms is not None and conn.last_used >= latest_latency_used:
                latest_latency_used = conn.last_used
                latest_latency = float(conn.latency_ms)
        if "ready" in states:
            state = "ready"
        elif "restarting" in states:
            state = "restarting"
        elif "starting" in states:
            state = "starting"
        elif "error" in states:
            state = "error"
        else:
            state = "stopped"
        return {
            "state": state,
            "restarts": restarts,
            "last_error": last_error,
            "latency_ms": latest_latency,
            "active_connections": active,
        }

    def public_view(self, server: dict[str, Any]) -> dict[str, Any]:
        server_id = server["id"]
        tools: list[dict[str, Any]] = []
        for tool in server.get("tools") or []:
            if not isinstance(tool, dict):
                continue
            name = str(tool.get("name") or "")
            schema = tool.get("input_schema")
            if not isinstance(schema, dict) or not schema:
                schema = {"type": "object"}
            tools.append(
                {
                    "name": name,
                    "full_name": mcp_tool_full_name(server_id, name),
                    "description": str(tool.get("description") or ""),
                    "input_schema": schema,
                    "enabled": bool(tool.get("enabled", True)),
                    "risk": tool.get("risk") if tool.get("risk") in RISKS else "active",
                    "approval": (
                        tool.get("approval")
                        if tool.get("approval") in APPROVALS
                        else "inherit"
                    ),
                }
            )
        info = server.get("server_info")
        return {
            "id": server_id,
            "name": server["name"],
            "transport": server.get("transport", "stdio"),
            "runtime": server.get("runtime", "container"),
            "command": server.get("command", ""),
            "args": list(server.get("args") or []),
            "env_keys": list(server.get("env_keys") or []),
            "url": server.get("url", ""),
            "header_keys": list(server.get("header_keys") or []),
            "image": server.get("image", ""),
            "enabled": bool(server.get("enabled", True)),
            "timeout_s": int(server.get("timeout_s") or DEFAULT_TIMEOUT_S),
            "status": server.get("status") or "unknown",
            "last_error": str(server.get("last_error") or ""),
            "protocol_version": str(server.get("protocol_version") or ""),
            "server_info": dict(info) if isinstance(info, dict) else {},
            "connection": self._connection_summary(server_id),
            "tools": tools,
            "created_at": server.get("created_at"),
            "updated_at": server.get("updated_at"),
        }

    def list_servers(self) -> list[dict[str, Any]]:
        self._reap_idle()
        with self._lock:
            return [self.public_view(server) for server in self._servers]

    def get_server(self, server_id: str) -> dict[str, Any]:
        self._reap_idle()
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

    # ------------------------------------------------------------------ secrets / env / headers
    @staticmethod
    def _secret_prefix(server_id: str) -> str:
        return f"mcp:{server_id}:"

    @staticmethod
    def _header_prefix(server_id: str) -> str:
        return f"mcp:{server_id}:header:"

    def _secret_values(self) -> list[str]:
        # One settings read per call instead of one per configured server: the
        # returned list is used on every tool invocation for redaction.
        try:
            all_secrets = self.settings.secrets_with_prefix("")
        except Exception:
            all_secrets = {}
        try:
            env_values = secret_values_from_env()
        except Exception:
            env_values = []
        values: list[str] = list(env_values)
        with self._lock:
            prefixes = tuple(
                self._secret_prefix(server["id"]) for server in self._servers
            )
        for key, value in all_secrets.items():
            if not isinstance(value, str) or not value:
                continue
            # Every stored MCP env/header value is included even when it is
            # shorter than the generic >= 4 character redaction threshold.
            if len(value) >= 4 or any(
                isinstance(key, str) and key.startswith(prefix) for prefix in prefixes
            ):
                values.append(value)
        return list(dict.fromkeys(values))

    def _env_values(self, server: dict[str, Any]) -> dict[str, str]:
        prefix = self._secret_prefix(server["id"])
        stored = self.settings.secrets_with_prefix(prefix)
        env: dict[str, str] = {}
        for key in server.get("env_keys") or []:
            value = stored.get(f"{prefix}{key}")
            env[key] = value if isinstance(value, str) else ""
        return env

    def _header_values(self, server: dict[str, Any]) -> dict[str, str]:
        prefix = self._header_prefix(server["id"])
        stored = self.settings.secrets_with_prefix(prefix)
        headers: dict[str, str] = {}
        for key in server.get("header_keys") or []:
            value = stored.get(f"{prefix}{key}")
            if isinstance(value, str) and value != "":
                headers[key] = value
        return headers

    def _replace_env_secrets(self, server_id: str, values: dict[str, str]) -> None:
        """Replace ONLY the env secrets, leaving HTTP header secrets intact."""

        prefix = self._secret_prefix(server_id)
        header_prefix = self._header_prefix(server_id)
        current = self.settings.secrets_with_prefix(prefix)
        for full_key in list(current.keys()):
            if full_key.startswith(header_prefix):
                continue
            self.settings.delete_secret(full_key)
        for key, value in values.items():
            if value != "":
                self.settings.set_secret(f"{prefix}{key}", value)

    def _replace_header_secrets(self, server_id: str, values: dict[str, str]) -> None:
        """Replace ONLY the HTTP header secrets, leaving env secrets intact."""

        self.settings.replace_secrets_with_prefix(self._header_prefix(server_id), values)

    def _delete_all_secrets(self, server_id: str) -> None:
        prefix = self._secret_prefix(server_id)
        for full_key in list(self.settings.secrets_with_prefix(prefix).keys()):
            self.settings.delete_secret(full_key)

    # ------------------------------------------------------------------ transport helpers
    @staticmethod
    def _resolve_probe_image(config: dict[str, Any]) -> str:
        image = str(config.get("image") or "").strip()
        if image:
            return image
        env_image = str(os.environ.get("MINI_COCHISE_MCP_IMAGE") or "").strip()
        # Never pass an unvalidated env value as a docker image argument (a
        # leading "-" would otherwise be parsed as a docker CLI flag).
        if env_image and _IMAGE_RE.fullmatch(env_image):
            return env_image
        return DEFAULT_PROBE_IMAGE

    @staticmethod
    def _resolve_probe_workspace() -> str:
        """Host workspace mounted read-only into one-shot stdio probes.

        Disabled by default: the project workspace tree can contain artifacts
        and credentials from every historical session, which a third-party MCP
        package must not read during its one-shot probe.  Operators who need
        ``python3 /workspace/my_server.py`` style local servers can opt in by
        setting ``MINI_COCHISE_MCP_PROBE_WORKSPACE`` to a dedicated directory
        (for example a separate trusted folder or, knowingly, the shared
        attacker workspace).  Session execution always uses the real
        per-session workspace.
        """

        env_value = os.environ.get("MINI_COCHISE_MCP_PROBE_WORKSPACE")
        if env_value is not None:
            value = env_value.strip()
            if not value:
                return ""
            # Docker treats a relative -v source as a named volume, so resolve
            # host workspace paths to absolute paths first.
            try:
                return str(Path(value).expanduser().resolve())
            except OSError:
                return value
        return ""

    def _build_transport(
        self,
        config: dict[str, Any],
        *,
        probe: bool,
        context: McpContext | None = None,
    ) -> Any:
        try:
            from .mcp_transport import StdioTransport, StreamableHttpTransport
        except Exception as exc:  # pragma: no cover - import failure is environment-specific
            raise McpError(f"MCP transport module is unavailable: {exc}") from exc
        timeout = float(config.get("timeout_s") or DEFAULT_TIMEOUT_S)
        if config.get("transport") == "http":
            headers = self._header_values(config)
            if probe:
                return StreamableHttpTransport(
                    config["url"],
                    headers,
                    timeout_s=timeout,
                    scope_entries=None,
                    allow_unscoped=True,
                )
            scope = tuple(context.scope) if context is not None and context.scope else ()
            active = context if context is not None else McpContext()
            return StreamableHttpTransport(
                config["url"],
                headers,
                timeout_s=timeout,
                scope_entries=list(scope),
                allow_unscoped=bool(active.allow_unscoped),
            )
        env = self._env_values(config)
        args = list(config.get("args") or [])
        runtime = config.get("runtime") or "container"
        probe_image = self._resolve_probe_image(config)
        if probe:
            return StdioTransport(
                config["command"],
                args,
                env=env,
                timeout_s=timeout,
                runtime=runtime,
                container=None,
                workspace="/workspace",
                probe_image=probe_image,
                probe_host_workspace=self._resolve_probe_workspace(),
            )
        if runtime == "container":
            if context is None or not context.container:
                raise McpError(
                    f"MCP server {config['id']} uses runtime=container but no session "
                    "container is available; refusing to fall back to the host"
                )
            return StdioTransport(
                config["command"],
                args,
                env=env,
                timeout_s=timeout,
                runtime="container",
                container=context.container,
                workspace=context.workspace or "/workspace",
                probe_image=probe_image,
            )
        return StdioTransport(
            config["command"],
            args,
            env=env,
            timeout_s=timeout,
            runtime="host",
            container=None,
            workspace=context.workspace if context is not None else "/workspace",
            probe_image=None,
        )

    @staticmethod
    def _transport_protocol(transport: Any) -> str:
        try:
            value = getattr(transport, "protocol_version", "")
        except Exception:
            return ""
        return value if isinstance(value, str) else str(value or "")

    @classmethod
    def _transport_info(cls, transport: Any) -> dict[str, Any]:
        try:
            value = getattr(transport, "server_info", {})
        except Exception:
            return {}
        return dict(value) if isinstance(value, dict) else {}

    # ------------------------------------------------------------------ connection pool
    def _close_connection_obj(self, conn: _Connection, *, remove: bool = False) -> None:
        transport = conn.transport
        conn.transport = None
        conn.state = "stopped"
        conn.last_used = time.monotonic()
        if remove:
            with self._lock:
                self._connections.pop((conn.server_id, conn.session_id), None)
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass

    def _close_server_connections(self, server_id: str) -> None:
        with self._lock:
            keys = [
                key
                for key, conn in self._connections.items()
                if conn.server_id == server_id
            ]
            conns = [self._connections.pop(key) for key in keys]
        for conn in conns:
            self._close_connection_obj(conn, remove=False)

    def _reap_idle(self, server_id: str | None = None) -> None:
        try:
            timeout = float(self.idle_timeout_s)
        except Exception:
            return
        if timeout <= 0:
            return
        now = time.monotonic()
        expired: list[_Connection] = []
        with self._lock:
            for key, conn in list(self._connections.items()):
                if server_id is not None and conn.server_id != server_id:
                    continue
                if conn.active > 0:
                    continue
                if conn.state not in {"ready", "error", "stopped"}:
                    continue
                if now - conn.last_used > timeout:
                    self._connections.pop(key, None)
                    expired.append(conn)
        for conn in expired:
            self._close_connection_obj(conn, remove=False)

    def _evict_capacity_locked(self, server_id: str) -> list[_Connection]:
        """Remove idle connections for ``server_id`` so a new one fits.

        The caller must hold ``self._lock`` and close the returned victims
        after releasing it.  Eviction and insertion happen in the same
        critical section so concurrent sessions cannot overshoot the limit.
        """

        limit = max(1, int(self.max_connections_per_server))
        conns = [
            conn
            for conn in self._connections.values()
            if conn.server_id == server_id
        ]
        victims: list[_Connection] = []
        while len(conns) >= limit:
            candidates = sorted(conns, key=lambda item: item.last_used)
            victim = next(
                (
                    item
                    for item in candidates
                    if item.active <= 0
                    and item.state in {"ready", "error", "stopped"}
                ),
                None,
            )
            if victim is None:
                raise McpError(
                    f"too many active MCP connections for server {server_id} "
                    f"(max {limit})"
                )
            self._connections.pop((victim.server_id, victim.session_id), None)
            conns.remove(victim)
            victims.append(victim)
        return victims

    def _make_capacity(self, server_id: str) -> None:
        with self._lock:
            victims = self._evict_capacity_locked(server_id)
        for victim in victims:
            self._close_connection_obj(victim, remove=False)

    def _sleep_backoff(self, seconds: float, stop_event: Any = None) -> None:
        if seconds <= 0:
            return
        deadline = time.monotonic() + seconds
        while True:
            if _stop_requested(stop_event):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.02, remaining))

    def _connect_with_retry(
        self,
        conn: _Connection,
        config: dict[str, Any],
        context: McpContext,
        stop_event: Any = None,
    ) -> _Connection:
        if conn.state == "error":
            conn.restarts = 0
        secrets = self._secret_values()
        while True:
            with self._lock:
                still_registered = (
                    self._connections.get((conn.server_id, conn.session_id)) is conn
                )
            if not still_registered:
                conn.state = "stopped"
                conn.last_error = "MCP connection closed during startup"
                raise McpError("MCP connection closed during startup")
            if _stop_requested(stop_event):
                conn.last_error = "stopped"
                conn.state = "error"
                raise McpError("stopped")
            conn.state = "restarting" if conn.restarts > 0 else "starting"
            conn.last_error = ""
            started = time.monotonic()
            transport: Any = None
            try:
                transport = self._build_transport(config, probe=False, context=context)
                transport.start()
            except Exception as exc:
                if transport is not None:
                    try:
                        transport.close()
                    except Exception:
                        pass
                message = str(exc) or exc.__class__.__name__
                error = _bound_text(_redact(message, secrets), MAX_LAST_ERROR_CHARS)
                conn.last_error = error
                if conn.restarts >= MAX_RESTARTS:
                    conn.state = "error"
                    conn.transport = None
                    limit_error = f"MCP connection restart limit reached: {error}"
                    conn.last_error = _bound_text(
                        limit_error, MAX_LAST_ERROR_CHARS
                    )
                    raise McpError(limit_error) from exc
                backoff = max(0.0, float(self.restart_backoff_s)) * (
                    2 ** conn.restarts
                )
                conn.restarts += 1
                conn.state = "restarting"
                self._sleep_backoff(backoff, stop_event)
                continue
            latency_ms = round((time.monotonic() - started) * 1000.0, 2)
            protocol_version = self._transport_protocol(transport)
            server_info = self._transport_info(transport)
            # Publish the new transport atomically with a "still registered"
            # check: close_session/close_all/delete_server may have popped this
            # connection while start() was in flight.  Assigning outside the
            # lock would leak a live process/client that is no longer tracked.
            with self._lock:
                registered = (
                    self._connections.get((conn.server_id, conn.session_id)) is conn
                )
                if registered:
                    conn.transport = transport
                    conn.state = "ready"
                    conn.restarts = 0
                    conn.last_error = ""
                    conn.latency_ms = latency_ms
                    conn.last_used = time.monotonic()
                    conn.protocol_version = protocol_version
                    conn.server_info = server_info
            if not registered:
                try:
                    transport.close()
                except Exception:
                    pass
                conn.state = "stopped"
                conn.last_error = "MCP connection closed during startup"
                raise McpError("MCP connection closed during startup")
            return conn

    @staticmethod
    def _acquire_connect_lock(lock: threading.Lock, stop_event: Any) -> bool:
        """Acquire a per-key connect lock without ignoring cancellation."""

        if stop_event is None:
            lock.acquire()
            return True
        while True:
            if lock.acquire(timeout=0.05):
                return True
            if _stop_requested(stop_event):
                return False

    def _config_is_current_locked(self, server_id: str, fingerprint: str) -> bool:
        """Whether the stored server config still matches ``fingerprint``.

        The caller must hold ``self._lock``.  Prevents a call that captured a
        snapshot before an update/delete from reviving an old configuration
        (or leaking a connection for a deleted server).
        """

        try:
            server = self._find(server_id)
        except KeyError:
            return False
        return self._fingerprint(self._snapshot(server)) == fingerprint

    def _acquire_connection(
        self,
        server_id: str,
        context: McpContext,
        config: dict[str, Any],
        stop_event: Any = None,
    ) -> _Connection:
        session_id = context.session_id or "admin"
        key = (server_id, session_id)
        fingerprint = self._fingerprint(config)
        self._reap_idle(server_id)
        stale: _Connection | None = None
        with self._lock:
            if not self._config_is_current_locked(server_id, fingerprint):
                raise McpError(
                    f"MCP server configuration changed during the call; retry ({server_id})"
                )
            conn = self._connections.get(key)
            if conn is not None and conn.fingerprint != fingerprint:
                self._connections.pop(key, None)
                stale = conn
                conn = None
            lock = self._connect_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._connect_locks[key] = lock
        if stale is not None:
            self._close_connection_obj(stale, remove=False)

        if not self._acquire_connect_lock(lock, stop_event):
            raise McpError("stopped")
        try:
            old_transport: Any = None
            old_stderr = ""
            stale_conn: _Connection | None = None
            victims: list[_Connection] = []
            with self._lock:
                if not self._config_is_current_locked(server_id, fingerprint):
                    raise McpError(
                        f"MCP server configuration changed during the call; retry ({server_id})"
                    )
                conn = self._connections.get(key)
                if conn is not None and conn.fingerprint != fingerprint:
                    # Configuration changed while we waited for the connect
                    # lock: never revive a connection built for stale config.
                    self._connections.pop(key, None)
                    stale_conn = conn
                    conn = None
                if conn is not None:
                    transport = conn.transport
                    alive = False
                    if transport is not None and conn.state == "ready":
                        try:
                            alive = bool(transport.is_alive)
                        except Exception:
                            alive = False
                    if alive:
                        conn.last_used = time.monotonic()
                        conn.active += 1
                        return conn
                    if transport is not None:
                        old_transport = transport
                        conn.transport = None
                        conn.state = "error"
                        try:
                            old_stderr = str(transport.stderr_text or "")
                        except Exception:
                            old_stderr = ""
                    elif conn.state == "stopped":
                        conn.state = "starting"
                else:
                    victims = self._evict_capacity_locked(server_id)
                    conn = _Connection(server_id, session_id, fingerprint)
                    self._connections[key] = conn
            for closing in victims:
                self._close_connection_obj(closing, remove=False)
            if stale_conn is not None:
                self._close_connection_obj(stale_conn, remove=False)
            if old_transport is not None:
                detail = ""
                if old_stderr.strip():
                    detail = f" (stderr: {_bound_text(old_stderr, 600)})"
                conn.last_error = _bound_text(
                    _redact(
                        "MCP server connection closed" + detail,
                        self._secret_values(),
                    ),
                    MAX_LAST_ERROR_CHARS,
                )
                try:
                    old_transport.close()
                except Exception:
                    pass
            conn = self._connect_with_retry(conn, config, context, stop_event)
            with self._lock:
                conn.active += 1
                conn.last_used = time.monotonic()
            return conn
        finally:
            lock.release()

    def _mark_connection_error(
        self, conn: _Connection, error: str, *, drop_transport: bool = True
    ) -> None:
        transport = conn.transport
        if drop_transport:
            conn.transport = None
        conn.state = "error"
        conn.last_error = _bound_text(
            _redact(error, self._secret_values()), MAX_LAST_ERROR_CHARS
        )
        conn.last_used = time.monotonic()
        if transport is not None and drop_transport:
            try:
                transport.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ probe
    def _probe_server(self, server_id: str) -> dict[str, Any] | None:
        with self._lock:
            current = self._find(server_id)
            config = self._snapshot(current)
            existing_tools = [dict(tool) for tool in current.get("tools") or []]
        probe_fingerprint = self._fingerprint(config)
        secrets = self._secret_values()
        timeout = float(config["timeout_s"])
        status = "failed"
        last_error = ""
        tools: list[dict[str, Any]] = []
        protocol_version = ""
        server_info: dict[str, Any] = {}
        transport: Any = None
        try:
            transport = self._build_transport(config, probe=True, context=None)
            transport.start()
            result = transport.request("tools/list", {}, timeout_s=timeout)
            tools = _merge_tools(result, existing_tools)
            status = "ready"
            protocol_version = self._transport_protocol(transport)
            server_info = self._transport_info(transport)
        except Exception as exc:  # noqa: BLE001 - probe failures become server state
            message = str(exc) or exc.__class__.__name__
            last_error = _bound_text(_redact(message, secrets), MAX_LAST_ERROR_CHARS)
            tools = []
            protocol_version = ""
            server_info = {}
        finally:
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass
        with self._lock:
            try:
                server = self._find(server_id)
            except KeyError:
                return None
            if self._fingerprint(self._snapshot(server)) != probe_fingerprint:
                # The configuration changed while this probe was in flight;
                # discard the stale result instead of overwriting newer state.
                return self.public_view(server)
            server["status"] = status
            server["last_error"] = last_error
            server["tools"] = tools if status == "ready" else []
            server["protocol_version"] = protocol_version if status == "ready" else ""
            server["server_info"] = server_info if status == "ready" else {}
            server["updated_at"] = utc_now_iso()
            self._save()
            return self.public_view(server)

    # ------------------------------------------------------------------ CRUD
    def create_server(
        self,
        *,
        name: Any,
        transport: Any = "stdio",
        runtime: Any = "container",
        command: Any = "",
        args: Any = None,
        env: Any = None,
        url: Any = "",
        headers: Any = None,
        timeout_s: Any = None,
        enabled: Any = True,
        image: Any = None,
        probe: Any = True,
    ) -> dict[str, Any]:
        clean_name = _clean_name(name)
        clean_transport = _clean_transport(transport)
        clean_runtime = _clean_runtime(runtime)
        clean_args = _clean_args(args)
        clean_timeout = _clean_timeout(timeout_s)
        clean_enabled = _clean_bool("enabled", enabled) if enabled is not None else True
        clean_env = _clean_env(env)
        clean_headers = _clean_headers(headers)
        clean_url = _clean_url(url)
        clean_image = _clean_image(image)
        if clean_transport == "http":
            if not clean_url:
                raise McpValidationError("url is required for http transport")
            clean_command = _clean_optional_command(command)
        else:
            if clean_url:
                raise McpValidationError("url is only supported for http transport")
            clean_command = _clean_command(command)
        probe_enabled = bool(probe)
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
                "transport": clean_transport,
                "runtime": clean_runtime,
                "command": clean_command,
                "args": clean_args,
                "env_keys": sorted(clean_env.keys()),
                "url": clean_url,
                "header_keys": sorted(clean_headers.keys()),
                "image": clean_image,
                "enabled": clean_enabled,
                "timeout_s": clean_timeout,
                "status": "unknown",
                "last_error": "",
                "tools": [],
                "protocol_version": "",
                "server_info": {},
                "created_at": now,
                "updated_at": now,
            }
            self._servers.append(server)
            self._replace_header_secrets(server_id, clean_headers)
            self._replace_env_secrets(server_id, clean_env)
            self._save()
            if not probe_enabled:
                return self.public_view(server)
        view = self._probe_server(server_id)
        if view is None:
            raise KeyError(server_id)
        return view

    def update_server(
        self,
        server_id: str,
        *,
        name: Any = None,
        transport: Any = None,
        runtime: Any = None,
        command: Any = None,
        args: Any = None,
        env: Any = _UNSET,
        url: Any = None,
        headers: Any = _UNSET,
        timeout_s: Any = None,
        enabled: Any = None,
        image: Any = None,
        probe: Any = True,
    ) -> dict[str, Any]:
        probe_enabled = bool(probe)
        with self._lock:
            server = self._find(server_id)
            new_name = _clean_name(name) if name is not None else server["name"]
            new_transport = (
                _clean_transport(transport)
                if transport is not None
                else server["transport"]
            )
            new_runtime = (
                _clean_runtime(runtime) if runtime is not None else server["runtime"]
            )
            new_args = _clean_args(args) if args is not None else list(server["args"])
            new_timeout = (
                _clean_timeout(timeout_s)
                if timeout_s is not None
                else int(server["timeout_s"])
            )
            new_enabled = (
                _clean_bool("enabled", enabled)
                if enabled is not None
                else bool(server["enabled"])
            )
            new_image = (
                _clean_image(image) if image is not None else server["image"]
            )
            new_url = _clean_url(url) if url is not None else server["url"]
            # Switching an existing HTTP server back to stdio without an
            # explicit URL clears the now-irrelevant endpoint. Without this,
            # editing transport alone would fail with "url is only supported
            # for http transport".
            if (
                new_transport == "stdio"
                and url is None
                and transport is not None
                and server["transport"] != "stdio"
            ):
                new_url = ""
            if command is not None:
                new_command = (
                    _clean_optional_command(command)
                    if new_transport == "http"
                    else _clean_command(command)
                )
            else:
                new_command = server["command"]
            if new_transport == "http":
                if not new_url:
                    raise McpValidationError("url is required for http transport")
                new_command = _clean_optional_command(new_command)
            else:
                if new_url:
                    raise McpValidationError("url is only supported for http transport")
                new_command = _clean_command(new_command)
            provided_env = (
                _clean_env(env)
                if env is not _UNSET and env is not None
                else None
            )
            provided_headers = (
                _clean_headers(headers)
                if headers is not _UNSET and headers is not None
                else None
            )
            server["name"] = new_name
            server["transport"] = new_transport
            server["runtime"] = new_runtime
            server["command"] = new_command
            server["args"] = new_args
            server["timeout_s"] = new_timeout
            server["enabled"] = new_enabled
            server["image"] = new_image
            server["url"] = new_url
            if provided_env is not None:
                server["env_keys"] = sorted(provided_env.keys())
                self._replace_env_secrets(server_id, provided_env)
            if provided_headers is not None:
                server["header_keys"] = sorted(provided_headers.keys())
                self._replace_header_secrets(server_id, provided_headers)
            server["updated_at"] = utc_now_iso()
            self._save()
        self._close_server_connections(server_id)
        if not probe_enabled:
            return self.get_server(server_id)
        view = self._probe_server(server_id)
        if view is None:
            raise KeyError(server_id)
        return view

    def delete_server(self, server_id: str) -> bool:
        with self._lock:
            server = self._find(server_id)
            self._servers = [item for item in self._servers if item is not server]
            self._delete_all_secrets(server_id)
            self._save()
        # Close pooled connections only after the server is unregistered so a
        # concurrent call cannot create a fresh connection for a deleted server.
        self._close_server_connections(server_id)
        return True

    def set_enabled(self, server_id: str, enabled: Any) -> dict[str, Any]:
        clean_enabled = _clean_bool("enabled", enabled)
        with self._lock:
            server = self._find(server_id)
            server["enabled"] = clean_enabled
            server["updated_at"] = utc_now_iso()
            needs_probe = clean_enabled and server.get("status") == "unknown"
            self._save()
            if not clean_enabled:
                view = self.public_view(server)
            elif not needs_probe:
                view = self.public_view(server)
            else:
                view = None
        if not clean_enabled:
            self._close_server_connections(server_id)
        if view is not None:
            return view
        probed = self._probe_server(server_id)
        if probed is None:
            raise KeyError(server_id)
        return probed

    def refresh_server(self, server_id: str) -> dict[str, Any]:
        with self._lock:
            self._find(server_id)
        self._close_server_connections(server_id)
        view = self._probe_server(server_id)
        if view is None:
            raise KeyError(server_id)
        return view

    # ------------------------------------------------------------------ tool mapping
    @staticmethod
    def _tool_spec(server: dict[str, Any], tool: dict[str, Any]) -> dict[str, Any]:
        server_id = server["id"]
        tool_name = str(tool.get("name") or "")
        full_name = mcp_tool_full_name(server_id, tool_name)
        schema = tool.get("input_schema")
        if not isinstance(schema, dict) or not schema:
            schema = {"type": "object"}
        risk = tool.get("risk") if tool.get("risk") in RISKS else "active"
        approval = (
            tool.get("approval") if tool.get("approval") in APPROVALS else "inherit"
        )
        return {
            "name": full_name,
            "kind": "mcp",
            "server_id": server_id,
            "server": server_id,
            "server_name": server["name"],
            "tool": tool_name,
            "tool_name": tool_name,
            "description": str(tool.get("description") or ""),
            "input_schema": dict(schema),
            "timeout_s": int(server.get("timeout_s") or DEFAULT_TIMEOUT_S),
            "risk": risk,
            "approval": approval,
            "transport": server.get("transport", "stdio"),
            "full_name": full_name,
            "enabled": bool(server.get("enabled", True))
            and bool(tool.get("enabled", True)),
        }

    def _match_tool_locked(
        self, full_name: str
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Find the unique (server, tool) for ``full_name``; ambiguous → None."""

        if not isinstance(full_name, str) or not full_name:
            return None
        matches: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for server in self._servers:
            for tool in server.get("tools") or []:
                if not isinstance(tool, dict):
                    continue
                name = str(tool.get("name") or "")
                if not name.strip():
                    continue
                if mcp_tool_full_name(server["id"], name) == full_name:
                    matches.append((server, tool))
        if len(matches) != 1:
            return None
        return matches[0]

    def _enabled_mapping(self) -> dict[str, dict[str, Any]]:
        mapping: dict[str, dict[str, Any]] = {}
        duplicates: set[str] = set()
        for server in self._servers:
            if not server.get("enabled"):
                continue
            for tool in server.get("tools") or []:
                if not isinstance(tool, dict) or not tool.get("enabled", True):
                    continue
                name = str(tool.get("name") or "")
                if not name.strip():
                    continue
                spec = self._tool_spec(server, tool)
                full_name = spec["full_name"]
                if full_name in mapping:
                    duplicates.add(full_name)
                    continue
                mapping[full_name] = spec
        for full_name in duplicates:
            mapping.pop(full_name, None)
        return mapping

    def enabled_tool_specs(self) -> list[dict[str, Any]]:
        """All uniquely mapped tools of enabled servers with enabled tools."""

        with self._lock:
            return list(self._enabled_mapping().values())

    def enabled_tool_names(self) -> list[str]:
        with self._lock:
            return list(self._enabled_mapping().keys())

    def resolve(self, full_name: str) -> dict[str, Any] | None:
        """Return the tool spec even when disabled (``enabled`` reflects state)."""

        with self._lock:
            match = self._match_tool_locked(full_name)
            if match is None:
                return None
            server, tool = match
            return dict(self._tool_spec(server, tool))

    def update_tool_policy(
        self,
        server_id: str,
        tool_name: str,
        *,
        enabled: Any = None,
        risk: Any = None,
        approval: Any = None,
    ) -> dict[str, Any]:
        if enabled is not None and not isinstance(enabled, bool):
            raise McpValidationError("enabled must be a boolean")
        if risk is not None and risk not in RISKS:
            raise McpValidationError("risk must be one of: read, active, exploit")
        if approval is not None and approval not in APPROVALS:
            raise McpValidationError("approval must be one of: inherit, always, never")
        with self._lock:
            server = self._find(server_id)
            target = None
            for tool in server.get("tools") or []:
                if isinstance(tool, dict) and tool.get("name") == tool_name:
                    target = tool
                    break
            if target is None:
                raise KeyError(tool_name)
            if enabled is not None:
                target["enabled"] = enabled
            if risk is not None:
                target["risk"] = risk
            if approval is not None:
                target["approval"] = approval
            server["updated_at"] = utc_now_iso()
            self._save()
            return self.public_view(server)

    # ------------------------------------------------------------------ logs
    def get_logs(self, server_id: str, limit: int = 200) -> dict[str, Any]:
        with self._lock:
            server = self._find(server_id)
            del server
            conns = [
                conn
                for conn in self._connections.values()
                if conn.server_id == server_id
            ]
        try:
            max_lines = max(1, int(limit))
        except (TypeError, ValueError):
            max_lines = 200
        max_lines = min(max_lines, 5000)
        secrets = self._secret_values()
        conns.sort(key=lambda conn: conn.last_used)
        stderr_lines: list[str] = []
        notification_lines: list[str] = []
        if conns:
            latest = conns[-1]
            transport = latest.transport
            raw_stderr = ""
            if transport is not None:
                try:
                    raw_stderr = str(transport.stderr_text or "")
                except Exception:
                    raw_stderr = ""
            raw_stderr = _redact(raw_stderr, secrets)
            if raw_stderr.strip():
                stderr_lines = raw_stderr.splitlines()[-max_lines:]
            for conn in conns:
                tr = conn.transport
                if tr is None:
                    continue
                for attr in ("notifications", "_notifications", "notification_log"):
                    try:
                        value = getattr(tr, attr, None)
                    except Exception:
                        value = None
                    if callable(value):
                        try:
                            value = value()
                        except Exception:
                            value = None
                    if not value:
                        continue
                    try:
                        items = list(value)
                    except Exception:
                        items = []
                    for item in items:
                        if isinstance(item, str):
                            text = item
                        else:
                            try:
                                text = json.dumps(item, ensure_ascii=False, default=str)
                            except Exception:
                                text = str(item)
                        text = _bound_text(_redact(text, secrets), 1000)
                        if text and (not notification_lines or notification_lines[-1] != text):
                            notification_lines.append(text)
                    break
        logs = (notification_lines or stderr_lines)[-max_lines:]
        return {
            "server_id": server_id,
            "connection": self._connection_summary(server_id),
            "stderr": "\n".join(stderr_lines),
            "logs": logs,
        }

    # ------------------------------------------------------------------ import / templates
    def import_servers(
        self,
        payload: Any,
        *,
        runtime: str = "container",
        timeout_s: Any = 30,
        enabled: bool = True,
        probe: bool = False,
    ) -> dict[str, Any]:
        clean_runtime = _clean_runtime(runtime)
        default_timeout = _clean_timeout(30 if timeout_s is None else timeout_s)
        clean_enabled = _clean_bool("enabled", enabled) if enabled is not None else True
        items: dict[str, Any] = {}
        if isinstance(payload, dict):
            if "mcpServers" in payload:
                raw_servers = payload.get("mcpServers")
                if not isinstance(raw_servers, dict):
                    raise McpValidationError("mcpServers must be an object")
                items = raw_servers
            else:
                items = payload
        else:
            raise McpValidationError("mcpServers must be an object")

        servers: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        secrets = self._secret_values()

        def expand(value: str) -> str:
            def _replace(match: re.Match[str]) -> str:
                name = match.group(1)
                if name not in os.environ:
                    raise McpValidationError(
                        f"missing environment variable for import: {name}"
                    )
                return os.environ.get(name, "")

            return _VAR_RE.sub(_replace, value)

        for raw_name, raw_cfg in items.items():
            name = raw_name if isinstance(raw_name, str) else str(raw_name)
            try:
                if not isinstance(raw_cfg, dict):
                    raise McpValidationError("server entry must be an object")
                if len(self._servers) >= MAX_SERVERS:
                    raise McpValidationError(
                        f"at most {MAX_SERVERS} MCP servers can be configured"
                    )
                kind = raw_cfg.get("type")
                if kind is None:
                    kind = raw_cfg.get("transport")
                kind_norm = str(kind).strip().lower() if kind is not None else ""
                raw_url = raw_cfg.get("url")
                has_url = isinstance(raw_url, str) and bool(raw_url.strip())
                raw_command = raw_cfg.get("command")
                has_command = (
                    isinstance(raw_command, str) and bool(raw_command.strip())
                )
                if kind_norm in {"http", "streamable-http", "streamablehttp"}:
                    transport = "http"
                elif kind_norm in {"", "stdio"}:
                    transport = "http" if (has_url and not has_command) else "stdio"
                else:
                    raise McpValidationError(
                        f"unsupported MCP transport type: {kind!r}"
                    )
                entry_timeout = raw_cfg.get("timeout_s")
                if entry_timeout is None:
                    entry_timeout = default_timeout
                if isinstance(entry_timeout, bool) or not isinstance(entry_timeout, int):
                    raise McpValidationError(
                        "timeout_s must be an integer between 1 and 300"
                    )
                if transport == "http":
                    if not has_url:
                        raise McpValidationError("url is required for http transport")
                    raw_headers = raw_cfg.get("headers")
                    headers: dict[str, str] = {}
                    if raw_headers is not None:
                        if not isinstance(raw_headers, dict):
                            raise McpValidationError(
                                "headers must be an object of string values"
                            )
                        for key, value in raw_headers.items():
                            if not isinstance(value, str):
                                raise McpValidationError(
                                    f"header value for {key} must be a string"
                                )
                            headers[str(key)] = value
                    server = self.create_server(
                        name=name,
                        transport="http",
                        runtime=clean_runtime,
                        command="",
                        url=raw_url,
                        headers=headers,
                        timeout_s=entry_timeout,
                        enabled=clean_enabled,
                        image=None,
                        probe=bool(probe),
                    )
                else:
                    raw_args = raw_cfg.get("args")
                    if raw_args is not None and not isinstance(raw_args, list):
                        raise McpValidationError("args must be a list of strings")
                    raw_env = raw_cfg.get("env")
                    env: dict[str, str] = {}
                    if raw_env is not None:
                        if not isinstance(raw_env, dict):
                            raise McpValidationError(
                                "env must be an object of string values"
                            )
                        for key, value in raw_env.items():
                            if not isinstance(value, str):
                                raise McpValidationError(
                                    f"env value for {key} must be a string"
                                )
                            env[str(key)] = expand(value)
                    server = self.create_server(
                        name=name,
                        transport="stdio",
                        runtime=clean_runtime,
                        command=raw_command if raw_command is not None else "",
                        args=raw_args,
                        env=env,
                        timeout_s=entry_timeout,
                        enabled=clean_enabled,
                        image=None,
                        probe=bool(probe),
                    )
                servers.append(server)
            except Exception as exc:  # noqa: BLE001 - per-entry errors are returned
                errors.append(
                    {
                        "name": name,
                        "error": _bound_text(
                            _redact(str(exc) or exc.__class__.__name__, secrets), 500
                        ),
                    }
                )
        return {"servers": servers, "errors": errors}

    def list_templates(self) -> list[dict[str, Any]]:
        """Static, offline import templates with editable placeholders."""

        return [
            {
                "id": "filesystem",
                "name": "Filesystem",
                "description": "本地文件系统 MCP（stdio，经 npx 启动；请替换 [ALLOWED_DIR]）。",
                "config": {
                    "mcpServers": {
                        "filesystem": {
                            "command": "npx",
                            "args": [
                                "-y",
                                "@modelcontextprotocol/server-filesystem",
                                "[ALLOWED_DIR]",
                            ],
                        }
                    }
                },
            },
            {
                "id": "fetch",
                "name": "Fetch",
                "description": "网页抓取 MCP（stdio，经 uvx 启动）。",
                "config": {
                    "mcpServers": {
                        "fetch": {
                            "command": "uvx",
                            "args": ["mcp-server-fetch"],
                        }
                    }
                },
            },
            {
                "id": "http",
                "name": "Streamable HTTP",
                "description": "远程 Streamable HTTP MCP 示例（请替换 [API_BASE_URL] 与认证头）。",
                "config": {
                    "mcpServers": {
                        "remote-http": {
                            "type": "http",
                            "url": "https://[API_BASE_URL]/mcp",
                            "headers": {"Authorization": "Bearer [API_TOKEN]"},
                        }
                    }
                },
            },
        ]

    # ------------------------------------------------------------------ tool execution
    def _acquire_call_slot(self, stop_event: Any = None) -> bool:
        with self._concurrency_cond:
            limit = max(1, int(self.max_tool_concurrency))
            while self._inflight_calls >= limit:
                if _stop_requested(stop_event):
                    return False
                self._concurrency_cond.wait(0.05)
            if _stop_requested(stop_event):
                return False
            self._inflight_calls += 1
            return True

    def _release_call_slot(self) -> None:
        with self._concurrency_cond:
            if self._inflight_calls > 0:
                self._inflight_calls -= 1
            self._concurrency_cond.notify()

    @staticmethod
    def _validate_arguments(
        full_name: str, schema: Any, args: dict[str, Any]
    ) -> str | None:
        if not isinstance(schema, dict) or not schema:
            return None
        try:
            from jsonschema import exceptions as _exceptions
            from jsonschema import validators as _validators
        except Exception:
            return None
        try:
            cls = _validators.validator_for(schema)
            cls.check_schema(schema)
        except Exception:
            # Invalid schema on the server side: skip validation, never crash.
            return None
        try:
            cls(schema).validate(args)
        except _exceptions.ValidationError as exc:
            path = ".".join(str(part) for part in (exc.absolute_path or ()))
            location = f" at {path}" if path else ""
            message = str(exc.message or "validation failed")
            return f"invalid arguments for {full_name}: {message}{location}"
        except Exception:
            return None
        return None

    def _parse_call_result(
        self,
        result: Any,
        secrets: list[str],
        *,
        context: McpContext,
        server_id: str,
        call_id: str,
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
        safe_text = _redact("\n".join(texts), secrets)
        total_bytes = len(safe_text.encode("utf-8"))
        truncated = False
        artifact_path = ""
        if len(safe_text) > MAX_MCP_OUTPUT_CHARS:
            truncated = True
            base_dir = (
                Path(context.artifact_dir)
                if context.artifact_dir is not None
                else self.data_dir / "mcp_artifacts"
            )
            try:
                target = base_dir / server_id / f"{call_id}.txt"
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(target, safe_text)
                artifact_path = (
                    str(target) if target.is_absolute() else str(target.resolve())
                )
            except Exception:
                artifact_path = ""
            safe_text = _bound_text(safe_text, MAX_MCP_OUTPUT_CHARS)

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
                    "preview": _bound_text(
                        serialized, MAX_MCP_STRUCTURED_CHARS - 100
                    ),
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
        if truncated:
            output["total_bytes"] = total_bytes
            if artifact_path:
                output["artifact"] = artifact_path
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
        context: McpContext | None = None,
    ) -> ToolResult:
        started = time.monotonic()
        active_context = context if context is not None else McpContext()
        tool_field = (
            full_name if isinstance(full_name, str) and full_name else str(full_name or "mcp")
        )
        raw_args = args
        secrets = self._secret_values()
        with self._lock:
            match = (
                self._match_tool_locked(full_name)
                if isinstance(full_name, str)
                else None
            )
            if match is not None:
                server_obj, tool_obj = match
                spec = self._tool_spec(server_obj, tool_obj)
                snapshot = self._snapshot(server_obj)
                server_tool_enabled = bool(tool_obj.get("enabled", True))
                server_enabled = bool(server_obj.get("enabled", True))
            else:
                spec = None
                snapshot = None
                server_tool_enabled = False
                server_enabled = False

        def _summarize_args() -> str:
            if raw_args is None:
                return ""
            try:
                safe = redact_value(raw_args, secrets)
                text = json.dumps(safe, ensure_ascii=False, default=str)
            except Exception:
                text = str(raw_args)
            text = _redact(text, secrets)
            return _bound_text(text, MAX_AUDIT_ARGS_CHARS)

        def finish(
            ok: bool,
            *,
            error: str | None = None,
            output: dict[str, Any] | None = None,
            artifact: str = "",
            output_chars: int = 0,
        ) -> ToolResult:
            duration_ms = int(round((time.monotonic() - started) * 1000))
            full_error = _redact(error, secrets) if error else ""
            tool_error = _bound_text(full_error, 800) if full_error else None
            audit_error = _bound_text(full_error, MAX_AUDIT_ERROR_CHARS)
            if spec is not None:
                server_id = spec["server_id"]
                server_name = spec["server_name"]
                tool_name = spec["tool"]
                risk = spec["risk"]
                approval = spec["approval"]
                transport_name = spec["transport"]
            else:
                server_id = ""
                server_name = ""
                tool_name = ""
                risk = ""
                approval = ""
                transport_name = ""
            if active_context.artifact_dir is not None:
                audit_path = Path(active_context.artifact_dir) / "audit.jsonl"
            else:
                audit_path = self.data_dir / "mcp_audit.jsonl"
            record = {
                "ts": utc_now_iso(),
                "session_id": active_context.session_id or "admin",
                "server_id": server_id,
                "server_name": server_name,
                "tool": tool_name,
                "full_name": tool_field,
                "risk": risk,
                "approval": approval,
                "transport": transport_name,
                "args_summary": _summarize_args(),
                "ok": bool(ok),
                "error": audit_error,
                "duration_ms": duration_ms,
                "output_chars": int(output_chars),
                "artifact": artifact or "",
                "ctx_container": active_context.container or "",
            }
            try:
                audit_path.parent.mkdir(parents=True, exist_ok=True)
                # Redact fields before JSON encoding so secrets containing
                # quotes/backslashes (which json.dumps escapes) are still
                # matched instead of slipping through a post-serialization
                # string replace.
                safe_record = redact_value(record, secrets)
                line = json.dumps(safe_record, ensure_ascii=False, default=str)
                line = _redact(line, secrets)
                with self._audit_lock:
                    with audit_path.open("a", encoding="utf-8", newline="\n") as handle:
                        handle.write(line + "\n")
            except Exception:
                pass
            return ToolResult(
                tool=tool_field,
                ok=bool(ok),
                output=output,
                error=None if ok else (tool_error or "MCP call failed"),
            )

        if spec is None or snapshot is None:
            return finish(
                False,
                error=f"MCP tool is not available or not uniquely mapped: {full_name}",
            )
        if not server_enabled or not server_tool_enabled:
            return finish(
                False,
                error=f"MCP tool is disabled for server or tool: {full_name}",
            )
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return finish(False, error="tool arguments must be a dictionary")
        # Compatibility: accept {"arguments": {...}} wrappers as direct args.
        if set(args.keys()) == {"arguments"} and isinstance(args.get("arguments"), dict):
            args = args["arguments"]

        schema_error = self._validate_arguments(
            full_name, spec.get("input_schema"), args
        )
        if schema_error is not None:
            return finish(False, error=schema_error)

        if snapshot["transport"] == "stdio" and snapshot["runtime"] == "container":
            if not active_context.container:
                return finish(
                    False,
                    error=(
                        f"MCP server {snapshot['name']} uses runtime=container but no "
                        "session container is available; refusing to fall back to the host"
                    ),
                )

        if not self._acquire_call_slot(stop_event):
            return finish(False, error="MCP call cancelled")

        conn: _Connection | None = None
        artifact = ""
        try:
            try:
                conn = self._acquire_connection(
                    snapshot["id"], active_context, snapshot, stop_event=stop_event
                )
            except Exception as exc:
                return finish(
                    False,
                    error=str(exc) or "MCP connection failed",
                )
            # _acquire_connection returns a lease (conn.active already
            # incremented); the outer finally always releases it.
            with self._lock:
                transport = conn.transport
                conn.last_used = time.monotonic()
            if _stop_requested(stop_event):
                return finish(False, error="stopped")
            if transport is None:
                return finish(False, error="MCP connection is not available")
            request_started = time.monotonic()
            try:
                result = transport.request(
                    "tools/call",
                    {"name": spec["tool"], "arguments": args},
                    timeout_s=float(snapshot["timeout_s"]),
                    stop_event=stop_event,
                )
            except Exception as exc:
                error_text = str(exc) or exc.__class__.__name__
                detail = error_text
                alive = False
                try:
                    alive = bool(transport.is_alive)
                except Exception:
                    alive = False
                stderr_text = ""
                try:
                    stderr_text = str(transport.stderr_text or "")
                except Exception:
                    stderr_text = ""
                if stderr_text and not alive and "stderr" not in detail.lower():
                    detail = f"{detail} (stderr: {_bound_text(stderr_text, 600)})"
                output: dict[str, Any] | None = None
                if stderr_text:
                    output = {
                        "stderr": _bound_text(_redact(stderr_text, secrets), 1000)
                    }
                # Any request-level transport failure (timeout, cancellation,
                # closed pipe, protocol error) drops the transport so the next
                # call rebuilds a fresh connection instead of talking to a
                # possibly poisoned or half-dead process.
                self._mark_connection_error(conn, detail, drop_transport=True)
                return finish(False, error=detail, output=output)
            with self._lock:
                conn.latency_ms = round(
                    (time.monotonic() - request_started) * 1000.0, 2
                )
                conn.protocol_version = (
                    self._transport_protocol(transport) or conn.protocol_version
                )
                conn.server_info = (
                    self._transport_info(transport) or conn.server_info
                )
                conn.last_used = time.monotonic()

            call_id = uuid.uuid4().hex
            output, ok, error = self._parse_call_result(
                result,
                secrets,
                context=active_context,
                server_id=snapshot["id"],
                call_id=call_id,
            )
            artifact = str(output.get("artifact") or "") if isinstance(output, dict) else ""
            output_chars = (
                len(output.get("text") or "") if isinstance(output, dict) else 0
            )
            return finish(
                ok,
                error=error,
                output=output,
                artifact=artifact,
                output_chars=output_chars,
            )
        except Exception as exc:  # noqa: BLE001 - tool failures are reported as data
            return finish(False, error=f"MCP call failed: {exc}")
        finally:
            if conn is not None:
                with self._lock:
                    conn.active = max(0, conn.active - 1)
                    conn.last_used = time.monotonic()
            self._release_call_slot()

    # ------------------------------------------------------------------ lifecycle
    def close_session(self, session_id: str) -> None:
        with self._lock:
            keys = [
                key
                for key, conn in self._connections.items()
                if conn.session_id == (session_id or "admin")
            ]
            conns = [self._connections.pop(key) for key in keys]
        for conn in conns:
            self._close_connection_obj(conn, remove=False)

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._connections.values())
            self._connections.clear()
        for conn in conns:
            self._close_connection_obj(conn, remove=False)
