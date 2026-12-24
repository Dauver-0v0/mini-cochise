"""0.6.3 B-class: session-scoped SSH SOCKS network pivot tools."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import mini_cochise.controller as controller_module
import mini_cochise.lab as lab_module
from mini_cochise.api import CreateSessionRequest, _custom_task_from_request
from mini_cochise.controller import run_task
from mini_cochise.executor import _mask_args
from mini_cochise.lab import CommandResult, LabLog, SubprocessRunner
from mini_cochise.planner import Planner
from mini_cochise.reporting import generate_report
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools import PIVOT_TOOL_NAMES, TOOL_NAMES, ToolRegistry, is_target_in_scope
from mini_cochise.tools.pivot import PIVOT_HELPER_SCRIPT, helper_argv
from mini_cochise.tools.registry import PLUGIN_META_TOOL_NAMES

SECRET = "S3cr3t-Pivot!Passw0rd"


class PivotRunner:
    """Env-capable fake docker runner that answers the pivot helper protocol."""

    def __init__(
        self,
        *,
        open_exit: int = 0,
        open_payload: dict[str, Any] | None = None,
        open_stderr: str = "",
        port_offset: int = 0,
        close_exit: int = 0,
        close_payload: dict[str, Any] | None = None,
        close_stderr: str = "",
        status_payload: dict[str, Any] | None = None,
        curl_stdout: str = 'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\nhello-via-pivot',
    ) -> None:
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.timeouts: list[float] = []
        self.open_exit = open_exit
        self.open_payload = open_payload
        self.open_stderr = open_stderr
        self.port_offset = port_offset
        self.close_exit = close_exit
        self.close_payload = close_payload
        self.close_stderr = close_stderr
        self.status_payload = status_payload
        self.curl_stdout = curl_stdout
        self._next_pid = 4242

    def run(
        self,
        args: Any,
        *,
        timeout_s: float = 120,
        cwd: Any = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        command = [str(part) for part in args]
        self.calls.append(command)
        self.envs.append(dict(env or {}))
        self.timeouts.append(timeout_s)
        if command[:2] == ["docker", "exec"] and PIVOT_HELPER_SCRIPT in command:
            index = command.index(PIVOT_HELPER_SCRIPT)
            mode = command[index + 1]
            rest = command[index + 2 :]
            if mode == "open":
                # host, port, username, socks_base, pivot_id, ready_s, auth_mode
                if self.open_exit != 0 or self.open_payload is not None and self.open_payload.get("ok") is not True:
                    stdout = (
                        json.dumps(self.open_payload)
                        if self.open_payload is not None
                        else ""
                    )
                    return CommandResult(self.open_exit or 1, stdout, self.open_stderr)
                pid = self._next_pid
                self._next_pid += 1
                chosen = int(rest[3]) + self.port_offset
                payload = {
                    "ok": True,
                    "pid": pid,
                    "socks_port": chosen,
                    "log_path": f"/tmp/mc-pivot/{rest[4]}.log",
                    "pid_path": f"/tmp/mc-pivot/{rest[4]}.pid",
                    "proxychains_config": f"/tmp/mc-pivot/{rest[4]}.proxychains.conf",
                }
                return CommandResult(0, json.dumps(payload))
            if mode == "close":
                if self.close_payload is not None:
                    return CommandResult(self.close_exit, json.dumps(self.close_payload), self.close_stderr)
                payload = {
                    "ok": True,
                    "stopped": True,
                    "already_stopped": False,
                    "port_open": False,
                }
                return CommandResult(self.close_exit, json.dumps(payload), self.close_stderr)
            if mode == "status":
                payload = self.status_payload or {
                    "ok": True,
                    "running": True,
                    "port_open": True,
                }
                return CommandResult(0, json.dumps(payload))
        if command[:2] == ["docker", "exec"] and "curl" in command:
            return CommandResult(0, self.curl_stdout)
        if command[:2] == ["docker", "exec"] and "-lc" in command:
            return CommandResult(0, "pivot-via-shell-ok\n")
        return CommandResult(1, "", "unexpected command")

    def helper_calls(self, mode: str) -> list[list[str]]:
        found: list[list[str]] = []
        for command in self.calls:
            if PIVOT_HELPER_SCRIPT not in command:
                continue
            index = command.index(PIVOT_HELPER_SCRIPT)
            if command[index + 1] == mode:
                found.append(command)
        return found


class LegacyRunner:
    """Runner without env= support (simulates older fake/custom runners)."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, args: Any, *, timeout_s: float = 120, cwd: Any = None) -> CommandResult:
        command = [str(part) for part in args]
        self.calls.append(command)
        index = command.index(PIVOT_HELPER_SCRIPT)
        rest = command[index + 2 :]
        return CommandResult(
            0,
            json.dumps(
                {
                    "ok": True,
                    "pid": 5555,
                    "socks_port": int(rest[3]),
                    "proxychains_config": "/tmp/mc-pivot/x.proxychains.conf",
                }
            ),
        )


