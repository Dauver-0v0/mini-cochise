from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from mini_cochise.api import SessionManager, create_app
from mini_cochise.assets import (
    AssetExtractor,
    AssetObservation,
    AssetRegistry,
)
from mini_cochise.tool_onboarding import (
    GitHubToolService,
    ToolManifest,
    _github_headers,
    _github_proxy,
    detect_repo_type,
    parse_github_url,
)


def test_asset_extractor_parses_nmap_and_http_outputs_without_inventing_fields():
    nmap = """
PORT     STATE SERVICE VERSION
3306/tcp open  mysql   MariaDB 10
8080/tcp open  http    Apache httpd 2.4.68
9999/tcp closed unknown
"""
    observations = AssetExtractor.parse_nmap(
        nmap,
        host="192.168.132.11",
        evidence_id="logs/run.jsonl#E7",
        source="logs/run.jsonl",
    )
    assert [(item.ports, item.services, item.technologies) for item in observations] == [
        ([3306], ["tcp/mysql"], ["MariaDB 10"]),
        ([8080], ["tcp/http"], ["Apache httpd 2.4.68"]),
    ]
    assert all(item.evidence_ids == ["logs/run.jsonl#E7"] for item in observations)

    http = AssetExtractor.parse_http(
        url="http://192.168.132.11:8080/login.php",
        text='{"status_code": 200, "headers": {"server": "Apache/2.4.68", "x-powered-by": "PHP/8.5"}}',
        evidence_id="logs/run.jsonl#E9",
        source="logs/run.jsonl",
    )
    assert http is not None
    assert http.host == "192.168.132.11"
    assert http.ports == [8080]
    assert http.services == ["http"]
    assert http.technologies == ["Apache/2.4.68", "PHP/8.5"]
    assert http.endpoints == ["http://192.168.132.11:8080/login.php"]
    assert http.evidence_ids == ["logs/run.jsonl#E9"]


def test_asset_registry_keeps_observation_history_and_graph(tmp_path):
    registry = AssetRegistry(tmp_path / "assets.sqlite3")
    registry.upsert(
        AssetObservation(
            asset_id="asset-web-192.168.132.11-8080",
            host="192.168.132.11",
            ip="192.168.132.11",
            ports=[8080],
            services=["http"],
            technologies=["DVWA"],
            evidence_ids=["manifest:P01"],
            source="tasks/manifest.json",
            tags=["in-scope"],
        )
    )
    registry.upsert(
        AssetObservation(
            asset_id="asset-web-192.168.132.11-8080",
            host="192.168.132.11",
            ip="192.168.132.11",
            ports=[8080],
            services=["http"],
            technologies=["PHP/8.5"],
            evidence_ids=["logs/run.jsonl#E9"],
            source="logs/run.jsonl",
            tags=["observed"],
        )
    )
    registry.upsert(
        AssetObservation(
            asset_id="asset-intranet-8000",
            host="intranet",
            ports=[8000],
            services=["audit-api"],
            evidence_ids=["logs/run.jsonl#E12"],
            source="logs/run.jsonl",
        )
    )
    web = registry.get("asset-web-192.168.132.11-8080")
    assert web["technologies"] == ["DVWA", "PHP/8.5"]
    assert web["evidence_ids"] == ["manifest:P01", "logs/run.jsonl#E9"]
    assert web["observation_count"] == 2
    assert len(web["observations"]) == 2
    try:
        registry.add_relation(
            "asset-web-192.168.132.11-8080",
            "asset-intranet-8000",
            "pivots_to",
            evidence_ids=[],
            source="logs/run.jsonl",
        )
    except ValueError:
        pass
    else:
        raise AssertionError("relation without evidence was accepted")
    registry.add_relation(
        "asset-web-192.168.132.11-8080",
        "asset-intranet-8000",
        "pivots_to",
        evidence_ids=["logs/run.jsonl#E12"],
        source="logs/run.jsonl",
    )
    registry.add_relation(
        "asset-web-192.168.132.11-8080",
        "asset-intranet-8000",
        "pivots_to",
        evidence_ids=["logs/run.jsonl#E12"],
        source="logs/run.jsonl",
    )
    relations = registry.list_relations("asset-web-192.168.132.11-8080")
    assert len(relations) == 1
    assert relations[0]["evidence_ids"] == ["logs/run.jsonl#E12"]
    graph = registry.graph(
        "asset-web-192.168.132.11-8080",
        kb_facts=[
            {
                "id": "run:F1",
                "value": "http service detected",
                "type": "service",
                "evidence_event": "E9",
            }
        ],
    )
    node_ids = {node["id"] for node in graph["nodes"]}
    assert "evidence:logs/run.jsonl#E9" in node_ids
    assert "kb:run:F1" in node_ids
    assert "asset-intranet-8000" in node_ids
    pivot_edges = [
        edge for edge in graph["edges"] if edge["relation"] == "pivots_to"
    ]
    assert pivot_edges == [
        {
            "source": "asset-web-192.168.132.11-8080",
            "target": "asset-intranet-8000",
            "relation": "pivots_to",
            "evidence_ids": ["logs/run.jsonl#E12"],
            "sources": ["logs/run.jsonl"],
        }
    ]
    reverse_graph = registry.graph("asset-intranet-8000")
    reverse_nodes = {node["id"] for node in reverse_graph["nodes"]}
    assert "asset-web-192.168.132.11-8080" in reverse_nodes
    assert any(
        edge["relation"] == "pivots_to"
        and edge["source"] == "asset-web-192.168.132.11-8080"
        and edge["target"] == "asset-intranet-8000"
        for edge in reverse_graph["edges"]
    )


