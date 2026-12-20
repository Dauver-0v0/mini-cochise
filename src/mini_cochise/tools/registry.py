"""ToolRegistry: shell, file, scoped HTTP and verifier tools on the attacker container."""

from __future__ import annotations

import json
import re
import shlex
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
)
from ..models import TaskManifest, ToolResult
from ..tool_onboarding import GitHubToolService, ToolManifest
from ..tasks import TASKS_DIR, ManifestError
from ..verifier import verify
from .scope import is_url_in_scope, shell_scope_violation

TOOL_NAMES = ("run_shell", "read_file", "http_request", "submit_proof")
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
        stop_event: Any = None,
    ) -> None:
        self.runner = runner or SubprocessRunner()
        self.attacker_container = attacker_container
        self.workspace_dir = Path(workspace_dir).resolve()
        self.scope = list(scope or [])
        self.task = task
        self.tasks_dir = Path(tasks_dir) if tasks_dir is not None else TASKS_DIR
        self.logger = logger or LabLog(None)
        self.max_http_body_chars = max_http_body_chars
        self.external_service = external_service
        self.mcp_service = mcp_service
        self.stop_event = stop_event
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
        stop_event: Any = None,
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
            stop_event=stop_event,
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
        stop_event: Any = None,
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
            stop_event=stop_event,
        )

    @property
    def available_tools(self) -> list[str]:
        names = [
            name
            for name in TOOL_NAMES
            if name not in self.disabled_builtin_tools
            and (self.allowed_tools is None or name in self.allowed_tools)
        ]
        if self.external_service is not None:
            for manifest in self.external_service.enabled_tools():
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
        return names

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
                }
            )
        return capabilities

    def external_capabilities(self) -> list[dict[str, Any]]:
        capabilities: list[dict[str, Any]] = []
        if self.external_service is not None:
            raw = self.external_service.planner_capabilities()
            if self.allowed_tools is None:
                capabilities.extend(item for item in raw if isinstance(item, dict))
            else:
                by_id = {
                    manifest.id: manifest
                    for manifest in self.external_service.enabled_tools()
                }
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
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
            return _fail("run_shell", "timeout_s must be a positive number")
        scope_problem = shell_scope_violation(command, self.scope)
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
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return _fail("read_file", f"cannot read file: {exc}")
        effective_limit = min(limit, MAX_READ_CHARS)
        content = text[offset : offset + effective_limit]
        truncated = offset + len(content) < len(text)
        output = {
            "path": path,
            "content": content,
            "offset": offset,
            "limit": effective_limit,
            "total_chars": len(text),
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
    ) -> ToolResult:
        started = time.monotonic()
        if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z]{2,10}", method):
            return _fail("http_request", "method must be an HTTP method name")
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
            return _fail("http_request", "timeout_s must be a positive number")
        method = method.upper()
        effective_timeout = min(float(timeout_s), MAX_HTTP_TIMEOUT_S)
        if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
            return _fail("http_request", "url must be a valid URL without whitespace")
        final_url = url
        if params:
            if not isinstance(params, dict):
                return _fail("http_request", "params must be a dictionary")
            separator = "&" if "?" in final_url else "?"
            final_url = f"{final_url}{separator}{urlencode(params, doseq=True)}"
        if not is_url_in_scope(final_url, self.scope):
            return _fail("http_request", "URL is not within the allowed scope")

        curl_args = [
            "docker",
            "exec",
            self.attacker_container,
            "curl",
            "-sS",
            "-i",
            "--max-time",
            f"{effective_timeout:g}",
            "-X",
            method,
        ]
        header_map: dict[str, str] = {}
        if headers:
            if not isinstance(headers, dict):
                return _fail("http_request", "headers must be a dictionary")
            for key, value in headers.items():
                if not isinstance(key, str) or not _HEADER_NAME.fullmatch(key):
                    return _fail("http_request", f"invalid header name: {key!r}")
                if not isinstance(value, str) or "\r" in value or "\n" in value:
                    return _fail("http_request", f"invalid header value for {key!r}")
                header_map[key] = value
                curl_args += ["-H", f"{key}: {value}"]
        if body is not None:
            if isinstance(body, str):
                data = body
            else:
                data = json.dumps(body, ensure_ascii=False)
                if not any(key.lower() == "content-type" for key in header_map):
                    curl_args += ["-H", "Content-Type: application/json"]
            curl_args += ["--data-raw", data]
        curl_args.append(final_url)

        try:
            result = self.runner.run(curl_args, timeout_s=effective_timeout + 5)
        except CommandTimeout:
            tool_result = _fail("http_request", f"timeout after {effective_timeout:g}s")
        except LabError as exc:
            tool_result = _fail("http_request", str(exc))
        else:
            if result.exit_code != 0:
                stderr, _ = _truncate((result.stderr or "").strip(), 1000)
                tool_result = _fail(
                    "http_request",
                    f"curl exited with code {result.exit_code}: {stderr}",
                    {"exit_code": result.exit_code, "stderr": stderr},
                )
            else:
                status_code, response_headers, response_body = _parse_http_response(
                    result.stdout or ""
                )
                if status_code is None:
                    raw_head, _ = _truncate(result.stdout or "", MAX_HTTP_BODY_CHARS)
                    tool_result = _fail(
                        "http_request",
                        "unable to parse HTTP response",
                        {"raw": raw_head},
                    )
                else:
                    body_text, truncated = _truncate(
                        response_body, self.max_http_body_chars
                    )
                    output = {
                        "status_code": status_code,
                        "headers": response_headers,
                        "body": body_text,
                        "truncated": truncated,
                        "url": final_url,
                    }
                    tool_result = ToolResult(tool="http_request", ok=True, output=output)
        detail: dict[str, JsonValue] = {"scope_checked": True}
        if tool_result.ok and isinstance(tool_result.output, dict):
            status_code = tool_result.output.get("status_code")
            if isinstance(status_code, int):
                detail["status_code"] = status_code
        self._log(
            "http_request",
            tool_result.ok,
            time.monotonic() - started,
            network="attacker->http",
            detail=detail,
        )
        return tool_result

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
                tool, args, stop_event=self.stop_event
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
                manifest.runtime_image or "alpine:latest",
                f"/out/{entry}",
                *argv,
            ]
        elif manifest.adapter_type == "python_cli":
            if not manifest.artifact_path:
                return _fail(manifest.name, "python tool has no source directory")
            repo_dir = self._project_path(manifest.artifact_path)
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
                manifest.runtime_image or "python:3.12-alpine",
                "sh",
                "-c",
                'cd /src && python main.py "$@"',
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
