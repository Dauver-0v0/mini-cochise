"""0.6.3: natural-language GitHub plugin discovery, approvals and agent meta tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import mini_cochise.tool_onboarding as tool_onboarding
from mini_cochise.api import (
    CreateSessionRequest,
    SessionManager,
    _custom_task_from_request,
    create_app,
)
from mini_cochise.planner import Planner
from mini_cochise.tasks import load_task
from mini_cochise.tool_onboarding import (
    GITHUB_SEARCH_URL,
    GitHubToolService,
    OnboardingJob,
    ToolManifest,
    _compatibility_hint,
    extract_plugin_keywords,
)
from mini_cochise.tools import TOOL_NAMES, ToolRegistry
from mini_cochise.tools.registry import PLUGIN_META_TOOL_NAMES


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        payload: Any = None,
        *,
        headers: dict[str, str] | None = None,
        text: str | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeHttpxClient:
    responses: list[Any] = []
    instances: list["_FakeHttpxClient"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.calls: list[dict[str, Any]] = []
        # Shared queue across Client instances so consecutive API calls consume
        # consecutive mocked upstream responses.
        self._responses = type(self).responses
        type(self).instances.append(self)

    def __enter__(self) -> "_FakeHttpxClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append({"url": url, "headers": headers or {}, "params": params or {}})
        if not self._responses:
            raise AssertionError(f"unexpected HTTP GET {url}")
        result = self._responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _mock_http(monkeypatch: pytest.MonkeyPatch, *responses: Any) -> type[_FakeHttpxClient]:
    _FakeHttpxClient.responses = list(responses)
    _FakeHttpxClient.instances = []
    monkeypatch.setattr(tool_onboarding.httpx, "Client", _FakeHttpxClient)
    return _FakeHttpxClient


def _repo_item(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": 1001,
        "name": "smb-enum-tool",
        "full_name": "acme/smb-enum-tool",
        "html_url": "https://github.com/acme/smb-enum-tool",
        "description": "SMB enumeration and lateral movement toolkit",
        "stargazers_count": 420,
        "forks_count": 37,
        "language": "Go",
        "license": {"spdx_id": "MIT", "name": "MIT License"},
        "default_branch": "main",
        "updated_at": "2026-12-20T08:00:00Z",
        "pushed_at": "2026-12-19T08:00:00Z",
        "topics": ["smb", "enumeration", "security"],
        "archived": False,
        "private": False,
        "visibility": "public",
    }
    payload.update(overrides)
    return payload


def _search_payload() -> dict[str, Any]:
    return {
        "total_count": 4,
        "items": [
            _repo_item(),
            _repo_item(
                id=1003,
                name="port-forwarder",
                full_name="demo/port-forwarder",
                html_url="https://github.com/demo/port-forwarder",
                description="Port forwarding toolkit for pentesters",
                stargazers_count=25,
                forks_count=3,
                language="Python",
                license=None,
                topics=["port-forwarding", "tunneling"],
                archived=True,
                default_branch="master",
                updated_at="2025-01-01T00:00:00Z",
                pushed_at="2024-12-01T00:00:00Z",
            ),
            _repo_item(
                id=1002,
                name="private-smb",
                full_name="acme/private-smb",
                html_url="https://github.com/acme/private-smb",
                private=True,
                visibility="private",
            ),
            _repo_item(
                id=1004,
                name="awesome-tunneling",
                full_name="links/awesome-tunneling",
                html_url="https://github.com/links/awesome-tunneling",
                description="A curated list of tunneling tools and services",
                topics=["awesome-list", "tunneling"],
            ),
        ],
    }


def _ready_manifest(**overrides: Any) -> ToolManifest:
    payload: dict[str, Any] = {
        "id": "acme__smb-enum-tool",
        "name": "smb-enum-tool",
        "repo_url": "https://github.com/acme/smb-enum-tool",
        "commit": "abc1234567890abc1234567890abc1234567890a",
        "license": "MIT",
        "adapter_type": "go_cli",
        "capabilities": ["cli"],
        "entrypoint": "smb-enum-tool",
        "args_schema": {"type": "object", "properties": {}},
        "healthcheck": "--help",
        "network": "none",
        "timeout_s": 30,
        "status": "ready",
        "enabled": True,
        "healthcheck_passed": True,
        "ready_to_enable": True,
        "runtime_image": "alpine:latest",
    }
    payload.update(overrides)
    return ToolManifest(**payload)


def _client(tmp_path: Path, service: GitHubToolService) -> TestClient:
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
    )
    return TestClient(create_app(manager, tool_service=service))


def test_discover_github_natural_language_fields_and_installed_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest())
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_PROXY", "http://127.0.0.1:7890")
    fake = _mock_http(monkeypatch, _FakeResponse(200, _search_payload()))
    query = "找能进行 SMB 枚举、横向移动和端口转发的插件"
    with _client(tmp_path, service) as client:
        response = client.post(
            "/api/tools/discover-github", json={"query": query, "limit": 5}
        )
    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data) == {
        "query",
        "search_query",
        "keywords",
        "total_count",
        "candidates",
    }
    assert data["query"] == query
    assert data["keywords"] == [
        "smb",
        "enumeration",
        "lateral movement",
        "port forwarding",
    ]
    assert data["search_query"] == (
        'smb OR enumeration OR "lateral movement" OR "port forwarding" is:public'
    )
    assert data["total_count"] == 4
    assert [item["id"] for item in data["candidates"]] == ["1001", "1003"]

    assert len(fake.instances) == 1
    http = fake.instances[0]
    assert http.kwargs["proxy"] == "http://127.0.0.1:7890"
    assert http.kwargs["timeout"] == 25.0
    assert http.kwargs["trust_env"] is False
    assert http.calls == [
        {
            "url": GITHUB_SEARCH_URL,
            "headers": {
                "Accept": "application/vnd.github+json",
                "User-Agent": "mini-cochise-tool-onboarding",
                "Authorization": "Bearer test-token",
            },
            "params": {"q": data["search_query"], "per_page": 5},
        }
    ]

    expected_fields = {
        "id",
        "name",
        "full_name",
        "repo_url",
        "description",
        "stars",
        "forks",
        "language",
        "license",
        "default_branch",
        "updated_at",
        "pushed_at",
        "topics",
        "archived",
        "adapter_hint",
        "compatibility",
        "compatibility_label",
        "match_reason",
        "already_installed",
        "existing_tool_id",
    }
    first, second = data["candidates"]
    assert set(first) == expected_fields
    assert first["name"] == "smb-enum-tool"
    assert first["full_name"] == "acme/smb-enum-tool"
    assert first["repo_url"] == "https://github.com/acme/smb-enum-tool"
    assert first["description"] == "SMB enumeration and lateral movement toolkit"
    assert first["stars"] == 420
    assert first["forks"] == 37
    assert first["language"] == "Go"
    assert first["license"] == "MIT"
    assert first["default_branch"] == "main"
    assert first["updated_at"] == "2026-12-20T08:00:00Z"
    assert first["pushed_at"] == "2026-12-19T08:00:00Z"
    assert first["topics"] == ["smb", "enumeration", "security"]
    assert first["archived"] is False
    assert first["compatibility"] == "likely"
    assert "go_cli" in first["adapter_hint"]
    assert "以接入预检为准" in first["adapter_hint"]
    assert "以接入预检为准" in first["compatibility_label"]
    for word in ("smb", "enumeration", "lateral movement"):
        assert word in first["match_reason"]
    assert first["already_installed"] is True
    assert first["existing_tool_id"] == "acme__smb-enum-tool"

    assert second["name"] == "port-forwarder"
    assert second["stars"] == 25
    assert second["forks"] == 3
    assert second["license"] == "NOASSERTION"
    assert second["topics"] == ["port-forwarding", "tunneling"]
    assert second["archived"] is True
    assert second["compatibility"] == "needs_adapter"
    assert "以接入预检为准" in second["compatibility_label"]
    assert "归档" in second["compatibility_label"]
    assert "port forwarding" in second["match_reason"]
    assert "topics" in second["match_reason"]
    assert second["already_installed"] is False
    assert second["existing_tool_id"] is None


def test_discover_github_reports_real_rate_limit_and_upstream_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = GitHubToolService(tmp_path / "tools_cache")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    fake = _mock_http(
        monkeypatch,
        _FakeResponse(
            403,
            {"message": "API rate limit exceeded for 203.0.113.9"},
            headers={"x-ratelimit-remaining": "0"},
        ),
        _FakeResponse(500, {"message": "upstream exploded"}),
        _FakeResponse(200, {"items": "not-a-list"}),
    )
    with _client(tmp_path, service) as client:
        limited = client.post(
            "/api/tools/discover-github", json={"query": "SMB 枚举"}
        )
        broken = client.post(
            "/api/tools/discover-github", json={"query": "SMB 枚举"}
        )
        malformed = client.post(
            "/api/tools/discover-github", json={"query": "SMB 枚举"}
        )
        empty = client.post(
            "/api/tools/discover-github", json={"query": "   "}
        )
        unmapped = client.post(
            "/api/tools/discover-github", json={"query": "好用的插件"}
        )
    assert limited.status_code == 429
    assert "GITHUB_TOKEN" in limited.json()["detail"]
    assert "限流" in limited.json()["detail"]
    assert broken.status_code == 502
    assert "HTTP 500" in broken.json()["detail"]
    assert malformed.status_code == 502
    assert "items" in malformed.json()["detail"]
    assert empty.status_code == 400
    assert unmapped.status_code == 400
    assert "英文检索词" in unmapped.json()["detail"]
    assert len(fake.instances) == 3  # validation failures never call GitHub
    assert len(fake.instances[0].calls) == 1


def test_install_request_pending_approve_reject_and_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = GitHubToolService(tmp_path / "tools_cache")
    started: list[str] = []

    def fake_start(repo_url: str) -> OnboardingJob:
        started.append(repo_url)
        return OnboardingJob(
            id="job-approved-1",
            repo_url=repo_url,
            owner="acme",
            repo="smb-enum-tool",
            status="queued",
        )

    monkeypatch.setattr(service, "start_onboarding", fake_start)
    with _client(tmp_path, service) as client:
        first_response = client.post(
            "/api/tools/install-requests",
            json={
                "repo_url": "https://github.com/acme/smb-enum-tool.git",
                "query": "SMB 枚举",
                "reason": "现有工具缺少 SMB 枚举能力",
                "source": "user",
                "session_id": "sess-user-1",
            },
        )
        assert first_response.status_code == 201, first_response.text
        first = first_response.json()
        assert set(first) == {
            "id",
            "repo_url",
            "full_name",
            "query",
            "reason",
            "source",
            "session_id",
            "status",
            "job_id",
            "created_at",
            "decided_at",
            "error",
        }
        assert first["repo_url"] == "https://github.com/acme/smb-enum-tool"
        assert first["full_name"] == "acme/smb-enum-tool"
        assert first["query"] == "SMB 枚举"
        assert first["reason"] == "现有工具缺少 SMB 枚举能力"
        assert first["source"] == "user"
        assert first["session_id"] == "sess-user-1"
        assert first["status"] == "pending"
        assert first["job_id"] is None
        assert first["decided_at"] is None
        assert first["error"] == ""
        assert started == []

        second = client.post(
            "/api/tools/install-requests",
            json={"repo_url": "https://github.com/other/second-tool"},
        ).json()
        third = client.post(
            "/api/tools/install-requests",
            json={"repo_url": "https://github.com/other/third-tool"},
        ).json()
        listed = client.get("/api/tools/install-requests").json()["requests"]
        assert [item["id"] for item in listed] == [
            third["id"],
            second["id"],
            first["id"],
        ]

        # Recreating the service reloads pending/decided requests from tools_cache.
        reloaded = GitHubToolService(service.cache_dir)
        assert [item.id for item in reloaded.list_install_requests()] == [
            third["id"],
            second["id"],
            first["id"],
        ]
        assert reloaded.list_install_requests()[0].status == "pending"

        approved_response = client.post(
            f"/api/tools/install-requests/{first['id']}/approve"
        )
        assert approved_response.status_code == 200, approved_response.text
        approved = approved_response.json()
        assert approved["status"] == "installing"
        assert approved["job_id"] == "job-approved-1"
        assert approved["decided_at"]
        assert approved["error"] == ""
        assert started == ["https://github.com/acme/smb-enum-tool"]
        # Re-approving an installing request is idempotent and starts no new job.
        again = client.post(
            f"/api/tools/install-requests/{first['id']}/approve"
        ).json()
        assert again["status"] == "installing"
        assert again["job_id"] == "job-approved-1"
        assert started == ["https://github.com/acme/smb-enum-tool"]

        rejected_response = client.post(
            f"/api/tools/install-requests/{second['id']}/reject",
            json={"reason": "不需要这个插件"},
        )
        assert rejected_response.status_code == 200
        rejected = rejected_response.json()
        assert rejected["status"] == "rejected"
        assert rejected["error"] == "不需要这个插件"
        assert rejected["decided_at"]
        assert rejected["job_id"] is None
        assert (
            client.post(
                f"/api/tools/install-requests/{second['id']}/reject"
            ).json()["status"]
            == "rejected"
        )
        no_body = client.post(
            f"/api/tools/install-requests/{third['id']}/reject"
        )
        assert no_body.status_code == 200
        assert no_body.json()["status"] == "rejected"
        assert no_body.json()["error"] == ""

        assert (
            client.post(
                f"/api/tools/install-requests/{second['id']}/approve"
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/api/tools/install-requests/{first['id']}/reject",
                json={"reason": "太晚了"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/tools/install-requests/req-missing/approve"
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/tools/install-requests/req-missing/reject"
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/tools/install-requests",
                json={"repo_url": "https://gitlab.com/acme/tool"},
            ).status_code
            == 400
        )
        assert started == ["https://github.com/acme/smb-enum-tool"]

    final_reload = GitHubToolService(service.cache_dir)
    by_id = {item.id: item for item in final_reload.list_install_requests()}
    assert by_id[first["id"]].status == "installing"
    assert by_id[first["id"]].job_id == "job-approved-1"
    assert by_id[second["id"]].status == "rejected"
    assert by_id[second["id"]].error == "不需要这个插件"
    assert by_id[third["id"]].status == "rejected"


def test_agent_meta_tools_search_then_pending_request_and_reject_forgery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = GitHubToolService(tmp_path / "tools_cache")
    fake = _mock_http(monkeypatch, _FakeResponse(200, _search_payload()))
    onboarding_calls: list[str] = []

    def should_not_start(repo_url: str) -> OnboardingJob:
        onboarding_calls.append(repo_url)
        raise AssertionError("request_plugin_install must not start onboarding")

    monkeypatch.setattr(service, "start_onboarding", should_not_start)
    task = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://127.0.0.1:18080/",
            instructions="Inspect the login service and use discovery if needed.",
            allowed_tools=["run_shell", "http_request"],
        ),
        service,
    )
    assert task.allowed_tools == [
        "run_shell",
        "http_request",
        "search_github_plugins",
        "request_plugin_install",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]
    registry = ToolRegistry.for_task(
        task,
        workspace_dir=tmp_path / "ws-meta",
        external_service=service,
        session_id="sess-meta-1",
    )
    assert set(PLUGIN_META_TOOL_NAMES) <= set(registry.available_tools)
    caps = {
        item["name"]: item
        for item in registry.external_capabilities()
        if isinstance(item, dict)
    }
    search_spec = caps["search_github_plugins"]
    request_spec = caps["request_plugin_install"]
    assert search_spec["description"]
    assert search_spec["args_schema"]["properties"]["query"]["type"] == "string"
    assert search_spec["args_schema"]["properties"]["limit"]["default"] == 5
    assert request_spec["description"]
    assert request_spec["args_schema"]["properties"]["repo_url"]["type"] == "string"
    assert "reason" in request_spec["args_schema"]["properties"]
    planner_messages = Planner(
        client=type("C", (), {"mock": True, "mock_handler": None})()
    ).build_messages(task, external_tools=list(caps.values()))
    assert "search_github_plugins" in planner_messages[1]["content"]
    assert "request_plugin_install" in planner_messages[1]["content"]

    search_result = registry.call(
        "search_github_plugins", {"query": "SMB 枚举和端口转发", "limit": 2}
    )
    assert search_result.ok is True, search_result.error
    output = search_result.output
    assert output["keywords"] == ["smb", "enumeration", "port forwarding"]
    assert output["search_query"] == (
        'smb OR enumeration OR "port forwarding" is:public'
    )
    assert len(output["candidates"]) == 2
    assert fake.instances[-1].calls[-1]["params"]["per_page"] == 2

    fabricated = registry.call(
        "request_plugin_install",
        {
            "repo_url": "https://github.com/attacker/made-up-plugin",
            "reason": "模型编造的候选",
        },
    )
    assert fabricated.ok is False
    assert "真实返回" in (fabricated.error or "")
    assert service.list_install_requests() == []
    assert onboarding_calls == []

    real_repo_url = output["candidates"][0]["repo_url"]
    created = registry.call(
        "request_plugin_install",
        {
            "repo_url": real_repo_url,
            "reason": "补足 SMB 枚举能力",
            "query": "SMB 枚举和端口转发",
        },
    )
    assert created.ok is True, created.error
    request = created.output
    assert request["status"] == "pending"
    assert request["source"] == "agent"
    assert request["session_id"] == "sess-meta-1"
    assert request["repo_url"] == real_repo_url
    assert request["reason"] == "补足 SMB 枚举能力"
    assert request["query"] == "SMB 枚举和端口转发"
    assert request["job_id"] is None
    assert onboarding_calls == []
    stored = service.list_install_requests()
    assert [item.id for item in stored] == [request["id"]]
    assert stored[0].status == "pending"

    # A candidate returned only to another session cannot be requested here.
    other = ToolRegistry.for_task(
        task,
        workspace_dir=tmp_path / "ws-other",
        external_service=service,
        session_id="sess-other",
    )
    cross_session = other.call(
        "request_plugin_install", {"repo_url": real_repo_url}
    )
    assert cross_session.ok is False
    assert "真实返回" in (cross_session.error or "")
    assert len(service.list_install_requests()) == 1
    assert onboarding_calls == []


def test_meta_tools_only_for_custom_task_allowlist_and_injection_keeps_validation(
    tmp_path: Path,
) -> None:
    service = GitHubToolService(tmp_path / "tools_cache")
    assert TOOL_NAMES == ("run_shell", "read_file", "http_request", "submit_proof")
    assert PLUGIN_META_TOOL_NAMES == (
        "search_github_plugins",
        "request_plugin_install",
    )

    formal = load_task("P01")
    formal_with_meta = formal.model_copy(
        update={"allowed_tools": [*formal.allowed_tools, *PLUGIN_META_TOOL_NAMES]}
    )
    formal_registry = ToolRegistry.for_task(
        formal_with_meta,
        workspace_dir=tmp_path / "ws-formal",
        external_service=service,
    )
    assert not (set(PLUGIN_META_TOOL_NAMES) & set(formal_registry.available_tools))
    assert not (
        {item.get("name") for item in formal_registry.external_capabilities()}
        & set(PLUGIN_META_TOOL_NAMES)
    )
    denied_formal = formal_registry.call("search_github_plugins", {"query": "smb"})
    assert denied_formal.ok is False
    assert not formal_registry.call(
        "request_plugin_install", {"repo_url": "https://github.com/acme/smb-enum-tool"}
    ).ok

    with pytest.raises(ValueError):
        _custom_task_from_request(
            CreateSessionRequest(
                mode="live",
                target_url="http://127.0.0.1:18080/",
                instructions="Only disabled real tools are requested.",
                allowed_tools=["run_shell"],
            ),
            service,
            disabled_builtin_tools=["run_shell"],
        )
    with pytest.raises(ValueError):
        _custom_task_from_request(
            CreateSessionRequest(
                mode="live",
                target_url="http://127.0.0.1:18080/",
                instructions="Meta tools alone are not a real selected tool.",
                allowed_tools=list(PLUGIN_META_TOOL_NAMES),
            ),
            service,
        )
    custom = _custom_task_from_request(
        CreateSessionRequest(
            mode="live",
            target_url="http://127.0.0.1:18080/",
            instructions="Custom task with a real builtin plus meta tools.",
            allowed_tools=["run_shell"],
        ),
        service,
    )
    assert custom.category == "custom-red-team"
    assert custom.allowed_tools == [
        "run_shell",
        "search_github_plugins",
        "request_plugin_install",
        "pivot_open",
        "pivot_close",
        "pivot_status",
    ]
    registry = ToolRegistry.for_task(
        custom,
        workspace_dir=tmp_path / "ws-custom",
        external_service=service,
    )
    assert set(PLUGIN_META_TOOL_NAMES) <= set(registry.available_tools)
    assert {
        item["name"]
        for item in registry.external_capabilities()
        if item.get("name") in PLUGIN_META_TOOL_NAMES
    } == set(PLUGIN_META_TOOL_NAMES)

    stripped = custom.model_copy(
        update={
            "allowed_tools": [
                name
                for name in custom.allowed_tools
                if name not in PLUGIN_META_TOOL_NAMES
            ]
        }
    )
    stripped_registry = ToolRegistry.for_task(
        stripped,
        workspace_dir=tmp_path / "ws-stripped",
        external_service=service,
    )
    assert not (set(PLUGIN_META_TOOL_NAMES) & set(stripped_registry.available_tools))
    assert not (
        {item.get("name") for item in stripped_registry.external_capabilities()}
        & set(PLUGIN_META_TOOL_NAMES)
    )
    strip_call = stripped_registry.call("search_github_plugins", {"query": "smb"})
    assert strip_call.ok is False
    assert "not allowed" in (strip_call.error or "")

    no_service = ToolRegistry.for_task(
        custom, workspace_dir=tmp_path / "ws-noservice"
    )
    assert not (set(PLUGIN_META_TOOL_NAMES) & set(no_service.available_tools))


def test_custom_executor_prompt_explains_meta_tool_approval_boundary() -> None:
    prompts = Path(__file__).resolve().parents[1] / "src" / "mini_cochise" / "prompts"
    custom_prompt = (prompts / "executor_custom.md").read_text(encoding="utf-8")
    formal_prompt = (prompts / "executor.md").read_text(encoding="utf-8")
    assert "search_github_plugins" in custom_prompt
    assert "request_plugin_install" in custom_prompt
    assert "真实返回" in custom_prompt
    assert "审批前不会" in custom_prompt
    assert "search_github_plugins" not in formal_prompt


def test_keyword_mapping_covers_contract_vocabulary() -> None:
    query = (
        "SMB enumeration, lateral movement, tunneling, port forwarding, "
        "fuzzing, web scan, privilege escalation, wordlist"
    )
    assert extract_plugin_keywords(query) == [
        "smb",
        "enumeration",
        "lateral movement",
        "tunneling",
        "port forwarding",
        "fuzzing",
        "web scan",
        "privilege escalation",
        "wordlist",
    ]


def test_python_adapter_hint_stays_tentative_and_curated_lists_are_filtered() -> None:
    hint, compatibility, label = _compatibility_hint(
        {"language": "Python", "archived": False}
    )
    assert compatibility == "unknown"
    assert "main.py" in hint
    assert "以接入预检为准" in label
