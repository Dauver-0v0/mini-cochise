"""ToolRegistry: shell, file, scoped HTTP and verifier tools on the attacker container."""

from __future__ import annotations

import inspect
import json
import math
import re
import shlex
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlencode

from pydantic import JsonValue

from ..lab import (
    ATTACKER_WORKSPACE,
    DEFAULT_ATTACKER_CONTAINER,
    PROJECT_ROOT,
    CommandTimeout,
    LabError,
    LabLog,
    SubprocessRunner,
    VmLabEnvironment,
    execution_mode_from_env,
    host_shell_enabled,
    normalize_execution_mode,
    resolve_host_curl,
)
from ..models import TaskManifest, ToolResult
from ..tool_onboarding import GitHubToolService, ToolManifest, parse_github_url
from ..tasks import TASKS_DIR, ManifestError
from ..verifier import verify
from .pivot import (
    DEFAULT_PIVOT_SOCKS_PORT,
    PIVOT_CLOSE_TIMEOUT_S,
    PIVOT_EXEC_TIMEOUT_S,
    PIVOT_READY_TIMEOUT_S,
    PIVOT_TOOL_NAMES,
    PivotRecord,
    helper_argv,
    pivot_tool_spec,
    sanitize_pivot_text,
    validate_pivot_host,
    validate_pivot_password,
    validate_pivot_port,
    validate_pivot_username,
)
from .scope import is_target_in_scope, is_url_in_scope, shell_scope_violation
from .http_form import (
    COOKIE_JAR_NAME_RE,
    DEFAULT_COOKIE_JAR_NAME,
    HttpFormError,
    extract_html_title,
    header_value,
    normalize_user_fields,
    prepare_form_submission,
)