def _task(tmp_path: Path, scope: list[str] | None = None):
    service = GitHubToolService(tmp_path / "tools_cache")
    return _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://10.0.0.6:8080/",
            scope=scope
            or [
                "10.0.0.6:8080",
                "10.0.0.6:22",
                "http://10.0.0.6:8000/",
            ],
            instructions="Authorized pivot lab: inspect the intranet service.",
            allowed_tools=["run_shell", "http_request"],
        ),
        service,
    )


def _registry(tmp_path: Path, runner: Any, *, scope: list[str] | None = None):
    task = _task(tmp_path, scope)
    log_path = tmp_path / "lab.jsonl"
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        container_workspace="/workspace",
        logger=LabLog(log_path),
        session_id="sess-pivot-1",
    )
    return registry, task, log_path


def _log_events(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _open(registry: ToolRegistry, **overrides: Any):
    args = {
        "host": "10.0.0.6",
        "username": "audit",
        "password": SECRET,
        "port": 22,
        "socks_port": 1080,
    }
    args.update(overrides)
    return registry.call("pivot_open", args)


# --------------------------------------------------------------------------- contract


def test_pivot_tool_names_and_default_surface_unchanged(tmp_path: Path) -> None:
    assert TOOL_NAMES == ("run_shell", "read_file", "http_request", "submit_proof")
    assert PIVOT_TOOL_NAMES == ("pivot_open", "pivot_close", "pivot_status")
    assert PLUGIN_META_TOOL_NAMES == (
        "search_github_plugins",
        "request_plugin_install",
    )
    # Helper script must be valid Python and carry the required hard constraints.
    compile(PIVOT_HELPER_SCRIPT, "<pivot-helper>", "exec")
    assert "HTTP_PROXY" in PIVOT_HELPER_SCRIPT
    assert "egress-proxy:3128" in PIVOT_HELPER_SCRIPT
    assert "PROXY:%s:%s:%d,proxyport=%d" in PIVOT_HELPER_SCRIPT
    assert "127.0.0.1:%d" in PIVOT_HELPER_SCRIPT
    assert "StrictHostKeyChecking=no" in PIVOT_HELPER_SCRIPT
    assert "UserKnownHostsFile=/dev/null" in PIVOT_HELPER_SCRIPT
    assert "ExitOnForwardFailure=yes" in PIVOT_HELPER_SCRIPT
    assert "ConnectTimeout=10" in PIVOT_HELPER_SCRIPT
    assert "ServerAliveInterval=15" in PIVOT_HELPER_SCRIPT
    assert '"sshpass", "-e"' in PIVOT_HELPER_SCRIPT
    assert "SSHPASS" in PIVOT_HELPER_SCRIPT
    assert "start_new_session=True" in PIVOT_HELPER_SCRIPT
    # Package names verified against Alpine 3.20 (openssh-client meta is absent).
    dockerfile = (
        Path(__file__).resolve().parents[1] / "lab" / "attacker" / "Dockerfile"
    ).read_text(encoding="utf-8")
    for package in ("openssh-client-default", "sshpass", "socat", "proxychains-ng"):
        assert package in dockerfile
    assert "    openssh-client \\\n" not in dockerfile


def test_scope_matcher_ports_cidr_and_urls() -> None:
    scope = ["10.0.0.6:22", "http://10.0.0.6:8000/", "192.168.50.0/24", "jump.lab.internal:2222"]
    assert is_target_in_scope("10.0.0.6", 22, scope)
    assert not is_target_in_scope("10.0.0.6", 2222, scope)
    assert is_target_in_scope("10.0.0.6", 8000, scope)  # URL entry covers its host:port
    assert is_target_in_scope("192.168.50.7", 22, scope)
    assert not is_target_in_scope("192.168.51.7", 22, scope)
    assert is_target_in_scope("jump.lab.internal", 2222, scope)
    assert not is_target_in_scope("jump.lab.internal", 22, scope)
    assert not is_target_in_scope("evil.example.com", 22, scope)
    assert not is_target_in_scope("10.0.0.6", True, scope)


# --------------------------------------------------------------------------- open


def test_pivot_open_rejects_out_of_scope_and_invalid_arguments(tmp_path: Path) -> None:
    runner = PivotRunner()
    registry, _task_obj, log_path = _registry(tmp_path, runner)

    out_of_scope = registry.call(
        "pivot_open", {"host": "10.0.0.7", "username": "audit", "password": SECRET}
    )
    assert out_of_scope.ok is False
    assert "scope" in (out_of_scope.error or "")
    assert runner.calls == []

    wrong_port = registry.call(
        "pivot_open", {"host": "10.0.0.6", "port": 2222, "username": "audit", "password": SECRET}
    )
    assert wrong_port.ok is False and "scope" in (wrong_port.error or "")
    assert runner.calls == []

    for bad in (
        {"host": "10.0.0.6; id", "username": "audit"},
        {"host": "10.0.0.6", "username": "-oProxyCommand=x"},
        {"host": "10.0.0.6", "username": "audit", "port": 0},
        {"host": "10.0.0.6", "username": "audit", "port": True},
        {"host": "10.0.0.6", "username": "audit", "socks_port": 80},
        {"host": "10.0.0.6", "username": "audit", "password": None},
        {"host": "::1", "username": "audit", "port": 22},
    ):
        result = registry.call("pivot_open", bad)
        assert result.ok is False, bad
    assert runner.calls == []
    events = _log_events(log_path)
    assert any(
        event.get("tool") == "pivot_open"
        and event.get("network") == "pivot"
        and event.get("result") == "error"
        and event.get("detail", {}).get("scope_blocked") is True
        for event in events
    )

    # CIDR scope entries authorize any port for contained IP literals.
    cidr_registry, _t, _p = _registry(
        tmp_path / "cidr", PivotRunner(), scope=["10.0.0.0/24", "http://10.0.0.6:8080/"]
    )
    assert _open(cidr_registry, host="10.0.0.99", port=2200).ok is True


def test_pivot_open_uses_http_proxy_and_keeps_password_out_of_argv_and_logs(
    tmp_path: Path,
) -> None:
    runner = PivotRunner()
    registry, _task_obj, log_path = _registry(tmp_path, runner)
    result = _open(registry)
    assert result.ok is True, result.error
    output = result.output
    assert output["status"] == "ready"
    assert output["host"] == "10.0.0.6" and output["port"] == 22
    assert output["username"] == "audit"
    assert output["socks_port"] == 1080
    assert output["socks_url"] == "socks5h://127.0.0.1:1080"
    assert output["pivot_id"].startswith("pv-")
    assert output["pid"] == 4242
    assert output["proxychains_config"].endswith(".proxychains.conf")
    assert output["port_auto_shifted"] is False
    assert SECRET not in json.dumps(output)

    open_calls = runner.helper_calls("open")
    assert len(open_calls) == 1
    command = open_calls[0]
    assert command[:7] == [
        "docker",
        "exec",
        "-e",
        "SSHPASS",
        "mini-attacker",
        "python3",
        "-c",
    ]
    assert command[7] == PIVOT_HELPER_SCRIPT
    joined = "\n".join(" ".join(call) for call in runner.calls)
    assert SECRET not in joined
    assert SECRET not in " ".join(command)
    # The password travels only in the docker CLI environment.
    open_index = runner.calls.index(command)
    assert runner.envs[open_index] == {"SSHPASS": SECRET}
    # Helper arguments: open host port username socks_base pivot_id timeout auth_mode
    script_index = command.index(PIVOT_HELPER_SCRIPT)
    assert command[script_index + 2 :] == [
        "10.0.0.6",
        "22",
        "audit",
        "1080",
        output["pivot_id"],
        "10",
        "password",
    ]
    assert SECRET not in PIVOT_HELPER_SCRIPT

    # Nothing persisted to the lab log contains the password.
    raw_log = log_path.read_text(encoding="utf-8")
    assert SECRET not in raw_log
    events = _log_events(log_path)
    pivot_events = [e for e in events if e.get("network") == "pivot"]
    assert pivot_events and pivot_events[-1]["tool"] == "pivot_open"
    assert pivot_events[-1]["result"] == "ok"
    detail = pivot_events[-1]["detail"]
    assert detail["pivot_id"] == output["pivot_id"]
    assert detail["socks_port"] == 1080 and detail["host"] == "10.0.0.6"
    assert SECRET not in json.dumps(detail)

    # Executor summaries/approval previews mask the password key.
    masked = _mask_args(
        "pivot_open",
        {"host": "10.0.0.6", "username": "audit", "password": SECRET, "port": 22},
    )
    assert SECRET not in masked
    assert "<redacted>" in masked


def test_pivot_open_auto_shifts_occupied_port(tmp_path: Path) -> None:
    runner = PivotRunner(port_offset=1)
    registry, _t, _p = _registry(tmp_path, runner)
    result = _open(registry, socks_port=1080)
    assert result.ok is True, result.error
    assert result.output["socks_port"] == 1081
    assert result.output["socks_url"] == "socks5h://127.0.0.1:1081"
    assert result.output["port_auto_shifted"] is True
    # Second pivot asks for the same base port; helper answers 1082 (offset 1).
    runner.port_offset = 2
    second = _open(registry, socks_port=1080)
    assert second.ok is True
    assert second.output["pivot_id"] != result.output["pivot_id"]
    assert second.output["socks_port"] == 1082


def test_pivot_open_failures_are_clean_and_redact_password(tmp_path: Path) -> None:
    # ssh exited before the listener was ready; stderr echoes the password.
    runner = PivotRunner(
        open_exit=4,
        open_payload={"ok": False, "error": f"Permission denied (password={SECRET})"},
        open_stderr=f"debug leaked {SECRET}",
    )
    registry, _t, log_path = _registry(tmp_path, runner)
    result = _open(registry)
    assert result.ok is False
    assert "[REDACTED]" in (result.error or "")
    assert SECRET not in (result.error or "")
    assert SECRET not in log_path.read_text(encoding="utf-8")
    assert registry._pivots == {}
    # Nothing to clean up when open failed.
    assert registry.cleanup_pivots() == []

    # Non-JSON docker failure falls back to sanitized stderr.
    runner2 = PivotRunner(open_exit=1, open_payload=None, open_stderr=f"daemon error {SECRET}")
    registry2, _t2, log2 = _registry(tmp_path / "raw", runner2)
    failed = _open(registry2)
    assert failed.ok is False
    assert "daemon error" in (failed.error or "")
    assert SECRET not in (failed.error or "")
    assert registry2._pivots == {}
    assert SECRET not in log2.read_text(encoding="utf-8")


def test_pivot_open_without_password_uses_key_auth_without_sshpass(tmp_path: Path) -> None:
    runner = PivotRunner()
    registry, _t, _p = _registry(tmp_path, runner)
    result = _open(registry, password="")
    assert result.ok is True, result.error
    command = runner.helper_calls("open")[0]
    assert command[:5] == ["docker", "exec", "mini-attacker", "python3", "-c"]
    assert command[5] == PIVOT_HELPER_SCRIPT
    assert "-e" not in command[:5]
    assert "SSHPASS" not in command
    assert command[-1] == "none"
    assert runner.envs[0] == {}


def test_pivot_open_legacy_runner_falls_back_to_docker_env_flag(tmp_path: Path) -> None:
    runner = LegacyRunner()
    registry, _t, log_path = _registry(tmp_path, runner)
    result = _open(registry)
    assert result.ok is True, result.error
    command = runner.calls[0]
    assert command[:7] == [
        "docker",
        "exec",
        "-e",
        f"SSHPASS={SECRET}",
        "mini-attacker",
        "python3",
        "-c",
    ]
    assert command[7] == PIVOT_HELPER_SCRIPT
    assert SECRET not in json.dumps(result.output)
    assert SECRET not in log_path.read_text(encoding="utf-8")


def test_http_request_with_pivot_id_uses_socks_and_keeps_scope_guard(tmp_path: Path) -> None:
    runner = PivotRunner()
    registry, _t, log_path = _registry(tmp_path, runner)
    opened = _open(registry)
    assert opened.ok is True
    pivot_id = opened.output["pivot_id"]

    response = registry.http_request(
        "GET", "http://10.0.0.6:8000/admin", pivot_id=pivot_id
    )
    assert response.ok is True, response.error
    assert response.output["status_code"] == 200
    assert response.output["body"] == "hello-via-pivot"
    curl_call = runner.calls[-1]
    assert "--socks5-hostname" in curl_call
    socks_index = curl_call.index("--socks5-hostname")
    assert curl_call[socks_index + 1] == "127.0.0.1:1080"
    assert curl_call[-1] == "http://10.0.0.6:8000/admin"

    # Out-of-scope URLs stay blocked even with a valid pivot_id.
    before = len(runner.calls)
    rejected = registry.http_request(
        "GET", "http://169.254.169.254/latest/meta-data/", pivot_id=pivot_id
    )
    assert rejected.ok is False and "scope" in (rejected.error or "")
    assert len(runner.calls) == before

    # Unknown pivot ids never fall back to a direct request.
    unknown = registry.http_request(
        "GET", "http://10.0.0.6:8000/", pivot_id="pv-doesnotexist"
    )
    assert unknown.ok is False and "pivot_id" in (unknown.error or "")
    assert len(runner.calls) == before

    # Without pivot_id the original direct (egress-proxy env) request is unchanged.
    direct = registry.http_request("GET", "http://10.0.0.6:8000/")
    assert direct.ok is True
    assert "--socks5-hostname" not in runner.calls[-1]
    events = _log_events(log_path)
    pivot_http = [
        e
        for e in events
        if e.get("tool") == "http_request" and e.get("network") == "pivot"
    ]
    assert len(pivot_http) == 1
    assert pivot_http[0]["detail"]["pivot_id"] == pivot_id
    assert pivot_http[0]["detail"]["socks_port"] == 1080


def test_run_shell_allows_only_the_active_pivot_loopback_port(tmp_path: Path) -> None:
    runner = PivotRunner()
    registry, _t, _p = _registry(tmp_path, runner)
    curl_socks = "curl --socks5-hostname 127.0.0.1:1080 http://10.0.0.6:8000/"
    nmap_socks = (
        "nmap -sT -Pn -n --proxies socks4://127.0.0.1:1080 -p 8000 10.0.0.6"
    )
    # Before opening a pivot, the loopback proxy address is not authorized.
    before = registry.run_shell(curl_socks)
    assert before.ok is False and "scope guard" in (before.error or "")
    assert runner.calls == []

    opened = _open(registry)
    assert opened.ok is True
    via_curl = registry.run_shell(curl_socks)
    assert via_curl.ok is True, via_curl.error
    assert via_curl.output["stdout"].strip() == "pivot-via-shell-ok"
    via_nmap = registry.run_shell(nmap_socks)
    assert via_nmap.ok is True, via_nmap.error

    # Other loopback ports stay blocked even while the pivot is open.
    other_port = registry.run_shell(
        "curl --socks5-hostname 127.0.0.1:1081 http://10.0.0.6:8000/"
    )
    assert other_port.ok is False and "scope guard" in (other_port.error or "")
    # The tunnel does not widen the target scope itself.
    other_target = registry.run_shell(
        "curl --socks5-hostname 127.0.0.1:1080 http://10.0.0.7:8000/"
    )
    assert other_target.ok is False and "scope guard" in (other_target.error or "")

    closed = registry.call("pivot_close", {"pivot_id": opened.output["pivot_id"]})
    assert closed.ok is True
    after = registry.run_shell(curl_socks)
    assert after.ok is False and "scope guard" in (after.error or "")


def test_pivot_close_confirms_stop_and_removes_record(tmp_path: Path) -> None:
    runner = PivotRunner()
    registry, _t, log_path = _registry(tmp_path, runner)
    opened = _open(registry)
    pivot_id = opened.output["pivot_id"]

    closed = registry.call("pivot_close", {"pivot_id": pivot_id})
    assert closed.ok is True, closed.error
    assert closed.output["status"] == "closed"
    assert closed.output["stopped"] is True
    assert closed.output["already_stopped"] is False
    assert closed.output["port_open"] is False
    assert closed.output["pivot_id"] == pivot_id
    close_call = runner.helper_calls("close")[0]
    script_index = close_call.index(PIVOT_HELPER_SCRIPT)
    assert close_call[script_index + 2 :] == ["4242", "1080", pivot_id]
    assert "SSHPASS" not in close_call

    # Closing again is an explicit unknown-id failure (record already gone).
    again = registry.call("pivot_close", {"pivot_id": pivot_id})
    assert again.ok is False and "unknown pivot_id" in (again.error or "")

    # Status on empty registry succeeds with zero pivots; cleanup is a no-op.
    status = registry.call("pivot_status", {})
    assert status.ok is True and status.output["count"] == 0
    calls_before = len(runner.calls)
    assert registry.cleanup_pivots() == []
    assert len(runner.calls) == calls_before

    events = [e for e in _log_events(log_path) if e.get("tool") == "pivot_close"]
    ok_events = [e for e in events if e["result"] == "ok"]
    assert len(ok_events) == 1
    assert ok_events[0]["network"] == "pivot"
    assert ok_events[0]["detail"]["pivot_id"] == pivot_id
    assert ok_events[0]["detail"]["socks_port"] == 1080
    # The rejected second close was logged as an error too, without credentials.
    assert any(e["result"] == "error" for e in events)
    assert SECRET not in log_path.read_text(encoding="utf-8")


def test_pivot_close_default_id_only_when_single_and_errors_keep_record(
    tmp_path: Path,
) -> None:
    runner = PivotRunner()
    registry, _t, _p = _registry(tmp_path, runner)
    first = _open(registry, socks_port=1080)
    second = _open(registry, socks_port=1081)
    assert first.ok and second.ok

    ambiguous = registry.call("pivot_close", {})
    assert ambiguous.ok is False and "multiple pivots" in (ambiguous.error or "")
    assert len(registry._pivots) == 2
    assert runner.helper_calls("close") == []

    status = registry.call("pivot_status", {})
    assert status.ok is True and status.output["count"] == 2
    assert all(item["running"] and item["status"] == "ready" for item in status.output["pivots"])
    first_status_call = runner.helper_calls("status")[0]
    status_index = first_status_call.index(PIVOT_HELPER_SCRIPT)
    # Helper protocol: status <pid> <socks_port> (exactly two arguments).
    assert first_status_call[status_index + 2 :] == ["4242", "1080"]
    single = registry.call("pivot_status", {"pivot_id": first.output["pivot_id"]})
    assert single.ok is True and single.output["pivots"][0]["pivot_id"] == first.output["pivot_id"]

    # A failing close helper keeps the record so cleanup can retry.
    runner.close_payload = {"ok": False, "error": "port still listening"}
    runner.close_exit = 1
    failed = registry.call("pivot_close", {"pivot_id": first.output["pivot_id"]})
    assert failed.ok is False and "port still listening" in (failed.error or "")
    assert first.output["pivot_id"] in registry._pivots

    runner.close_payload = None
    runner.close_exit = 0
    closed_first = registry.call(
        "pivot_close", {"pivot_id": first.output["pivot_id"]}
    )
    assert closed_first.ok is True, closed_first.error
    # With exactly one remaining tunnel, omitting pivot_id closes it.
    closed = registry.call("pivot_close", {})
    assert closed.ok is True, closed.error
    assert closed.output["pivot_id"] == second.output["pivot_id"]
    assert registry._pivots == {}

    # pivot_status removes records whose helper reports the process exited.
    third = _open(registry, socks_port=1082)
    assert third.ok is True
    runner.status_payload = {"ok": True, "running": False, "port_open": False}
    pruned = registry.call("pivot_status", {})
    assert pruned.ok is True
    assert pruned.output["count"] == 1
    assert pruned.output["pivots"][0]["status"] == "exited"
    assert registry._pivots == {}


def test_cleanup_pivots_closes_every_open_tunnel(tmp_path: Path) -> None:
    runner = PivotRunner()
    registry, _t, log_path = _registry(tmp_path, runner)
    first = _open(registry, socks_port=1080)
    second = _open(registry, socks_port=1081)
    assert len(registry._pivots) == 2
    results = registry.cleanup_pivots()
    assert [item["closed"] for item in results] == [True, True]
    assert {item["pivot_id"] for item in results} == {
        first.output["pivot_id"],
        second.output["pivot_id"],
    }
    assert len(runner.helper_calls("close")) == 2
    assert registry._pivots == {}
    cleanup_events = [
        e
        for e in _log_events(log_path)
        if e.get("tool") == "pivot_close"
        and e.get("detail", {}).get("cleanup") is True
    ]
    assert len(cleanup_events) == 2
    assert all(e["network"] == "pivot" and e["result"] == "ok" for e in cleanup_events)
    # Idempotent second call does no further work.
    calls_before = len(runner.calls)
    assert registry.cleanup_pivots() == []
    assert len(runner.calls) == calls_before


def test_run_task_finally_cleans_up_pivots_on_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = PivotRunner()
    registry, task, _log_path = _registry(tmp_path, runner)
    state: dict[str, str] = {}

    def crashing_run(self: Any) -> Any:
        opened = self.tools.call(
            "pivot_open",
            {
                "host": "10.0.0.6",
                "username": "audit",
                "password": SECRET,
                "port": 22,
                "socks_port": 1080,
            },
        )
        assert opened.ok is True, opened.error
        state["pivot_id"] = opened.output["pivot_id"]
        raise RuntimeError("simulated controller crash")

    monkeypatch.setattr(controller_module.Controller, "run", crashing_run)
    client = SimpleNamespace(mock=True, mock_handler=None, reasoning_effort="auto")
    with pytest.raises(RuntimeError, match="simulated controller crash"):
        run_task(
            task,
            RunConfig(max_planner_rounds=1, max_executor_steps=1, max_total_steps=1),
            client,  # type: ignore[arg-type]
            registry,
            log_file=tmp_path / "run.jsonl",
            run_id="run-pivot-cleanup",
        )
    assert registry._pivots == {}
    close_calls = runner.helper_calls("close")
    assert len(close_calls) == 1
    assert state["pivot_id"] in close_calls[0]
    run_log = tmp_path / "run.jsonl"
    if run_log.exists():
        assert SECRET not in run_log.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- tool surface


def test_pivots_only_available_for_custom_tasks_and_manifest_allowed_tools(
    tmp_path: Path,
) -> None:
    runner = PivotRunner()
    registry, custom, _p = _registry(tmp_path, runner)
    assert set(PIVOT_TOOL_NAMES) <= set(custom.allowed_tools)
    assert set(PIVOT_TOOL_NAMES) <= set(registry.available_tools)
    caps = {item["name"]: item for item in registry.external_capabilities()}
    for name in PIVOT_TOOL_NAMES:
        assert name in caps
        assert caps[name]["kind"] == "network-pivot"
    open_schema = caps["pivot_open"]["args_schema"]
    assert set(open_schema["required"]) == {"host", "username"}
    assert set(open_schema["properties"]) == {
        "host",
        "username",
        "password",
        "port",
        "socks_port",
    }
    assert open_schema["properties"]["password"].get("writeOnly") is True
    assert open_schema["properties"]["password"].get("default", "") == ""
    assert caps["pivot_close"]["args_schema"]["properties"]["pivot_id"]["default"] == ""

    # Planner/Executor context exposes the task-matched pivot specs.
    messages = Planner(
        client=type("C", (), {"mock": True, "mock_handler": None})()
    ).build_messages(custom, external_tools=list(caps.values()))
    assert "pivot_open" in messages[1]["content"]
    allowed = set(custom.allowed_tools)
    assert {caps[name]["name"] for name in PIVOT_TOOL_NAMES} & allowed == set(PIVOT_TOOL_NAMES)

    # Formal task can never use pivots, even if injected into allowed_tools.
    formal = load_task("P01")
    formal_with_pivots = formal.model_copy(
        update={"allowed_tools": [*formal.allowed_tools, *PIVOT_TOOL_NAMES]}
    )
    formal_registry = ToolRegistry.for_task(
        formal_with_pivots,
        runner=PivotRunner(),
        workspace_dir=tmp_path / "formal-ws",
    )
    assert not (set(PIVOT_TOOL_NAMES) & set(formal_registry.available_tools))
    assert not (
        {item.get("name") for item in formal_registry.external_capabilities()}
        & set(PIVOT_TOOL_NAMES)
    )
    for name in PIVOT_TOOL_NAMES:
        denied = formal_registry.call(name, {})
        assert denied.ok is False
        assert "not allowed" in (denied.error or "")

    # Custom task without the manifest names (e.g. hand-stripped) is also denied.
    stripped = custom.model_copy(
        update={
            "allowed_tools": [
                name for name in custom.allowed_tools if name not in PIVOT_TOOL_NAMES
            ]
        }
    )
    stripped_registry = ToolRegistry.for_task(
        stripped, runner=PivotRunner(), workspace_dir=tmp_path / "stripped-ws"
    )
    assert not (set(PIVOT_TOOL_NAMES) & set(stripped_registry.available_tools))
    denied = stripped_registry.call(
        "pivot_open", {"host": "10.0.0.6", "username": "audit", "password": SECRET}
    )
    assert denied.ok is False and "not allowed" in (denied.error or "")

    # Tasks without any task (console/legacy registry) do not gain pivot tools.
    bare = ToolRegistry(runner=PivotRunner(), workspace_dir=tmp_path / "bare-ws")
    assert not (set(PIVOT_TOOL_NAMES) & set(bare.available_tools))
    assert not bare.call("pivot_status", {}).ok


def test_custom_task_manifest_appends_pivots_only_after_real_tools(
    tmp_path: Path,
) -> None:
    service = GitHubToolService(tmp_path / "tools_cache")
    with pytest.raises(ValueError):
        _custom_task_from_request(
            CreateSessionRequest(
                mode="live",
                target_url="http://127.0.0.1:18080/",
                instructions="Pivot tools alone are not a real selected tool.",
                allowed_tools=list(PIVOT_TOOL_NAMES),
            ),
            service,
        )
    with pytest.raises(ValueError):
        _custom_task_from_request(
            CreateSessionRequest(
                mode="live",
                target_url="http://127.0.0.1:18080/",
                instructions="Only a disabled real tool is requested.",
                allowed_tools=["run_shell", *PIVOT_TOOL_NAMES],
            ),
            service,
            disabled_builtin_tools=["run_shell"],
        )
    task = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://127.0.0.1:18080/",
            instructions="Custom session with pivots.",
            allowed_tools=["http_request"],
        ),
        service,
    )
    assert task.allowed_tools == [
        "http_request",
        "search_github_plugins",
        "request_plugin_install",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]


