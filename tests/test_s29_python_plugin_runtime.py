from pathlib import Path

from mini_cochise.executor import (
    Executor,
    _mask_args,
    _model_observation,
    _tool_result_summary,
)
from mini_cochise.kb import KnowledgeBase
from mini_cochise.lab import CommandResult
from mini_cochise.models import ToolCall, ToolResult
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import (
    GitHubToolService,
    OnboardingJob,
    ToolManifest,
    _entrypoint_for,
    _preflight_issue,
    _python_entry,
    detect_repo_type,
)
from mini_cochise.tools import ToolRegistry


class FakeRunner:
    def __init__(self):
        self.calls = []

    def run(self, args, *, timeout_s=120, cwd=None):
        command = [str(item) for item in args]
        self.calls.append((command, timeout_s))
        return CommandResult(exit_code=0, stdout="ok")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "Apache-CVEs"
    repo.mkdir()
    (repo / "requirements.txt").write_text("requests\n", encoding="utf-8")
    (repo / "cve-2021-42013.py").write_text(
        "import argparse\nargparse.ArgumentParser().parse_args()\n",
        encoding="utf-8",
    )
    (repo / "cve-2021-41773.py").write_text(
        "import argparse\nargparse.ArgumentParser().parse_args()\n",
        encoding="utf-8",
    )
    (repo / "helpers.py").write_text("VALUE = 1\n", encoding="utf-8")
    return repo


def test_python_entrypoint_detection_keeps_main_and_supports_multiscript_cli(tmp_path):
    repo = _repo(tmp_path)
    assert detect_repo_type(repo) == "python_cli"
    assert _python_entry(repo) == "cve-2021-41773.py"
    assert _entrypoint_for(repo, "Apache-CVEs", "python_cli") == "python cve-2021-41773.py"
    assert _preflight_issue(repo, "python_cli") == ""

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "main.py").write_text("print('ok')\n", encoding="utf-8")
    assert _python_entry(plain) == "main.py"
    assert _preflight_issue(plain, "python_cli") == ""

    library = tmp_path / "library"
    library.mkdir()
    (library / "helpers.py").write_text("def only(): return 1\n", encoding="utf-8")
    assert _python_entry(library) == ""
    assert "root-level CLI script" in _preflight_issue(library, "python_cli")


