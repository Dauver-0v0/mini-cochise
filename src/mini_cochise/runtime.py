"""Per-session container runtime with container-level egress isolation (0.6.2).

Every live session can run in its own attacker container attached only to an
internal Docker network (no external route).  A per-session egress proxy
container is dual-homed: internal network (alias ``egress-proxy``) + the
original attacker network.  The proxy only forwards HTTP/CONNECT traffic to
``host:port`` entries derived from the session's scope.

Layout per session (slug = sanitised session id)::

    network  mc-sess-<slug>      (internal, no external route)
    proxy    mc-proxy-<slug>     (internal alias egress-proxy + egress net)
    attacker mc-attacker-<slug>  (internal only; /workspace = session workspace)

The Docker runner is injectable (``runner=``) so unit tests never touch
Docker.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit

from .lab import (
    ATTACKER_WORKSPACE,
    DEFAULT_ATTACKER_CONTAINER,
    CommandResult,
    CommandTimeout,
    LabError,
    SubprocessRunner,
)

DEFAULT_PROXY_IMAGE = "mini-cochise-egress-proxy:local"
DEFAULT_ATTACKER_IMAGE = "mini-cochise-attacker:local"
DEFAULT_EGRESS_NETWORK = "bridge"
PROXY_ALIAS = "egress-proxy"
PROXY_PORT = 3128
PROXY_ENV = f"http://{PROXY_ALIAS}:{PROXY_PORT}"

_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]*$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_MAX_IMAGE_CHARS = 300
_MAX_NAME_CHARS = 128


def _clean_image(value: object, *, default: str = "") -> str:
    """Return a safe docker image reference or ``default`` when invalid."""

    text = str(value or "").strip()
    if text and len(text) <= _MAX_IMAGE_CHARS and _IMAGE_RE.fullmatch(text):
        return text
    return default


def _valid_network_name(value: object) -> bool:
    text = str(value or "")
    return bool(text) and len(text) <= _MAX_NAME_CHARS and bool(_NAME_RE.fullmatch(text))


class SessionRuntimeError(RuntimeError):
    """Raised when a per-session runtime cannot be started or inspected."""


@dataclass
class RuntimeHandle:
    session_id: str
    slug: str
    network: str
    proxy_container: str
    container_name: str
    workspace_dir: Path
    image: str
    proxy_image: str
    egress_network: str | None = None
    allow_entries: list[str] = field(default_factory=list)

    @property
    def container(self) -> str:
        return self.container_name


def session_slug(session_id: str) -> str:
    raw = _SLUG_RE.sub("-", str(session_id or "")).strip("-._").lower()
    if not raw:
        raw = "session"
    return raw[:64]


def session_workspace(base: Path | str, session_id: str) -> Path:
    """Host-side per-session workspace path (validated against traversal)."""

    if not isinstance(session_id, str) or not session_id:
        raise ValueError("invalid session id")
    if any(ch in session_id for ch in ("/", "\\", "\x00")) or session_id in {".", ".."}:
        raise ValueError("invalid session id")
    root = Path(base).resolve()
    return root / "sessions" / session_id


def _host_port(host: str, port: int) -> str:
    host = host.lower()
    if ":" in host and not host.startswith("["):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def allowlist_entries(scope: Sequence[str] | None) -> list[str]:
    """Parse scope entries into egress-proxy allowlist entries.

    Supported entries: absolute http(s) URLs (→ ``host:port`` with the
    explicit or default port), ``host:port`` pairs and bare hosts.  CIDR
    ranges cannot be expressed by the proxy allowlist and are skipped.
    """

    entries: list[str] = []
    for raw in scope or []:
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value:
            continue
        entry: str | None = None
        if "://" in value:
            try:
                parsed = urlsplit(value)
            except ValueError:
                continue
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                continue
            if parsed.username is not None or parsed.password is not None:
                continue
            try:
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
            except ValueError:
                continue
            entry = _host_port(parsed.hostname, port)
        elif "/" in value:
            # CIDR network: not representable as a proxy host allowlist entry.
            continue
        elif value.startswith("["):
            end = value.find("]")
            if end == -1:
                continue
            host = value[1:end].lower()
            rest = value[end + 1 :]
            if rest.startswith(":") and rest[1:].isdigit():
                port = int(rest[1:])
                if not 1 <= port <= 65535:
                    continue
                entry = f"[{host}]:{port}"
            elif not rest:
                entry = host
            else:
                continue
        elif value.count(":") == 1:
            host, port_text = value.rsplit(":", 1)
            if not host or not port_text.isdigit():
                continue
            port = int(port_text)
            if not 1 <= port <= 65535:
                continue
            entry = f"{host.lower()}:{port}"
        elif value.count(":") > 1:
            # Bare IPv6 literal without a port.
            entry = value.lower()
        else:
            entry = value.lower()
        if entry and entry not in entries:
            entries.append(entry)
    return entries


def allowlist_for_task(task: Any) -> list[str]:
    scope: list[str] = []
    if task is not None:
        scope.extend(list(getattr(task, "scope", None) or []))
        target = getattr(task, "target", None)
        if target is not None:
            scope.extend(list(getattr(target, "scope", None) or []))
    entries = allowlist_entries(scope)
    if not entries and task is not None:
        target = getattr(task, "target", None)
        base_url = getattr(target, "base_url", None) if target is not None else None
        if base_url:
            entries = allowlist_entries([base_url])
    return entries


def allow_json(entries: Sequence[str]) -> str:
    return json.dumps({"entries": list(entries)}, ensure_ascii=False, separators=(",", ":"))


# Aliases kept for callers that prefer explicit names.
session_workspace_dir = session_workspace
parse_scope_entries = allowlist_entries


class SessionRuntime:
    """Starts/stops the per-session Docker network, proxy and attacker container."""

    def __init__(
        self,
        *,
        runner: Any = None,
        attacker_container: str = DEFAULT_ATTACKER_CONTAINER,
        attacker_workspace: Path | str = ATTACKER_WORKSPACE,
        image: str | None = None,
        proxy_image: str | None = None,
        proxy_port: int = PROXY_PORT,
    ) -> None:
        self.runner = runner or SubprocessRunner()
        self.attacker_container = attacker_container
        self.attacker_workspace = Path(attacker_workspace)
        if image is not None and str(image).strip() and not _clean_image(image):
            raise ValueError("invalid attacker image reference")
        if proxy_image is not None and str(proxy_image).strip() and not _clean_image(proxy_image):
            raise ValueError("invalid egress proxy image reference")
        self.image = _clean_image(image) or None
        self.proxy_image = (
            _clean_image(proxy_image)
            or _clean_image(os.environ.get("MINI_COCHISE_EGRESS_PROXY_IMAGE"))
            or DEFAULT_PROXY_IMAGE
        )
        proxy_port = int(proxy_port)
        if not 1 <= proxy_port <= 65535:
            raise ValueError("proxy_port must be between 1 and 65535")
        self.proxy_port = proxy_port
        self._handles: dict[str, RuntimeHandle] = {}
        self._starting: set[str] = set()
        self._starting_slugs: set[str] = set()
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ helpers
    def _run(
        self, args: Sequence[str], *, timeout_s: float = 60
    ) -> CommandResult:
        try:
            return self.runner.run([str(part) for part in args], timeout_s=timeout_s)
        except (LabError, CommandTimeout) as exc:
            raise SessionRuntimeError(str(exc)) from exc
        except OSError as exc:
            raise SessionRuntimeError(f"failed to execute docker: {exc}") from exc

    def _run_quiet(self, args: Sequence[str], *, timeout_s: float = 20) -> CommandResult | None:
        try:
            result = self.runner.run([str(part) for part in args], timeout_s=timeout_s)
        except (LabError, CommandTimeout, OSError):
            return None
        if getattr(result, "exit_code", 1) != 0:
            return None
        return result

    @staticmethod
    def _tail(result: CommandResult) -> str:
        text = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
        lines = text.splitlines()
        return (lines[-1] if lines else "")[:300]

    def _run_required(self, args: Sequence[str], action: str, *, timeout_s: float = 120) -> CommandResult:
        result = self._run(args, timeout_s=timeout_s)
        if result.exit_code != 0:
            raise SessionRuntimeError(
                f"{action} failed (exit {result.exit_code}): {self._tail(result)}"
            )
        return result

    def _detect_attacker_image(self) -> str:
        if self.image:
            return self.image
        result = self._run_quiet(
            [
                "docker",
                "inspect",
                "--format",
                "{{.Config.Image}}",
                self.attacker_container,
            ]
        )
        if result is not None:
            value = (result.stdout or "").strip().splitlines()
            if value and value[0].strip():
                candidate = value[0].strip()
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*", candidate):
                    return candidate
        return DEFAULT_ATTACKER_IMAGE

    def _detect_egress_network(self) -> str:
        result = self._run_quiet(
            [
                "docker",
                "inspect",
                "--format",
                "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}",
                self.attacker_container,
            ]
        )
        if result is not None:
            names = [
                part
                for part in (result.stdout or "").split()
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", part)
            ]
            if names:
                return names[0]
        return DEFAULT_EGRESS_NETWORK

    def handle(self, session_id: str) -> RuntimeHandle | None:
        with self._lock:
            return self._handles.get(session_id)

    # ------------------------------------------------------------------ start
    def start(
        self,
        session_id: str,
        task: Any,
        workspace_dir: Path | str | None = None,
        image: str | None = None,
        proxy_image: str | None = None,
        egress_network: str | None = None,
    ) -> RuntimeHandle:
        slug = session_slug(session_id)
        network = f"mc-sess-{slug}"
        proxy_container = f"mc-proxy-{slug}"
        container_name = f"mc-attacker-{slug}"

        explicit_image = ""
        if image is not None:
            explicit_image = _clean_image(image)
            if not explicit_image and str(image).strip():
                raise SessionRuntimeError("invalid attacker image reference")
        explicit_proxy_image = ""
        if proxy_image is not None:
            explicit_proxy_image = _clean_image(proxy_image)
            if not explicit_proxy_image and str(proxy_image).strip():
                raise SessionRuntimeError("invalid egress proxy image reference")
        explicit_egress = str(egress_network or "").strip()
        if explicit_egress and not _valid_network_name(explicit_egress):
            raise SessionRuntimeError("invalid egress network name")

        with self._lock:
            if session_id in self._handles or session_id in self._starting:
                raise SessionRuntimeError(
                    f"session runtime already started: {session_id}"
                )
            # Distinct session ids must never share container/network names;
            # otherwise start() would rm -f another live session's containers.
            if slug in self._starting_slugs or any(
                handle.slug == slug for handle in self._handles.values()
            ):
                raise SessionRuntimeError(
                    f"session runtime name collision for slug: {slug}"
                )
            self._starting.add(session_id)
            self._starting_slugs.add(slug)
        try:
            return self._start_registered(
                session_id=session_id,
                slug=slug,
                network=network,
                proxy_container=proxy_container,
                container_name=container_name,
                task=task,
                workspace_dir=workspace_dir,
                explicit_image=explicit_image,
                explicit_proxy_image=explicit_proxy_image,
                explicit_egress=explicit_egress,
            )
        finally:
            with self._lock:
                self._starting.discard(session_id)
                self._starting_slugs.discard(slug)

    def _start_registered(
        self,
        *,
        session_id: str,
        slug: str,
        network: str,
        proxy_container: str,
        container_name: str,
        task: Any,
        workspace_dir: Path | str | None,
        explicit_image: str,
        explicit_proxy_image: str,
        explicit_egress: str,
    ) -> RuntimeHandle:
        if workspace_dir is None:
            workspace = session_workspace(self.attacker_workspace, session_id)
        else:
            workspace = Path(workspace_dir).resolve()
        try:
            workspace.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SessionRuntimeError(f"cannot create session workspace: {exc}") from exc

        attacker_image = explicit_image or self._detect_attacker_image()
        effective_proxy_image = (
            explicit_proxy_image
            or _clean_image(os.environ.get("MINI_COCHISE_EGRESS_PROXY_IMAGE"))
            or _clean_image(self.proxy_image)
            or DEFAULT_PROXY_IMAGE
        )
        egress = explicit_egress or self._detect_egress_network()
        entries = allowlist_for_task(task)
        allow = allow_json(entries)
        proxy_url = f"http://{PROXY_ALIAS}:{self.proxy_port}"

        created: list[list[str]] = []
        try:
            # 1. Internal network (no external route).
            created.append(["docker", "network", "rm", network])
            self._run_required(
                [
                    "docker",
                    "network",
                    "create",
                    "--driver",
                    "bridge",
                    "--internal",
                    network,
                ],
                "create network",
            )

            # 2. Proxy container on the internal network (alias egress-proxy).
            created.append(["docker", "rm", "-f", proxy_container])
            self._run_required(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    proxy_container,
                    "--network",
                    network,
                    "--network-alias",
                    PROXY_ALIAS,
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "-e",
                    f"ALLOW_JSON={allow}",
                    effective_proxy_image,
                ],
                "start egress proxy",
            )

            # 3. Attach the proxy to the original attacker network so it can
            #    reach authorised targets (fallback: bridge).
            if egress and egress != network:
                self._run_required(
                    ["docker", "network", "connect", egress, proxy_container],
                    "connect egress proxy",
                )

            # 4. Per-session attacker container, only on the internal network.
            created.append(["docker", "rm", "-f", container_name])
            volumes = f"{workspace}:/workspace:rw"
            attacker_cmd = [
                "docker",
                "run",
                "-d",
                "--name",
                container_name,
                "--network",
                network,
                "--read-only",
                "--tmpfs",
                "/tmp:rw,size=256m",
                "--tmpfs",
                "/root:rw,size=64m",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "NET_RAW",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "1g",
                "--pids-limit",
                "256",
                "--cpus",
                "1",
                "-v",
                volumes,
                "-e",
                f"HTTP_PROXY={proxy_url}",
                "-e",
                f"HTTPS_PROXY={proxy_url}",
                "-e",
                f"http_proxy={proxy_url}",
                "-e",
                f"https_proxy={proxy_url}",
                "-e",
                "NO_PROXY=localhost,127.0.0.1",
                "--entrypoint",
                "sleep",
                attacker_image,
                "infinity",
            ]
            self._run_required(attacker_cmd, "start attacker container")
        except Exception as exc:
            # Clean up anything partially created; never leave an isolated
            # half-started runtime behind.
            for cleanup in reversed(created):
                self._run_quiet(cleanup)
            if isinstance(exc, SessionRuntimeError):
                raise
            raise SessionRuntimeError(f"runtime start failed: {exc}") from exc

        handle = RuntimeHandle(
            session_id=session_id,
            slug=slug,
            network=network,
            proxy_container=proxy_container,
            container_name=container_name,
            workspace_dir=workspace,
            image=attacker_image,
            proxy_image=effective_proxy_image,
            egress_network=egress,
            allow_entries=entries,
        )
        with self._lock:
            self._handles[session_id] = handle
        return handle

    # ------------------------------------------------------------------ stop
    def stop(self, session_id: str) -> bool:
        """Remove the session's containers and network (idempotent)."""

        with self._lock:
            handle = self._handles.pop(session_id, None)
        if handle is None:
            return False
        # Best-effort, idempotent cleanup: missing containers/networks are fine.
        self._run_quiet(["docker", "rm", "-f", handle.container_name])
        self._run_quiet(["docker", "rm", "-f", handle.proxy_container])
        self._run_quiet(["docker", "network", "rm", handle.network])
        return True

    def stop_all(self) -> None:
        with self._lock:
            sessions = list(self._handles.keys())
        for session_id in sessions:
            self.stop(session_id)

    # ------------------------------------------------------------------ info
    @staticmethod
    def shell_quote(value: str) -> str:
        return shlex.quote(value)
