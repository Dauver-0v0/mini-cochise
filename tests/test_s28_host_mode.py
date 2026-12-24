"""S28: offline host execution mode (no Docker/uv/Node/Python on the target PC)."""

from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import mini_cochise
from mini_cochise import api
from mini_cochise.controller import RunReport
from mini_cochise.lab import CommandResult, CommandTimeout, LabError, LabLog
from mini_cochise.sessions import SessionManager
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools import ToolRegistry

BASE = "http://192.168.56.101:8080"
LOGIN_URL = f"{BASE}/login.php"
LOGIN_HTML = """<!doctype html>
<html><body>
<form action="login.php" method="post">
  <input type="hidden" name="user_token" value="host-csrf-token-123">
  <input type="text" name="username" value="">
  <input type="password" name="password" value="">
  <input type="submit" name="Submit" value="Login">
</form>
</body></html>"""

_ENV_KEYS = (
    "MINI_COCHISE_EXECUTION_MODE",
    "MINI_COCHISE_ALLOW_HOST_SHELL",
    "MINI_COCHISE_HOST_WORKSPACE",
    "MINI_COCHISE_HOST_CURL",
    "MINI_COCHISE_PER_SESSION_RUNTIME",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


class RecordingRunner:
    """Fake runner recording argv/cwd/timeout for deterministic host-mode tests."""

    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls: list[SimpleNamespace] = []

    def run(self, args, *, timeout_s=120, cwd=None, env=None):
        call = SimpleNamespace(
            args=[str(part) for part in args],
            timeout_s=timeout_s,
            cwd=cwd,
            env=env,
        )
        self.calls.append(call)
        if not self.responses:
            raise AssertionError(f"unexpected runner call: {call.args!r}")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if callable(response):
            return response(call)
        return response


def _raw(
    body: str,
    status: str = "200 OK",
    content_type: str = "text/html; charset=utf-8",
) -> str:
    return f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\n\r\n{body}"


def _flag_value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _host_registry(
    tmp_path: Path,
    runner: RecordingRunner,
    *,
    scope: list[str] | None = None,
    workspace: Path | None = None,
    **kwargs,
) -> ToolRegistry:
    return ToolRegistry(
        runner=runner,
        workspace_dir=workspace or (tmp_path / "host-workspace"),
        scope=scope if scope is not None else ["192.168.56.101:8080"],
        logger=LabLog(tmp_path / "lab.jsonl"),
        execution_mode="host",
        **kwargs,
    )


def _dummy_completion(**kwargs):
    return {
        "choices": [{"message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _fake_report(task_id: str, tmp_path: Path) -> RunReport:
    return RunReport(
        run_id="run-host-fake",
        task_id=task_id,
        success=True,
        stop_reason="agent_finished",
        total_tokens=3,
        log_file=str(tmp_path / "unused.jsonl"),
    )


def _wait_finalized(manager: SessionManager, session_id: str, timeout: float = 8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = manager.get(session_id)
        if state.status in {"completed", "failed", "stopped"} and state.finalized:
            return state
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


# --------------------------------------------------------------------------- SessionManager


def test_host_mode_session_manager_disables_runtime_and_uses_host_workspace(
    tmp_path, monkeypatch
):
    host_root = tmp_path / "offline-host-root"
    monkeypatch.setenv("MINI_COCHISE_EXECUTION_MODE", "host")
    monkeypatch.setenv("MINI_COCHISE_HOST_WORKSPACE", str(host_root))
    monkeypatch.setenv("MINI_COCHISE_PER_SESSION_RUNTIME", "1")
    captured: list[SimpleNamespace] = []

    def fake_run_task(task, config, client, tools, **kwargs):
        captured.append(SimpleNamespace(task=task, tools=tools, kwargs=kwargs))
        return _fake_report(task.id, tmp_path)

    def forbidden_runtime_factory():
        raise AssertionError("host mode must never start a per-session runtime")

    monkeypatch.setattr("mini_cochise.sessions.run_task", fake_run_task)
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=_dummy_completion,
        recon_default=False,
        runtime_enabled=True,
        runtime_factory=forbidden_runtime_factory,
    )
    assert manager.execution_mode == "host"
    assert manager.runtime_enabled is False
    assert manager._host_workspace_root() == host_root.resolve()

    state = manager.create(task_id="P01", mode="live")
    final = _wait_finalized(manager, state.id)
    assert final.status == "completed", final.error
    assert len(captured) == 1
    registry = captured[0].tools
    expected_workspace = (host_root / "sessions" / state.id).resolve()
    assert isinstance(registry, ToolRegistry)
    assert registry.execution_mode == "host"
    assert registry.workspace_dir == expected_workspace
    assert registry.workspace_dir.is_dir()
    assert registry.attacker_container == ""
    assert registry.container_workspace == "/workspace"
    context = registry.mcp_context
    assert context is not None
    assert context.container == ""
    assert context.workspace == str(expected_workspace)
    assert Path(context.workspace).is_absolute()
    assert context.session_id == state.id
    assert registry._pivot_tool_available("pivot_open") is False


def test_host_mode_default_workspace_root_is_under_data_root(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_COCHISE_EXECUTION_MODE", "host")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        recon_default=False,
    )
    expected_root = (manager.data_root / "host-workspace").resolve()
    assert manager.execution_mode == "host"
    assert manager._host_workspace_root() == expected_root
    assert expected_root.is_dir()


def test_docker_mode_session_manager_keeps_legacy_behaviour(tmp_path, monkeypatch):
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        recon_default=False,
    )
    assert manager.execution_mode == "docker"
    assert manager.runtime_enabled is False
    monkeypatch.setenv("MINI_COCHISE_PER_SESSION_RUNTIME", "1")
    manager2 = SessionManager(log_dir=tmp_path / "sessions2", recon_default=False)
    assert manager2.execution_mode == "docker"
    assert manager2.runtime_enabled is True


# --------------------------------------------------------------------------- run_shell (host)


def test_host_shell_disabled_returns_clear_error_without_runner_call(tmp_path):
    runner = RecordingRunner([CommandResult(0, "should not run", "")])
    registry = _host_registry(tmp_path, runner)

    direct = registry.run_shell("Write-Output 'host-shell-ok'")
    assert direct.ok is False
    assert "MINI_COCHISE_ALLOW_HOST_SHELL=1" in (direct.error or "")
    assert runner.calls == []

    via_call = registry.call("run_shell", {"command": "Write-Output 'host-shell-ok'"})
    assert via_call.ok is False
    assert "MINI_COCHISE_ALLOW_HOST_SHELL=1" in (via_call.error or "")
    assert runner.calls == []


def test_host_shell_enabled_runs_powershell_in_workspace_and_reports_shape(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MINI_COCHISE_EXECUTION_MODE", "host")
    monkeypatch.setenv("MINI_COCHISE_ALLOW_HOST_SHELL", "1")
    workspace = tmp_path / "host-workspace"
    registry = ToolRegistry(
        workspace_dir=workspace,
        scope=[],
        execution_mode="host",
    )

    result = registry.run_shell("Write-Output 'host-shell-ok'")
    assert result.ok is True, result.error
    assert set(result.output) == {"exit_code", "stdout", "stderr", "truncated"}
    assert result.output["exit_code"] == 0
    assert "host-shell-ok" in result.output["stdout"]
    assert result.output["truncated"] is False
    assert workspace.is_dir()

    cwd_result = registry.run_shell("Write-Output (Get-Location).Path")
    assert cwd_result.ok is True, cwd_result.error
    assert str(workspace.resolve()).lower() in cwd_result.output["stdout"].lower()

    nonzero = registry.run_shell("Write-Output 'before-exit'; exit 3")
    assert nonzero.ok is False
    assert nonzero.output["exit_code"] == 3
    assert "before-exit" in nonzero.output["stdout"]
    assert nonzero.error == "exit code 3"
    assert set(nonzero.output) == {"exit_code", "stdout", "stderr", "truncated"}


def test_host_shell_scope_guard_blocks_out_of_scope_targets(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_COCHISE_ALLOW_HOST_SHELL", "1")
    runner = RecordingRunner([CommandResult(0, "ok", ""), CommandResult(0, "ok", "")])
    registry = _host_registry(tmp_path, runner)

    blocked_url = registry.run_shell("curl http://10.0.0.5:8080/admin")
    assert blocked_url.ok is False
    assert "scope guard rejected command" in (blocked_url.error or "")

    blocked_ip = registry.run_shell("ping 10.0.0.5")
    assert blocked_ip.ok is False
    assert "scope guard rejected command" in (blocked_ip.error or "")
    assert runner.calls == []

    allowed = registry.run_shell("Write-Output 'no target here'")
    assert allowed.ok is True
    in_scope = registry.run_shell("curl http://192.168.56.101:8080/")
    assert in_scope.ok is True
    assert len(runner.calls) == 2
    argv = runner.calls[0].args
    assert argv[:4] == [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
    ]
    assert argv[4] == "Write-Output 'no target here'"
    assert runner.calls[0].cwd == str((tmp_path / "host-workspace").resolve())
    assert runner.calls[0].env is None


def test_host_shell_timeout_truncation_and_runner_error_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_COCHISE_ALLOW_HOST_SHELL", "1")
    runner = RecordingRunner(
        [
            CommandTimeout(1.0, "partial-out", "partial-err"),
            CommandResult(0, "x" * 5000, "y" * 5000),
            LabError("powershell missing"),
        ]
    )
    registry = _host_registry(tmp_path, runner)

    timed_out = registry.run_shell("Start-Sleep 10", timeout_s=1.0)
    assert timed_out.ok is False
    assert "timeout after 1s" in (timed_out.error or "")
    assert timed_out.output == {
        "exit_code": 124,
        "stdout": "partial-out",
        "stderr": "partial-err",
        "truncated": False,
    }

    truncated = registry.run_shell("big output")
    assert truncated.ok is True
    assert len(truncated.output["stdout"]) == 4000
    assert len(truncated.output["stderr"]) == 4000
    assert truncated.output["truncated"] is True

    failed = registry.run_shell("anything")
    assert failed.ok is False
    assert "powershell missing" in (failed.error or "")
    assert failed.output is None


# --------------------------------------------------------------------------- http_request (host)


def test_host_http_get_uses_configured_curl_without_docker(tmp_path, monkeypatch):
    curl = str(tmp_path / "tools" / "curl.exe")
    monkeypatch.setenv("MINI_COCHISE_HOST_CURL", curl)
    runner = RecordingRunner([CommandResult(0, _raw("hello-host"), "")])
    registry = _host_registry(tmp_path, runner)

    result = registry.http_request(
        "GET",
        f"{BASE}/hello",
        params={"q": "1"},
        headers={"X-Test": "yes"},
    )
    assert result.ok is True, result.error
    assert result.output["status_code"] == 200
    assert result.output["body"] == "hello-host"
    assert result.output["headers"]["content-type"] == "text/html; charset=utf-8"
    assert result.output["url"] == f"{BASE}/hello?q=1"
    assert result.output["truncated"] is False
    assert set(result.output) == {
        "status_code",
        "headers",
        "body",
        "truncated",
        "url",
    }

    assert len(runner.calls) == 1
    call = runner.calls[0]
    args = call.args
    assert args[0] == curl
    assert "docker" not in args
    assert "exec" not in args
    assert call.cwd is None
    assert _flag_value(args, "-X") == "GET"
    assert _flag_value(args, "--max-time") == "10"
    assert "-H" in args and "X-Test: yes" in args
    assert "-c" not in args and "-b" not in args
    assert args[-1] == f"{BASE}/hello?q=1"
    assert call.timeout_s == 15.0


def test_host_http_auto_form_cookie_jar_is_host_temp_and_reused_across_calls(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MINI_COCHISE_HOST_CURL", str(tmp_path / "curl.exe"))
    runner = RecordingRunner(
        [
            CommandResult(0, _raw(LOGIN_HTML), ""),
            CommandResult(0, _raw("welcome-host"), ""),
            CommandResult(0, _raw("second-call"), ""),
        ]
    )
    registry = _host_registry(tmp_path, runner)
    jar_dir = (
        Path(tempfile.gettempdir())
        / f"mini-cochise-http-{registry._http_cookie_run_id}"
    )
    expected_jar = jar_dir / "offline.cookies"
    try:
        login = registry.http_request(
            "POST",
            LOGIN_URL,
            body={"username": "admin", "password": "pw-value"},
            auto_form=True,
            cookie_jar="offline",
        )
        assert login.ok is True, login.error
        assert login.output["status_code"] == 200
        assert login.output["body"] == "welcome-host"
        assert login.output["auto_form"]["enabled"] is True
        assert login.output["auto_form"]["cookie_jar"] == "offline"
        assert login.output["auto_form"]["action"] == LOGIN_URL
        assert "Submit" in login.output["auto_form"]["auto_filled"]

        assert jar_dir.is_dir()
        assert len(runner.calls) == 2
        for call in runner.calls:
            args = call.args
            assert args[0] == str(tmp_path / "curl.exe")
            assert "docker" not in args
            assert _flag_value(args, "-c") == str(expected_jar)
            assert _flag_value(args, "-b") == str(expected_jar)
        assert _flag_value(runner.calls[0].args, "-X") == "GET"
        assert _flag_value(runner.calls[1].args, "-X") == "POST"
        post_args = runner.calls[1].args
        assert "--data-raw" in post_args
        assert "user_token=host-csrf-token-123" in _flag_value(
            post_args, "--data-raw"
        )

        follow_up = registry.http_request(
            "GET", f"{BASE}/next", cookie_jar="offline"
        )
        assert follow_up.ok is True, follow_up.error
        assert follow_up.output["body"] == "second-call"
        third_args = runner.calls[2].args
        assert _flag_value(third_args, "-c") == str(expected_jar)
        assert _flag_value(third_args, "-b") == str(expected_jar)
        assert str(expected_jar) == _flag_value(runner.calls[1].args, "-c")
    finally:
        shutil.rmtree(jar_dir, ignore_errors=True)


def test_host_http_no_form_compact_path_keeps_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_COCHISE_HOST_CURL", str(tmp_path / "curl.exe"))
    runner = RecordingRunner([CommandResult(0, _raw("raw-body"), "")])
    registry = _host_registry(tmp_path, runner)
    result = registry.http_request("post", f"{BASE}/submit", body="a=1")
    assert result.ok is True, result.error
    assert set(result.output) == {
        "status_code",
        "headers",
        "body",
        "truncated",
        "url",
    }
    assert result.output["body"] == "raw-body"
    assert "auto_form" not in result.output
    args = runner.calls[0].args
    assert _flag_value(args, "-X") == "POST"
    assert _flag_value(args, "--data-raw") == "a=1"
    assert "-c" not in args and "-b" not in args


def test_host_http_rejects_pivot_id(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_COCHISE_HOST_CURL", str(tmp_path / "curl.exe"))
    runner = RecordingRunner()
    registry = _host_registry(tmp_path, runner)
    result = registry.http_request(
        "GET", f"{BASE}/", pivot_id="pv-deadbeef"
    )
    assert result.ok is False
    assert "pivot_id is not supported in host execution mode" in (result.error or "")
    assert runner.calls == []


# --------------------------------------------------------------------------- read_file / pivots


def test_host_read_file_inside_host_workspace_and_rejects_escape(tmp_path):
    workspace = tmp_path / "host-workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("host-note-content", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("must-not-leak", encoding="utf-8")
    runner = RecordingRunner()
    registry = _host_registry(tmp_path, runner, workspace=workspace)

    relative = registry.read_file("notes.txt")
    assert relative.ok is True, relative.error
    assert relative.output["content"] == "host-note-content"
    assert relative.output["path"] == "notes.txt"

    prefixed = registry.read_file("/workspace/notes.txt")
    assert prefixed.ok is True, prefixed.error
    assert prefixed.output["content"] == "host-note-content"

    absolute = registry.read_file(str(workspace / "notes.txt"))
    assert absolute.ok is True, absolute.error
    assert absolute.output["content"] == "host-note-content"

    escaped = registry.read_file("../outside.txt")
    assert escaped.ok is False
    assert "escapes" in (escaped.error or "")

    absolute_escape = registry.read_file(str(tmp_path / "outside.txt"))
    assert absolute_escape.ok is False
    assert "inside the host workspace" in (absolute_escape.error or "")
    assert runner.calls == []


def test_host_mode_hides_pivots_even_when_manifest_allows_them(tmp_path):
    runner = RecordingRunner()
    custom_task = SimpleNamespace(category="custom-red-team")
    allowed = [
        "run_shell",
        "read_file",
        "http_request",
        "submit_proof",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]
    registry = _host_registry(
        tmp_path,
        runner,
        task=custom_task,
        allowed_tools=allowed,
    )

    assert registry._pivot_tool_available("pivot_open") is False
    assert registry._pivot_tool_available("pivot_close") is False
    assert registry._pivot_tool_available("pivot_status") is False
    available = registry.available_tools
    for name in ("pivot_open", "pivot_close", "pivot_status"):
        assert name not in available
    capability_names = {
        str(item.get("name") or "")
        for item in registry.external_capabilities()
        if isinstance(item, dict)
    }
    assert capability_names.isdisjoint(
        {"pivot_open", "pivot_close", "pivot_status"}
    )

    opened = registry.pivot_open("192.168.56.101", "tester")
    assert opened.ok is False
    assert "host execution mode" in (opened.error or "")
    assert registry.pivot_close("pv-1").ok is False
    assert "host execution mode" in (registry.pivot_close("pv-1").error or "")
    assert registry.pivot_status().ok is False
    via_call = registry.call("pivot_open", {"host": "192.168.56.101", "username": "u"})
    assert via_call.ok is False
    assert "host execution mode" in (via_call.error or "")
    assert registry.cleanup_pivots() == []
    assert runner.calls == []


# --------------------------------------------------------------------------- API health / legacy docker


def test_host_health_and_tools_metadata_avoid_docker(tmp_path, monkeypatch):
    monkeypatch.setenv("MINI_COCHISE_EXECUTION_MODE", "host")
    monkeypatch.setenv("MINI_COCHISE_HOST_WORKSPACE", str(tmp_path / "hostws"))
    monkeypatch.setattr(api, "_host_powershell_path", lambda: "powershell.exe")

    calls: list[list[str]] = []

    def fake_run(args, **kwargs):
        command = [str(part) for part in args]
        calls.append(command)
        assert command[0] != "docker", "host health must not invoke docker"
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(api.subprocess, "run", fake_run)
    try:
        assert api._attacker_health() == (True, "host PowerShell ready")
        assert calls and all(command[0] != "docker" for command in calls)

        manager = SessionManager(log_dir=tmp_path / "sessions", recon_default=False)
        tools = {item["name"]: item for item in api._tools(manager)}
        assert tools["run_shell"]["health"] == "degraded"
        assert "MINI_COCHISE_ALLOW_HOST_SHELL=1" in tools["run_shell"]["health_detail"]
        assert "PowerShell" in tools["run_shell"]["description"]
        assert tools["http_request"]["health"] == "ready"
        assert "宿主机" in tools["http_request"]["description"]
        assert "host curl ready" in tools["http_request"]["health_detail"]
        assert tools["read_file"]["health"] == "ready"

        monkeypatch.setenv("MINI_COCHISE_ALLOW_HOST_SHELL", "1")
        enabled = {item["name"]: item for item in api._tools(manager)}
        assert enabled["run_shell"]["health"] == "ready"
        assert "host shell enabled" in enabled["run_shell"]["health_detail"]

        service = GitHubToolService(tmp_path / "tools_cache")
        app = api.create_app(manager, tool_service=service)
        client = TestClient(app)
        with client:
            assert client.get("/api/health").json()["status"] == "ok"
            settings = client.get("/api/settings").json()
            assert settings["api_version"] == "0.6.4"
            assert mini_cochise.__version__ == "0.6.4"
            payload = client.get("/api/tools").json()
            builtin = {item["name"]: item for item in payload["tools"]}
            assert builtin["http_request"]["health"] == "ready"
            assert builtin["run_shell"]["health"] == "ready"
    finally:
        assert all(command[0] != "docker" for command in calls)


def test_docker_mode_default_keeps_docker_argv_and_jar_path(tmp_path):
    runner = RecordingRunner(
        [
            CommandResult(0, "shell-ok", ""),
            CommandResult(0, _raw("docker-http-body"), ""),
            CommandResult(0, _raw("docker-http-body-2"), ""),
        ]
    )
    registry = ToolRegistry(
        runner=runner,
        attacker_container="mini-attacker",
        workspace_dir=tmp_path / "workspace",
        scope=["192.168.56.101:8080"],
        logger=LabLog(tmp_path / "lab.jsonl"),
    )
    assert registry.execution_mode == "docker"

    shell = registry.run_shell("id")
    assert shell.ok is True
    assert runner.calls[0].args == [
        "docker",
        "exec",
        "mini-attacker",
        "sh",
        "-lc",
        "id",
    ]
    assert runner.calls[0].cwd is None

    response = registry.http_request("GET", f"{BASE}/legacy")
    assert response.ok is True, response.error
    args = runner.calls[1].args
    assert args[:4] == ["docker", "exec", "mini-attacker", "curl"]
    assert _flag_value(args, "-X") == "GET"
    assert args[-1] == f"{BASE}/legacy"
    assert "-c" not in args and "-b" not in args

    jar_args = registry.http_request(
        "GET", f"{BASE}/legacy", cookie_jar="dvwa"
    )
    assert jar_args.ok is True
    jar_cargs = runner.calls[2].args[:4]
    assert jar_cargs == ["docker", "exec", "mini-attacker", "curl"]
    expected = (
        f"/tmp/mc-http-{registry._http_cookie_run_id}-dvwa.cookies"
    )
    assert runner.calls[2].args[runner.calls[2].args.index("-c") + 1] == expected
    assert runner.calls[2].args[runner.calls[2].args.index("-b") + 1] == expected