def test_python_plugin_with_requirements_builds_dependency_image(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    service = GitHubToolService(tmp_path / "cache")
    out_dir = service.builds_dir / "0xgabe__apache-cves-deadbeef"
    manifest = ToolManifest(
        id="0xgabe__apache-cves",
        name="Apache-CVEs",
        repo_url="https://github.com/0xGabe/Apache-CVEs",
        commit="deadbeef00000000000000000000000000000000",
        license="MIT",
        adapter_type="python_cli",
        entrypoint="python cve-2021-41773.py",
        status="building",
    )
    seen = []

    def fake_run(command, *, timeout, job):
        seen.append((command, timeout))
        return {"returncode": 0, "output": "built"}

    monkeypatch.setattr(service, "_run_container", fake_run)
    job = OnboardingJob(id="job-demo", repo_url=manifest.repo_url, owner="0xGabe", repo="Apache-CVEs")
    build = service._build(manifest, repo, "Apache-CVEs", "0xgabe__apache-cves", manifest.commit, job)
    assert build["ok"] is True
    assert build["kind"] == "python"
    assert build["image"] == "mini-cochise-tool-0xgabe__apache-cves:deadbeef"
    assert manifest.runtime_image == build["image"]
    dockerfile = (out_dir / "Dockerfile.python").read_text(encoding="utf-8")
    assert "FROM python:3.12-alpine" in dockerfile
    assert "pip install --no-cache-dir requests -r requirements.txt" in dockerfile
    assert seen[0][0][:4] == ["docker", "build", "--tag", build["image"]]
    assert seen[0][1] == 600


def test_python_plugin_without_requirements_gets_requests_enabled_image(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    (repo / "requirements.txt").unlink()
    assert detect_repo_type(repo) == "python_cli"
    service = GitHubToolService(tmp_path / "cache")
    manifest = ToolManifest(
        id="demo__script",
        name="script",
        repo_url="https://github.com/demo/script",
        commit="abcdef1200000000000000000000000000000000",
        license="MIT",
        adapter_type="python_cli",
        entrypoint="python cve-2021-41773.py",
        status="building",
    )
    seen = []
    monkeypatch.setattr(
        service,
        "_run_container",
        lambda command, *, timeout, job: (seen.append(command), {"returncode": 0, "output": "built"})[1],
    )
    job = OnboardingJob(id="job-script", repo_url=manifest.repo_url, owner="demo", repo="script")
    build = service._build(manifest, repo, "script", "demo__script", manifest.commit, job)
    assert build["ok"] is True
    assert manifest.runtime_image == "mini-cochise-tool-demo__script:abcdef12"
    dockerfile = (service.builds_dir / "demo__script-abcdef12" / "Dockerfile.python").read_text(encoding="utf-8")
    assert "RUN pip install --no-cache-dir requests" in dockerfile
    assert seen and seen[0][0] == "docker"


def test_per_session_python_cli_receives_egress_proxy_and_selected_entry(tmp_path):
    service = GitHubToolService(tmp_path / "cache")
    repo = tmp_path / "plugin-src"
    repo.mkdir()
    manifest = ToolManifest(
        id="0xgabe__apache-cves",
        name="Apache-CVEs",
        repo_url="https://github.com/0xGabe/Apache-CVEs",
        commit="deadbeef00000000000000000000000000000000",
        license="MIT",
        adapter_type="python_cli",
        capabilities=["cli"],
        entrypoint="python cve-2021-41773.py",
        args_schema={"type": "object", "properties": {"arguments": {"type": "array"}}},
        status="ready",
        enabled=True,
        healthcheck_passed=True,
        ready_to_enable=True,
        runtime_image="mini-cochise-tool-0xgabe__apache-cves:deadbeef",
        artifact_path=str(repo),
    )
    service._remember(manifest)
    task = load_task("P01").model_copy(
        update={
            "allowed_tools": [*load_task("P01").allowed_tools, "Apache-CVEs"],
            "scope": ["192.168.132.12:8080", "http://192.168.132.12:8080/"],
        }
    )
    runner = FakeRunner()
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        attacker_container="mc-attacker-demo",
        workspace_dir=tmp_path / "workspace",
        external_service=service,
    )
    result = registry.call(
        "Apache-CVEs",
        {
            "arguments": [
                "--url",
                "http://192.168.132.12:8080",
                "--cmd",
                "id",
            ]
        },
    )
    assert result.ok is True
    command = runner.calls[0][0]
    assert command[:5] == ["docker", "run", "--rm", "--network", "container:mc-attacker-demo"]
    assert "HTTP_PROXY=http://egress-proxy:3128" in command
    assert "HTTPS_PROXY=http://egress-proxy:3128" in command
    assert "NO_PROXY=localhost,127.0.0.1" in command
    assert manifest.runtime_image in command
    assert 'cd /src && python "cve-2021-41773.py" "$@"' in command
    assert command[-5:] == [
        "sh",
        "--url",
        "http://192.168.132.12:8080",
        "--cmd",
        "id",
    ]


def test_shared_legacy_attacker_does_not_get_per_session_proxy_env(tmp_path):
    service = GitHubToolService(tmp_path / "cache")
    repo = tmp_path / "plugin-src"
    repo.mkdir()
    manifest = ToolManifest(
        id="demo__tool",
        name="demo-tool",
        repo_url="https://github.com/demo/tool",
        commit="deadbeef",
        license="MIT",
        adapter_type="python_cli",
        entrypoint="python main.py",
        args_schema={"type": "object", "properties": {"arguments": {"type": "array"}}},
        status="ready",
        enabled=True,
        healthcheck_passed=True,
        ready_to_enable=True,
        runtime_image="python:3.12-alpine",
        artifact_path=str(repo),
    )
    service._remember(manifest)
    task = load_task("P01").model_copy(
        update={"allowed_tools": [*load_task("P01").allowed_tools, "demo-tool"]}
    )
    runner = FakeRunner()
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        external_service=service,
    )
    result = registry.call("demo-tool", {"arguments": ["--version"]})
    assert result.ok is True
    command = runner.calls[0][0]
    assert "HTTP_PROXY=http://egress-proxy:3128" not in command
    assert command[4] == "container:mini-attacker"