def _fake_task(
    task_id="P01",
    *,
    host="192.168.132.11",
    web_port=8080,
    category="recon",
    scope=None,
    entry="http://192.168.132.11:8080/",
):
    scope = scope or [f"{host}:{web_port}", f"http://{host}:{web_port}/"]
    target = SimpleNamespace(
        host=host,
        web_port=web_port,
        scheme="http",
        base_url=f"http://{host}:{web_port}",
        scope=scope,
        reset=None,
    )
    return SimpleNamespace(
        id=task_id,
        category=category,
        target=target,
        scope=scope,
        entry=entry,
        materials=[],
        credentials=[],
        objective=None,
        reset=None,
    )


def test_derive_relations_only_uses_explicit_manifest_and_compose_evidence(
    tmp_path, monkeypatch
):
    import mini_cochise.assets as assets_module

    monkeypatch.setattr(assets_module, "PROJECT_ROOT", tmp_path)
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "target.compose.yml").write_text(
        """
services:
  web:
    image: ghcr.io/digininja/dvwa:latest
    depends_on:
      - db
  db:
    image: mariadb:10
  intranet:
    image: mini-cochise-audit-api:local
""".strip()
        + "\n",
        encoding="utf-8",
    )
    web_scope = [
        "192.168.132.11:8080",
        "http://192.168.132.11:8080/",
        "http://intranet:8000/",
    ]
    tasks = [
        _fake_task("P07", category="intranet_discovery", scope=web_scope),
        _fake_task("P08", category="intranet_pivot", scope=web_scope),
        _fake_task("P01", category="recon"),
    ]
    extractor = AssetExtractor(tmp_path / "tasks")
    relations = extractor.derive_relations(tasks)
    pivots = [item for item in relations if item["relation"] == "pivots_to"]
    assert len(pivots) == 2
    assert {tuple(item["evidence_ids"]) for item in pivots} == {
        ("tasks/manifest.json#P07",),
        ("tasks/manifest.json#P08",),
    }
    assert all(
        item["source_id"] == "asset-web-192.168.132.11-8080"
        and item["target_id"] == "asset-intranet-8000"
        for item in pivots
    )
    depends = [item for item in relations if item["relation"] == "depends_on"]
    assert depends == [
        {
            "source_id": "asset-web-192.168.132.11-8080",
            "target_id": "asset-db-3306",
            "relation": "depends_on",
            "evidence_ids": ["lab/target.compose.yml#services.web.depends_on"],
            "source": "lab/target.compose.yml",
        }
    ]
    assert {item["relation"] for item in relations} == {"pivots_to", "depends_on"}


