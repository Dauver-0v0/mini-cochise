import os
from pathlib import Path

from fastapi.testclient import TestClient

from mini_cochise.api import FRONTEND_DIST, SessionManager, create_app
from mini_cochise.llm_client import _sanitize_no_proxy
from mini_cochise.tool_onboarding import GitHubToolService


def _client(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manager = SessionManager(
        log_dir=tmp_path / "sessions", external_tool_service=service
    )
    return TestClient(create_app(manager, tool_service=service))


def test_fastapi_serves_frontend_and_spa_fallback(tmp_path):
    with _client(tmp_path) as client:
        index = client.get("/")
        assert index.status_code == 200
        assert "text/html" in index.headers["content-type"]
        assert "<div id=\"root\">" in index.text

        deep_link = client.get("/session/does-not-exist")
        assert deep_link.status_code == 200
        assert deep_link.text == index.text

        assets = sorted((FRONTEND_DIST / "assets").glob("*.js"))
        assert assets
        asset = client.get(f"/assets/{assets[0].name}")
        assert asset.status_code == 200
        assert "javascript" in asset.headers["content-type"]

        missing_api = client.get("/api/does-not-exist")
        assert missing_api.status_code == 404
        missing_file = client.get("/missing.js")
        assert missing_file.status_code == 404


def test_health_and_lab_reset_validation(tmp_path, monkeypatch):
    with _client(tmp_path) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        monkeypatch.delenv("TARGET_VM_IP", raising=False)
        missing_target = client.post("/api/lab/reset")
        assert missing_target.status_code == 400

        monkeypatch.setenv("TARGET_VM_IP", "192.0.2.10")
        for name in ("TARGET_VM_SSH_HOST", "TARGET_VM_SSH_USER", "TARGET_VM_SSH_KEY"):
            monkeypatch.delenv(name, raising=False)
        no_ssh = client.post("/api/lab/reset")
        assert no_ssh.status_code == 409
        assert "TARGET_VM_SSH_HOST" in no_ssh.json()["detail"]


def test_no_proxy_cleanup_drops_bracketed_ipv6(monkeypatch):
    monkeypatch.setenv(
        "NO_PROXY", "deepseek.com,localhost,127.0.0.1,::1,[::1],mxzzz.xyz"
    )
    _sanitize_no_proxy()
    value = os.environ["NO_PROXY"]
    assert "[::1]" not in value
    assert "deepseek.com" in value
    assert "127.0.0.1" in value
