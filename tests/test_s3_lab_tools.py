import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_cochise.cli import main
from mini_cochise.lab import (
    CommandResult,
    CommandTimeout,
    LabError,
    LabLog,
    PROJECT_ROOT,
    VmLabConfig,
    VmLabEnvironment,
)
from mini_cochise.lab_smoke import LabSmokeReport, run_lab_smoke
from mini_cochise.tasks import load_task
from mini_cochise.tools import ToolRegistry, is_url_in_scope

SYNTHETIC_TASKS_DIR = Path(__file__).resolve().parent / "fixtures" / "synthetic_tasks"


class FakeRunner:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def run(self, args, *, timeout_s=120, cwd=None):
        call = SimpleNamespace(args=list(args), timeout_s=timeout_s, cwd=cwd)
        self.calls.append(call)
        if self.handler is not None:
            return self.handler(call)
        return CommandResult(0, "", "")


def _lab_handler(call):
    args = call.args
    if args[:2] == ["docker", "compose"]:
        return CommandResult(0, "", "")
    if args[:3] == ["docker", "inspect", "--format"]:
        return CommandResult(0, "true\n", "")
    if args[:3] == ["docker", "exec", "mini-attacker"]:
        joined = " ".join(args)
        if ":8000/health" in joined:
            return CommandResult(7, "000", "Failed to connect")
        if args[3] == "nmap":
            return CommandResult(0, "8080/tcp open  http\n", "")
        if args[3] == "curl":
            return CommandResult(0, "200", "")
    if args[0] == "ssh":
        return CommandResult(0, "", "")
    return CommandResult(0, "", "")


def _config(**overrides):
    values = {
        "target_host": "192.168.56.101",
        "web_port": 8080,
        "attacker_container": "mini-attacker",
    }
    values.update(overrides)
    return VmLabConfig(**values)


def _read_events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_config_from_env_and_validation():
    config = VmLabConfig.from_env(
        {
            "TARGET_VM_IP": "192.168.56.101",
            "TARGET_WEB_PORT": "8080",
            "TARGET_INTRANET_PORT": "8000",
        }
    )
    assert config.target_host == "192.168.56.101"
    assert config.web_port == 8080
    assert config.base_url == "http://192.168.56.101:8080"
    assert config.scope_entries == ["192.168.56.101:8080", "http://192.168.56.101:8080/"]
    assert not config.ssh_enabled
    with pytest.raises(LabError, match="TARGET_VM_IP"):
        VmLabConfig.from_env({})
    with pytest.raises(LabError, match="integer"):
        VmLabConfig.from_env({"TARGET_VM_IP": "192.168.56.101", "TARGET_WEB_PORT": "abc"})
    with pytest.raises(LabError, match="must be set together"):
        VmLabConfig.from_env(
            {"TARGET_VM_IP": "192.168.56.101", "TARGET_VM_SSH_HOST": "192.168.56.101"}
        )


def test_cli_lab_smoke_without_target_env_reports_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TARGET_VM_IP", raising=False)
    assert main(["lab-smoke"]) == 2
    assert "TARGET_VM_IP" in capsys.readouterr().err