def test_sync_verifier_accepted_creates_finding_and_rejected_does_not(
    tmp_path, monkeypatch
):
    import mini_cochise.assets as assets_module

    monkeypatch.setattr(assets_module, "PROJECT_ROOT", tmp_path)
    (tmp_path / "lab").mkdir()
    log = tmp_path / "run.jsonl"
    log.write_text(
        "\n".join(
            [
                '{"id":"E1","event":"verifier","task_id":"P01","result_summary":"rejected: sha256 mismatch"}',
                '{"id":"E2","event":"verifier","task_id":"P01","result_summary":"accepted: token hash match"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    tasks = [_fake_task("P01")]
    registry = AssetRegistry(tmp_path / "assets.sqlite3")
    extractor = AssetExtractor(tmp_path / "tasks")
    extractor.sync(
        registry, tasks=tasks, log_files=[log], include_compose=False
    )
    web = registry.get("asset-web-192.168.132.11-8080")
    assert web["findings"] == ["P01: accepted"]
    assert "run.jsonl#E1" not in web["evidence_ids"]
    assert "run.jsonl#E2" in web["evidence_ids"]
    graph = registry.graph(web["asset_id"])
    node_ids = {node["id"] for node in graph["nodes"]}
    assert "finding:P01: accepted" in node_ids


def test_parse_http_raw_curl_headers_are_case_insensitive_and_deduplicated():
    raw = (
        "HTTP/1.1 200 OK\r\n"
        "server: nginx/1.24.0\r\n"
        "X-Powered-By: PHP/8.2\r\n"
        "Content-Type: text/html\r\n"
    )
    observation = AssetExtractor.parse_http(
        url="http://192.168.132.11:8080/login.php",
        text=raw,
        evidence_id="logs/run.jsonl#E9",
        source="logs/run.jsonl",
    )
    assert observation is not None
    assert observation.technologies == ["nginx/1.24.0", "PHP/8.2"]

    mixed = (
        '{"headers": {"Server": "Apache/2.4.68", "X-Powered-By": "PHP/8.5"}}\n'
        "Server: Apache/2.4.68\n"
        "x-powered-by: PHP/8.5\n"
        "X-Powered-By: PHP/8.5\n"
    )
    merged = AssetExtractor.parse_http(
        url="http://192.168.132.11:8080/",
        text=mixed,
        evidence_id="logs/run.jsonl#E10",
        source="logs/run.jsonl",
    )
    assert merged is not None
    assert merged.technologies == ["Apache/2.4.68", "PHP/8.5"]


def test_log_other_tool_outputs_only_extract_in_scope_urls(tmp_path, monkeypatch):
    import mini_cochise.assets as assets_module

    monkeypatch.setattr(assets_module, "PROJECT_ROOT", tmp_path)
    log = tmp_path / "run.jsonl"
    log.write_text(
        "\n".join(
            [
                '{"id":"E1","event":"tool_call","task_id":"P01","tool":"search_docs","args_summary":"query dvwa"}',
                '{"id":"E2","event":"tool_result","task_id":"P01","tool":"search_docs","result_summary":"docs https://docs.example.com/guide and http://192.168.132.11:8080/admin/ and http://intranet:8000/health)."}',
                '{"id":"E3","event":"tool_call","task_id":"P01","tool":"http_request","args_summary":"GET http://192.168.132.11:8080/login.php"}',
                '{"id":"E4","event":"tool_result","task_id":"P01","tool":"http_request","result_summary":"HTTP/1.1 200 OK\\nServer: nginx\\nsee http://intranet:8000/other"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    allowed = {("192.168.132.11", 8080), ("intranet", 8000)}
    extractor = AssetExtractor(tmp_path / "tasks")
    observations = extractor.from_log_files(
        [log], allowed_host_ports=allowed, task_asset_ids={"P01": "asset-web-192.168.132.11-8080"}
    )
    scanned = [item for item in observations if item.evidence_ids == ["run.jsonl#E2"]]
    assert {(item.host, item.ports[0]) for item in scanned} == {
        ("192.168.132.11", 8080),
        ("intranet", 8000),
    }
    assert {item.host for item in observations} == {"192.168.132.11", "intranet"}
    assert all(
        item.host != "docs.example.com" for item in observations
    )
    preferred = [item for item in observations if item.evidence_ids == ["run.jsonl#E4"]]
    assert len(preferred) == 1
    assert preferred[0].host == "192.168.132.11"
    assert preferred[0].endpoints == ["http://192.168.132.11:8080/login.php"]
    assert preferred[0].technologies == ["nginx"]


def test_asset_api_detail_and_graph(tmp_path, monkeypatch):
    monkeypatch.setattr("mini_cochise.api.ASSET_REGISTRY_PATH", tmp_path / "assets.sqlite3")
    service = GitHubToolService(tmp_path / "tools_cache")
    with TestClient(
        create_app(SessionManager(log_dir=tmp_path / "sessions"), tool_service=service)
    ) as client:
        assets = client.get("/api/assets").json()["assets"]
        web = next(a for a in assets if a["asset_id"] == "asset-web-192.168.132.11-8080")
        assert "192.168.132.11:8080" in web["scope"]
        assert web["observation_count"] >= 1
        detail = client.get(f"/api/assets/{web['asset_id']}")
        assert detail.status_code == 200
        assert detail.json()["observations"]
        graph = client.get(f"/api/assets/{web['asset_id']}/graph")
        assert graph.status_code == 200
        assert graph.json()["nodes"]
        assert graph.json()["edges"]
        assert client.get("/api/assets/missing").status_code == 404


def test_github_url_validation_and_repo_type_detection(tmp_path):
    assert parse_github_url("https://github.com/ffuf/ffuf") == (
        "https://github.com/ffuf/ffuf",
        "ffuf",
        "ffuf",
    )
    for invalid in (
        "not-a-url",
        "https://gitlab.com/a/b",
        "https://github.com/a",
        "https://github.com/a/b/issues",
    ):
        try:
            parse_github_url(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted invalid GitHub URL: {invalid}")

    docker = tmp_path / "docker"
    docker.mkdir()
    (docker / "Dockerfile").write_text("FROM alpine\n", encoding="utf-8")
    assert detect_repo_type(docker) == "dockerfile"
    go = tmp_path / "go"
    go.mkdir()
    (go / "go.mod").write_text("module example\n", encoding="utf-8")
    assert detect_repo_type(go) == "go_cli"
    unknown = tmp_path / "unknown"
    unknown.mkdir()
    assert detect_repo_type(unknown) == "unknown"


def test_external_tool_enable_and_planner_visibility(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    manifest = ToolManifest(
        id="demo-tool",
        name="demo",
        repo_url="https://github.com/example/demo",
        commit="abc123456789",
        license="MIT",
        adapter_type="go_cli",
        capabilities=["cli", "http"],
        entrypoint="demo",
        args_schema={"type": "object", "properties": {}},
        healthcheck="--help",
        network="none",
        timeout_s=30,
        status="metadata_only",
        enabled=False,
        healthcheck_passed=True,
        ready_to_enable=True,
    )
    service._remember(manifest)
    assert service.planner_capabilities() == []
    enabled = service.enable("demo-tool")
    assert enabled.status == "ready"
    assert enabled.enabled is True
    planner = service.planner_capabilities()
    assert planner == [
        {
            "id": "demo-tool",
            "name": "demo",
            "capabilities": ["cli", "http"],
            "entrypoint": "demo",
            "args_schema": {"type": "object", "properties": {}},
            "timeout_s": 30,
            "network": "none",
            "adapter_type": "go_cli",
        }
    ]


def test_tool_onboarding_api_rejects_invalid_url(tmp_path):
    service = GitHubToolService(tmp_path / "tools_cache")
    with TestClient(
        create_app(SessionManager(log_dir=tmp_path / "sessions"), tool_service=service)
    ) as client:
        response = client.post(
            "/api/tools/from-github",
            json={"repo_url": "https://github.com/not-a-repo"},
        )
        assert response.status_code == 400


def test_github_headers_and_proxy_read_from_environment(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_PROXY", "http://127.0.0.1:7890")
    headers = _github_headers()
    assert headers["Authorization"] == "Bearer test-token"
    assert _github_proxy() == "http://127.0.0.1:7890"

    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.delenv("GITHUB_PROXY")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8899")
    assert "Authorization" not in _github_headers()
    assert _github_proxy() == "http://127.0.0.1:8899"
