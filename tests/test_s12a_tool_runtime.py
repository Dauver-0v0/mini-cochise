import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.controller import run_task
from mini_cochise.lab import CommandResult
from mini_cochise.llm_client import LLMClient, LLMConfig
from mini_cochise.models import PlannerTaskSpec
from mini_cochise.planner import Planner
from mini_cochise.run_config import RunConfig
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import (
    GitHubToolService,
    OnboardingJob,
    ToolManifest,
    _dockerfile_for_http,
    _dockerfile_for_node,
    detect_repo_type,
)
from mini_cochise.tools import ToolRegistry


class FakeRunner:
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def run(self, args, *, timeout_s=120, cwd=None):
        command = [str(item) for item in args]
        self.calls.append((command, timeout_s))
        if self.handler is not None:
            return self.handler(command, timeout_s)
        return CommandResult(exit_code=0, stdout="ok")


def _ready_manifest(**overrides):
    payload = dict(
        id="ffuf__ffuf",
        name="ffuf",
        repo_url="https://github.com/ffuf/ffuf",
        commit="8d65e0373e5f223530174e5694285af849770078",
        license="MIT",
        adapter_type="go_cli",
        capabilities=["cli", "web-fuzzing"],
        entrypoint="ffuf",
        args_schema={"type": "object", "properties": {}},
        healthcheck="--help",
        network="none",
        timeout_s=5,
        status="ready",
        enabled=True,
        healthcheck_passed=True,
        ready_to_enable=True,
        runtime_image="alpine:latest",
        artifact_path="tools_cache/builds/ffuf__ffuf-8d65e037",
    )
    payload.update(overrides)
    return ToolManifest(**payload)


def test_detect_http_api_node_and_proxy_readme(tmp_path):
    openapi_repo = tmp_path / "openapi"
    openapi_repo.mkdir()
    (openapi_repo / "openapi.yaml").write_text(
        "openapi: 3.0.0\npaths:\n  /health:\n    get: {}\n", encoding="utf-8"
    )
    assert detect_repo_type(openapi_repo) == "http_api"

    readme_repo = tmp_path / "readme"
    readme_repo.mkdir()
    (readme_repo / "README.md").write_text(
        "Start the API and call:\ncurl http://localhost:8000/health\n",
        encoding="utf-8",
    )
    assert detect_repo_type(readme_repo) == "http_api"

    proxy_only = tmp_path / "proxy"
    proxy_only.mkdir()
    (proxy_only / "README.md").write_text(
        "Proxy example: http://127.0.0.1:8080\n", encoding="utf-8"
    )
    assert detect_repo_type(proxy_only) == "unknown"

    node = tmp_path / "node"
    node.mkdir()
    (node / "package.json").write_text(
        json.dumps({"name": "demo", "bin": {"demo": "cli.js"}}), encoding="utf-8"
    )
    (node / "cli.js").write_text("console.log('ok')\n", encoding="utf-8")
    assert detect_repo_type(node) == "node_cli"
    dockerfile = _dockerfile_for_node(node)
    assert dockerfile is not None
    assert 'ENTRYPOINT ["node", "cli.js"]' in dockerfile

    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    (prebuilt / "docker-compose.yml").write_text(
        "services:\n  api:\n    image: example/api:1\n", encoding="utf-8"
    )
    assert detect_repo_type(prebuilt) == "prebuilt_image"


def test_python_fastapi_dockerfile_generation(tmp_path):
    repo = tmp_path / "fastapi"
    repo.mkdir()
    (repo / "main.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8"
    )
    dockerfile = _dockerfile_for_http(repo, 8000)
    assert dockerfile is not None
    assert "uvicorn" in dockerfile
    assert "main:app" in dockerfile
    assert "EXPOSE 8000" in dockerfile


def test_external_tool_is_visible_and_executes_with_scope(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest())
    task = load_task("P01")
    task = task.model_copy(update={"allowed_tools": [*task.allowed_tools, "ffuf"]})
    runner = FakeRunner()
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        external_service=service,
    )
    assert "ffuf" in registry.available_tools
    assert registry.external_capabilities()[0]["name"] == "ffuf"

    result = registry.call(
        "ffuf",
        {"arguments": ["-u", "http://192.168.132.11:8080/", "-w", "/workspace/words.txt"]},
    )
    assert result.ok is True
    command = runner.calls[0][0]
    assert command[:4] == ["docker", "run", "--rm", "--network"]
    assert command[4] == "container:mini-attacker"
    assert "/out/ffuf" in command
    assert "-u" in command

    rejected = registry.call(
        "ffuf",
        {"arguments": ["-u", "http://192.168.132.11:9999/out-of-scope"]},
    )
    assert rejected.ok is False
    assert "scope" in (rejected.error or "")
    assert len(runner.calls) == 1


