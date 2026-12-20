"""S12A asset registry and evidence-backed extraction."""

from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .models import StrictModel
from .tasks import TASKS_DIR, ManifestError, load_tasks
from .lab import PROJECT_ROOT

DEFAULT_ENGAGEMENT = "mini-cochise-lab"
_NMAP_LINE = re.compile(
    r"^\s*(\d{1,5})/(tcp|udp)\s+(open|closed|filtered)\s+(\S+)(?:\s+(.*))?$",
    re.I,
)
_HTTP_RESULT_SERVER = re.compile(r'"server"\s*:\s*"([^"]+)"', re.I)
_HTTP_RESULT_POWERED = re.compile(r'"x-powered-by"\s*:\s*"([^"]+)"', re.I)
_HTTP_RAW_HEADER = re.compile(
    r"^[ \t]*(server|x-powered-by)[ \t]*:[ \t]*(\S.*?)[ \t]*$", re.I
)
_URL_RE = re.compile(r"https?://[^\s\"'\\;]+", re.I)
_HOST_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unique(values: list[Any]) -> list[Any]:
    result: list[Any] = []
    for value in values:
        if value in (None, ""):
            continue
        if value not in result:
            result.append(value)
    return result


def _clean_url(value: str) -> str:
    return value.rstrip(".,;:)]}>\"'")


