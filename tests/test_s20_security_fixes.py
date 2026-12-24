"""Lead security hardening regressions for 0.6.3.

Covers dot-segment scope bypasses, host MCP environment isolation, probe
workspace opt-in, whitespace-preserving tool payloads, approval/KB argument
redaction, HTTP MCP response caps and the local-origin guard/security headers.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.executor import _mask_args
from mini_cochise.kb import KnowledgeBase
from mini_cochise.mcp_service import MCPManager
from mini_cochise.mcp_transport import (
    HTTP_MAX_RESPONSE_BYTES,
    McpTransportError,
    StreamableHttpTransport,
    _host_child_env,
)
from mini_cochise.models import ToolCall, ToolResult
from mini_cochise.tool_onboarding import GitHubToolService
from mini_cochise.tools.scope import is_url_in_scope, shell_scope_violation


# --------------------------------------------------------------------------- URL scope dot segments


@pytest.mark.parametrize(
    "url",
    [
        "http://target.local/app/../admin",
        "http://target.local/app/x/../../admin",
        "http://target.local/app/%2e%2e/admin",
        "http://target.local/app/%2E%2e/admin",
        "http://target.local/app/%252e%252e/admin",
        "http://target.local/app/%2fadmin",
        "http://target.local/app/%5cadmin",
        "http://target.local/app/./login",
    ],
)
def test_scope_rejects_dot_segments_and_encoded_separators(url):
    assert is_url_in_scope(url, ["http://target.local/app/"]) is False
    assert shell_scope_violation(f"curl {url}", ["http://target.local/app/"]) is not None


@pytest.mark.parametrize(
    "url",
    [
        "http://target.local/app",
        "http://target.local/app/",
        "http://target.local/app/login.php",
        "http://target.local/app/login.php?next=/admin",
        "http://target.local/app//login.php",
        "http://target.local/app/%6cogin.php",
    ],
)
def test_scope_keeps_legitimate_prefix_urls(url):
    assert is_url_in_scope(url, ["http://target.local/app/"]) is True


def test_scope_root_and_query_behavior_unchanged():
    assert is_url_in_scope("http://target.local/anything", ["http://target.local/"])
    assert is_url_in_scope("http://target.local/app?x=1", ["http://target.local/app"])
    assert not is_url_in_scope("http://target.local/app/../admin", ["http://target.local/app"])


# --------------------------------------------------------------------------- host MCP env / probe workspace


def test_host_mcp_env_does_not_inherit_backend_secrets(monkeypatch):
    monkeypatch.setenv("LITELLM_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_should_not_leak")
    monkeypatch.setenv("MINI_COCHISE_DATA_DIR", "C:/secrets")
    env = _host_child_env({"MCP_TOKEN": "configured-value"})
    assert env["MCP_TOKEN"] == "configured-value"
    assert "PATH" in env or "Path" in env
    for key in ("LITELLM_API_KEY", "GITHUB_TOKEN", "MINI_COCHISE_DATA_DIR"):
        assert key not in env
    assert "sk-should-not-leak" not in " ".join(env.values())


def test_probe_workspace_is_opt_in_and_absolute(tmp_path, monkeypatch):
    monkeypatch.delenv("MINI_COCHISE_MCP_PROBE_WORKSPACE", raising=False)
    assert MCPManager._resolve_probe_workspace() == ""
    workspace = tmp_path / "probe-ws"
    monkeypatch.setenv("MINI_COCHISE_MCP_PROBE_WORKSPACE", str(workspace))
    assert MCPManager._resolve_probe_workspace() == str(workspace.resolve())
    monkeypatch.setenv("MINI_COCHISE_MCP_PROBE_WORKSPACE", "   ")
    assert MCPManager._resolve_probe_workspace() == ""


# --------------------------------------------------------------------------- whitespace fidelity


def test_tool_call_and_result_preserve_argument_and_output_whitespace():
    call = ToolCall(tool="read_file", args={"path": "a.txt", "text": "  keep\n"})
    assert call.args["text"] == "  keep\n"
    result = ToolResult(tool="read_file", ok=True, output={"content": "\nfirst line\n"})
    assert result.output["content"] == "\nfirst line\n"


# --------------------------------------------------------------------------- approval / KB redaction


def test_mask_args_redacts_sensitive_values_and_boundary_secret():
    secret = "very-secret-mcp-token-12345"
    summary = _mask_args(
        "http_request",
        {
            "url": "http://target.local/login",
            "headers": {"Authorization": f"Bearer {secret}", "Cookie": "sid=abc"},
            "password": "hunter2",
            "custom_field": secret,
        },
        extra_secrets=(secret,),
    )
    assert "hunter2" not in summary
    assert secret not in summary
    assert "sid=abc" not in summary
    assert "Bearer " not in summary
    assert "http://target.local/login" in summary
    assert "<redacted>" in summary


def test_kb_attempt_args_are_redacted_before_persistence(tmp_path):
    kb = KnowledgeBase(run_id="r1", task_id="T00")
    attempt = kb.add_attempt(
        tool="http_request",
        args={
            "url": "http://target.local/",
            "password": "hunter2",
            "headers": {"Authorization": "Bearer abcdef123456"},
            "custom": "sk-1234567890abcdef",
        },
        result="ok",
        error=None,
        evidence_event="E1",
    )
    stored = tmp_path / "kb.json"
    stored.write_text(kb.model_dump_json(indent=2), encoding="utf-8")
    text = stored.read_text(encoding="utf-8")
    assert "hunter2" not in text
    assert "abcdef123456" not in text
    assert "sk-1234567890abcdef" not in text
    assert attempt.args["password"] == "<redacted>"


# --------------------------------------------------------------------------- HTTP MCP response cap


class _FakeStreamResponse:
    status_code = 200
    headers = {"content-type": "application/json"}

    def __init__(self) -> None:
        self._chunks = [b"x" * (1024 * 1024) for _ in range(9)]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_bytes(self):
        yield from self._chunks


class _FakeStreamClient:
    def stream(self, *args, **kwargs):
        return _FakeStreamResponse()


def test_http_mcp_response_is_bounded(monkeypatch):
    transport = StreamableHttpTransport(
        "http://127.0.0.1:9/mcp", timeout_s=10, allow_unscoped=True
    )
    transport._client = _FakeStreamClient()
    with pytest.raises(McpTransportError, match="exceeds"):
        transport._post(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            method="initialize",
        )
    assert HTTP_MAX_RESPONSE_BYTES == 8 * 1024 * 1024


# --------------------------------------------------------------------------- local-origin guard / headers


@pytest.fixture()
def client(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(log_dir=tmp_path / "sessions", external_tool_service=service)
    with TestClient(create_app(manager, tool_service=service)) as test_client:
        yield test_client


def test_security_headers_present(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("referrer-policy") == "same-origin"


def test_cross_origin_state_change_rejected_but_local_origin_allowed(client):
    blocked = client.post(
        "/api/mcp/import",
        headers={"Origin": "https://evil.example"},
        json={"mcpServers": {}},
    )
    assert blocked.status_code == 403
    assert "cross-origin" in blocked.text
    assert blocked.headers.get("x-frame-options") == "DENY"

    # Same-origin browser request reaches the route (validation error, not 403).
    allowed = client.post(
        "/api/mcp/import",
        headers={"Origin": "http://127.0.0.1:9167"},
        json={"mcpServers": {}},
    )
    assert allowed.status_code != 403

    # Non-browser API clients without Origin also reach the route.
    api_client = client.post("/api/mcp/import", json={"mcpServers": {}})
    assert api_client.status_code != 403