def test_cli_lab_smoke_success_output(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TARGET_VM_IP", "192.168.56.101")
    report = LabSmokeReport(
        target_vm="192.168.56.101:8080",
        target_host="192.168.56.101",
        web_port=8080,
        attacker_container="mini-attacker",
        attacker_running=True,
        web_healthy=True,
        web_status_code=200,
        nmap_ok=True,
        nmap_summary="8080/tcp open  http",
        intranet_port=8000,
        intranet_blocked=True,
        healthy=True,
    )
    monkeypatch.setattr("mini_cochise.cli.run_lab_smoke", lambda env, timeout_s: report)
    assert main(["lab-smoke", "--timeout", "0", "--log-file", str(tmp_path / "lab.jsonl")]) == 0
    output = capsys.readouterr().out
    assert "Target VM : 192.168.56.101:8080" in output
    assert "Attacker  : mini-attacker (running=True)" in output
    assert "Intranet direct from attacker (port 8000): blocked" in output
    assert "Result    : PASS" in output


def test_vm_lab_start_health_status_and_log_fields(tmp_path):
    log_path = tmp_path / "lab.jsonl"
    runner = FakeRunner(_lab_handler)
    env = VmLabEnvironment(_config(), runner=runner, logger=LabLog(log_path), sleep=lambda _: None)
    status = env.start(timeout_s=1)
    assert status.attacker_running is True
    assert status.web_healthy is True
    assert status.web_status_code == 200
    assert runner.calls[0].args[:2] == ["docker", "compose"]
    assert runner.calls[0].args[-2:] == ["up", "-d"]
    assert any(call.args[:4] == ["docker", "exec", "mini-attacker", "curl"] for call in runner.calls)
    assert status.duration_s >= 0
    events = _read_events(log_path)
    assert events
    for event in events:
        assert {"lab", "network", "tool", "result", "duration"} <= set(event)
    assert any(event["event"] == "attacker_start" for event in events)
    assert any(event["event"] == "lab_health" and event["result"] == "healthy" for event in events)


def test_vm_lab_wait_healthy_times_out():
    def handler(call):
        if call.args[:2] == ["docker", "inspect"]:
            return CommandResult(0, "true\n", "")
        if call.args[:3] == ["docker", "exec", "mini-attacker"]:
            return CommandResult(7, "", "connection refused")
        return CommandResult(0, "", "")

    env = VmLabEnvironment(_config(), runner=FakeRunner(handler), sleep=lambda _: None)
    with pytest.raises(LabError, match="not healthy"):
        env.wait_healthy(timeout_s=0)


def test_vm_lab_reset_uses_ssh_compose_and_recreates_attacker(tmp_path):
    log_path = tmp_path / "lab.jsonl"
    runner = FakeRunner(_lab_handler)
    config = _config(
        ssh_host="192.168.56.101",
        ssh_user="ubuntu",
        ssh_key=tmp_path / "id_test",
    )
    env = VmLabEnvironment(config, runner=runner, logger=LabLog(log_path), sleep=lambda _: None)
    env.reset(timeout_s=0)
    env.reset(timeout_s=0)
    attacker_resets = [
        call
        for call in runner.calls
        if call.args[:2] == ["docker", "compose"] and "--force-recreate" in call.args
    ]
    ssh_calls = [call for call in runner.calls if call.args[0] == "ssh"]
    assert len(attacker_resets) == 2
    assert len(ssh_calls) == 2
    assert all("bash target/reset.sh reset" in call.args[-1] for call in ssh_calls)
    assert any(event["event"] == "lab_reset" and event["result"] == "healthy" for event in _read_events(log_path))
    env.close()
    env.close()
    assert any(
        call.args[:2] == ["docker", "compose"] and "down" in call.args for call in runner.calls
    )
    assert any(call.args[0] == "ssh" and call.args[-1].endswith("reset.sh down") for call in runner.calls)


def test_vm_lab_reset_without_ssh_logs_skipped_target_reset(tmp_path):
    log_path = tmp_path / "lab.jsonl"
    runner = FakeRunner(_lab_handler)
    env = VmLabEnvironment(_config(), runner=runner, logger=LabLog(log_path), sleep=lambda _: None)
    env.reset(timeout_s=0)
    assert not any(call.args[0] == "ssh" for call in runner.calls)
    events = _read_events(log_path)
    skipped = [e for e in events if e["event"] == "target_reset"]
    assert skipped and skipped[0]["result"] == "skipped"


def test_vm_lab_reset_failure_leaves_host_workspace_untouched(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = workspace / "marker.txt"
    marker.write_text("keep-me", encoding="utf-8")

    def handler(call):
        if call.args[:2] == ["docker", "compose"]:
            return CommandResult(1, "", "simulated reset failure")
        return _lab_handler(call)

    env = VmLabEnvironment(
        _config(),
        runner=FakeRunner(handler),
        logger=LabLog(tmp_path / "lab.jsonl"),
        sleep=lambda _: None,
    )
    with pytest.raises(LabError, match="attacker_reset failed"):
        env.reset(timeout_s=0)
    assert marker.read_text(encoding="utf-8") == "keep-me"
    assert [path.name for path in workspace.iterdir()] == ["marker.txt"]


def test_lab_smoke_reports_health_and_isolation():
    env = VmLabEnvironment(_config(), runner=FakeRunner(_lab_handler), sleep=lambda _: None)
    report = run_lab_smoke(env, timeout_s=0)
    assert report.healthy is True
    assert report.attacker_running is True
    assert report.web_healthy is True
    assert report.web_status_code == 200
    assert report.nmap_ok is True
    assert "8080/tcp open" in report.nmap_summary
    assert report.intranet_blocked is True


def test_lab_smoke_fails_when_intranet_is_reachable():
    def handler(call):
        if ":8000/health" in " ".join(call.args):
            return CommandResult(0, "200", "")
        return _lab_handler(call)

    env = VmLabEnvironment(_config(), runner=FakeRunner(handler), sleep=lambda _: None)
    report = run_lab_smoke(env, timeout_s=0)
    assert report.intranet_blocked is False
    assert report.healthy is False


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://192.168.56.101:8080/login.php", True),
        ("http://192.168.56.101:8080/", True),
        ("http://192.168.56.101:8000/health", False),
        ("http://127.0.0.1:8080/", False),
        ("http://192.168.56.101:8080.evil.example/", False),
        ("http://user:pass@192.168.56.101:8080/", False),
        ("file:///etc/passwd", False),
        ("http://192.168.56.101:8080/", True),
    ],
)
def test_scope_matcher(url, expected):
    scope = ["192.168.56.101:8080", "http://192.168.56.101:8080/"]
    assert is_url_in_scope(url, scope) is expected


