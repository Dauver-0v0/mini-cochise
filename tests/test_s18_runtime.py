"""0.6.2 per-session runtime, per-session workspace and read_file prefixes."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_cochise.controller import RunReport
from mini_cochise.lab import CommandResult
from mini_cochise.runtime import (
    SessionRuntime,
    SessionRuntimeError,
    allow_json,
    allowlist_entries,
    allowlist_for_task,
    session_workspace,
)
from mini_cochise.sessions import SessionManager
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools import ToolRegistry


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)
    monkeypatch.delenv("MINI_COCHISE_EGRESS_PROXY_IMAGE", raising=False)
    monkeypatch.delenv("MINI_COCHISE_MODE", raising=False)


class FakeRunner:
    def __init__(
        self,
        *,
        image: str = "mini-cochise-attacker:probe",
        networks: str = "mc_default bridge",
        fail_on=None,
    ):
        self.image = image
        self.networks = networks
        self.fail_on = fail_on
        self.calls: list[list[str]] = []

    def run(self, args, *, timeout_s=120, cwd=None):
        cmd = [str(part) for part in args]
        self.calls.append(cmd)
        if self.fail_on is not None and self.fail_on(cmd):
            return CommandResult(exit_code=1, stdout="", stderr="simulated docker failure")
        if cmd[:2] == ["docker", "inspect"]:
            joined = " ".join(cmd)
            if "Config.Image" in joined:
                return CommandResult(exit_code=0, stdout=self.image + "\n")
            if "NetworkSettings.Networks" in joined:
                return CommandResult(exit_code=0, stdout=self.networks + "\n")
            return CommandResult(exit_code=0, stdout="")
        return CommandResult(exit_code=0, stdout="container-id\n")


def _task(scope, target_scope=(), base_url="http://127.0.0.1:18080/"):
    return SimpleNamespace(
        scope=list(scope),
        target=SimpleNamespace(scope=list(target_scope), base_url=base_url),
    )


def _call_with(calls: list[list[str]], predicate) -> list[str]:
    matches = [cmd for cmd in calls if predicate(cmd)]
    assert matches, f"no matching docker call in {calls}"
    return matches[-1]


def _arg_value(cmd: list[str], flag: str) -> str | None:
    if flag not in cmd:
        return None
    index = cmd.index(flag)
    return cmd[index + 1] if index + 1 < len(cmd) else None


def _env_value(cmd: list[str], name: str) -> str | None:
    prefix = name + "="
    for index, value in enumerate(cmd):
        if value == "-e" and index + 1 < len(cmd) and cmd[index + 1].startswith(prefix):
            return cmd[index + 1][len(prefix) :]
    return None


# --------------------------------------------------------------------------- allowlist


def test_allowlist_entries_parses_urls_hostports_hosts_and_skips_cidr():
    entries = allowlist_entries(
        [
            "http://Example.com:8080/path?x=1",
            "http://example.com:8080/",  # duplicate after normalisation
            "host.test:443",
            "bare.host",
            "https://[::1]:8443/",
            "https://default-https.test/",
            "10.0.0.0/24",  # CIDR not expressible for the proxy
            "  ",
            "ftp://ignored.test:21/",
            "bad://x",
        ]
    )
    assert entries == [
        "example.com:8080",
        "host.test:443",
        "bare.host",
        "[::1]:8443",
        "default-https.test:443",
    ]
    assert json.loads(allow_json(entries)) == {"entries": entries}


def test_allowlist_for_task_uses_scope_and_target_fallback():
    task = _task(
        ["192.168.132.11:8080", "http://192.168.132.11:8080/"],
        target_scope=["intranet:8000"],
    )
    assert allowlist_for_task(task) == [
        "192.168.132.11:8080",
        "intranet:8000",
    ]
    fallback = SimpleNamespace(
        scope=[],
        target=SimpleNamespace(scope=[], base_url="http://127.0.0.1:18080/"),
    )
    assert allowlist_for_task(fallback) == ["127.0.0.1:18080"]
    assert allowlist_for_task(None) == []


# --------------------------------------------------------------------------- runtime commands


def test_runtime_start_builds_isolated_commands_and_stop_is_idempotent(tmp_path):
    runner = FakeRunner()
    workspace = tmp_path / "ws" / "sess-abc"
    runtime = SessionRuntime(
        runner=runner,
        attacker_workspace=tmp_path / "attacker",
        proxy_image="proxy:test",
    )
    task = _task(
        ["192.168.132.11:8080", "http://192.168.132.11:8080/", "intranet"],
    )
    handle = runtime.start(
        session_id="sess-abc",
        task=task,
        workspace_dir=workspace,
        image=None,
        proxy_image=None,
        egress_network=None,
    )

    assert handle.session_id == "sess-abc"
    assert handle.network == "mc-sess-sess-abc"
    assert handle.proxy_container == "mc-proxy-sess-abc"
    assert handle.container_name == "mc-attacker-sess-abc"
    assert handle.image == "mini-cochise-attacker:probe"
    assert handle.proxy_image == "proxy:test"
    assert handle.egress_network == "mc_default"
    assert handle.workspace_dir == workspace.resolve()
    assert workspace.is_dir()

    # 1. internal network
    net_create = _call_with(
        runner.calls, lambda c: c[:3] == ["docker", "network", "create"]
    )
    assert "--internal" in net_create
    assert "mc-sess-sess-abc" in net_create

    # 2. proxy container: internal network + alias egress-proxy + ALLOW_JSON
    proxy_run = _call_with(
        runner.calls,
        lambda c: c[:2] == ["docker", "run"] and "mc-proxy-sess-abc" in c,
    )
    assert _arg_value(proxy_run, "--network") == "mc-sess-sess-abc"
    assert _arg_value(proxy_run, "--network-alias") == "egress-proxy"
    allow_raw = _env_value(proxy_run, "ALLOW_JSON")
    assert allow_raw is not None
    assert json.loads(allow_raw) == {
        "entries": ["192.168.132.11:8080", "intranet"]
    }
    assert "proxy:test" in proxy_run

    # 3. proxy attached to the original attacker network (or bridge fallback)
    connect = _call_with(
        runner.calls, lambda c: c[:3] == ["docker", "network", "connect"]
    )
    assert connect == [
        "docker",
        "network",
        "connect",
        "mc_default",
        "mc-proxy-sess-abc",
    ]

    # 4. attacker container hardening + env + mount + entrypoint
    attacker_run = _call_with(
        runner.calls,
        lambda c: c[:2] == ["docker", "run"] and "mc-attacker-sess-abc" in c,
    )
    assert _arg_value(attacker_run, "--name") == "mc-attacker-sess-abc"
    assert _arg_value(attacker_run, "--network") == "mc-sess-sess-abc"
    assert "mc_default" not in attacker_run
    assert "--read-only" in attacker_run
    assert "--cap-drop" in attacker_run
    assert attacker_run[attacker_run.index("--cap-drop") + 1] == "ALL"
    assert attacker_run[attacker_run.index("--cap-add") + 1] == "NET_RAW"
    assert attacker_run[attacker_run.index("--security-opt") + 1] == "no-new-privileges"
    assert attacker_run[attacker_run.index("--memory") + 1] == "1g"
    assert attacker_run[attacker_run.index("--pids-limit") + 1] == "256"
    assert attacker_run[attacker_run.index("--cpus") + 1] == "1"
    tmpfs = [
        attacker_run[i + 1]
        for i, token in enumerate(attacker_run)
        if token == "--tmpfs"
    ]
    assert "/tmp:rw,size=256m" in tmpfs
    assert "/root:rw,size=64m" in tmpfs
    assert _arg_value(attacker_run, "-v") == f"{workspace.resolve()}:/workspace:rw"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert _env_value(attacker_run, key) == "http://egress-proxy:3128"
    assert _env_value(attacker_run, "NO_PROXY") == "localhost,127.0.0.1"
    assert _arg_value(attacker_run, "--entrypoint") == "sleep"
    assert attacker_run[-4:] == [
        "--entrypoint",
        "sleep",
        "mini-cochise-attacker:probe",
        "infinity",
    ]
    assert attacker_run[-2:] == ["mini-cochise-attacker:probe", "infinity"]

    # stop removes attacker, proxy then network; second stop is a no-op.
    before = len(runner.calls)
    assert runtime.stop("sess-abc") is True
    stop_calls = runner.calls[before:]
    assert ["docker", "rm", "-f", "mc-attacker-sess-abc"] in stop_calls
    assert ["docker", "rm", "-f", "mc-proxy-sess-abc"] in stop_calls
    assert ["docker", "network", "rm", "mc-sess-sess-abc"] in stop_calls
    after_first = len(runner.calls)
    assert runtime.stop("sess-abc") is False
    assert len(runner.calls) == after_first
    assert runtime.handle("sess-abc") is None


def test_runtime_env_proxy_image_explicit_args_and_bridge_fallback(tmp_path):
    runner = FakeRunner(image="ignored:img", networks="")
    runtime = SessionRuntime(runner=runner, attacker_workspace=tmp_path / "attacker")
    handle = runtime.start(
        "sess-env",
        _task(["example.test:443"]),
        workspace_dir=tmp_path / "ws",
        image="explicit-agent:1",
        proxy_image=None,
        egress_network=None,
    )
    proxy_run = _call_with(
        runner.calls,
        lambda c: c[:2] == ["docker", "run"] and "mc-proxy-sess-env" in c,
    )
    # Default proxy image (no env override).
    assert "mini-cochise-egress-proxy:local" in proxy_run
    # Network detection failed → bridge fallback.
    connect = _call_with(
        runner.calls, lambda c: c[:3] == ["docker", "network", "connect"]
    )
    assert connect[-2] == "bridge"
    assert handle.egress_network == "bridge"
    assert handle.image == "explicit-agent:1"
    runtime.stop("sess-env")

    # Environment override + explicit egress network + explicit proxy image.
    runner2 = FakeRunner()
    runtime2 = SessionRuntime(runner=runner2, attacker_workspace=tmp_path / "attacker")
    import os

    os.environ["MINI_COCHISE_EGRESS_PROXY_IMAGE"] = "env-proxy:9"
    try:
        handle2 = runtime2.start(
            "sess-explicit",
            _task(["example.test:443"]),
            workspace_dir=tmp_path / "ws2",
            image="agent:2",
            proxy_image=None,
            egress_network="custom-net",
        )
    finally:
        os.environ.pop("MINI_COCHISE_EGRESS_PROXY_IMAGE", None)
    assert handle2.proxy_image == "env-proxy:9"
    proxy_run2 = _call_with(
        runner2.calls,
        lambda c: c[:2] == ["docker", "run"] and "mc-proxy-sess-explicit" in c,
    )
    assert "env-proxy:9" in proxy_run2
    connect2 = _call_with(
        runner2.calls, lambda c: c[:3] == ["docker", "network", "connect"]
    )
    assert connect2[3] == "custom-net"
    # No docker inspect needed when image and egress network are explicit.
    assert not any(c[:2] == ["docker", "inspect"] for c in runner2.calls)
    runtime2.stop("sess-explicit")


def test_runtime_start_failure_cleans_up_partial_resources(tmp_path):
    def fail_on(cmd: list[str]) -> bool:
        return cmd[:2] == ["docker", "run"] and "mc-attacker-sess-fail" in cmd

    runner = FakeRunner(fail_on=fail_on)
    runtime = SessionRuntime(runner=runner, attacker_workspace=tmp_path / "attacker")
    with pytest.raises(SessionRuntimeError):
        runtime.start(
            "sess-fail",
            _task(["127.0.0.1:18080"]),
            workspace_dir=tmp_path / "ws",
        )
    assert runtime.handle("sess-fail") is None
    tail = runner.calls[-3:]
    assert ["docker", "rm", "-f", "mc-attacker-sess-fail"] in tail
    assert ["docker", "rm", "-f", "mc-proxy-sess-fail"] in tail
    assert ["docker", "network", "rm", "mc-sess-sess-fail"] in tail

    # Proxy start failure also aborts before the attacker container is created.
    runner2 = FakeRunner(
        fail_on=lambda cmd: cmd[:2] == ["docker", "run"] and "mc-proxy-sess-fail2" in cmd
    )
    runtime2 = SessionRuntime(runner=runner2, attacker_workspace=tmp_path / "attacker")
    with pytest.raises(SessionRuntimeError):
        runtime2.start(
            "sess-fail2",
            _task(["127.0.0.1:18080"]),
            workspace_dir=tmp_path / "ws2",
        )
    assert not any("mc-attacker-" in " ".join(c) for c in runner2.calls)
    assert ["docker", "rm", "-f", "mc-proxy-sess-fail2"] in runner2.calls[-2:]
    assert ["docker", "network", "rm", "mc-sess-sess-fail2"] in runner2.calls[-2:]


def test_session_workspace_rejects_traversal(tmp_path):
    assert session_workspace(tmp_path, "sess-ok") == tmp_path.resolve() / "sessions" / "sess-ok"
    with pytest.raises(ValueError):
        session_workspace(tmp_path, "../escape")


# --------------------------------------------------------------------------- manager integration


def _dummy_completion(**kwargs):
    return {
        "choices": [{"message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _fake_report(task_id: str, tmp_path: Path) -> RunReport:
    return RunReport(
        run_id="run-fake",
        task_id=task_id,
        success=True,
        stop_reason="agent_finished",
        total_tokens=3,
        log_file=str(tmp_path / "unused.jsonl"),
    )


def _wait_finalized(manager, session_id, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = manager.get(session_id)
        if state.status in {"completed", "failed", "stopped"} and state.finalized:
            return state
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} did not finish")


class FakeHandle:
    def __init__(self, session_id: str, workspace_dir: Path) -> None:
        self.session_id = session_id
        self.container_name = f"mc-attacker-{session_id}"
        self.workspace_dir = workspace_dir


class FakeRuntime:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.started: list[dict] = []
        self.stopped: list[str] = []

    def start(
        self,
        session_id,
        task,
        workspace_dir=None,
        image=None,
        proxy_image=None,
        egress_network=None,
    ):
        self.started.append(
            {
                "session_id": session_id,
                "task": task,
                "workspace_dir": Path(workspace_dir),
                "image": image,
                "proxy_image": proxy_image,
                "egress_network": egress_network,
            }
        )
        if self.fail:
            raise SessionRuntimeError("proxy unavailable")
        workspace = Path(workspace_dir)
        workspace.mkdir(parents=True, exist_ok=True)
        return FakeHandle(session_id, workspace)

    def stop(self, session_id):
        self.stopped.append(session_id)
        return True


def _manager(tmp_path, monkeypatch, **kwargs):
    monkeypatch.setattr("mini_cochise.sessions.ATTACKER_WORKSPACE", tmp_path / "attacker")
    service = GitHubToolService(tmp_path / "tools_cache")
    return SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
        completion_fn=_dummy_completion,
        recon_default=False,
        **kwargs,
    )


def test_run_live_starts_runtime_uses_isolated_container_and_stops_in_finally(
    tmp_path, monkeypatch
):
    captured: list[SimpleNamespace] = []

    def fake_run_task(task, config, client, tools, **kwargs):
        captured.append(SimpleNamespace(task=task, config=config, tools=tools, kwargs=kwargs))
        return _fake_report(task.id, tmp_path)

    monkeypatch.setattr("mini_cochise.sessions.run_task", fake_run_task)
    fake_runtime = FakeRuntime()
    manager = _manager(
        tmp_path,
        monkeypatch,
        runtime_enabled=True,
        runtime_factory=lambda: fake_runtime,
    )
    state = manager.create(task_id="P01", mode="live")
    final = _wait_finalized(manager, state.id)
    assert final.status == "completed", final.error
    assert len(fake_runtime.started) == 1
    started = fake_runtime.started[0]
    assert started["session_id"] == state.id
    assert started["workspace_dir"] == tmp_path / "attacker" / "sessions" / state.id
    assert state.id in fake_runtime.stopped
    # finally stops exactly once after the run.
    assert fake_runtime.stopped.count(state.id) == 1

    assert captured
    registry = captured[0].tools
    assert isinstance(registry, ToolRegistry)
    assert registry.attacker_container == f"mc-attacker-{state.id}"
    assert registry.workspace_dir == (tmp_path / "attacker" / "sessions" / state.id).resolve()
    assert registry.container_workspace == "/workspace"


def test_run_live_runtime_failure_marks_session_failed_and_stops_runtime(
    tmp_path, monkeypatch
):
    calls: list = []

    def fake_run_task(*args, **kwargs):
        calls.append(True)
        return _fake_report("P01", tmp_path)

    monkeypatch.setattr("mini_cochise.sessions.run_task", fake_run_task)
    fake_runtime = FakeRuntime(fail=True)
    manager = _manager(
        tmp_path,
        monkeypatch,
        runtime_enabled=True,
        runtime_factory=lambda: fake_runtime,
    )
    state = manager.create(task_id="P01", mode="live")
    final = _wait_finalized(manager, state.id)
    assert final.status == "failed"
    assert "proxy unavailable" in final.error
    assert calls == [], "runtime failure must not fall back to run_task"
    assert state.id in fake_runtime.stopped
    # Events still record a run_end so history/reload works.
    assert any(event.event == "run_end" for event in state.events)


def test_run_live_with_tools_factory_skips_runtime(tmp_path, monkeypatch):
    captured: list = []

    def fake_run_task(task, config, client, tools, **kwargs):
        captured.append(tools)
        return _fake_report(task.id, tmp_path)

    monkeypatch.setattr("mini_cochise.sessions.run_task", fake_run_task)
    fake_runtime = FakeRuntime()
    tools_obj = object()
    manager = _manager(
        tmp_path,
        monkeypatch,
        runtime_enabled=True,
        runtime_factory=lambda: fake_runtime,
        tools_factory=lambda task: tools_obj,
    )
    state = manager.create(task_id="P01", mode="live")
    final = _wait_finalized(manager, state.id)
    assert final.status == "completed"
    assert captured == [tools_obj]
    assert fake_runtime.started == []
    assert fake_runtime.stopped == []


def test_run_live_without_runtime_uses_per_session_workspace(tmp_path, monkeypatch):
    captured: list = []

    def fake_run_task(task, config, client, tools, **kwargs):
        captured.append(tools)
        return _fake_report(task.id, tmp_path)

    monkeypatch.setattr("mini_cochise.sessions.run_task", fake_run_task)
    manager = _manager(tmp_path, monkeypatch, runtime_enabled=False)
    state = manager.create(task_id="P01", mode="live")
    final = _wait_finalized(manager, state.id)
    assert final.status == "completed", final.error
    assert captured
    registry = captured[0]
    assert isinstance(registry, ToolRegistry)
    assert registry.attacker_container == "mini-attacker"
    expected_ws = (tmp_path / "attacker" / "sessions" / state.id).resolve()
    assert registry.workspace_dir == expected_ws
    assert registry.container_workspace == f"/workspace/sessions/{state.id}"
    assert expected_ws.is_dir()


def test_default_runtime_disabled_unless_env_enabled(tmp_path, monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_PER_SESSION_RUNTIME", raising=False)
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions", external_tool_service=service
    )
    assert manager.runtime_enabled is False
    monkeypatch.setenv("MINI_COCHISE_PER_SESSION_RUNTIME", "1")
    manager2 = SessionManager(
        log_dir=tmp_path / "sessions2", external_tool_service=service
    )
    assert manager2.runtime_enabled is True
    monkeypatch.setenv("MINI_COCHISE_PER_SESSION_RUNTIME", "0")
    manager3 = SessionManager(
        log_dir=tmp_path / "sessions3", external_tool_service=service
    )
    assert manager3.runtime_enabled is False


# --------------------------------------------------------------------------- registry paths


def test_read_file_supports_workspace_and_container_workspace_prefixes(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "sub").mkdir(parents=True)
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    (workspace / "sub" / "b.txt").write_text("world", encoding="utf-8")

    registry = ToolRegistry(
        runner=FakeRunner(),
        workspace_dir=workspace,
        container_workspace="/workspace/sessions/s1",
    )
    for path, content in (
        ("a.txt", "hello"),
        ("/workspace/a.txt", "hello"),
        ("/workspace/sessions/s1/a.txt", "hello"),
        ("/workspace/sessions/s1/sub/b.txt", "world"),
        ("sub/b.txt", "world"),
    ):
        result = registry.read_file(path)
        assert result.ok is True, (path, result.error)
        assert result.output["content"] == content

    for bad in ("/etc/passwd", "/workspace/sessions/s1/../../outside.txt", "../outside.txt"):
        assert registry.read_file(bad).ok is False

    # Old default container_workspace=None still accepts /workspace prefixes.
    legacy = ToolRegistry(runner=FakeRunner(), workspace_dir=workspace)
    assert legacy.read_file("/workspace/sub/b.txt").output["content"] == "world"
    assert legacy.read_file("sub/b.txt").ok is True
    assert legacy.read_file("/workspace/../a.txt").ok is False

    task = load_task("P01")
    reg = ToolRegistry.for_task(
        task,
        runner=FakeRunner(),
        attacker_container="mc-attacker-custom",
        workspace_dir=workspace,
        container_workspace="/workspace",
    )
    assert reg.attacker_container == "mc-attacker-custom"
    assert reg.workspace_root == "/workspace"
    assert reg.read_file("/workspace/a.txt").output["content"] == "hello"
