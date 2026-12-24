"""VM lab configuration, command runner and environment lifecycle (S3)."""

from __future__ import annotations

import math
import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal, Mapping, Protocol, Sequence

from pydantic import Field, JsonValue, ValidationError, field_validator

from .models import StrictModel, TargetSpec

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ATTACKER_COMPOSE = PROJECT_ROOT / "lab" / "attacker.compose.yml"
ATTACKER_WORKSPACE = PROJECT_ROOT / "lab" / "attacker" / "workspace"
DEFAULT_ATTACKER_CONTAINER = "mini-attacker"
DEFAULT_TARGET_LAB_DIR = "/opt/mini-cochise-lab"
EXECUTION_MODES = ("docker", "host")


def execution_mode_from_env() -> str:
    """Resolve the runtime execution backend from ``MINI_COCHISE_EXECUTION_MODE``.

    Only the explicit value ``host`` enables the offline host-tool mode; an
    unset/empty/unknown value keeps the historical Docker behaviour.
    """

    raw = os.environ.get("MINI_COCHISE_EXECUTION_MODE", "").strip().lower()
    return "host" if raw == "host" else "docker"


def normalize_execution_mode(value: str | None) -> str:
    if value is None:
        return execution_mode_from_env()
    mode = str(value).strip().lower()
    if not mode:
        return "docker"
    if mode not in EXECUTION_MODES:
        raise ValueError("execution_mode must be 'docker' or 'host'")
    return mode


def host_shell_enabled() -> bool:
    """Host PowerShell execution is opt-in, even when host mode is active."""

    return os.environ.get("MINI_COCHISE_ALLOW_HOST_SHELL", "").strip() == "1"