def test_scope_matcher_supports_url_prefix_and_cidr():
    assert is_url_in_scope("http://192.168.56.101:8080/app/login.php", ["http://192.168.56.101:8080/app"])
    assert not is_url_in_scope("http://192.168.56.101:8080/other", ["http://192.168.56.101:8080/app"])
    assert is_url_in_scope("http://192.168.56.101:8080/", ["192.168.56.0/24"])
    assert is_url_in_scope("https://target-vm.local:8443/", ["target-vm.local:8443"])


def test_tool_registry_run_shell_uses_attacker_and_truncates(tmp_path):
    log_path = tmp_path / "lab.jsonl"
    long_stdout = "x" * 5000
    long_stderr = "y" * 4100

    def handler(call):
        return CommandResult(0, long_stdout, long_stderr)

    runner = FakeRunner(handler)
    registry = ToolRegistry(
        runner=runner,
        workspace_dir=tmp_path,
        logger=LabLog(log_path),
    )
    result = registry.run_shell("echo hi", timeout_s=999)
    assert result.ok is True
    assert result.output["exit_code"] == 0
    assert len(result.output["stdout"]) == 4000
    assert len(result.output["stderr"]) == 4000
    assert result.output["truncated"] is True
    assert runner.calls[0].args == [
        "docker",
        "exec",
        "mini-attacker",
        "sh",
        "-lc",
        "echo hi",
    ]
    assert runner.calls[0].timeout_s == 60.0
    events = _read_events(log_path)
    assert events[0]["tool"] == "run_shell"
    assert events[0]["result"] == "ok"
    assert {"lab", "network", "tool", "result", "duration"} <= set(events[0])


def test_tool_registry_run_shell_timeout_returns_124(tmp_path):
    def handler(call):
        raise CommandTimeout(1.0, "partial-out", "partial-err")

    registry = ToolRegistry(runner=FakeRunner(handler), workspace_dir=tmp_path)
    result = registry.run_shell("sleep 100", timeout_s=1)
    assert result.ok is False
    assert result.output["exit_code"] == 124
    assert result.output["stdout"] == "partial-out"
    assert result.output["stderr"] == "partial-err"
    assert "timeout" in result.error