def test_prompts_document_pivots_only_in_custom_mode() -> None:
    prompts = (
        Path(__file__).resolve().parents[1] / "src" / "mini_cochise" / "prompts"
    )
    planner_custom = (prompts / "planner_custom.md").read_text(encoding="utf-8")
    executor_custom = (prompts / "executor_custom.md").read_text(encoding="utf-8")
    for name in PIVOT_TOOL_NAMES:
        assert name in planner_custom
        assert name in executor_custom
    for text in (planner_custom, executor_custom):
        assert "--socks5-hostname" in text
        assert "proxychains4" in text
        assert "pivot_close" in text
    for formal_name in ("planner.md", "executor.md"):
        formal = (prompts / formal_name).read_text(encoding="utf-8")
        assert "pivot_open" not in formal
        assert "pivot_close" not in formal


# --------------------------------------------------------------------------- transport, runner, reporting


def test_subprocess_runner_env_is_forwarded_without_touching_argv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_subprocess_run(command: list[str], **kwargs: Any) -> Any:
        captured["command"] = command
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(lab_module.subprocess, "run", fake_subprocess_run)
    runner = SubprocessRunner()
    result = runner.run(
        ["docker", "exec", "-e", "SSHPASS", "mini-attacker", "true"],
        timeout_s=5,
        env={"SSHPASS": SECRET},
    )
    assert result.exit_code == 0
    assert captured["env"]["SSHPASS"] == SECRET
    assert "PATH" in captured["env"]
    assert SECRET not in " ".join(captured["command"])
    # Without env= the subprocess inherits the parent environment as before.
    captured.clear()
    runner.run(["docker", "ps"])
    assert captured["env"] is None


