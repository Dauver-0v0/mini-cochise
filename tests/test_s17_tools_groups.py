"""0.6.1 /api/tools classification: groups, unsupported, agent_tools."""

import pytest
from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.tool_onboarding import GitHubToolService, ToolManifest


def _ready_manifest(**overrides):
    payload = dict(
        id="demo__tool",
        name="tool",
        repo_url="https://github.com/demo/tool",
        commit="abc1234567890abc1234567890abc1234567890a",
        license="MIT",
        adapter_type="go_cli",
        capabilities=["cli"],
        entrypoint="tool",
        args_schema={"type": "object", "properties": {}},
        healthcheck="--help",
        network="none",
        timeout_s=5,
        status="ready",
        enabled=True,
        healthcheck_passed=True,
        ready_to_enable=True,
        runtime_image="alpine:latest",
    )
    payload.update(overrides)
    return ToolManifest(**payload)


def _client(tmp_path, service=None):
    service = service or GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions",
        external_tool_service=service,
    )
    return manager, TestClient(create_app(manager, tool_service=service))


def test_tools_api_groups_unsupported_and_agent_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api._attacker_health", lambda: (True, "test attacker")
    )
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest())
    service._remember(
        _ready_manifest(
            id="broken__tool",
            name="broken-tool",
            repo_url="https://github.com/broken/tool",
            status="building",
            enabled=False,
            healthcheck_passed=False,
            ready_to_enable=False,
        )
    )
    manager, client = _client(tmp_path, service)
    with client:
        payload = client.get("/api/tools").json()
        # Legacy fields stay available.
        assert set(payload) >= {
            "tools",
            "external_tools",
            "planner_tools",
            "groups",
            "unsupported",
            "agent_tools",
        }
        assert payload["groups"]["builtin"] == payload["tools"]
        assert payload["groups"]["plugins"] == payload["external_tools"]
        assert all(item["kind"] == "builtin" for item in payload["tools"])
        assert all(item["kind"] == "plugin" for item in payload["external_tools"])
        assert {item["name"] for item in payload["tools"]} == {
            "run_shell",
            "read_file",
            "http_request",
            "submit_proof",
        }
        assert {item["id"] for item in payload["external_tools"]} == {
            "demo__tool",
            "broken__tool",
        }
        unsupported = {item["id"]: item for item in payload["unsupported"]}
        assert set(unsupported) == {"mcp", "skill"}
        for item in unsupported.values():
            assert set(item) == {"id", "label", "reason"}
            assert item["label"] and item["reason"]
        # No fake executable entries for MCP or skills anywhere.
        names = {item["name"] for item in payload["tools"]} | {
            item["id"] for item in payload["external_tools"]
        } | set(payload["agent_tools"]) | {
            str(item.get("name") or "") for item in payload["planner_tools"]
        }
        assert not any(
            name.lower().startswith(("mcp", "skill")) for name in names if name
        )
        # Real callable set: enabled builtins + ready/enabled plugins, deduped.
        assert payload["agent_tools"] == [
            "run_shell",
            "read_file",
            "http_request",
            "submit_proof",
            "tool",
        ]
        assert [item["name"] for item in payload["planner_tools"]] == ["tool"]

        # Toggling builtin/plugin removes them from agent_tools.
        assert (
            client.post(
                "/api/tools/run_shell/toggle", json={"enabled": False}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/tools/demo__tool/toggle", json={"enabled": False}
            ).status_code
            == 200
        )
        updated = client.get("/api/tools").json()
        assert "run_shell" not in updated["agent_tools"]
        assert "tool" not in updated["agent_tools"]
        assert updated["agent_tools"] == [
            "read_file",
            "http_request",
            "submit_proof",
        ]
        assert updated["planner_tools"] == []
        assert (
            next(item for item in updated["tools"] if item["name"] == "run_shell")[
                "enabled"
            ]
            is False
        )

        # Unsupported capabilities expose no executable toggle endpoint.
        for identifier in ("mcp", "skill"):
            assert (
                client.post(
                    f"/api/tools/{identifier}/toggle", json={"enabled": True}
                ).status_code
                == 404
            )


def test_agent_tools_deduplicates_same_plugin_name(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "mini_cochise.api._attacker_health", lambda: (True, "test attacker")
    )
    service = GitHubToolService(tmp_path / "tools_cache")
    service._remember(_ready_manifest(id="demo__tool@1"))
    service._remember(
        _ready_manifest(id="demo__tool@2", commit="b" * 40)
    )
    manager, client = _client(tmp_path, service)
    with client:
        payload = client.get("/api/tools").json()
        assert payload["agent_tools"].count("tool") == 1
        assert len(payload["groups"]["plugins"]) == 2
        assert all(item["kind"] == "plugin" for item in payload["groups"]["plugins"])