def test_disabled_external_tool_is_not_callable(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manifest = _ready_manifest(status="metadata_only", enabled=False)
    service._remember(manifest)
    runner = FakeRunner()
    registry = ToolRegistry.for_task(
        load_task("P01"),
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        external_service=service,
    )
    assert "ffuf" not in registry.available_tools
    result = registry.call("ffuf", {"arguments": ["--help"]})
    assert result.ok is False
    assert "ready/enabled" in (result.error or "")
    assert runner.calls == []


def test_http_api_tool_invocation_uses_ephemeral_service(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manifest = _ready_manifest(
        id="demo__api",
        name="demo-api",
        adapter_type="http_api",
        entrypoint="GET /:8000",
        runtime_image="example/api:1",
        artifact_path="",
        http_port=8000,
        http_health_path="/health",
        capabilities=["http-api"],
    )
    service._remember(manifest)

    def handler(command, timeout_s):
        if command[:3] == ["docker", "run", "-d"]:
            return CommandResult(exit_code=0, stdout="container-id\n")
        if command[:2] == ["docker", "exec"]:
            return CommandResult(
                exit_code=0,
                stdout="HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\":true}",
            )
        if command[:2] == ["docker", "rm"]:
            return CommandResult(exit_code=0)
        return CommandResult(exit_code=1, stderr="unexpected")

    runner = FakeRunner(handler)
    task = load_task("P07")
    task = task.model_copy(update={"allowed_tools": [*task.allowed_tools, "demo-api"]})
    registry = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        external_service=service,
    )
    result = registry.call(
        "demo-api",
        {"method": "POST", "path": "/audit/token", "query": {"q": "1"}, "body": {"x": 1}},
    )
    assert result.ok is True
    assert result.output["status_code"] == 200
    assert result.output["body"] == '{"ok":true}'
    assert any(call[0][:2] == ["docker", "rm"] for call in runner.calls)
    exec_calls = [call for call in runner.calls if call[0][:2] == ["docker", "exec"]]
    assert any("--data-raw" in call[0] for call in exec_calls)
    assert any("audit/token?q=1" in call[0][-1] for call in exec_calls)


def test_external_tool_names_pass_planner_validation():
    task = load_task("P01")
    spec = PlannerTaskSpec(
        goal="use ffuf",
        hypothesis="the enabled tool can enumerate paths",
        allowed_tools=["ffuf", "submit_proof"],
        max_executor_steps=2,
        success_criteria="a path is observed",
    )
    with pytest.raises(ValueError, match="outside the task manifest"):
        Planner._validate_spec_tools(spec, task, {"ffuf"})
    task = task.model_copy(update={"allowed_tools": [*task.allowed_tools, "ffuf"]})
    Planner._validate_spec_tools(spec, task, {"ffuf"})
    messages = Planner(
        client=type("C", (), {"mock": True, "mock_handler": None})()
    ).build_messages(
        task,
        external_tools=[{"name": "ffuf", "capabilities": ["web-fuzzing"]}],
    )
    assert "external_tools" in messages[1]["content"]
    assert "ffuf" in messages[1]["content"]


def test_live_controller_plans_and_calls_enabled_external_tool(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest())
    task = load_task("P01")
    task = task.model_copy(update={"allowed_tools": [*task.allowed_tools, "ffuf"]})
    runner = FakeRunner()
    tools = ToolRegistry.for_task(
        task,
        runner=runner,
        workspace_dir=tmp_path / "workspace",
        external_service=service,
    )

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        if "Mini Cochise Planner" in system:
            text = json.dumps(
                {
                    "goal": "enumerate with ffuf",
                    "hypothesis": "ffuf is enabled for this task",
                    "allowed_tools": ["ffuf", "submit_proof"],
                    "max_executor_steps": 1,
                    "success_criteria": "ffuf runs",
                }
            )
        elif "Mini Cochise Executor" in system:
            text = json.dumps(
                {"tool": "ffuf", "args": {"arguments": ["-h"]}}
            )
        else:
            text = "{}"
        return {
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    client = LLMClient(
        LLMConfig(planner_model="fake", executor_model="fake", api_key="fake"),
        mock=False,
        completion_fn=completion,
    )
    log_path = tmp_path / "run.jsonl"
    report = run_task(
        task,
        RunConfig(
            max_planner_rounds=1,
            max_executor_steps=1,
            max_total_steps=1,
        ),
        client,
        tools,
        log_file=log_path,
        run_id="run-external",
    )
    assert report.tool_calls == 1
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert any(
        event.get("event") == "tool_call" and event.get("tool") == "ffuf"
        for event in events
    )
    assert runner.calls[0][0][-1] == "-h"


def test_failed_reonboarding_keeps_ready_tool(tmp_path, monkeypatch):
    service = GitHubToolService(tmp_path / "tools_cache")
    existing = _ready_manifest()
    service._remember(existing)
    job = OnboardingJob(
        id="job-failure1",
        repo_url="https://github.com/ffuf/ffuf",
        owner="ffuf",
        repo="ffuf",
    )
    service._jobs[job.id] = job
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    monkeypatch.setattr(
        service,
        "_fetch_metadata",
        lambda *args, **kwargs: {
            "branch": "master",
            "license": "MIT",
            "language": "Go",
            "commit": "newcommit123456",
        },
    )
    monkeypatch.setattr(
        service,
        "_clone",
        lambda *args, **kwargs: (repo_dir, "newcommit123456"),
    )
    monkeypatch.setattr(
        "mini_cochise.tool_onboarding.detect_repo_type",
        lambda _repo: "go_cli",
    )
    monkeypatch.setattr(
        service,
        "_build",
        lambda *args, **kwargs: {"ok": False, "error": "simulated build failure"},
    )
    service._run_job(job, "ffuf", "ffuf")

    kept = service._tools["ffuf__ffuf"]
    assert kept.status == "ready"
    assert kept.enabled is True
    assert job.status == "failed"
    assert "simulated build failure" in job.error
    assert len(service._tools) == 2


def test_enabling_new_version_disables_previous_version(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    old = _ready_manifest()
    service._remember(old)
    new = _ready_manifest(
        id="ffuf__ffuf@new",
        commit="newcommit1234567890",
        status="metadata_only",
        enabled=False,
    )
    service._remember(new)
    enabled = service.enable("ffuf__ffuf@new")
    assert enabled.status == "ready"
    assert enabled.enabled is True
    assert service._tools["ffuf__ffuf"].enabled is False
    assert [item["name"] for item in service.planner_capabilities()] == ["ffuf"]


def test_metadata_falls_back_to_cache_offline(tmp_path, monkeypatch):
    service = GitHubToolService(tmp_path / "tools_cache")
    service._write_metadata_cache(
        "ffuf",
        "ffuf",
        {
            "branch": "master",
            "license": "MIT",
            "language": "Go",
            "commit": "8d65e0373e5f",
        },
    )

    def fail_client(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr("mini_cochise.tool_onboarding.httpx.Client", fail_client)
    job = OnboardingJob(
        id="job-cache", repo_url="https://github.com/ffuf/ffuf", owner="ffuf", repo="ffuf"
    )
    metadata = service._fetch_metadata("ffuf", "ffuf", job)
    assert metadata["commit"] == "8d65e0373e5f"
    assert any("fallback=cache" in line for line in job.logs)


def test_retry_endpoint_creates_new_job(tmp_path, monkeypatch):
    service = GitHubToolService(tmp_path / "tools_cache")
    original = OnboardingJob(
        id="job-old",
        repo_url="https://github.com/ffuf/ffuf",
        owner="ffuf",
        repo="ffuf",
        status="failed",
    )
    service._jobs[original.id] = original
    replacement = OnboardingJob(
        id="job-new",
        repo_url=original.repo_url,
        owner="ffuf",
        repo="ffuf",
        status="queued",
    )

    def fake_retry(job_id):
        assert job_id == "job-old"
        service._jobs[replacement.id] = replacement
        return replacement

    monkeypatch.setattr(service, "retry_job", fake_retry)
    with TestClient(
        create_app(
            SessionManager(log_dir=tmp_path / "sessions", external_tool_service=service),
            tool_service=service,
        )
    ) as client:
        response = client.post("/api/tools/onboarding/job-old/retry")
    assert response.status_code == 202
    assert response.json()["job_id"] == "job-new"