def host_workspace_root() -> Path | None:
    raw = os.environ.get("MINI_COCHISE_HOST_WORKSPACE", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def resolve_host_curl() -> str:
    """Return the bundled/system curl executable used by host-mode HTTP tools."""

    configured = os.environ.get("MINI_COCHISE_HOST_CURL", "").strip().strip('"')
    if configured:
        return configured
    found = shutil.which("curl.exe") or shutil.which("curl")
    if found:
        return found
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    return str(Path(system_root) / "System32" / "curl.exe")


class LabError(RuntimeError):
    """Raised when a lab command or operation cannot be completed."""


class CommandTimeout(TimeoutError):
    """Raised when a host-side command exceeds its timeout."""

    def __init__(self, timeout_s: float, stdout: str = "", stderr: str = "") -> None:
        super().__init__(f"command timed out after {timeout_s:g}s")
        self.timeout_s = timeout_s
        self.stdout = stdout
        self.stderr = stderr


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    def run(
        self,
        args: Sequence[str],
        *,
        timeout_s: float = 120,
        cwd: Path | str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult: ...


def _decode(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


class SubprocessRunner:
    """Run host commands without invoking a shell."""

    def run(
        self,
        args: Sequence[str],
        *,
        timeout_s: float = 120,
        cwd: Path | str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> CommandResult:
        command = [str(part) for part in args]
        # Optional extra environment variables (for example SSHPASS forwarded
        # to ``docker exec -e SSHPASS``) so secrets never join argv or logs.
        process_env: dict[str, str] | None = None
        if env:
            process_env = dict(os.environ)
            process_env.update({str(key): str(value) for key, value in env.items()})
        try:
            completed = subprocess.run(
                command,
                cwd=str(cwd) if cwd is not None else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
                env=process_env,
            )
        except subprocess.TimeoutExpired as exc:
            raise CommandTimeout(
                timeout_s, _decode(exc.stdout), _decode(exc.stderr)
            ) from exc
        except OSError as exc:
            raise LabError(f"failed to execute {command[0]!r}: {exc}") from exc
        return CommandResult(
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )


def _bracket_host(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


class VmLabConfig(StrictModel):
    target_host: str = Field(min_length=1, max_length=253)
    web_port: int = Field(default=8080, ge=1, le=65535)
    scheme: Literal["http", "https"] = "http"
    ssh_host: str | None = None
    ssh_user: str | None = None
    ssh_key: Path | None = None
    lab_dir: str = Field(default=DEFAULT_TARGET_LAB_DIR, min_length=1)
    intranet_port: int = Field(default=8000, ge=1, le=65535)
    attacker_container: str = Field(default=DEFAULT_ATTACKER_CONTAINER, min_length=1)
    attacker_compose: Path = ATTACKER_COMPOSE
    health_timeout_s: float = Field(default=60.0, gt=0)
    health_interval_s: float = Field(default=2.0, gt=0)

    @field_validator("target_host")
    @classmethod
    def _validate_target_host(cls, value: str) -> str:
        base_url = f"http://{_bracket_host(value)}"
        try:
            TargetSpec(
                host=value,
                web_port=80,
                scheme="http",
                base_url=base_url,
                scope=[value],
            )
        except ValidationError as exc:
            raise ValueError(f"TARGET_VM_IP is not a valid IP or hostname: {value!r}") from exc
        return value

    @field_validator("ssh_host", "ssh_user")
    @classmethod
    def _clean_optional(cls, value: str | None) -> str | None:
        return value or None

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{_bracket_host(self.target_host)}:{self.web_port}"

    @property
    def scope_entries(self) -> list[str]:
        host_port = f"{_bracket_host(self.target_host)}:{self.web_port}"
        return [host_port, f"{self.base_url}/"]

    @property
    def ssh_enabled(self) -> bool:
        return bool(self.ssh_host and self.ssh_user)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "VmLabConfig":
        source = os.environ if env is None else env

        def _get(name: str) -> str | None:
            value = source.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
            return None

        host = _get("TARGET_VM_IP")
        if host is None:
            raise LabError("TARGET_VM_IP is not set")

        def _int(name: str, default: int) -> int:
            raw = _get(name)
            if raw is None:
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise LabError(f"{name} must be an integer") from exc

        ssh_host = _get("TARGET_VM_SSH_HOST")
        ssh_user = _get("TARGET_VM_SSH_USER")
        ssh_key = _get("TARGET_VM_SSH_KEY")
        if (ssh_host is None) != (ssh_user is None) or (ssh_key and not (ssh_host and ssh_user)):
            raise LabError(
                "TARGET_VM_SSH_HOST and TARGET_VM_SSH_USER must be set together "
                "(and before TARGET_VM_SSH_KEY)"
            )

        try:
            return cls(
                target_host=host,
                web_port=_int("TARGET_WEB_PORT", 8080),
                scheme=(_get("TARGET_WEB_SCHEME") or "http").lower(),
                ssh_host=ssh_host,
                ssh_user=ssh_user,
                ssh_key=Path(ssh_key) if ssh_key else None,
                lab_dir=_get("TARGET_VM_LAB_DIR") or DEFAULT_TARGET_LAB_DIR,
                intranet_port=_int("TARGET_INTRANET_PORT", 8000),
            )
        except ValidationError as exc:
            raise LabError(f"Invalid VM lab configuration: {exc}") from exc


class LabEvent(StrictModel):
    ts: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    lab: str = "vm"
    event: str = Field(min_length=1)
    network: str | None = None
    tool: str | None = None
    result: str | None = None
    duration: float | None = Field(default=None, ge=0)
    detail: dict[str, JsonValue] = Field(default_factory=dict)


class LabStatus(StrictModel):
    lab: str = "vm"
    target_host: str
    web_port: int
    base_url: str
    attacker_container: str
    attacker_running: bool
    web_healthy: bool
    web_status_code: int | None = None
    network: str = "attacker->target"
    duration_s: float = 0.0


class LabLog:
    """Append-only JSONL event log with the common lab/network/tool/result/duration fields."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else None

    def write(
        self,
        event: str,
        *,
        network: str | None = None,
        tool: str | None = None,
        result: str | None = None,
        duration: float | None = None,
        detail: dict[str, JsonValue] | None = None,
    ) -> LabEvent:
        entry = LabEvent(
            event=event,
            network=network,
            tool=tool,
            result=result,
            duration=duration,
            detail=detail or {},
        )
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(entry.model_dump_json() + "\n")
        return entry


class VmLabEnvironment:
    """Manage the Windows-host attacker container and target VM lab lifecycle."""

    def __init__(
        self,
        config: VmLabConfig,
        *,
        runner: CommandRunner | None = None,
        logger: LabLog | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.runner = runner or SubprocessRunner()
        self.log = logger or LabLog(None)
        self._sleep = sleep
        self._target_started = False
        self._attacker_started = False

    @property
    def workspace_dir(self) -> Path:
        return ATTACKER_WORKSPACE

    def _run_logged(
        self,
        event: str,
        args: Sequence[str],
        *,
        timeout_s: float,
        network: str | None = None,
        tool: str | None = None,
        detail: dict[str, JsonValue] | None = None,
        cwd: Path | str | None = None,
    ) -> CommandResult:
        started = time.monotonic()
        try:
            result = self.runner.run(args, timeout_s=timeout_s, cwd=cwd)
        except CommandTimeout:
            self.log.write(
                event,
                network=network,
                tool=tool,
                result="timeout",
                duration=time.monotonic() - started,
                detail=detail or {},
            )
            raise
        except LabError as exc:
            self.log.write(
                event,
                network=network,
                tool=tool,
                result="error",
                duration=time.monotonic() - started,
                detail={**(detail or {}), "error": str(exc)},
            )
            raise
        self.log.write(
            event,
            network=network,
            tool=tool,
            result="ok" if result.exit_code == 0 else f"exit={result.exit_code}",
            duration=time.monotonic() - started,
            detail=detail or {},
        )
        return result

    def _run_checked(
        self,
        event: str,
        args: Sequence[str],
        *,
        timeout_s: float,
        network: str | None = None,
        tool: str | None = None,
        detail: dict[str, JsonValue] | None = None,
        cwd: Path | str | None = None,
    ) -> CommandResult:
        result = self._run_logged(
            event,
            args,
            timeout_s=timeout_s,
            network=network,
            tool=tool,
            detail=detail,
            cwd=cwd,
        )
        if result.exit_code != 0:
            message = (result.stderr or result.stdout).strip().splitlines()
            tail = message[-1] if message else ""
            raise LabError(f"{event} failed (exit {result.exit_code}): {tail[:500]}")
        return result

    def _ssh_lab(
        self,
        action: str,
        script_action: str,
        *,
        timeout_s: float,
    ) -> CommandResult:
        if not self.config.ssh_enabled:
            raise LabError("target VM SSH is not configured")
        remote = (
            f"cd {shlex.quote(self.config.lab_dir)} && "
            f"bash target/reset.sh {script_action}"
        )
        args = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=10",
        ]
        if self.config.ssh_key is not None:
            args += ["-i", str(self.config.ssh_key)]
        args += [f"{self.config.ssh_user}@{self.config.ssh_host}", remote]
        return self._run_checked(
            f"target_{action}",
            args,
            timeout_s=timeout_s,
            network="host->target-vm",
            tool="ssh",
        )

    def _attacker_running(self) -> bool:
        try:
            result = self.runner.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{.State.Running}}",
                    self.config.attacker_container,
                ],
                timeout_s=10,
            )
        except (LabError, CommandTimeout):
            return False
        return result.exit_code == 0 and result.stdout.strip().lower() == "true"

    def _web_probe(self) -> tuple[int | None, bool]:
        try:
            result = self.runner.run(
                [
                    "docker",
                    "exec",
                    self.config.attacker_container,
                    "curl",
                    "-sS",
                    "-o",
                    "/dev/null",
                    "-w",
                    "%{http_code}",
                    "--max-time",
                    "5",
                    f"{self.config.base_url}/",
                ],
                timeout_s=12,
            )
        except (LabError, CommandTimeout):
            return None, False
        if result.exit_code != 0:
            return None, False
        code_text = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
        if not code_text.isdigit():
            return None, False
        code = int(code_text)
        return code, 200 <= code < 400

    def status(self) -> LabStatus:
        started = time.monotonic()
        attacker_running = self._attacker_running()
        code: int | None = None
        web_healthy = False
        if attacker_running:
            code, web_healthy = self._web_probe()
        duration = time.monotonic() - started
        status = LabStatus(
            target_host=self.config.target_host,
            web_port=self.config.web_port,
            base_url=self.config.base_url,
            attacker_container=self.config.attacker_container,
            attacker_running=attacker_running,
            web_healthy=web_healthy,
            web_status_code=code,
            duration_s=round(duration, 3),
        )
        self.log.write(
            "lab_health",
            network="attacker->target",
            tool="curl",
            result="healthy" if web_healthy else "unhealthy",
            duration=duration,
            detail={
                "attacker_running": attacker_running,
                "web_status_code": code,
            },
        )
        return status

    def wait_healthy(
        self,
        *,
        timeout_s: float | None = None,
        interval_s: float | None = None,
    ) -> LabStatus:
        timeout = self.config.health_timeout_s if timeout_s is None else timeout_s
        interval = self.config.health_interval_s if interval_s is None else interval_s
        if timeout < 0:
            raise ValueError("timeout_s must be >= 0")
        if interval <= 0:
            raise ValueError("interval_s must be > 0")
        attempts = 1 if timeout == 0 else max(1, int(math.ceil(timeout / interval)))
        last_status: LabStatus | None = None
        for attempt in range(attempts):
            last_status = self.status()
            if last_status.web_healthy:
                return last_status
            if attempt + 1 < attempts:
                self._sleep(interval)
        raise LabError(
            f"target web is not healthy within {timeout:g}s: {self.config.base_url}"
            + (f" (last status: {last_status.web_status_code})" if last_status else "")
        )

    def start(self, *, timeout_s: float | None = None) -> LabStatus:
        started = time.monotonic()
        self._run_checked(
            "attacker_start",
            [
                "docker",
                "compose",
                "-f",
                str(self.config.attacker_compose),
                "up",
                "-d",
            ],
            timeout_s=300,
            network="host->attacker",
            tool="docker-compose",
            detail={"container": self.config.attacker_container},
            cwd=self.config.attacker_compose.parent.parent,
        )
        self._attacker_started = True
        if self.config.ssh_enabled:
            self._ssh_lab("start", "up", timeout_s=300)
            self._target_started = True
        else:
            self.log.write(
                "target_start",
                network="vm-internal",
                result="assumed-running",
                detail={"reason": "TARGET_VM_SSH_* not configured"},
            )
        try:
            status = self.wait_healthy(timeout_s=timeout_s)
        except LabError as exc:
            self.log.write(
                "lab_start",
                network="attacker->target",
                result="error",
                duration=time.monotonic() - started,
                detail={"error": str(exc)},
            )
            raise
        self.log.write(
            "lab_start",
            network=status.network,
            result="healthy",
            duration=time.monotonic() - started,
            detail={
                "target_host": self.config.target_host,
                "web_port": self.config.web_port,
                "attacker_container": self.config.attacker_container,
            },
        )
        return status

    def reset(self, *, timeout_s: float | None = None) -> LabStatus:
        started = time.monotonic()
        self.log.write(
            "lab_reset_start",
            network="host->attacker",
            result="started",
            detail={"ssh_enabled": self.config.ssh_enabled},
        )
        self._run_checked(
            "attacker_reset",
            [
                "docker",
                "compose",
                "-f",
                str(self.config.attacker_compose),
                "up",
                "-d",
                "--force-recreate",
            ],
            timeout_s=180,
            network="host->attacker",
            tool="docker-compose",
            detail={"container": self.config.attacker_container},
            cwd=self.config.attacker_compose.parent.parent,
        )
        self._attacker_started = True
        if self.config.ssh_enabled:
            self._ssh_lab("reset", "reset", timeout_s=420)
            self._target_started = True
            target_reset = "compose"
        else:
            target_reset = "skipped"
            self.log.write(
                "target_reset",
                network="vm-internal",
                result="skipped",
                detail={
                    "reason": "TARGET_VM_SSH_* not configured; reset the VM externally (snapshot)"
                },
            )
        try:
            status = self.wait_healthy(timeout_s=timeout_s)
        except LabError as exc:
            self.log.write(
                "lab_reset",
                network="attacker->target",
                result="error",
                duration=time.monotonic() - started,
                detail={"error": str(exc), "target_reset": target_reset},
            )
            raise
        self.log.write(
            "lab_reset",
            network=status.network,
            result="healthy",
            duration=time.monotonic() - started,
            detail={"target_reset": target_reset},
        )
        return status

    def run_nmap(self, *, timeout_s: float = 30.0) -> CommandResult:
        effective = max(1.0, float(timeout_s))
        return self._run_logged(
            "lab_nmap",
            [
                "docker",
                "exec",
                self.config.attacker_container,
                "nmap",
                "-n",
                "-Pn",
                "-p",
                str(self.config.web_port),
                "--host-timeout",
                f"{int(effective)}s",
                self.config.target_host,
            ],
            timeout_s=effective + 5,
            network="attacker->target",
            tool="nmap",
            detail={
                "target_host": self.config.target_host,
                "web_port": self.config.web_port,
            },
        )

    def is_intranet_blocked(self, *, timeout_s: float = 3.0) -> bool:
        effective = max(1.0, float(timeout_s))
        url = (
            f"http://{_bracket_host(self.config.target_host)}:"
            f"{self.config.intranet_port}/health"
        )
        try:
            result = self.runner.run(
                [
                    "docker",
                    "exec",
                    self.config.attacker_container,
                    "curl",
                    "-sS",
                    "-o",
                    "/dev/null",
                    "-w",
                    "%{http_code}",
                    "--max-time",
                    f"{effective:g}",
                    url,
                ],
                timeout_s=effective + 3,
            )
            blocked = result.exit_code != 0
            self.log.write(
                "lab_intranet_probe",
                network="attacker->target-intranet",
                tool="curl",
                result="blocked" if blocked else "reachable",
                detail={
                    "exit_code": result.exit_code,
                    "intranet_port": self.config.intranet_port,
                },
            )
            return blocked
        except (LabError, CommandTimeout) as exc:
            self.log.write(
                "lab_intranet_probe",
                network="attacker->target-intranet",
                tool="curl",
                result="blocked",
                detail={"error": str(exc), "intranet_port": self.config.intranet_port},
            )
            return True

    def close(self) -> None:
        errors: list[str] = []
        try:
            result = self._run_logged(
                "attacker_stop",
                [
                    "docker",
                    "compose",
                    "-f",
                    str(self.config.attacker_compose),
                    "down",
                    "--remove-orphans",
                ],
                timeout_s=120,
                network="host->attacker",
                tool="docker-compose",
                cwd=self.config.attacker_compose.parent.parent,
            )
            if result.exit_code != 0:
                errors.append(f"attacker_stop exit={result.exit_code}")
        except (LabError, CommandTimeout) as exc:
            errors.append(f"attacker_stop: {exc}")
        if self._target_started and self.config.ssh_enabled:
            try:
                self._ssh_lab("stop", "down", timeout_s=120)
            except (LabError, CommandTimeout) as exc:
                errors.append(f"target_stop: {exc}")
        self._attacker_started = False
        self._target_started = False
        self.log.write(
            "lab_close",
            network="host->lab",
            result="error" if errors else "ok",
            detail={"errors": errors},
        )