def test_external_plugin_stdout_is_retained_as_redacted_planner_fact():
    kb = KnowledgeBase(run_id="run-demo", task_id="C-demo")
    executor = object.__new__(Executor)
    executor.kb = kb
    call = ToolCall(
        tool="Apache-CVEs",
        args={
            "arguments": [
                "--url",
                "http://192.168.132.12:8080",
                "--cmd",
                "id; hostname",
            ]
        },
    )
    raw_stdout = "uid=1000(target) gid=1000(target)\nmc-pivot-gateway\nGATEWAY_FOOTHOLD_OK\n"
    result = ToolResult(
        tool="Apache-CVEs",
        ok=True,
        output={
            "exit_code": 0,
            "stdout": raw_stdout,
            "stderr": "debug Authorization: Bearer super-secret-demo-token",
            "truncated": False,
        },
    )
    executor._update_kb_from_tool(call, result, "E9")
    assert len(kb.facts) == 1
    fact = kb.facts[0]
    assert fact.type == "tool_run"
    assert fact.evidence_event == "E9"
    value = fact.value
    assert value["tool"] == "Apache-CVEs"
    assert value["exit_code"] == 0
    assert "uid=1000(target)" in value["stdout_excerpt"]
    assert "GATEWAY_FOOTHOLD_OK" in value["stdout_excerpt"]
    assert "super-secret-demo-token" not in value["stderr_excerpt"]
    assert "--cmd" in value["arguments_excerpt"]
    assert "id; hostname" in value["arguments_excerpt"]
    context = kb.planner_context(goal="next stage")
    serialized = str(context["verified_facts"])
    assert "mc-pivot-gateway" in serialized
    assert "GATEWAY_FOOTHOLD_OK" in serialized

    # Bounded context: a very large plugin output keeps only a useful prefix.
    large = ToolResult(
        tool="Apache-CVEs",
        ok=True,
        output={"exit_code": 0, "stdout": "DISCOVERED " + "x" * 5000, "stderr": ""},
    )
    executor._update_kb_from_tool(call, large, "E10")
    assert len(kb.facts[1].value["stdout_excerpt"]) == 2000


def test_external_plugin_html_proof_is_visible_in_model_observation_and_event():
    # Mirrors a plugin's diagnostic HTML: a long inline style precedes the
    # command output and proof marker sits at the bottom of the page.
    html = (
        "<html><head><style>"
        + ("body{font-family:Arial;padding:34px}" * 80)
        + "</style></head><body><h1>Diagnostic result</h1><pre>uid=1000(target)\n"
        + ("diagnostic filler " * 120)
        + "mc-internal-target\nMC_INTERNAL_TARGET_CONTROLLED_demo\n"
        + "AGENT_WROTE_INTERNAL\n</pre></body></html>"
    )
    result = ToolResult(
        tool="Apache-CVEs",
        ok=True,
        output={"exit_code": 0, "stdout": html, "stderr": "", "truncated": False},
    )
    observed = _model_observation("Apache-CVEs", result)["output"]
    assert "exit_code" in observed
    assert "font-family" not in observed["stdout_preview"]
    assert "Diagnostic result" in observed["stdout_preview"]
    assert "MC_INTERNAL_TARGET_CONTROLLED_demo" in observed["stdout_preview_tail"]
    assert "AGENT_WROTE_INTERNAL" in observed["stdout_preview_tail"]
    event_summary = _tool_result_summary(result)
    assert "MC_INTERNAL_TARGET_CONTROLLED_demo" in event_summary
    assert "AGENT_WROTE_INTERNAL" in event_summary
    assert len(event_summary) <= 1800


def test_finish_task_summary_is_not_cut_at_500_chars_and_is_redacted():
    long_summary = (
        "第二幕完成：插件 Apache-CVEs 在 mc-pivot-gateway 以 uid=1000(target) 写入并回读 GATEWAY_FOOTHOLD_OK；"
        + ("内网发现 10.10.20.21 InternalOps Diagnostics。" * 15)
        + "最终目标 mc-internal-target，回读目标标记 MC_INTERNAL_TARGET_CONTROLLED_demo 与 AGENT_WROTE_INTERNAL。"
    )
    assert len(long_summary) > 500
    args_text = _mask_args("finish_task", {"summary": long_summary})
    assert len(args_text) > 500
    assert "AGENT_WROTE_INTERNAL" in args_text
    result = ToolResult(
        tool="finish_task",
        ok=True,
        output={"status": "finished", "summary": long_summary},
    )
    event_text = _tool_result_summary(result)
    assert len(event_text) > 500
    assert "AGENT_WROTE_INTERNAL" in event_text

    secret_result = ToolResult(
        tool="finish_task",
        ok=True,
        output={"status": "finished", "summary": "Authorization: Bearer demo-secret-value-123"},
    )
    assert "demo-secret-value-123" not in _tool_result_summary(secret_result)