def _task_asset_map(tasks: list[Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for task in tasks:
        target = getattr(task, "target", None)
        if target is None:
            continue
        mapping[str(task.id)] = _asset_id(target.host, target.web_port)
    return mapping


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _slug_host(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-") or "unknown"


def _asset_id(host: str, port: int | None) -> str:
    if host == "192.168.132.11" and port == 8080:
        return "asset-web-192.168.132.11-8080"
    return f"asset-{_slug_host(host)}-{port}" if port else f"asset-{_slug_host(host)}"


def _asset_display_name(asset_id: str, host: str, ports: list[int]) -> str:
    if asset_id == "asset-web-192.168.132.11-8080":
        return "DVWA Web Surface"
    if asset_id == "asset-intranet-8000":
        return "Audit API (intranet)"
    if asset_id == "asset-db-3306":
        return "DVWA Database"
    if asset_id == "asset-192.168.132.11-8081":
        return "Closed Target Port"
    return f"{host}:{ports[0]}" if ports else host


class AssetObservation(StrictModel):
    asset_id: str | None = None
    engagement_id: str = DEFAULT_ENGAGEMENT
    host: str = ""
    ip: str = ""
    ports: list[int] = []
    services: list[str] = []
    technologies: list[str] = []
    endpoints: list[str] = []
    findings: list[str] = []
    evidence_ids: list[str] = []
    scope: list[str] = []
    source: str = ""
    tags: list[str] = []
    observed_at: str | None = None


class AssetRegistry:
    """SQLite-backed asset store; every distinct observation is retained."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS assets (
                    asset_id TEXT PRIMARY KEY,
                    engagement_id TEXT NOT NULL,
                    host TEXT NOT NULL,
                    ip TEXT NOT NULL,
                    ports TEXT NOT NULL,
                    services TEXT NOT NULL,
                    technologies TEXT NOT NULL,
                    endpoints TEXT NOT NULL,
                    findings TEXT NOT NULL,
                    evidence_ids TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    source TEXT NOT NULL,
                    tags TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    evidence_id TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_obs_asset
                    ON observations(asset_id, observed_at);
                CREATE TABLE IF NOT EXISTS relations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    evidence_ids TEXT NOT NULL,
                    source TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_rel_unique
                    ON relations(source_id, target_id, relation, source);
                CREATE INDEX IF NOT EXISTS idx_rel_source
                    ON relations(source_id);
                CREATE INDEX IF NOT EXISTS idx_rel_target
                    ON relations(target_id);
                """
            )

    @staticmethod
    def _row_to_asset(row: sqlite3.Row) -> dict[str, Any]:
        ports = json.loads(row["ports"])
        services = json.loads(row["services"])
        asset = {
            "asset_id": row["asset_id"],
            "engagement_id": row["engagement_id"],
            "host": row["host"],
            "ip": row["ip"],
            "ports": ports,
            "services": services,
            "technologies": json.loads(row["technologies"]),
            "endpoints": json.loads(row["endpoints"]),
            "findings": json.loads(row["findings"]),
            "evidence_ids": json.loads(row["evidence_ids"]),
            "scope": json.loads(row["scope"]),
            "first_seen": row["first_seen"],
            "last_seen": row["last_seen"],
            "source": row["source"],
            "tags": json.loads(row["tags"]),
        }
        asset["name"] = _asset_display_name(row["asset_id"], row["host"], ports)
        asset["details"] = (
            f"{row['host']} · ports {', '.join(str(port) for port in ports) or '—'} "
            f"· services {', '.join(services) or '—'} · source {row['source']}"
        )
        return asset

    def upsert(self, observation: AssetObservation | dict[str, Any]) -> dict[str, Any]:
        obs = (
            observation
            if isinstance(observation, AssetObservation)
            else AssetObservation.model_validate(observation)
        )
        host = obs.host or obs.ip
        if not host and obs.asset_id:
            with self._connect() as connection:
                known = connection.execute(
                    "SELECT host FROM assets WHERE asset_id = ?", (obs.asset_id,)
                ).fetchone()
            if known is not None:
                host = known["host"]
        if not host:
            raise ValueError("asset observation needs host or ip")
        ports = sorted({int(port) for port in obs.ports})
        asset_id = obs.asset_id or _asset_id(host, ports[0] if ports else None)
        observed_at = obs.observed_at or _utc_now()
        payload = {
            "host": host,
            "ip": obs.ip or (host if _is_ip(host) else ""),
            "ports": ports,
            "services": _unique(obs.services),
            "technologies": _unique(obs.technologies),
            "endpoints": _unique(obs.endpoints),
            "findings": _unique(obs.findings),
            "evidence_ids": _unique(obs.evidence_ids),
            "scope": _unique(obs.scope),
            "source": obs.source,
            "tags": _unique(obs.tags),
        }
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            if row is None:
                existing: dict[str, Any] = {
                    "host": host,
                    "ip": payload["ip"],
                    "ports": [],
                    "services": [],
                    "technologies": [],
                    "endpoints": [],
                    "findings": [],
                    "evidence_ids": [],
                    "scope": [],
                    "source": "",
                    "tags": [],
                }
                first_seen = observed_at
            else:
                existing = self._row_to_asset(row)
                first_seen = row["first_seen"]
            merged = dict(existing)
            merged["asset_id"] = asset_id
            merged["engagement_id"] = obs.engagement_id or DEFAULT_ENGAGEMENT
            merged["host"] = existing.get("host") or host
            merged["ip"] = existing.get("ip") or payload["ip"]
            for field in (
                "ports",
                "services",
                "technologies",
                "endpoints",
                "findings",
                "evidence_ids",
                "scope",
                "tags",
            ):
                merged[field] = _unique([*existing.get(field, []), *payload[field]])
            existing_sources = [
                part.strip()
                for part in str(existing.get("source", "")).split(" | ")
                if part.strip()
            ]
            merged["source"] = " | ".join(
                _unique([*existing_sources, obs.source])[:8]
            )
            merged["first_seen"] = first_seen
            merged["last_seen"] = observed_at
            connection.execute(
                """
                INSERT INTO assets (
                    asset_id, engagement_id, host, ip, ports, services,
                    technologies, endpoints, findings, evidence_ids, scope,
                    first_seen, last_seen, source, tags
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id) DO UPDATE SET
                    engagement_id=excluded.engagement_id,
                    host=excluded.host,
                    ip=excluded.ip,
                    ports=excluded.ports,
                    services=excluded.services,
                    technologies=excluded.technologies,
                    endpoints=excluded.endpoints,
                    findings=excluded.findings,
                    evidence_ids=excluded.evidence_ids,
                    scope=excluded.scope,
                    first_seen=excluded.first_seen,
                    last_seen=excluded.last_seen,
                    source=excluded.source,
                    tags=excluded.tags
                """,
                (
                    asset_id,
                    merged["engagement_id"],
                    merged["host"],
                    merged["ip"],
                    json.dumps(merged["ports"]),
                    json.dumps(merged["services"], ensure_ascii=False),
                    json.dumps(merged["technologies"], ensure_ascii=False),
                    json.dumps(merged["endpoints"], ensure_ascii=False),
                    json.dumps(merged["findings"], ensure_ascii=False),
                    json.dumps(merged["evidence_ids"], ensure_ascii=False),
                    json.dumps(merged["scope"], ensure_ascii=False),
                    first_seen,
                    observed_at,
                    merged["source"],
                    json.dumps(merged["tags"], ensure_ascii=False),
                ),
            )
            evidence_key = ",".join(payload["evidence_ids"])
            exists = connection.execute(
                """
                SELECT 1 FROM observations
                WHERE asset_id=? AND source=? AND evidence_id=? AND payload=?
                LIMIT 1
                """,
                (asset_id, obs.source, evidence_key, payload_json),
            ).fetchone()
            if exists is None:
                connection.execute(
                    """
                    INSERT INTO observations
                        (asset_id, observed_at, source, evidence_id, payload)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (asset_id, observed_at, obs.source, evidence_key, payload_json),
                )
        return self.get(asset_id)

    def get(self, asset_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            if row is None:
                raise KeyError(asset_id)
            observations = [
                {
                    "id": item["id"],
                    "observed_at": item["observed_at"],
                    "source": item["source"],
                    "evidence_id": item["evidence_id"],
                    "payload": json.loads(item["payload"]),
                }
                for item in connection.execute(
                    "SELECT * FROM observations WHERE asset_id=? ORDER BY id",
                    (asset_id,),
                )
            ]
        asset = self._row_to_asset(row)
        asset["observations"] = observations
        asset["observation_count"] = len(observations)
        return asset

    def list(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM assets ORDER BY asset_id"
            ).fetchall()
            assets = []
            for row in rows:
                asset = self._row_to_asset(row)
                count = connection.execute(
                    "SELECT COUNT(*) FROM observations WHERE asset_id=?",
                    (row["asset_id"],),
                ).fetchone()[0]
                asset["observation_count"] = int(count)
                assets.append(asset)
        return sorted(
            assets,
            key=lambda asset: (-int(asset.get("observation_count") or 0), asset["asset_id"]),
        )

    @staticmethod
    def _row_to_relation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "source_id": row["source_id"],
            "target_id": row["target_id"],
            "relation": row["relation"],
            "evidence_ids": json.loads(row["evidence_ids"]),
            "source": row["source"],
        }

    def add_relation(
        self,
        source_id: str,
        target_id: str,
        relation: str,
        evidence_ids: list[str] | None = None,
        source: str = "",
    ) -> dict[str, Any]:
        source_id = str(source_id or "").strip()
        target_id = str(target_id or "").strip()
        relation = str(relation or "").strip()
        if not source_id or not target_id or not relation:
            raise ValueError("relation needs source_id, target_id and relation")
        if isinstance(evidence_ids, str):
            evidence_ids = [evidence_ids]
        evidence = _unique(
            [str(item).strip() for item in evidence_ids or [] if str(item).strip()]
        )
        if not evidence:
            raise ValueError("relation needs evidence_ids")
        source = str(source or "").strip()
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT * FROM relations
                WHERE source_id=? AND target_id=? AND relation=? AND source=?
                """,
                (source_id, target_id, relation, source),
            ).fetchone()
            if existing is not None:
                merged = _unique([*json.loads(existing["evidence_ids"]), *evidence])
                connection.execute(
                    "UPDATE relations SET evidence_ids=? WHERE id=?",
                    (json.dumps(merged, ensure_ascii=False), existing["id"]),
                )
                relation_id = existing["id"]
            else:
                cursor = connection.execute(
                    """
                    INSERT INTO relations
                        (source_id, target_id, relation, evidence_ids, source)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        source_id,
                        target_id,
                        relation,
                        json.dumps(evidence, ensure_ascii=False),
                        source,
                    ),
                )
                relation_id = cursor.lastrowid
            row = connection.execute(
                "SELECT * FROM relations WHERE id=?", (relation_id,)
            ).fetchone()
        return self._row_to_relation(row)

    def list_relations(
        self,
        asset_id: str | None = None,
        *,
        relation: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM relations"
        clauses: list[str] = []
        params: list[Any] = []
        if asset_id is not None:
            clauses.append("(source_id=? OR target_id=?)")
            params.extend([asset_id, asset_id])
        if relation is not None:
            clauses.append("relation=?")
            params.append(relation)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY id"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._row_to_relation(row) for row in rows]

    def graph(
        self,
        asset_id: str,
        *,
        kb_facts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        asset = self.get(asset_id)
        seen_nodes: set[str] = {asset_id}
        nodes: list[dict[str, Any]] = [
            {
                "id": asset_id,
                "type": "asset",
                "label": asset.get("name") or asset["host"],
                "meta": asset["services"],
            }
        ]
        edges: list[dict[str, Any]] = []
        evidence_total = len(asset["evidence_ids"])
        for evidence in asset["evidence_ids"][-24:]:
            evidence_node = f"evidence:{evidence}"
            if evidence_node in seen_nodes:
                continue
            seen_nodes.add(evidence_node)
            nodes.append(
                {
                    "id": evidence_node,
                    "type": "evidence",
                    "label": evidence,
                    "meta": "log/seed evidence",
                }
            )
            edges.append(
                {
                    "source": asset_id,
                    "target": evidence_node,
                    "relation": "evidenced_by",
                }
            )
        for finding in asset["findings"]:
            finding_node = f"finding:{finding}"
            if finding_node in seen_nodes:
                continue
            seen_nodes.add(finding_node)
            nodes.append(
                {
                    "id": finding_node,
                    "type": "finding",
                    "label": finding,
                    "meta": "finding",
                }
            )
            edges.append(
                {
                    "source": asset_id,
                    "target": finding_node,
                    "relation": "has_finding",
                }
            )
        evidence_ids = {item.split("#")[-1] for item in asset["evidence_ids"]}
        kb_added = 0
        for fact in kb_facts or []:
            if fact.get("evidence_event") in evidence_ids:
                if kb_added >= 24:
                    break
                node_id = f"kb:{fact.get('id')}"
                if node_id in seen_nodes:
                    continue
                seen_nodes.add(node_id)
                nodes.append(
                    {
                        "id": node_id,
                        "type": "kb",
                        "label": fact.get("value", "")[:120],
                        "meta": fact.get("type", "fact"),
                    }
                )
                edges.append(
                    {
                        "source": asset_id,
                        "target": node_id,
                        "relation": "supported_by_kb",
                    }
                )
                kb_added += 1
        grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in self.list_relations(asset_id):
            key = (item["source_id"], item["target_id"], item["relation"])
            entry = grouped.setdefault(
                key,
                {
                    "source_id": item["source_id"],
                    "target_id": item["target_id"],
                    "relation": item["relation"],
                    "evidence_ids": [],
                    "sources": [],
                },
            )
            entry["evidence_ids"] = _unique(
                [*entry["evidence_ids"], *item["evidence_ids"]]
            )
            if item["source"]:
                entry["sources"] = _unique([*entry["sources"], item["source"]])
        for entry in grouped.values():
            rel_source = entry["source_id"]
            rel_target = entry["target_id"]
            neighbor_id = rel_target if rel_source == asset_id else rel_source
            if neighbor_id == asset_id:
                continue
            try:
                neighbor = self.get(neighbor_id)
            except KeyError:
                continue
            if neighbor_id not in seen_nodes:
                seen_nodes.add(neighbor_id)
                nodes.append(
                    {
                        "id": neighbor_id,
                        "type": "asset",
                        "label": neighbor.get("name") or neighbor["host"],
                        "meta": neighbor["services"],
                    }
                )
            edges.append(
                {
                    "source": rel_source,
                    "target": rel_target,
                    "relation": entry["relation"],
                    "evidence_ids": entry["evidence_ids"],
                    "sources": entry["sources"],
                }
            )
        return {
            "asset_id": asset_id,
            "nodes": nodes,
            "edges": edges,
            "observations": asset["observations"][-20:],
            "observation_count": asset["observation_count"],
            "evidence_total": evidence_total,
        }


class AssetExtractor:
    """Extracts observations from manifest scopes, seed data and event logs."""

    def __init__(self, tasks_dir: Path | str = TASKS_DIR) -> None:
        self.tasks_dir = Path(tasks_dir)

    @staticmethod
    def _scope_host_ports(tasks: list[Any]) -> set[tuple[str, int]]:
        keys: set[tuple[str, int]] = set()
        for task in tasks:
            if task.target is not None:
                keys.add((task.target.host, task.target.web_port))
            for entry in [*task.scope, *getattr(task.target, "scope", [])]:
                try:
                    parsed = urlsplit(entry)
                except ValueError:
                    continue
                if parsed.scheme in {"http", "https"} and parsed.hostname:
                    try:
                        port = parsed.port or (443 if parsed.scheme == "https" else 80)
                    except ValueError:
                        continue
                    keys.add((parsed.hostname, port))
        return keys

    def from_manifest(
        self, tasks: list[Any] | None = None
    ) -> list[AssetObservation]:
        if tasks is None:
            try:
                tasks = load_tasks(self.tasks_dir)
            except ManifestError:
                tasks = []
        observations: list[AssetObservation] = []
        for task in tasks:
            if task.target is None:
                continue
            target = task.target
            scope = _unique([*task.scope, *target.scope])
            observations.append(
                AssetObservation(
                    host=target.host,
                    ip=target.host if _is_ip(target.host) else "",
                    ports=[target.web_port],
                    services=[target.scheme],
                    endpoints=[task.entry],
                    scope=scope,
                    evidence_ids=[f"tasks/manifest.json#{task.id}"],
                    source=f"tasks/manifest.json#{task.id}",
                    tags=["in-scope", task.category],
                )
            )
            for entry in scope:
                try:
                    parsed = urlsplit(entry)
                except ValueError:
                    continue
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    continue
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if parsed.hostname == target.host and port == target.web_port:
                    continue
                observations.append(
                    AssetObservation(
                        host=parsed.hostname,
                        ip=parsed.hostname if _is_ip(parsed.hostname) else "",
                        ports=[port],
                        services=[parsed.scheme],
                        endpoints=[entry],
                        scope=[entry],
                        evidence_ids=[f"tasks/manifest.json#{task.id}"],
                        source=f"tasks/manifest.json#{task.id}",
                        tags=["scope-only"],
                    )
                )
        return observations

    def from_compose(
        self, tasks: list[Any] | None = None
    ) -> list[AssetObservation]:
        if tasks is None:
            try:
                tasks = load_tasks(self.tasks_dir)
            except ManifestError:
                tasks = []
        compose_path = PROJECT_ROOT / "lab" / "target.compose.yml"
        if not compose_path.is_file():
            return []
        try:
            compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return []
        services = compose.get("services", {}) if isinstance(compose, dict) else {}
        if not isinstance(services, dict):
            return []
        web_tasks = [
            task
            for task in tasks
            if task.target is not None
            and task.target.web_port == 8080
            and task.id.startswith("P")
        ]
        web_host = web_tasks[0].target.host if web_tasks and web_tasks[0].target else ""
        observations: list[AssetObservation] = []
        web_image = str((services.get("web") or {}).get("image") or "")
        if web_host and web_image:
            tech = ["DVWA"] if "dvwa" in web_image.lower() else [web_image]
            observations.append(
                AssetObservation(
                    asset_id=_asset_id(web_host, 8080),
                    host=web_host,
                    ip=web_host if _is_ip(web_host) else "",
                    ports=[8080],
                    services=["http"],
                    technologies=tech,
                    endpoints=[f"http://{web_host}:8080/"],
                    scope=[
                        f"{web_host}:8080",
                        f"http://{web_host}:8080/",
                    ],
                    evidence_ids=["lab/target.compose.yml#services.web"],
                    source="lab/target.compose.yml",
                    tags=["in-scope", "seed"],
                )
            )
        db_image = str((services.get("db") or {}).get("image") or "")
        if db_image:
            tech = ["MariaDB 10"] if "mariadb" in db_image.lower() else [db_image]
            observations.append(
                AssetObservation(
                    asset_id="asset-db-3306",
                    host="db",
                    ip="",
                    ports=[3306],
                    services=["mariadb"],
                    technologies=tech,
                    endpoints=["db:3306"],
                    scope=["lab:back_net"],
                    evidence_ids=["lab/target.compose.yml#services.db"],
                    source="lab/target.compose.yml",
                    tags=["internal", "seed"],
                )
            )
        if "intranet" in services:
            observations.append(
                AssetObservation(
                    asset_id="asset-intranet-8000",
                    host="intranet",
                    ip="",
                    ports=[8000],
                    services=["audit-api"],
                    technologies=["Python http.server", "MiniAuditAPI/1.0"],
                    endpoints=[
                        "http://intranet:8000/health",
                        "http://intranet:8000/audit/token",
                    ],
                    scope=["http://intranet:8000/"],
                    evidence_ids=["lab/target/audit_api/app.py#GET /health"],
                    source="lab/target/audit_api/app.py",
                    tags=["internal", "seed"],
                )
            )
        return observations

    @staticmethod
    def parse_nmap(
        text: str,
        *,
        host: str,
        evidence_id: str,
        source: str,
    ) -> list[AssetObservation]:
        if not host:
            return []
        observations: list[AssetObservation] = []
        for line in text.splitlines():
            match = _NMAP_LINE.match(line)
            if not match:
                continue
            port, protocol, state, service, extra = match.groups()
            if state.lower() != "open":
                continue
            technologies = [extra.strip()] if extra and extra.strip() else []
            observations.append(
                AssetObservation(
                    host=host,
                    ports=[int(port)],
                    services=[f"{protocol}/{service}"],
                    technologies=technologies,
                    evidence_ids=[evidence_id],
                    source=source,
                    tags=["nmap", "observed"],
                )
            )
        return observations

    @staticmethod
    def parse_http(
        *,
        url: str,
        text: str,
        host_hint: str = "",
        evidence_id: str,
        source: str,
    ) -> AssetObservation | None:
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            return None
        technologies: list[str] = []
        server = _HTTP_RESULT_SERVER.search(text)
        powered = _HTTP_RESULT_POWERED.search(text)
        if server:
            technologies.append(server.group(1))
        if powered:
            technologies.append(powered.group(1))
        for line in text.splitlines():
            match = _HTTP_RAW_HEADER.match(line)
            if match:
                technologies.append(match.group(2).strip())
        endpoint = url
        if parsed.path and parsed.path != "/":
            endpoint = f"{parsed.scheme}://{host}:{port}{parsed.path}"
        return AssetObservation(
            host=host,
            ip=host if _is_ip(host) else host_hint,
            ports=[port],
            services=[parsed.scheme],
            technologies=_unique(technologies),
            endpoints=[endpoint],
            evidence_ids=[evidence_id],
            source=source,
            tags=["http", "observed"],
        )

    def derive_relations(self, tasks: list[Any] | None = None) -> list[dict[str, Any]]:
        if tasks is None:
            try:
                tasks = load_tasks(self.tasks_dir)
            except ManifestError:
                tasks = []
        relations: list[dict[str, Any]] = []
        web_tasks = [
            task
            for task in tasks
            if task.target is not None
            and task.target.web_port == 8080
            and task.id.startswith("P")
        ]
        for task in tasks:
            target = task.target
            if target is None or target.web_port != 8080:
                continue
            if not str(task.category).startswith("intranet"):
                continue
            web_id = _asset_id(target.host, target.web_port)
            evidence = f"tasks/manifest.json#{task.id}"
            seen_intranet: list[str] = []
            for entry in [*task.scope, *target.scope]:
                try:
                    parsed = urlsplit(entry)
                    port = parsed.port or (443 if parsed.scheme == "https" else 80)
                except ValueError:
                    continue
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    continue
                if parsed.hostname.lower() != "intranet":
                    continue
                intranet_id = _asset_id(parsed.hostname, port)
                if intranet_id in seen_intranet:
                    continue
                seen_intranet.append(intranet_id)
                relations.append(
                    {
                        "source_id": web_id,
                        "target_id": intranet_id,
                        "relation": "pivots_to",
                        "evidence_ids": [evidence],
                        "source": "tasks/manifest.json",
                    }
                )
        compose_path = PROJECT_ROOT / "lab" / "target.compose.yml"
        if compose_path.is_file():
            try:
                compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                compose = None
            services = compose.get("services", {}) if isinstance(compose, dict) else {}
            web_service = services.get("web") if isinstance(services, dict) else None
            depends_on = (
                web_service.get("depends_on") if isinstance(web_service, dict) else None
            )
            if isinstance(depends_on, dict):
                depends = list(depends_on.keys())
            elif isinstance(depends_on, list):
                depends = depends_on
            else:
                depends = []
            web_host = (
                web_tasks[0].target.host if web_tasks and web_tasks[0].target else ""
            )
            if web_host and any(str(dep) == "db" for dep in depends):
                relations.append(
                    {
                        "source_id": _asset_id(web_host, 8080),
                        "target_id": "asset-db-3306",
                        "relation": "depends_on",
                        "evidence_ids": [
                            "lab/target.compose.yml#services.web.depends_on"
                        ],
                        "source": "lab/target.compose.yml",
                    }
                )
        return relations

    def from_log_files(
        self,
        files: list[Path],
        allowed_host_ports: set[tuple[str, int]] | None = None,
        *,
        task_asset_ids: dict[str, str] | None = None,
    ) -> list[AssetObservation]:
        if task_asset_ids is None:
            try:
                task_asset_ids = _task_asset_map(load_tasks(self.tasks_dir))
            except ManifestError:
                task_asset_ids = {}
        observations: list[AssetObservation] = []
        allowed_hosts = {str(host).lower() for host, _ in allowed_host_ports or set()}

        def _allowed(url: str) -> bool:
            if allowed_host_ports is None:
                return True
            try:
                parsed = urlsplit(url)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
            except ValueError:
                return False
            return (
                bool(parsed.hostname)
                and (parsed.hostname.lower(), port) in allowed_host_ports
            )

        for path in files:
            source = _relative(path)
            try:
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            last_call: dict[str, Any] | None = None
            current_task_id = ""
            for line in lines:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                event_task_id = str(event.get("task_id") or "").strip()
                if event_task_id:
                    current_task_id = event_task_id
                event_name = event.get("event")
                evidence_id = f"{source}#{event.get('id', '')}"
                if event_name == "recon_result":
                    result_text = str(event.get("result_summary") or "")
                    try:
                        payload = json.loads(result_text)
                    except json.JSONDecodeError:
                        payload = {}
                    if isinstance(payload, dict) and payload.get("ok", True) is not False:
                        url = str(payload.get("url") or "").strip()
                        if url and _allowed(url):
                            headers = payload.get("headers")
                            header_text = (
                                json.dumps(headers, ensure_ascii=False)
                                if isinstance(headers, dict)
                                else ""
                            )
                            observation = self.parse_http(
                                url=url,
                                text=header_text
                                + "\n"
                                + str(payload.get("body_preview") or ""),
                                evidence_id=evidence_id,
                                source=source,
                            )
                            if observation:
                                observation.tags = _unique(
                                    [*observation.tags, "recon"]
                                )
                                observations.append(observation)
                    last_call = None
                    continue
                if event_name == "verifier":
                    result_text = str(event.get("result_summary") or "").strip()
                    task_id = str(
                        event.get("task_id") or current_task_id or ""
                    ).strip()
                    if result_text.startswith("accepted") and task_id:
                        asset_id = task_asset_ids.get(task_id)
                        if asset_id:
                            observations.append(
                                AssetObservation(
                                    asset_id=asset_id,
                                    findings=[f"{task_id}: accepted"],
                                    evidence_ids=[evidence_id],
                                    source=source,
                                    tags=["finding", "verifier"],
                                )
                            )
                    continue
                if event_name == "tool_call":
                    last_call = event
                    continue
                if event_name != "tool_result":
                    continue
                tool = str(event.get("tool") or (last_call or {}).get("tool") or "")
                args_text = str((last_call or {}).get("args_summary") or "")
                result_text = str(event.get("result_summary") or "")
                if tool == "http_request":
                    urls = _URL_RE.findall(args_text)
                    if urls:
                        url = _clean_url(urls[0])
                        if _allowed(url):
                            observation = self.parse_http(
                                url=url,
                                text=result_text,
                                evidence_id=evidence_id,
                                source=source,
                            )
                            if observation:
                                observations.append(observation)
                        last_call = None
                        continue
                    for url in _unique(
                        [_clean_url(item) for item in _URL_RE.findall(result_text)]
                    ):
                        if not _allowed(url):
                            continue
                        observation = self.parse_http(
                            url=url,
                            text=result_text,
                            evidence_id=evidence_id,
                            source=source,
                        )
                        if observation:
                            observations.append(observation)
                elif tool == "run_shell":
                    host_match = _HOST_RE.search(args_text) or _HOST_RE.search(
                        result_text
                    )
                    host = host_match.group(0) if host_match else ""
                    if "nmap" in args_text.lower() or "open" in result_text.lower():
                        if host and (
                            allowed_host_ports is None or host.lower() in allowed_hosts
                        ):
                            observations.extend(
                                self.parse_nmap(
                                    result_text,
                                    host=host,
                                    evidence_id=evidence_id,
                                    source=source,
                                )
                            )
                    for url in _unique(
                        [
                            _clean_url(item)
                            for item in _URL_RE.findall(
                                args_text + " " + result_text
                            )
                        ]
                    ):
                        if not _allowed(url):
                            continue
                        observation = self.parse_http(
                            url=url,
                            text=result_text,
                            host_hint=host,
                            evidence_id=evidence_id,
                            source=source,
                        )
                        if observation:
                            observations.append(observation)
                else:
                    for url in _unique(
                        [_clean_url(item) for item in _URL_RE.findall(result_text)]
                    ):
                        if not _allowed(url):
                            continue
                        observation = self.parse_http(
                            url=url,
                            text=result_text,
                            evidence_id=evidence_id,
                            source=source,
                        )
                        if observation:
                            observations.append(observation)
                last_call = None
        return observations

    def sync(
        self,
        registry: AssetRegistry,
        *,
        tasks: list[Any] | None = None,
        log_files: list[Path] | None = None,
        include_compose: bool = True,
        extra_observations: list[AssetObservation] | None = None,
        extra_scopes: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if tasks is None:
            try:
                tasks = load_tasks(self.tasks_dir)
            except ManifestError:
                tasks = []
        observations = self.from_manifest(tasks)
        if include_compose:
            observations.extend(self.from_compose(tasks))
        if extra_observations:
            observations.extend(extra_observations)
        if log_files:
            task_asset_ids = _task_asset_map(tasks)
            allowed_host_ports = self._scope_host_ports(tasks)
            for entry in extra_scopes or []:
                pair = self._scope_host_port(entry)
                if pair is not None:
                    allowed_host_ports.add(pair)
            for observation in extra_observations or []:
                host = observation.host or observation.ip
                if not host:
                    continue
                if observation.ports:
                    for port in observation.ports:
                        allowed_host_ports.add((host.lower(), int(port)))
                else:
                    allowed_host_ports.add((host.lower(), 80))
                    allowed_host_ports.add((host.lower(), 443))
            observations.extend(
                self.from_log_files(
                    log_files,
                    allowed_host_ports=allowed_host_ports,
                    task_asset_ids=task_asset_ids,
                )
            )
        for observation in observations:
            registry.upsert(observation)
        for relation in self.derive_relations(tasks):
            registry.add_relation(
                relation["source_id"],
                relation["target_id"],
                relation["relation"],
                evidence_ids=relation["evidence_ids"],
                source=relation["source"],
            )
        return registry.list()

    @staticmethod
    def _scope_host_port(entry: str) -> tuple[str, int] | None:
        if not isinstance(entry, str) or not entry.strip():
            return None
        value = entry.strip()
        try:
            if "://" in value:
                parsed = urlsplit(value)
                if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                    return None
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                return (parsed.hostname.lower(), int(port))
            if value.count(":") == 1:
                host, port_text = value.rsplit(":", 1)
                if host and port_text.isdigit():
                    port = int(port_text)
                    if 1 <= port <= 65535:
                        return (host.lower(), port)
        except ValueError:
            return None
        return None


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)