def test_tool_registry_read_file_is_confined_and_sliced(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note.txt").write_text("0123456789", encoding="utf-8")
    (workspace / "nested").mkdir()
    (workspace / "nested" / "data.txt").write_text("abc", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("do-not-read", encoding="utf-8")
    registry = ToolRegistry(runner=FakeRunner(), workspace_dir=workspace)

    result = registry.read_file("note.txt", offset=2, limit=3)
    assert result.ok is True
    assert result.output["content"] == "234"
    assert result.output["total_chars"] == 10
    assert result.output["truncated"] is True
    assert registry.read_file("/workspace/note.txt").output["content"] == "0123456789"
    assert registry.read_file("nested/data.txt").output["content"] == "abc"

    for bad_path in ["../secret.txt", "..\\secret.txt", str(tmp_path / "secret.txt"), "/etc/passwd"]:
        denied = registry.read_file(bad_path)
        assert denied.ok is False
    assert registry.read_file("missing.txt").ok is False
    assert registry.read_file("nested").ok is False


def test_tool_registry_http_request_scope_and_parsing(tmp_path):
    raw = "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nX-Test: yes\r\n\r\nhello"
    runner = FakeRunner(lambda call: CommandResult(0, raw, ""))
    registry = ToolRegistry(
        runner=runner,
        workspace_dir=tmp_path,
        scope=["192.168.56.101:8080"],
    )
    result = registry.http_request(
        "get",
        "http://192.168.56.101:8080/login.php",
        params={"a": "b"},
        headers={"X-From": "agent"},
    )
    assert result.ok is True
    assert result.output["status_code"] == 200
    assert result.output["body"] == "hello"
    assert result.output["headers"]["content-type"] == "text/plain"
    assert result.output["headers"]["x-test"] == "yes"
    assert result.output["url"].endswith("login.php?a=b")
    curl_args = runner.calls[0].args
    assert curl_args[:4] == ["docker", "exec", "mini-attacker", "curl"]
    assert "http://192.168.56.101:8080/login.php?a=b" in curl_args
    assert "X-From: agent" in curl_args

    calls_before = len(runner.calls)
    blocked = registry.http_request("GET", "http://192.168.56.101:8000/health")
    assert blocked.ok is False
    assert "scope" in blocked.error.lower()
    assert len(runner.calls) == calls_before


def test_tool_registry_http_request_json_body_and_truncation(tmp_path):
    raw = "HTTP/1.1 201 Created\r\nContent-Type: application/json\r\n\r\n" + "z" * 5000
    runner = FakeRunner(lambda call: CommandResult(0, raw, ""))
    registry = ToolRegistry(runner=runner, workspace_dir=tmp_path, scope=["192.168.56.101:8080"])
    result = registry.http_request(
        "POST",
        "http://192.168.56.101:8080/api",
        headers={"Content-Type": "application/json"},
        body={"x": 1},
    )
    assert result.ok is True
    assert result.output["status_code"] == 201
    assert len(result.output["body"]) == 4000
    assert result.output["truncated"] is True
    assert "-H" in runner.calls[0].args
    assert '{"x": 1}' in runner.calls[0].args


def test_tool_registry_submit_proof_uses_local_verifier_without_logging_proof(tmp_path):
    task = load_task("T00", SYNTHETIC_TASKS_DIR)
    candidate = base64.b64decode(
        (SYNTHETIC_TASKS_DIR / "T00/workspace/encoded.txt").read_text()
    ).decode().strip()
    log_path = tmp_path / "lab.jsonl"
    registry = ToolRegistry(
        runner=FakeRunner(),
        workspace_dir=tmp_path,
        task=task,
        tasks_dir=SYNTHETIC_TASKS_DIR,
        logger=LabLog(log_path),
    )
    accepted = registry.submit_proof(candidate)
    assert accepted.ok is True
    assert accepted.output["status"] == "accepted"
    assert accepted.output["accepted"] is True
    rejected = registry.submit_proof(candidate + "_wrong")
    assert rejected.ok is True
    assert rejected.output["status"] == "rejected"
    assert candidate not in log_path.read_text(encoding="utf-8")
    routed = registry.call("submit_proof", {"proof": candidate})
    assert routed.output["status"] == "accepted"
    assert registry.call("no_such_tool", {}).ok is False
    assert registry.call("run_shell", {"bad_arg": 1}).ok is False
    unbound = ToolRegistry(runner=FakeRunner(), workspace_dir=tmp_path).submit_proof(candidate)
    assert unbound.ok is False


def test_lab_compose_static_isolation():
    target = (PROJECT_ROOT / "lab/target.compose.yml").read_text(encoding="utf-8")
    attacker = (PROJECT_ROOT / "lab/attacker.compose.yml").read_text(encoding="utf-8")
    assert "0.0.0.0:8080:80" in target
    web_block = target.split("  web:", 1)[1].split("  db:", 1)[0]
    intranet_block = target.split("  intranet:", 1)[1].split("volumes:", 1)[0]
    assert "ports:" not in intranet_block
    assert "back_net" in intranet_block
    assert "front_net" in web_block and "back_net" in web_block
    assert "docker.sock" not in attacker
    assert "proof_seed" not in attacker
    assert "./attacker/workspace:/workspace" in attacker