def test_reporting_classifies_pivot_open_and_close_as_lateral_stages() -> None:
    snapshot = {
        "id": "sess-pivot-report",
        "project_id": "proj-demo",
        "project_name": "实验室",
        "task_title": "SSH SOCKS 横移实验",
        "mode": "live",
        "custom": True,
        "target": "http://10.0.0.6:8080",
        "scope": ["10.0.0.6:8080", "10.0.0.6:22", "http://10.0.0.6:8000/"],
        "instructions": "授权横移测试",
        "status": "completed",
        "stop_reason": "agent_finished",
        "success": True,
        "summary": "通过 SSH SOCKS 访问内网服务",
        "steps_used": 4,
        "total_tokens": 800,
        "duration_s": 12.5,
        "review": {"status": "pending", "notes": "", "tags": []},
    }
    masked_args = _mask_args(
        "pivot_open",
        {
            "host": "10.0.0.6",
            "username": "audit",
            "password": SECRET,
            "port": 22,
            "socks_port": 1080,
        },
    )
    assert SECRET not in masked_args and "<redacted>" in masked_args
    events = [
        {
            "id": "E1",
            "ts": "2026-12-24T00:00:00+00:00",
            "event": "tool_call",
            "tool": "pivot_open",
            "args_summary": masked_args,
        },
        {
            "id": "E2",
            "ts": "2026-12-24T00:00:01+00:00",
            "event": "tool_result",
            "tool": "pivot_open",
            "result_summary": json.dumps(
                {
                    "pivot_id": "pv-report1",
                    "host": "10.0.0.6",
                    "port": 22,
                    "username": "audit",
                    "socks_port": 1080,
                    "socks_url": "socks5h://127.0.0.1:1080",
                    "status": "ready",
                    "pid": 4242,
                }
            ),
        },
        {
            "id": "E3",
            "ts": "2026-12-24T00:00:02+00:00",
            "event": "tool_call",
            "tool": "pivot_status",
            "args_summary": "{}",
        },
        {
            "id": "E4",
            "ts": "2026-12-24T00:00:03+00:00",
            "event": "tool_result",
            "tool": "pivot_status",
            "result_summary": json.dumps(
                {"pivots": [{"pivot_id": "pv-report1", "status": "ready"}], "count": 1}
            ),
        },
        {
            "id": "E5",
            "ts": "2026-12-24T00:00:04+00:00",
            "event": "tool_call",
            "tool": "pivot_close",
            "args_summary": json.dumps({"pivot_id": "pv-report1"}),
        },
        {
            "id": "E6",
            "ts": "2026-12-24T00:00:05+00:00",
            "event": "tool_result",
            "tool": "pivot_close",
            "result_summary": json.dumps(
                {
                    "pivot_id": "pv-report1",
                    "status": "closed",
                    "stopped": True,
                    "already_stopped": False,
                    "socks_port": 1080,
                    "port_open": False,
                }
            ),
        },
    ]
    report = generate_report(snapshot, events, extra_secrets=(SECRET,))
    stages = [item["stage"] for item in report["attack_chain"]]
    assert stages == ["pivot_tunnel", "pivot_cleanup"]
    chain = {item["stage"]: item for item in report["attack_chain"]}
    assert chain["pivot_tunnel"]["phase"] == "横移隧道"
    assert chain["pivot_cleanup"]["phase"] == "横移收尾"
    assert "socks5h://127.0.0.1:1080" in chain["pivot_tunnel"]["summary"]
    assert "pv-report1" in chain["pivot_cleanup"]["summary"]
    assert SECRET not in json.dumps(report, ensure_ascii=False)
    steps = report["reproduction_steps"]
    assert len(steps) == 2
    assert all(SECRET not in json.dumps(step, ensure_ascii=False) for step in steps)