# Default built-in tool surface for formal tasks; never widened by pivots.
TOOL_NAMES = ("run_shell", "read_file", "http_request", "submit_proof")
PLUGIN_META_TOOL_NAMES = ("search_github_plugins", "request_plugin_install")
# Session-scoped network pivot tools: only custom-red-team manifests that
# explicitly carry these names (api._custom_task_from_request appends them).
__all__ = ["PIVOT_TOOL_NAMES", "TOOL_NAMES", "ToolRegistry"]
_PLUGIN_META_TOOL_SPECS: dict[str, dict[str, Any]] = {
    "search_github_plugins": {
        "name": "search_github_plugins",
        "id": "search_github_plugins",
        "kind": "plugin-meta",
        "description": (
            "只读搜索公开 GitHub 仓库，按自然语言插件需求返回真实候选及初步兼容提示"
            "（以接入预检为准）；不安装、不启用、不改变当前会话工具。"
        ),
        "capabilities": ["plugin-discovery"],
        "args_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "插件能力需求，可使用中文或英文，例如：SMB 枚举、端口转发、目录爆破",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 5,
                    "description": "返回候选数量上限",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    "request_plugin_install": {
        "name": "request_plugin_install",
        "id": "request_plugin_install",
        "kind": "plugin-meta",
        "description": (
            "仅对当前会话近期 search_github_plugins 真实返回过的 repo_url 创建待用户批准的安装请求；"
            "只生成 pending 请求，不直接启动 onboarding、不安装或启用插件，审批前不改变当前会话工具。"
        ),
        "capabilities": ["plugin-install-request"],
        "args_schema": {
            "type": "object",
            "properties": {
                "repo_url": {
                    "type": "string",
                    "description": "必须原样取自近期 search_github_plugins 返回的真实候选 repo_url",
                },
                "reason": {
                    "type": "string",
                    "default": "",
                    "description": "为什么该插件能补足当前工具能力",
                },
                "query": {
                    "type": "string",
                    "default": "",
                    "description": "触发本次发现的原始插件需求",
                },
            },
            "required": ["repo_url"],
            "additionalProperties": False,
        },
    },
}
MAX_SHELL_OUTPUT_CHARS = 4000
MAX_SHELL_TIMEOUT_S = 60.0
MAX_READ_CHARS = 20000
MAX_HTTP_BODY_CHARS = 4000
MAX_HTTP_TIMEOUT_S = 60.0
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _fail(tool: str, error: str, output: JsonValue = None) -> ToolResult:
    return ToolResult(tool=tool, ok=False, output=output, error=error)


def _parse_http_response(raw: str) -> tuple[int | None, dict[str, str], str]:
    """Parse curl -i output, skipping any interim 1xx header blocks."""

    normalized = raw.replace("\r\n", "\n")
    position = 0
    status_code: int | None = None
    headers: dict[str, str] = {}
    while normalized.startswith("HTTP/", position):
        header_end = normalized.find("\n\n", position)
        if header_end == -1:
            break
        block = normalized[position:header_end]
        lines = block.split("\n")
        match = re.match(r"HTTP/\S+\s+(\d{3})", lines[0])
        if match is None:
            break
        status_code = int(match.group(1))
        parsed_headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            key = key.strip().lower()
            if key:
                parsed_headers[key] = value.strip()
        headers = parsed_headers
        position = header_end + 2
        if 100 <= status_code < 200:
            continue
        break
    body = normalized[position:] if status_code is not None else normalized
    return status_code, headers, body


class ToolRegistry:
    """Execute agent tools inside the host-side attacker container.

    `run_shell` and `http_request` go through `docker exec` into the attacker
    container. `read_file` reads the host-side bind mount of the attacker
    workspace after resolving and confining the path. `submit_proof` calls the
    deterministic local verifier.
    """

    def __init__(
        self,
        *,
        runner: Any = None,
        attacker_container: str = DEFAULT_ATTACKER_CONTAINER,
        workspace_dir: Path | str = ATTACKER_WORKSPACE,
        scope: Sequence[str] | None = None,
        task: TaskManifest | None = None,
        tasks_dir: Path | str | None = None,
        logger: LabLog | None = None,
        max_http_body_chars: int = MAX_HTTP_BODY_CHARS,
        container_workspace: str | None = None,
        external_service: GitHubToolService | None = None,
        disabled_builtin_tools: Sequence[str] | None = None,
        allowed_tools: Sequence[str] | None = None,
        mcp_service: Any = None,
        mcp_context: Any = None,
        stop_event: Any = None,
        session_id: str | None = None,
        execution_mode: str | None = None,
    ) -> None:
        self.runner = runner or SubprocessRunner()
        self.execution_mode = normalize_execution_mode(execution_mode)
        self.attacker_container = attacker_container
        self.workspace_dir = Path(workspace_dir).resolve()
        self.scope = list(scope or [])
        self.task = task
        self.tasks_dir = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
        self.logger = logger or LabLog(None)
        self.max_http_body_chars = max_http_body_chars
        self.external_service = external_service
        self.mcp_service = mcp_service
        self.mcp_context = mcp_context
        self.stop_event = stop_event
        self.session_id = session_id
        self.disabled_builtin_tools: set[str] = {
            str(name) for name in (disabled_builtin_tools or ()) if str(name) in TOOL_NAMES
        }
        if allowed_tools is not None:
            self.allowed_tools: set[str] | None = {
                str(name) for name in allowed_tools if str(name)
            }
        elif task is not None:
            self.allowed_tools = {str(name) for name in task.allowed_tools}
        else:
            self.allowed_tools = None
        if container_workspace is not None:
            if not container_workspace.startswith("/") or ".." in container_workspace.split("/"):
                raise ValueError("container_workspace must be an absolute path without '..'")
            self.container_workspace = container_workspace.rstrip("/") or "/"
        else:
            self.container_workspace = None
        self.workspace_root = self.container_workspace or "/workspace"
        self._pivots: dict[str, PivotRecord] = {}
        self._pivot_lock = threading.RLock()
        self._http_cookie_run_id = uuid.uuid4().hex[:8]
        self._runner_accepts_env = self._accepts_env(runner=self.runner)

    @classmethod
    def from_environment(
        cls,
        env: VmLabEnvironment,
        *,
        scope: Sequence[str] | None = None,
        task: TaskManifest | None = None,
        tasks_dir: Path | str | None = None,
        disabled_builtin_tools: Sequence[str] | None = None,
        allowed_tools: Sequence[str] | None = None,
        mcp_service: Any = None,
        mcp_context: Any = None,
        stop_event: Any = None,
        session_id: str | None = None,
        execution_mode: str | None = None,
    ) -> "ToolRegistry":
        return cls(
            runner=env.runner,
            attacker_container=env.config.attacker_container,
            workspace_dir=env.workspace_dir,
            scope=env.config.scope_entries if scope is None else scope,
            task=task,
            tasks_dir=tasks_dir,
            logger=env.log,
            disabled_builtin_tools=disabled_builtin_tools,
            allowed_tools=allowed_tools,
            mcp_service=mcp_service,
            mcp_context=mcp_context,
            stop_event=stop_event,
            session_id=session_id,
            execution_mode=execution_mode
            if execution_mode is not None
            else execution_mode_from_env(),
        )

    @classmethod
    def for_task(
        cls,
        task: TaskManifest,
        *,
        runner: Any = None,
        attacker_container: str = DEFAULT_ATTACKER_CONTAINER,
        workspace_dir: Path | str = ATTACKER_WORKSPACE,
        tasks_dir: Path | str | None = None,
        logger: LabLog | None = None,
        container_workspace: str | None = None,
        external_service: GitHubToolService | None = None,
        disabled_builtin_tools: Sequence[str] | None = None,
        allowed_tools: Sequence[str] | None = None,
        mcp_service: Any = None,
        mcp_context: Any = None,
        stop_event: Any = None,
        session_id: str | None = None,
        execution_mode: str | None = None,
    ) -> "ToolRegistry":
        scope: list[str] = list(task.scope)
        if task.target is not None:
            for entry in task.target.scope:
                if entry not in scope:
                    scope.append(entry)
        return cls(
            runner=runner,
            attacker_container=attacker_container,
            workspace_dir=workspace_dir,
            scope=scope,
            task=task,
            tasks_dir=tasks_dir,
            logger=logger,
            container_workspace=container_workspace,
            external_service=external_service,
            disabled_builtin_tools=disabled_builtin_tools,
            allowed_tools=allowed_tools,
            mcp_service=mcp_service,
            mcp_context=mcp_context,
            stop_event=stop_event,
            session_id=session_id,
            execution_mode=execution_mode
            if execution_mode is not None
            else execution_mode_from_env(),
        )

    @staticmethod
    def _accepts_env(runner: Any) -> bool:
        """Whether ``runner.run`` accepts the optional ``env=`` keyword.

        Real SubprocessRunner does; older/fake runners without it still work
        through the docker ``-e SSHPASS=...`` fallback (never used for the
        standard runner, whose secrets stay out of argv).
        """

        run = getattr(runner, "run", None)
        if not callable(run):
            return False
        try:
            parameters = inspect.signature(run).parameters.values()
        except (TypeError, ValueError):
            return False
        for parameter in parameters:
            if parameter.name == "env" or parameter.kind == inspect.Parameter.VAR_KEYWORD:
                return True
        return False

    @property
    def available_tools(self) -> list[str]:
        names = [
            name
            for name in TOOL_NAMES
            if name not in self.disabled_builtin_tools
            and (self.allowed_tools is None or name in self.allowed_tools)
        ]
        if self.external_service is not None:
            try:
                manifests = self.external_service.enabled_tools()
            except Exception:
                manifests = []
            for manifest in manifests:
                if not self._external_allowed(manifest):
                    continue
                for name in (manifest.name, manifest.id):
                    if name and name not in names:
                        names.append(name)
        if self.mcp_service is not None:
            for spec in self._enabled_mcp_specs():
                name = str(spec.get("name") or "")
                if name and self.allowed_tools is not None and name not in self.allowed_tools:
                    continue
                if name and name not in names:
                    names.append(name)
        for name in PLUGIN_META_TOOL_NAMES:
            if self._meta_tool_available(name) and name not in names:
                names.append(name)
        for name in PIVOT_TOOL_NAMES:
            if self._pivot_tool_available(name) and name not in names:
                names.append(name)
        return names

    def _pivot_tool_available(self, name: str) -> bool:
        """Network pivots exist only for custom tasks that allow them."""

        if name not in PIVOT_TOOL_NAMES:
            return False
        if self.execution_mode == "host":
            # Host mode has no Docker/SSH tunnel helper; never advertise pivots.
            return False
        if self.task is None or self.task.category != "custom-red-team":
            return False
        if self.allowed_tools is None:
            return False
        return name in self.allowed_tools

    def _meta_session_id(self) -> str | None:
        if self.session_id is not None and str(self.session_id).strip():
            return str(self.session_id).strip()
        value = getattr(self.mcp_context, "session_id", None)
        if value is not None and str(value).strip():
            return str(value).strip()
        return None

    def _meta_tool_available(self, name: str) -> bool:
        """Plugin meta tools exist only for custom tasks that allow them."""

        if name not in PLUGIN_META_TOOL_NAMES:
            return False
        if self.external_service is None:
            return False
        if self.task is None or self.task.category != "custom-red-team":
            return False
        if self.allowed_tools is None:
            return False
        return name in self.allowed_tools

    def _external_allowed(self, manifest: ToolManifest) -> bool:
        if self.allowed_tools is None:
            return True
        return manifest.name in self.allowed_tools or manifest.id in self.allowed_tools

    def _enabled_mcp_specs(self) -> list[dict[str, Any]]:
        if self.mcp_service is None:
            return []
        try:
            specs = self.mcp_service.enabled_tool_specs()
        except Exception:
            return []
        return [spec for spec in specs or [] if isinstance(spec, dict)]

    def _mcp_capabilities(self) -> list[dict[str, Any]]:
        capabilities: list[dict[str, Any]] = []
        for spec in self._enabled_mcp_specs():
            name = str(spec.get("name") or "")
            if not name:
                continue
            if self.allowed_tools is not None and name not in self.allowed_tools:
                continue
            schema = spec.get("input_schema")
            capabilities.append(
                {
                    "name": name,
                    "id": name,
                    "kind": "mcp",
                    "server": spec.get("server_id") or spec.get("server") or "",
                    "server_name": spec.get("server_name") or "",
                    "description": str(spec.get("description") or ""),
                    "capabilities": [str(spec.get("tool") or spec.get("tool_name") or "")],
                    "args_schema": dict(schema) if isinstance(schema, dict) else {},
                    "timeout_s": int(spec.get("timeout_s") or 30),
                    "risk": str(spec.get("risk") or "active"),
                    "approval": str(spec.get("approval") or "inherit"),
                    "full_name": str(spec.get("full_name") or name),
                    "transport": str(spec.get("transport") or ""),
                }
            )
        return capabilities

    def external_capabilities(self) -> list[dict[str, Any]]:
        capabilities: list[dict[str, Any]] = []
        if self.external_service is not None:
            try:
                raw = list(self.external_service.planner_capabilities() or [])
            except Exception:
                raw = []
            if self.allowed_tools is None:
                capabilities.extend(item for item in raw if isinstance(item, dict))
            else:
                try:
                    enabled_manifests = self.external_service.enabled_tools()
                except Exception:
                    enabled_manifests = []
                by_id = {manifest.id: manifest for manifest in enabled_manifests}
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    manifest = by_id.get(str(item.get("id") or ""))
                    if manifest is not None and self._external_allowed(manifest):
                        capabilities.append(item)
                        continue
                    names = {str(item.get("name") or ""), str(item.get("id") or "")}
                    if names & self.allowed_tools:
                        capabilities.append(item)
        capabilities.extend(self._mcp_capabilities())
        for name in PLUGIN_META_TOOL_NAMES:
            if not self._meta_tool_available(name):
                continue
            spec = _PLUGIN_META_TOOL_SPECS[name]
            capabilities.append(json.loads(json.dumps(spec, ensure_ascii=False)))
        for name in PIVOT_TOOL_NAMES:
            if self._pivot_tool_available(name):
                capabilities.append(pivot_tool_spec(name))
        return capabilities

    def _log(
        self,
        tool: str,
        ok: bool,
        duration: float,
        *,
        network: str | None = None,
        detail: dict[str, JsonValue] | None = None,
    ) -> None:
        self.logger.write(
            "tool_result",
            network=network,
            tool=tool,
            result="ok" if ok else "error",
            duration=duration,
            detail=detail or {},
        )

    def run_shell(self, command: str, timeout_s: float = MAX_SHELL_TIMEOUT_S) -> ToolResult:
        started = time.monotonic()
        if not isinstance(command, str) or not command.strip():
            return _fail("run_shell", "command must be a non-empty string")
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(float(timeout_s))
            or timeout_s <= 0
        ):
            return _fail("run_shell", "timeout_s must be a positive number")
        with self._pivot_lock:
            pivot_loopback_ports = {
                record.socks_port for record in self._pivots.values()
            }
        scope_problem = shell_scope_violation(
            command, self.scope, allowed_loopback_ports=sorted(pivot_loopback_ports)
        )
        if scope_problem is not None:
            self._log(
                "run_shell",
                False,
                time.monotonic() - started,
                network="attacker-container",
                detail={"scope_checked": True, "scope_blocked": True},
            )
            return _fail("run_shell", f"scope guard rejected command: {scope_problem}")
        effective = min(float(timeout_s), MAX_SHELL_TIMEOUT_S)
        if self.execution_mode == "host":
            return self._run_shell_host(command, effective, started)
        shell_command = command
        if self.container_workspace and self.container_workspace != "/workspace":
            shell_command = f"cd {shlex.quote(self.container_workspace)} && {command}"
        try:
            result = self.runner.run(
                [
                    "docker",
                    "exec",
                    self.attacker_container,
                    "sh",
                    "-lc",
                    shell_command,
                ],
                timeout_s=effective,
            )
        except CommandTimeout as exc:
            stdout, stdout_cut = _truncate(exc.stdout or "", MAX_SHELL_OUTPUT_CHARS)
            stderr, stderr_cut = _truncate(exc.stderr or "", MAX_SHELL_OUTPUT_CHARS)
            output = {
                "exit_code": 124,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": stdout_cut or stderr_cut,
            }
            tool_result = _fail("run_shell", f"timeout after {effective:g}s", output)
        except LabError as exc:
            tool_result = _fail("run_shell", str(exc))
        else:
            stdout, stdout_cut = _truncate(result.stdout or "", MAX_SHELL_OUTPUT_CHARS)
            stderr, stderr_cut = _truncate(result.stderr or "", MAX_SHELL_OUTPUT_CHARS)
            output = {
                "exit_code": result.exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": stdout_cut or stderr_cut,
            }
            ok = result.exit_code == 0
            tool_result = ToolResult(
                tool="run_shell",
                ok=ok,
                output=output,
                error=None if ok else f"exit code {result.exit_code}",
            )
        self._log(
            "run_shell",
            tool_result.ok,
            time.monotonic() - started,
            network="attacker-container",
            detail={"timeout_s": effective},
        )
        return tool_result

    def _run_shell_host(
        self, command: str, effective: float, started: float
    ) -> ToolResult:
        """Run a scope-checked command through host PowerShell (opt-in only)."""

        network = "host-powershell"
        if not host_shell_enabled():
            self._log(
                "run_shell",
                False,
                time.monotonic() - started,
                network=network,
                detail={
                    "execution_mode": "host",
                    "reason": "host_shell_disabled",
                },
            )
            return _fail(
                "run_shell",
                "host shell execution is disabled; set "
                "MINI_COCHISE_ALLOW_HOST_SHELL=1 to enable run_shell in host mode",
            )
        try:
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._log(
                "run_shell",
                False,
                time.monotonic() - started,
                network=network,
                detail={
                    "execution_mode": "host",
                    "reason": "workspace_unavailable",
                },
            )
            return _fail("run_shell", f"host workspace is unavailable: {exc}")
        argv = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
        ]
        try:
            result = self.runner.run(
                argv, timeout_s=effective, cwd=str(self.workspace_dir)
            )
        except CommandTimeout as exc:
            stdout, stdout_cut = _truncate(exc.stdout or "", MAX_SHELL_OUTPUT_CHARS)
            stderr, stderr_cut = _truncate(exc.stderr or "", MAX_SHELL_OUTPUT_CHARS)
            output = {
                "exit_code": 124,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": stdout_cut or stderr_cut,
            }
            tool_result = _fail("run_shell", f"timeout after {effective:g}s", output)
        except (LabError, OSError) as exc:
            tool_result = _fail("run_shell", str(exc))
        else:
            stdout, stdout_cut = _truncate(result.stdout or "", MAX_SHELL_OUTPUT_CHARS)
            stderr, stderr_cut = _truncate(result.stderr or "", MAX_SHELL_OUTPUT_CHARS)
            output = {
                "exit_code": result.exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": stdout_cut or stderr_cut,
            }
            ok = result.exit_code == 0
            tool_result = ToolResult(
                tool="run_shell",
                ok=ok,
                output=output,
                error=None if ok else f"exit code {result.exit_code}",
            )
        self._log(
            "run_shell",
            tool_result.ok,
            time.monotonic() - started,
            network=network,
            detail={"timeout_s": effective, "execution_mode": "host"},
        )
        return tool_result

    def _resolve_workspace_path(self, path: str) -> Path:
        if not isinstance(path, str) or not path.strip() or "\x00" in path:
            raise ValueError("path must be a non-empty string")
        normalized = path.replace("\\", "/")
        # Accept absolute container paths under /workspace or the configured
        # container_workspace (e.g. /workspace/sessions/<sid> for fallback).
        prefixes = ["/workspace"]
        if self.container_workspace and self.container_workspace != "/":
            prefixes.append(self.container_workspace.rstrip("/"))
        relative: str | None = None
        for prefix in sorted(set(prefixes), key=len, reverse=True):
            if normalized == prefix:
                relative = ""
                break
            if normalized.startswith(prefix + "/"):
                relative = normalized[len(prefix) :].lstrip("/")
                break
        if relative is None:
            if Path(path).is_absolute():
                if self.execution_mode == "host":
                    candidate = Path(path).resolve()
                    if candidate.is_relative_to(self.workspace_dir):
                        return candidate
                    raise ValueError("path must be inside the host workspace")
                raise ValueError("path must be inside the attacker workspace")
            relative = normalized
        if not relative:
            raise ValueError("path must point to a file inside the attacker workspace")
        candidate = (self.workspace_dir / relative).resolve()
        if not candidate.is_relative_to(self.workspace_dir):
            raise ValueError("path escapes the attacker workspace")
        return candidate

    def read_file(self, path: str, offset: int = 0, limit: int = MAX_READ_CHARS) -> ToolResult:
        started = time.monotonic()
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            return _fail("read_file", "offset must be a non-negative integer")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            return _fail("read_file", "limit must be a positive integer")
        try:
            candidate = self._resolve_workspace_path(path)
        except ValueError as exc:
            return _fail("read_file", str(exc))
        if not candidate.exists():
            return _fail("read_file", f"file not found: {path}")
        if not candidate.is_file():
            return _fail("read_file", f"not a regular file: {path}")
        effective_limit = min(limit, MAX_READ_CHARS)
        try:
            # Stream the file so a large file never has to be materialized in
            # memory; only the requested window is retained. TextIOWrapper's
            # incremental newline translation matches Path.read_text() even
            # when a CRLF pair straddles a read chunk boundary.
            with candidate.open("r", encoding="utf-8", errors="replace") as handle:
                skip = offset
                pieces: list[str] = []
                collected = 0
                total_chars = 0
                while True:
                    block = handle.read(65536)
                    if not block:
                        break
                    total_chars += len(block)
                    if skip:
                        if skip >= len(block):
                            skip -= len(block)
                            continue
                        block = block[skip:]
                        skip = 0
                    if collected < effective_limit:
                        piece = block[: effective_limit - collected]
                        pieces.append(piece)
                        collected += len(piece)
            content = "".join(pieces)
        except OSError as exc:
            return _fail("read_file", f"cannot read file: {exc}")
        truncated = offset + len(content) < total_chars
        output = {
            "path": path,
            "content": content,
            "offset": offset,
            "limit": effective_limit,
            "total_chars": total_chars,
            "truncated": truncated,
        }
        result = ToolResult(tool="read_file", ok=True, output=output)
        self._log(
            "read_file",
            True,
            time.monotonic() - started,
            network="attacker-workspace",
            detail={"offset": offset, "limit": effective_limit, "truncated": truncated},
        )
        return result

    def http_request(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        body: Any = None,
        timeout_s: float = 10.0,
        pivot_id: str = "",
        auto_form: bool = False,
        cookie_jar: str = "",
    ) -> ToolResult:
        started = time.monotonic()
        if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z]{2,10}", method):
            return _fail("http_request", "method must be an HTTP method name")
        if not isinstance(pivot_id, str):
            return _fail("http_request", "pivot_id must be a string")
        if not isinstance(auto_form, bool):
            return _fail("http_request", "auto_form must be a boolean")
        if not isinstance(cookie_jar, str) or (
            cookie_jar and not COOKIE_JAR_NAME_RE.fullmatch(cookie_jar)
        ):
            return _fail(
                "http_request",
                "cookie_jar must be empty or match [A-Za-z0-9_-]{1,32}",
            )
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(float(timeout_s))
            or timeout_s <= 0
        ):
            return _fail("http_request", "timeout_s must be a positive number")
        method = method.upper()
        effective_timeout = min(float(timeout_s), MAX_HTTP_TIMEOUT_S)
        if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
            return _fail("http_request", "url must be a valid URL without whitespace")
        final_url = url
        if params is not None:
            if not isinstance(params, dict):
                return _fail("http_request", "params must be a dictionary")
            if params:
                separator = "&" if "?" in final_url else "?"
                final_url = f"{final_url}{separator}{urlencode(params, doseq=True)}"
        if not is_url_in_scope(final_url, self.scope):
            return _fail("http_request", "URL is not within the allowed scope")
        if pivot_id and self.execution_mode == "host":
            return _fail(
                "http_request",
                "pivot_id is not supported in host execution mode; "
                "network pivots require Docker",
            )
        pivot_socks_port: int | None = None
        if pivot_id:
            with self._pivot_lock:
                pivot = self._pivots.get(pivot_id)
            if pivot is None:
                return _fail(
                    "http_request",
                    f"unknown or closed pivot_id: {pivot_id}",
                )
            pivot_socks_port = pivot.socks_port

        header_map: dict[str, str] = {}
        if headers is not None:
            if not isinstance(headers, dict):
                return _fail("http_request", "headers must be a dictionary")
            for key, value in headers.items():
                if not isinstance(key, str) or not _HEADER_NAME.fullmatch(key):
                    return _fail("http_request", f"invalid header name: {key!r}")
                if not isinstance(value, str) or "\r" in value or "\n" in value:
                    return _fail("http_request", f"invalid header value for {key!r}")
                header_map[key] = value

        jar_name = cookie_jar or DEFAULT_COOKIE_JAR_NAME
        # Passing cookie_jar explicitly is enough to persist/reuse cookies even
        # for ordinary GET/POST calls (for example after a login performed by
        # auto_form=True).  auto_form remains the switch that enables HTML form
        # parsing and auto-submission for POST requests.
        use_cookie_jar = auto_form or bool(cookie_jar)
        if self.execution_mode == "host":
            host_jar_path = (
                Path(tempfile.gettempdir())
                / f"mini-cochise-http-{self._http_cookie_run_id}"
                / f"{jar_name}.cookies"
            )
            jar_path = str(host_jar_path) if use_cookie_jar else ""
            if use_cookie_jar:
                try:
                    host_jar_path.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    return _fail(
                        "http_request",
                        f"cannot prepare host cookie jar directory: {exc}",
                    )
        else:
            jar_path = (
                f"/tmp/mc-http-{self._http_cookie_run_id}-{jar_name}.cookies"
                if use_cookie_jar
                else ""
            )

        def build_curl_args(
            target_url: str,
            request_method: str,
            request_headers: dict[str, str],
            data: str | None,
        ) -> list[str]:
            if self.execution_mode == "host":
                args = [resolve_host_curl()]
            else:
                args = [
                    "docker",
                    "exec",
                    self.attacker_container,
                    "curl",
                ]
            if pivot_socks_port is not None:
                # Remote DNS through the SSH SOCKS tunnel; never via container DNS.
                args += ["--socks5-hostname", f"127.0.0.1:{pivot_socks_port}"]
            args += [
                "-sS",
                "-i",
                "--max-time",
                f"{effective_timeout:g}",
                "-X",
                request_method,
            ]
            if use_cookie_jar:
                # Persistent per-registry jar inside the attacker container.
                args += ["-c", jar_path, "-b", jar_path]
            for key, value in request_headers.items():
                args += ["-H", f"{key}: {value}"]
            if data is not None:
                args += ["--data-raw", data]
            args.append(target_url)
            return args

        def execute_curl(
            curl_args: list[str], *, expose_raw: bool
        ) -> tuple[int | None, dict[str, str], str, ToolResult | None]:
            try:
                result = self.runner.run(curl_args, timeout_s=effective_timeout + 5)
            except CommandTimeout:
                return (
                    None,
                    {},
                    "",
                    _fail("http_request", f"timeout after {effective_timeout:g}s"),
                )
            except LabError as exc:
                return None, {}, "", _fail("http_request", str(exc))
            if result.exit_code != 0:
                stderr, _ = _truncate((result.stderr or "").strip(), 1000)
                return (
                    None,
                    {},
                    "",
                    _fail(
                        "http_request",
                        f"curl exited with code {result.exit_code}: {stderr}",
                        {"exit_code": result.exit_code, "stderr": stderr},
                    ),
                )
            status_code, response_headers, response_body = _parse_http_response(
                result.stdout or ""
            )
            if status_code is None:
                if expose_raw:
                    raw_head, _ = _truncate(result.stdout or "", MAX_HTTP_BODY_CHARS)
                    failure = _fail(
                        "http_request",
                        "unable to parse HTTP response",
                        {"raw": raw_head},
                    )
                else:
                    failure = _fail("http_request", "unable to parse HTTP response")
                return None, {}, "", failure
            return status_code, response_headers, response_body, None

        auto_meta: dict[str, JsonValue] | None = None
        response_url = final_url
        tool_result: ToolResult | None = None

        if auto_form and method == "POST":
            try:
                user_pairs = normalize_user_fields(
                    body, header_value(header_map, "content-type")
                )
            except HttpFormError as exc:
                tool_result = _fail("http_request", str(exc))
            else:
                page_headers = {
                    key: value
                    for key, value in header_map.items()
                    if key.lower() not in ("content-type", "content-length")
                }
                _page_status, _page_headers, page_body, failure = execute_curl(
                    build_curl_args(final_url, "GET", page_headers, None),
                    expose_raw=False,
                )
                if failure is not None:
                    tool_result = _fail(
                        "http_request", f"auto_form page fetch failed: {failure.error}"
                    )
                else:
                    try:
                        prepared = prepare_form_submission(
                            page_body, final_url, user_pairs
                        )
                    except HttpFormError as exc:
                        tool_result = _fail("http_request", str(exc))
                    else:
                        post_url = prepared.action_url
                        if not is_url_in_scope(post_url, self.scope):
                            tool_result = _fail(
                                "http_request",
                                "auto_form form action is not within the allowed scope",
                            )
                        else:
                            post_headers = dict(header_map)
                            if not any(
                                key.lower() == "content-type"
                                for key in post_headers
                            ):
                                post_headers["Content-Type"] = (
                                    "application/x-www-form-urlencoded"
                                )
                            auto_meta = {
                                "enabled": True,
                                "page_url": final_url,
                                "action": post_url,
                                "method": "POST",
                                "auto_filled": list(prepared.auto_filled),
                                "cookie_jar": jar_name,
                            }
                            (
                                status_code,
                                response_headers,
                                response_body,
                                failure,
                            ) = execute_curl(
                                build_curl_args(
                                    post_url, "POST", post_headers, prepared.body
                                ),
                                expose_raw=False,
                            )
                            if failure is not None:
                                tool_result = failure
                            else:
                                response_url = post_url
                                body_text, truncated = _truncate(
                                    response_body, self.max_http_body_chars
                                )
                                output: dict[str, Any] = {
                                    "status_code": status_code,
                                    "url": response_url,
                                    "auto_form": auto_meta,
                                    "page_title": extract_html_title(response_body),
                                    "headers": response_headers,
                                    "body": body_text,
                                    "truncated": truncated,
                                }
                                tool_result = ToolResult(
                                    tool="http_request", ok=True, output=output
                                )

        if tool_result is None:
            # Legacy path (auto_form=False), or auto_form=True on a non-POST
            # method where the jar is attached but no form is auto-submitted.
            request_headers = dict(header_map)
            post_data: str | None = None
            if body is not None:
                if isinstance(body, str):
                    post_data = body
                else:
                    post_data = json.dumps(body, ensure_ascii=False)
                    if not any(
                        key.lower() == "content-type" for key in request_headers
                    ):
                        request_headers["Content-Type"] = "application/json"
            curl_args = build_curl_args(
                final_url, method, request_headers, post_data
            )
            (
                status_code,
                response_headers,
                response_body,
                failure,
            ) = execute_curl(curl_args, expose_raw=not auto_form)
            if failure is not None:
                tool_result = failure
            else:
                if auto_form:
                    auto_meta = {
                        "enabled": True,
                        "page_url": final_url,
                        "action": final_url,
                        "method": method,
                        "auto_filled": [],
                        "cookie_jar": jar_name,
                    }
                body_text, truncated = _truncate(
                    response_body, self.max_http_body_chars
                )
                if auto_meta is not None:
                    output = {
                        "status_code": status_code,
                        "url": response_url,
                        "auto_form": auto_meta,
                        "page_title": extract_html_title(response_body),
                        "headers": response_headers,
                        "body": body_text,
                        "truncated": truncated,
                    }
                else:
                    output = {
                        "status_code": status_code,
                        "headers": response_headers,
                        "body": body_text,
                        "truncated": truncated,
                        "url": response_url,
                    }
                tool_result = ToolResult(
                    tool="http_request", ok=True, output=output
                )

        detail: dict[str, JsonValue] = {"scope_checked": True}
        if pivot_socks_port is not None:
            detail["pivot_id"] = pivot_id
            detail["socks_port"] = pivot_socks_port
        if auto_form:
            detail["auto_form"] = (
                auto_meta
                if auto_meta is not None
                else {"enabled": True, "cookie_jar": jar_name}
            )
        if tool_result.ok and isinstance(tool_result.output, dict):
            status_code = tool_result.output.get("status_code")
            if isinstance(status_code, int):
                detail["status_code"] = status_code
        self._log(
            "http_request",
            tool_result.ok,
            time.monotonic() - started,
            network=(
                "host->http"
                if self.execution_mode == "host"
                else ("pivot" if pivot_socks_port is not None else "attacker->http")
            ),
            detail=detail,
        )
        return tool_result

    # ------------------------------------------------------------------ network pivot
    def _run_pivot_helper(
        self,
        mode: str,
        *args: str,
        password: str = "",
        timeout_s: float = PIVOT_CLOSE_TIMEOUT_S,
    ) -> Any:
        """Run the container-side pivot helper through ``docker exec``.

        The SSH password travels in the docker CLI environment
        (``docker exec -e SSHPASS``) for env-capable runners, so it never
        appears in argv, tool results or lab logs.  Legacy/custom runners
        without an ``env=`` keyword fall back to ``-e SSHPASS=...``.
        """

        if self.execution_mode == "host":
            raise LabError(
                "network pivot helpers are not supported in host execution mode"
            )
        command = ["docker", "exec"]
        env: dict[str, str] | None = None
        if password:
            if self._runner_accepts_env:
                command += ["-e", "SSHPASS"]
                env = {"SSHPASS": password}
            else:
                command += ["-e", f"SSHPASS={password}"]
        command += [self.attacker_container, *helper_argv(mode, *args)]
        if env is not None:
            return self.runner.run(command, timeout_s=timeout_s, env=env)
        return self.runner.run(command, timeout_s=timeout_s)

    @staticmethod
    def _parse_pivot_payload(stdout: object) -> dict[str, Any] | None:
        raw = str(stdout or "").strip()
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict):
                return payload
        return None

    def pivot_open(
        self,
        host: str,
        username: str,
        password: str = "",
        port: int = 22,
        socks_port: int = DEFAULT_PIVOT_SOCKS_PORT,
    ) -> ToolResult:
        started = time.monotonic()
        tool = "pivot_open"
        if self.execution_mode == "host":
            return _fail(
                tool,
                f"{tool} is not supported in host execution mode; "
                "network pivots require Docker",
            )
        if not self._pivot_tool_available(tool):
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        secret = password if isinstance(password, str) else ""

        def fail(error: str, detail: dict[str, JsonValue] | None = None) -> ToolResult:
            safe_error = sanitize_pivot_text(error, secret)
            log_detail: dict[str, JsonValue] = {"status": "failed"}
            if detail:
                log_detail.update(detail)
            self._log(
                tool,
                False,
                time.monotonic() - started,
                network="pivot",
                detail=log_detail,
            )
            return _fail(tool, safe_error)

        normalized_host, problem = validate_pivot_host(host)
        if problem is not None or normalized_host is None:
            return fail(problem or "invalid host")
        problem = validate_pivot_username(username)
        if problem is not None:
            return fail(problem)
        problem = validate_pivot_password(password)
        if problem is not None:
            return fail(problem)
        problem = validate_pivot_port(port, name="port")
        if problem is not None:
            return fail(problem)
        problem = validate_pivot_port(
            socks_port, name="socks_port", minimum=1024
        )
        if problem is not None:
            return fail(problem)
        if not is_target_in_scope(normalized_host, port, self.scope):
            return fail(
                f"SSH target is not within the allowed scope: {normalized_host}:{port}",
                {
                    "scope_checked": True,
                    "scope_blocked": True,
                    "host": normalized_host,
                    "port": port,
                },
            )

        with self._pivot_lock:
            pivot_id = f"pv-{uuid.uuid4().hex[:8]}"
            while pivot_id in self._pivots:
                pivot_id = f"pv-{uuid.uuid4().hex[:8]}"
        auth_mode = "password" if secret else "none"
        try:
            result = self._run_pivot_helper(
                "open",
                normalized_host,
                str(port),
                username,
                str(socks_port),
                pivot_id,
                f"{PIVOT_READY_TIMEOUT_S:g}",
                auth_mode,
                password=secret,
                timeout_s=PIVOT_EXEC_TIMEOUT_S,
            )
        except CommandTimeout as exc:
            tail = sanitize_pivot_text(
                ((exc.stderr or "") + "\n" + (exc.stdout or "")).strip()[-800:],
                secret,
            )
            return fail(
                f"pivot_open timed out after {PIVOT_EXEC_TIMEOUT_S:g}s"
                + (f": {tail}" if tail else ""),
                {"pivot_id": pivot_id},
            )
        except LabError as exc:
            return fail(
                f"pivot_open failed to run docker exec: {exc}",
                {"pivot_id": pivot_id},
            )

        payload = self._parse_pivot_payload(result.stdout)
        if result.exit_code != 0 or not payload or payload.get("ok") is not True:
            if payload and payload.get("error"):
                message = str(payload["error"])
            else:
                message = sanitize_pivot_text(
                    (result.stderr or result.stdout or "").strip()[-800:],
                    secret,
                )
                if not message:
                    message = f"docker exec exited with code {result.exit_code}"
            return fail(message, {"pivot_id": pivot_id})

        pid = payload.get("pid")
        chosen_port = payload.get("socks_port")
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 1
            or isinstance(chosen_port, bool)
            or not isinstance(chosen_port, int)
            or not socks_port <= chosen_port <= min(65535, socks_port + 49)
        ):
            return fail(
                "pivot helper returned an invalid pid/socks_port response",
                {"pivot_id": pivot_id},
            )
        record = PivotRecord(
            pivot_id=pivot_id,
            host=normalized_host,
            port=port,
            username=username,
            socks_port=chosen_port,
            pid=pid,
            container=self.attacker_container,
            proxychains_config=str(payload.get("proxychains_config") or ""),
        )
        with self._pivot_lock:
            self._pivots[pivot_id] = record
        output = record.public()
        output["port_auto_shifted"] = chosen_port != socks_port
        proxy_clean = "env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy"
        output["usage"] = {
            "http_request": (
                f'http_request(method="GET", url="http://<scope-host>:<port>/", '
                f'pivot_id="{pivot_id}")'
            ),
            "curl": (
                f"curl --socks5-hostname 127.0.0.1:{chosen_port} "
                "http://<scope-host>:<port>/"
            ),
            "nmap": (
                f"{proxy_clean} proxychains4 -f {record.proxychains_config} "
                f"nmap -sT -Pn -n -p <ports> <scope-host>"
                if record.proxychains_config
                else ""
            ),
            "proxychains": (
                f"{proxy_clean} proxychains4 -f {record.proxychains_config} <command>"
                if record.proxychains_config
                else ""
            ),
        }
        self._log(
            tool,
            True,
            time.monotonic() - started,
            network="pivot",
            detail={
                "pivot_id": pivot_id,
                "host": normalized_host,
                "port": port,
                "socks_port": chosen_port,
                "status": "ready",
            },
        )
        return ToolResult(tool=tool, ok=True, output=output)

    def pivot_close(self, pivot_id: str = "") -> ToolResult:
        started = time.monotonic()
        tool = "pivot_close"
        if self.execution_mode == "host":
            return _fail(
                tool,
                f"{tool} is not supported in host execution mode; "
                "network pivots require Docker",
            )
        if not self._pivot_tool_available(tool):
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        if not isinstance(pivot_id, str):
            return _fail(tool, "pivot_id must be a string")

        def fail(error: str, detail: dict[str, JsonValue] | None = None) -> ToolResult:
            log_detail: dict[str, JsonValue] = {"status": "failed"}
            if detail:
                log_detail.update(detail)
            self._log(
                tool,
                False,
                time.monotonic() - started,
                network="pivot",
                detail=log_detail,
            )
            return _fail(tool, error)

        requested = pivot_id.strip()
        with self._pivot_lock:
            open_pivots = dict(self._pivots)
        if not requested:
            if not open_pivots:
                self._log(
                    tool,
                    True,
                    time.monotonic() - started,
                    network="pivot",
                    detail={"status": "closed", "closed_count": 0},
                )
                return ToolResult(
                    tool=tool,
                    ok=True,
                    output={"status": "closed", "pivot_id": "", "stopped": False},
                )
            if len(open_pivots) > 1:
                return fail(
                    "multiple pivots are open; specify pivot_id ("
                    + ", ".join(sorted(open_pivots))
                    + ")"
                )
            requested = next(iter(open_pivots))
        record = open_pivots.get(requested)
        if record is None:
            return fail(f"unknown pivot_id: {requested}")
        try:
            result = self._run_pivot_helper(
                "close",
                str(record.pid),
                str(record.socks_port),
                record.pivot_id,
                timeout_s=PIVOT_CLOSE_TIMEOUT_S,
            )
        except CommandTimeout:
            return fail(
                f"pivot_close timed out after {PIVOT_CLOSE_TIMEOUT_S:g}s",
                {"pivot_id": record.pivot_id, "socks_port": record.socks_port},
            )
        except LabError as exc:
            return fail(
                f"pivot_close failed to run docker exec: {exc}",
                {"pivot_id": record.pivot_id, "socks_port": record.socks_port},
            )
        payload = self._parse_pivot_payload(result.stdout)
        if result.exit_code != 0 or not payload or payload.get("ok") is not True:
            if payload and payload.get("error"):
                message = str(payload["error"])
            else:
                message = (result.stderr or result.stdout or "").strip()[-800:]
                if not message:
                    message = f"docker exec exited with code {result.exit_code}"
            return fail(
                message,
                {"pivot_id": record.pivot_id, "socks_port": record.socks_port},
            )
        with self._pivot_lock:
            self._pivots.pop(record.pivot_id, None)
        output = {
            "pivot_id": record.pivot_id,
            "status": "closed",
            "stopped": bool(payload.get("stopped")),
            "already_stopped": bool(payload.get("already_stopped")),
            "socks_port": record.socks_port,
            "port_open": bool(payload.get("port_open")),
            "socks_url": record.socks_url,
        }
        self._log(
            tool,
            True,
            time.monotonic() - started,
            network="pivot",
            detail={
                "pivot_id": record.pivot_id,
                "socks_port": record.socks_port,
                "status": "closed",
                "stopped": output["stopped"],
            },
        )
        return ToolResult(tool=tool, ok=True, output=output)

    def pivot_status(self, pivot_id: str = "") -> ToolResult:
        started = time.monotonic()
        tool = "pivot_status"
        if self.execution_mode == "host":
            return _fail(
                tool,
                f"{tool} is not supported in host execution mode; "
                "network pivots require Docker",
            )
        if not self._pivot_tool_available(tool):
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        if not isinstance(pivot_id, str):
            return _fail(tool, "pivot_id must be a string")
        requested = pivot_id.strip()
        with self._pivot_lock:
            open_pivots = dict(self._pivots)
        if requested and requested not in open_pivots:
            return _fail(tool, f"unknown pivot_id: {requested}")
        selected = (
            [open_pivots[requested]] if requested else list(open_pivots.values())
        )
        entries: list[dict[str, Any]] = []
        for record in selected:
            entry: dict[str, Any] = {
                "pivot_id": record.pivot_id,
                "host": record.host,
                "port": record.port,
                "username": record.username,
                "socks_port": record.socks_port,
                "socks_url": record.socks_url,
                "running": False,
                "port_open": False,
                "status": "unknown",
            }
            try:
                result = self._run_pivot_helper(
                    "status",
                    str(record.pid),
                    str(record.socks_port),
                    timeout_s=PIVOT_CLOSE_TIMEOUT_S,
                )
                payload = self._parse_pivot_payload(result.stdout)
            except (CommandTimeout, LabError) as exc:
                entry["error"] = str(exc)
                entries.append(entry)
                continue
            if (
                result.exit_code != 0
                or not payload
                or payload.get("ok") is not True
            ):
                entry["error"] = str(
                    (payload or {}).get("error")
                    or (result.stderr or result.stdout or "").strip()[-400:]
                    or f"docker exec exited with code {result.exit_code}"
                )
                entries.append(entry)
                continue
            running = bool(payload.get("running"))
            entry["running"] = running
            entry["port_open"] = bool(payload.get("port_open"))
            entry["status"] = "ready" if running and entry["port_open"] else ("running" if running else "exited")
            if not running:
                with self._pivot_lock:
                    self._pivots.pop(record.pivot_id, None)
            entries.append(entry)
        self._log(
            tool,
            True,
            time.monotonic() - started,
            network="pivot",
            detail={"count": len(entries)},
        )
        return ToolResult(
            tool=tool,
            ok=True,
            output={"pivots": entries, "count": len(entries)},
        )

    def cleanup_pivots(self) -> list[dict[str, Any]]:
        """Best-effort close of every open pivot; safe to call repeatedly."""

        results: list[dict[str, Any]] = []
        with self._pivot_lock:
            records = list(self._pivots.values())
        for record in records:
            started = time.monotonic()
            closed = False
            stopped = False
            error = ""
            try:
                result = self._run_pivot_helper(
                    "close",
                    str(record.pid),
                    str(record.socks_port),
                    record.pivot_id,
                    timeout_s=PIVOT_CLOSE_TIMEOUT_S,
                )
                payload = self._parse_pivot_payload(result.stdout)
                if (
                    result.exit_code == 0
                    and payload
                    and payload.get("ok") is True
                ):
                    closed = True
                    stopped = bool(payload.get("stopped"))
                else:
                    error = str(
                        (payload or {}).get("error")
                        or (result.stderr or result.stdout or "").strip()[-400:]
                        or f"docker exec exited with code {result.exit_code}"
                    )
            except (CommandTimeout, LabError, OSError) as exc:
                error = str(exc) or type(exc).__name__
            if closed:
                with self._pivot_lock:
                    self._pivots.pop(record.pivot_id, None)
            self._log(
                "pivot_close",
                closed,
                time.monotonic() - started,
                network="pivot",
                detail={
                    "pivot_id": record.pivot_id,
                    "socks_port": record.socks_port,
                    "status": "closed" if closed else "cleanup_failed",
                    "cleanup": True,
                },
            )
            item: dict[str, Any] = {
                "pivot_id": record.pivot_id,
                "closed": closed,
                "stopped": stopped,
            }
            if error:
                item["error"] = error
            results.append(item)
        return results

    def submit_proof(self, proof: str) -> ToolResult:
        started = time.monotonic()
        if self.task is None:
            result = _fail("submit_proof", "no task is bound to this tool registry")
            self._log(
                "submit_proof",
                False,
                time.monotonic() - started,
                network="local-verifier",
                detail={"reason": "no_task"},
            )
            return result
        if not isinstance(proof, str):
            result = _fail("submit_proof", "proof must be a string")
            self._log(
                "submit_proof",
                False,
                time.monotonic() - started,
                network="local-verifier",
                detail={"reason": "invalid_proof_type"},
            )
            return result
        try:
            verification = verify(self.task, proof, self.tasks_dir)
        except ManifestError as exc:
            result = _fail("submit_proof", str(exc))
            log_result = "error"
            detail: dict[str, JsonValue] = {"error": str(exc)}
        else:
            output = {
                "status": verification.status,
                "accepted": verification.accepted,
                "reason": verification.reason,
            }
            result = ToolResult(tool="submit_proof", ok=True, output=output)
            log_result = verification.status
            detail = {"status": verification.status}
        self._log(
            "submit_proof",
            result.ok,
            time.monotonic() - started,
            network="local-verifier",
            detail=detail,
        )
        return result

    def call(self, tool: str, args: dict[str, Any] | None = None) -> ToolResult:
        try:
            return self._call(tool, args)
        except Exception as exc:  # noqa: BLE001 - tool failures are reported as data
            name = str(tool) or "unknown"
            return _fail(
                name,
                f"tool execution failed: {type(exc).__name__}: {exc}",
            )

    def _call_plugin_meta(
        self, tool: str, args: dict[str, Any] | None
    ) -> ToolResult:
        if not self._meta_tool_available(tool):
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _fail(tool, "tool arguments must be a dictionary")
        try:
            return getattr(self, tool)(**args)
        except TypeError as exc:
            return _fail(tool, f"invalid arguments: {exc}")

    def search_github_plugins(self, query: str, limit: int = 5) -> ToolResult:
        """Read-only plugin discovery through the official GitHub search API."""

        started = time.monotonic()
        tool_name = "search_github_plugins"
        if not isinstance(query, str) or not query.strip():
            result = _fail(tool_name, "query must be a non-empty string")
        elif (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 20
        ):
            result = _fail(tool_name, "limit must be an integer between 1 and 20")
        elif self.external_service is None:
            result = _fail(tool_name, "GitHub tool service is not configured")
        else:
            try:
                discovery = self.external_service.discover_github_plugins(
                    query,
                    limit,
                    session_id=self._meta_session_id(),
                    remember=True,
                )
                if hasattr(discovery, "model_dump"):
                    output = discovery.model_dump(mode="json")
                elif isinstance(discovery, dict):
                    output = discovery
                else:
                    raise TypeError("discovery service returned an invalid result")
                result = ToolResult(tool=tool_name, ok=True, output=output)
            except Exception as exc:  # noqa: BLE001 - surfaced as tool error data
                result = _fail(tool_name, str(exc) or type(exc).__name__)
        output = result.output if isinstance(result.output, dict) else {}
        candidates = output.get("candidates")
        self._log(
            tool_name,
            result.ok,
            time.monotonic() - started,
            network="github-search",
            detail={
                "candidate_count": len(candidates) if isinstance(candidates, list) else 0,
                "keywords": [
                    str(item) for item in (output.get("keywords") or []) if item is not None
                ]
                if isinstance(output.get("keywords"), list)
                else [],
            },
        )
        return result

    def request_plugin_install(
        self, repo_url: str, reason: str = "", query: str = ""
    ) -> ToolResult:
        """Create a pending install request; never install or enable directly."""

        started = time.monotonic()
        tool_name = "request_plugin_install"
        if not isinstance(repo_url, str) or not repo_url.strip():
            result = _fail(tool_name, "repo_url must be a non-empty string")
        elif not isinstance(reason, str) or not isinstance(query, str):
            result = _fail(tool_name, "reason and query must be strings")
        elif self.external_service is None:
            result = _fail(tool_name, "GitHub tool service is not configured")
        else:
            try:
                normalized, _owner, _repo = parse_github_url(repo_url)
            except ValueError as exc:
                result = _fail(tool_name, f"invalid repo_url: {exc}")
            else:
                session_id = self._meta_session_id()
                try:
                    recent = self.external_service.is_recent_plugin_candidate(
                        session_id, normalized
                    )
                except Exception:
                    recent = False
                if not recent:
                    result = _fail(
                        tool_name,
                        "repo_url 未出现在当前会话近期 search_github_plugins "
                        "的真实返回候选中，已拒绝创建安装请求",
                    )
                else:
                    try:
                        request = self.external_service.create_install_request(
                            repo_url=normalized,
                            query=query,
                            reason=reason,
                            source="agent",
                            session_id=session_id,
                        )
                        if hasattr(request, "model_dump"):
                            output = request.model_dump(mode="json")
                        elif isinstance(request, dict):
                            output = request
                        else:
                            raise TypeError(
                                "install request service returned an invalid result"
                            )
                        result = ToolResult(tool=tool_name, ok=True, output=output)
                    except Exception as exc:  # noqa: BLE001
                        result = _fail(tool_name, str(exc) or type(exc).__name__)
        output = result.output if isinstance(result.output, dict) else {}
        self._log(
            tool_name,
            result.ok,
            time.monotonic() - started,
            network="plugin-install-request",
            detail={
                "request_id": str(output.get("id") or ""),
                "status": str(output.get("status") or ""),
            },
        )
        return result

    def _call_pivot(self, tool: str, args: dict[str, Any] | None) -> ToolResult:
        if self.execution_mode == "host":
            return _fail(
                tool,
                f"{tool} is not supported in host execution mode; "
                "network pivots require Docker",
            )
        if not self._pivot_tool_available(tool):
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _fail(tool, "tool arguments must be a dictionary")
        try:
            return getattr(self, tool)(**args)
        except TypeError as exc:
            return _fail(tool, f"invalid arguments: {exc}")

    def _call(self, tool: str, args: dict[str, Any] | None = None) -> ToolResult:
        if tool in PIVOT_TOOL_NAMES:
            return self._call_pivot(tool, args)
        if tool in PLUGIN_META_TOOL_NAMES:
            return self._call_plugin_meta(tool, args)
        if tool not in TOOL_NAMES:
            manifest = (
                self.external_service.resolve_enabled(tool)
                if self.external_service is not None
                else None
            )
            if manifest is not None:
                if not self._external_allowed(manifest):
                    return _fail(tool, f"tool is not allowed for this task: {tool}")
                if args is None:
                    args = {}
                if not isinstance(args, dict):
                    return _fail(tool, "tool arguments must be a dictionary")
                return self._call_external(manifest, args)
            if self.mcp_service is not None and (
                tool.startswith("mcp__") or self.mcp_service.resolve(tool) is not None
            ):
                return self._call_mcp(tool, args)
            if self.external_service is not None and (
                self.external_service.resolve_enabled(tool) is None
            ):
                return _fail(
                    tool,
                    f"external tool is not ready/enabled or does not exist: {tool}",
                )
            return _fail(tool, f"unknown tool: {tool}")
        if tool in self.disabled_builtin_tools:
            return _fail(tool, f"tool is disabled: {tool}")
        if self.allowed_tools is not None and tool not in self.allowed_tools:
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _fail(tool, "tool arguments must be a dictionary")
        try:
            return getattr(self, tool)(**args)
        except TypeError as exc:
            return _fail(tool, f"invalid arguments: {exc}")

    def _call_mcp(self, tool: str, args: dict[str, Any] | None) -> ToolResult:
        started = time.monotonic()
        if self.allowed_tools is not None and tool not in self.allowed_tools:
            return _fail(tool, f"tool is not allowed for this task: {tool}")
        spec = None
        try:
            spec = self.mcp_service.resolve(tool)
        except Exception:
            spec = None
        if spec is None:
            return _fail(
                tool,
                f"MCP tool is not enabled, uniquely mapped or does not exist: {tool}",
            )
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _fail(tool, "tool arguments must be a dictionary")
        # Compatibility: accept {"arguments": {...}} wrappers as direct args.
        if set(args.keys()) == {"arguments"} and isinstance(args.get("arguments"), dict):
            args = args["arguments"]
        try:
            result = self.mcp_service.call(
                tool,
                args,
                stop_event=self.stop_event,
                context=self.mcp_context,
            )
        except Exception as exc:  # noqa: BLE001 - tool failures are reported as data
            result = _fail(tool, f"MCP call failed: {exc}")
        if not isinstance(result, ToolResult):
            result = _fail(tool, "MCP service returned an invalid result")
        self._log(
            tool,
            result.ok,
            time.monotonic() - started,
            network="mcp",
            detail={
                "server": str(spec.get("server_id") or spec.get("server") or ""),
                "tool": str(spec.get("tool") or spec.get("tool_name") or ""),
                "transport": str(spec.get("transport") or ""),
                "risk": str(spec.get("risk") or ""),
            },
        )
        return result

    @staticmethod
    def _external_argv(args: dict[str, Any]) -> list[str]:
        raw = args.get("arguments", args.get("args"))
        if raw is None:
            raise ValueError("external CLI tools require args.arguments")
        if not isinstance(raw, list):
            raise ValueError("args.arguments must be a list of strings")
        argv: list[str] = []
        for item in raw:
            if not isinstance(item, (str, int, float)) or isinstance(item, bool):
                raise ValueError("args.arguments items must be strings")
            value = str(item)
            if "\x00" in value:
                raise ValueError("args.arguments contains a NUL byte")
            argv.append(value)
        return argv

    @staticmethod
    def _project_path(value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else PROJECT_ROOT / path

    def _check_external_scope(self, argv: Sequence[str]) -> str | None:
        for value in argv:
            for url in re.findall(r"https?://[^\s\"'<>]+", value):
                if not is_url_in_scope(url, self.scope):
                    return f"external tool URL is not within the allowed scope: {url}"
        joined = " ".join(str(item) for item in argv)
        if joined.strip():
            violation = shell_scope_violation(joined, self.scope)
            if violation is not None:
                return f"external tool arguments blocked by scope guard: {violation}"
        return None

    def _external_proxy_env(self) -> list[str]:
        """Expose the scoped egress proxy to CLI plugins in per-session runtime.

        External CLI plugins run in a sibling container sharing the per-session
        attacker's network namespace.  That namespace is internal-only; without
        the proxy variables a plain ``requests``/``urllib`` client tries a
        direct route and fails.  The shared legacy attacker has no such proxy
        and keeps its previous direct-network behaviour.
        """

        if (
            self.execution_mode == "host"
            or self.attacker_container == DEFAULT_ATTACKER_CONTAINER
        ):
            return []
        proxy = "http://egress-proxy:3128"
        return [
            "-e",
            f"HTTP_PROXY={proxy}",
            "-e",
            f"HTTPS_PROXY={proxy}",
            "-e",
            f"http_proxy={proxy}",
            "-e",
            f"https_proxy={proxy}",
            "-e",
            "NO_PROXY=localhost,127.0.0.1",
            "-e",
            "no_proxy=localhost,127.0.0.1",
        ]

    def _call_external(self, manifest: ToolManifest, args: dict[str, Any]) -> ToolResult:
        started = time.monotonic()
        if manifest.adapter_type == "http_api":
            return self._call_external_http_api(manifest, args, started)
        if manifest.adapter_type not in {
            "go_cli",
            "python_cli",
            "node_cli",
            "dockerfile",
            "prebuilt_image",
        }:
            return _fail(manifest.name, f"unsupported external adapter: {manifest.adapter_type}")
        try:
            argv = self._external_argv(args)
        except ValueError as exc:
            return _fail(manifest.name, str(exc))
        scope_error = self._check_external_scope(argv)
        if scope_error is not None:
            return _fail(manifest.name, scope_error)
        timeout_s = max(1, int(manifest.timeout_s))
        proxy_env = self._external_proxy_env()
        if manifest.adapter_type == "go_cli":
            if not manifest.artifact_path or not manifest.entrypoint:
                return _fail(manifest.name, "go tool has no built artifact")
            artifact_dir = self._project_path(manifest.artifact_path)
            entry = manifest.entrypoint.strip()
            if not entry or "/" in entry or "\\" in entry:
                return _fail(manifest.name, "go tool entrypoint is invalid")
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                f"container:{self.attacker_container}",
                "-v",
                f"{artifact_dir}:/out:ro",
                "-v",
                f"{self.workspace_dir}:/workspace:ro",
                *proxy_env,
                manifest.runtime_image or "alpine:latest",
                f"/out/{entry}",
                *argv,
            ]
        elif manifest.adapter_type == "python_cli":
            if not manifest.artifact_path:
                return _fail(manifest.name, "python tool has no source directory")
            repo_dir = self._project_path(manifest.artifact_path)
            entry = manifest.entrypoint.strip()
            if entry.startswith("python "):
                entry = entry[len("python ") :].strip()
            if not entry or "/" in entry or "\\" in entry or entry in {".", ".."}:
                return _fail(manifest.name, "python_cli entrypoint is invalid")
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                f"container:{self.attacker_container}",
                "-v",
                f"{repo_dir}:/src:ro",
                "-v",
                f"{self.workspace_dir}:/workspace:ro",
                *proxy_env,
                manifest.runtime_image or "python:3.12-alpine",
                "sh",
                "-c",
                f'cd /src && python "{entry}" "$@"',
                "sh",
                *argv,
            ]
        else:
            if not manifest.runtime_image:
                return _fail(manifest.name, "tool image is missing")
            command = [
                "docker",
                "run",
                "--rm",
                "--network",
                f"container:{self.attacker_container}",
                "-v",
                f"{self.workspace_dir}:/workspace:ro",
                *proxy_env,
                manifest.runtime_image,
                *argv,
            ]
        try:
            result = self.runner.run(command, timeout_s=timeout_s + 5)
        except CommandTimeout:
            tool_result = _fail(
                manifest.name,
                f"timeout after {timeout_s + 5:g}s",
            )
        except LabError as exc:
            tool_result = _fail(manifest.name, str(exc))
        else:
            stdout, stdout_cut = _truncate(result.stdout or "", MAX_SHELL_OUTPUT_CHARS)
            stderr, stderr_cut = _truncate(result.stderr or "", MAX_SHELL_OUTPUT_CHARS)
            output = {
                "exit_code": result.exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "truncated": stdout_cut or stderr_cut,
            }
            ok = result.exit_code == 0
            tool_result = ToolResult(
                tool=manifest.name,
                ok=ok,
                output=output,
                error=None if ok else f"exit code {result.exit_code}",
            )
        self._log(
            manifest.name,
            tool_result.ok,
            time.monotonic() - started,
            network="external-tool",
            detail={"id": manifest.id, "adapter": manifest.adapter_type},
        )
        return tool_result

    def _call_external_http_api(
        self, manifest: ToolManifest, args: dict[str, Any], started: float
    ) -> ToolResult:
        if not manifest.runtime_image or not manifest.http_port:
            return _fail(manifest.name, "http tool has no runtime image or port")
        method = str(args.get("method") or "GET").upper()
        if not re.fullmatch(r"[A-Za-z]{2,10}", method):
            return _fail(manifest.name, "method must be an HTTP method name")
        path = str(args.get("path") or "/")
        if not path.startswith("/"):
            return _fail(manifest.name, "path must start with /")
        query = args.get("query")
        if query:
            if not isinstance(query, dict):
                return _fail(manifest.name, "query must be a dictionary")
            separator = "&" if "?" in path else "?"
            path = f"{path}{separator}{urlencode(query, doseq=True)}"
        headers = args.get("headers")
        header_items: list[tuple[str, str]] = []
        if headers:
            if not isinstance(headers, dict):
                return _fail(manifest.name, "headers must be a dictionary")
            for key, value in headers.items():
                if not isinstance(key, str) or not _HEADER_NAME.fullmatch(key):
                    return _fail(manifest.name, f"invalid header name: {key!r}")
                if not isinstance(value, str) or "\r" in value or "\n" in value:
                    return _fail(manifest.name, f"invalid header value for {key!r}")
                header_items.append((key, value))
        body = args.get("body")
        body_text: str | None = None
        if body is not None:
            if isinstance(body, str):
                body_text = body
            else:
                body_text = json.dumps(body, ensure_ascii=False)
                if not any(key.lower() == "content-type" for key, _ in header_items):
                    header_items.append(("Content-Type", "application/json"))
        container = f"mini-cochise-api-{uuid.uuid4().hex[:12]}"
        timeout_s = max(1, int(manifest.timeout_s))
        try:
            start = self.runner.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--rm",
                    "--network",
                    f"container:{self.attacker_container}",
                    "--name",
                    container,
                    manifest.runtime_image,
                ],
                timeout_s=120,
            )
        except (CommandTimeout, LabError) as exc:
            return _fail(manifest.name, f"failed to start http tool: {exc}")
        if start.exit_code != 0:
            return _fail(
                manifest.name,
                f"failed to start http tool: {_truncate((start.stderr or start.stdout).strip(), 800)}",
            )
        curl_args = [
            "docker",
            "exec",
            self.attacker_container,
            "curl",
            "-sS",
            "-i",
            "--max-time",
            str(timeout_s),
            "-X",
            method,
        ]
        for key, value in header_items:
            curl_args += ["-H", f"{key}: {value}"]
        if body_text is not None:
            curl_args += ["--data-raw", body_text]
        url = f"http://127.0.0.1:{manifest.http_port}{path}"
        tool_result = _fail(manifest.name, "http tool did not respond")
        try:
            for attempt in range(10):
                try:
                    result = self.runner.run(
                        [*curl_args, url], timeout_s=timeout_s + 5
                    )
                except CommandTimeout:
                    tool_result = _fail(manifest.name, f"timeout after {timeout_s}s")
                    break
                except LabError as exc:
                    tool_result = _fail(manifest.name, str(exc))
                    break
                if result.exit_code != 0:
                    tool_result = _fail(
                        manifest.name,
                        f"curl exited with code {result.exit_code}: "
                        f"{_truncate((result.stderr or '').strip(), 800)}",
                    )
                else:
                    status_code, response_headers, response_body = _parse_http_response(
                        result.stdout or ""
                    )
                    if status_code is None:
                        tool_result = _fail(
                            manifest.name,
                            "unable to parse HTTP response",
                            {"raw": _truncate(result.stdout or "", 800)},
                        )
                    else:
                        body_text_out, truncated = _truncate(
                            response_body, self.max_http_body_chars
                        )
                        tool_result = ToolResult(
                            tool=manifest.name,
                            ok=True,
                            output={
                                "status_code": status_code,
                                "headers": response_headers,
                                "body": body_text_out,
                                "truncated": truncated,
                                "url": url,
                            },
                        )
                        break
                if attempt < 9:
                    time.sleep(0.3)
        finally:
            try:
                self.runner.run(
                    ["docker", "rm", "-f", container], timeout_s=30
                )
            except (CommandTimeout, LabError):
                pass
        self._log(
            manifest.name,
            tool_result.ok,
            time.monotonic() - started,
            network="external-tool",
            detail={"id": manifest.id, "adapter": "http_api"},
        )
        return tool_result
