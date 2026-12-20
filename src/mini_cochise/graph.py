"""Evidence-backed session / project graph construction (0.5.0)."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

_URL_RE = re.compile(r"https?://[^\s\"'\\;<>]+", re.I)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_NMAP_LINE = re.compile(r"^\s*(\d{1,5})/(tcp|udp)\s+(open)\s+(\S+)", re.I)


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-") or "unknown"


def _parse_json(text: Any) -> Any:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _url_parts(url: str) -> tuple[str, str, int, str] | None:
    try:
        parsed = urlsplit(url.rstrip(".,;:)]}>\"'"))
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    host = parsed.hostname.lower()
    port_suffix = "" if (parsed.scheme == "http" and port == 80) or (
        parsed.scheme == "https" and port == 443
    ) else f":{port}"
    path = parsed.path or "/"
    normalized = f"{parsed.scheme}://{host}{port_suffix}{path}"
    return parsed.scheme, host, port, normalized


class _GraphBuilder:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.event_count = 0
        self.tool_calls = 0

    def add_node(
        self,
        node_id: str,
        node_type: str,
        label: str,
        *,
        details: str = "",
        evidence_ids: list[str] | None = None,
        commands: list[dict[str, str]] | None = None,
        meta: Any = None,
    ) -> dict[str, Any]:
        node = self.nodes.get(node_id)
        if node is None:
            node = {"id": node_id, "type": node_type, "label": label[:200]}
            if meta is not None:
                node["meta"] = meta
            node["details"] = details[:600]
            node["evidence_ids"] = []
            node["commands"] = []
            self.nodes[node_id] = node
        elif details and len(details) > len(str(node.get("details") or "")):
            node["details"] = details[:600]
        if evidence_ids:
            for evidence in evidence_ids:
                if evidence and evidence not in node["evidence_ids"]:
                    node["evidence_ids"].append(evidence)
        if commands:
            existing = {item.get("label") for item in node["commands"]}
            for command in commands:
                if command.get("label") not in existing:
                    node["commands"].append(command)
                    existing.add(command.get("label"))
        return node

    def add_edge(self, source: str, target: str, relation: str) -> None:
        if source not in self.nodes or target not in self.nodes:
            return
        key = (source, target, relation)
        if key not in self.edges:
            self.edges[key] = {"source": source, "target": target, "relation": relation}

    def evidence_node(self, event_id: str, label: str = "") -> str | None:
        if not event_id:
            return None
        node_id = f"evidence:{self.session_id}#{event_id}"
        self.add_node(
            node_id,
            "evidence",
            label or f"{self.session_id}#{event_id}",
            details=f"事件 {event_id}（会话 {self.session_id}）",
            evidence_ids=[event_id],
            meta={"session_id": self.session_id, "event_id": event_id},
        )
        return node_id

    def add_http_observation(
        self,
        url: str,
        event_id: str,
        *,
        status_code: Any = None,
        technologies: list[str] | None = None,
        source_label: str = "HTTP 探测",
    ) -> None:
        parts = _url_parts(url)
        if parts is None:
            return
        scheme, host, port, normalized = parts
        evidence = event_id
        host_id = f"host:{host}"
        port_id = f"port:{host}:{port}"
        service_id = f"service:{scheme}@{host}:{port}"
        asset_id = f"asset:{_slug(host)}-{port}"
        endpoint_id = f"endpoint:{normalized}"
        base_url = (
            f"{scheme}://{host}:{port}"
            if not (
                (scheme == "http" and port == 80)
                or (scheme == "https" and port == 443)
            )
            else f"{scheme}://{host}"
        )
        tech_text = "、".join(technologies or [])
        status_text = f"HTTP {status_code}" if status_code is not None else "已观测"
        self.add_node(host_id, "host", host, details=f"主机 {host}", evidence_ids=[evidence])
        self.add_node(
            port_id,
            "port",
            str(port),
            details=f"{host} 端口 {port}（{scheme}）",
            evidence_ids=[evidence],
            meta={"protocol": "tcp"},
        )
        self.add_node(
            service_id,
            "service",
            scheme,
            details=f"{host}:{port} 上的 {scheme} 服务"
            + (f"；技术标识：{tech_text}" if tech_text else ""),
            evidence_ids=[evidence],
            meta={"technologies": technologies or []},
        )
        self.add_node(
            asset_id,
            "asset",
            f"{host}:{port}",
            details=(
                f"资产 {base_url}；{source_label} 观测到 {status_text}"
                + (f"；技术标识：{tech_text}" if tech_text else "")
            ),
            evidence_ids=[evidence],
            meta={"url": base_url, "host": host, "port": port, "scheme": scheme,
                  "status_code": status_code, "technologies": technologies or []},
            commands=[
                {
                    "label": "HTTP 探测",
                    "prompt": f"对资产 URL {base_url}/ 发起 HTTP 探测（GET/HEAD），记录状态码、响应头、页面标题与关键内容，并把结果作为证据。",
                },
                {
                    "label": "端点枚举",
                    "prompt": f"针对 {base_url}/ 在授权 scope 内做低并发的路径/端点探测（如常见入口与 robots.txt），只记录观察到的状态码和响应特征。",
                },
            ],
        )
        self.add_node(
            endpoint_id,
            "endpoint",
            normalized,
            details=f"端点 {normalized}；{source_label} 观测到 {status_text}",
            evidence_ids=[evidence],
            meta={"url": normalized, "status_code": status_code},
            commands=[
                {
                    "label": "HTTP 探测",
                    "prompt": f"对端点 {normalized} 发起 HTTP 探测（GET），记录状态码、响应头与响应内容差异，并引用证据。",
                }
            ],
        )
        ev_node = self.evidence_node(event_id)
        for source, target, relation in (
            (asset_id, host_id, "has_host"),
            (asset_id, port_id, "has_port"),
            (port_id, service_id, "runs_service"),
            (service_id, endpoint_id, "exposes"),
            (asset_id, endpoint_id, "exposes"),
        ):
            self.add_edge(source, target, relation)
        if ev_node:
            for source in (asset_id, service_id, endpoint_id):
                self.add_edge(source, ev_node, "evidenced_by")

    def add_port_observation(
        self, host: str, port: int, service_name: str, event_id: str, raw: str = ""
    ) -> None:
        if not host:
            return
        host = host.lower()
        scheme = "http" if port in {80, 443, 8000, 8080, 8443, 8888} else service_name
        url = f"{'https' if port in {443, 8443} else 'http'}://{host}:{port}/"
        self.add_http_observation(
            url,
            event_id,
            status_code="open",
            technologies=[service_name] if service_name else [],
            source_label=f"端口扫描 {port}/{service_name}",
        )
        if raw:
            asset_id = f"asset:{_slug(host)}-{port}"
            node = self.nodes.get(asset_id)
            if node is not None:
                node["details"] = (str(node.get("details")) + f"；原始观测：{raw[:160]}")[:600]

    def add_finding(self, text: str, event_id: str, *, asset_id: str | None = None) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        finding_id = f"finding:{self.session_id}:{_slug(clean[:60])}"
        self.add_node(
            finding_id,
            "finding",
            clean[:160],
            details=clean[:600],
            evidence_ids=[event_id] if event_id else [],
            meta={"session_id": self.session_id},
        )
        ev_node = self.evidence_node(event_id) if event_id else None
        if ev_node:
            self.add_edge(finding_id, ev_node, "evidenced_by")
        if asset_id and asset_id in self.nodes:
            self.add_edge(asset_id, finding_id, "has_finding")
        else:
            asset_nodes = [nid for nid, node in self.nodes.items() if node["type"] == "asset"]
            if len(asset_nodes) == 1:
                self.add_edge(asset_nodes[0], finding_id, "has_finding")

    def add_kb(self, text: str, event_id: str, *, meta: Any = None) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        node_id = f"kb:{self.session_id}:{event_id or len(self.nodes)}"
        self.add_node(
            node_id,
            "kb",
            clean[:160],
            details=clean[:600],
            evidence_ids=[event_id] if event_id else [],
            meta=meta,
        )
        ev_node = self.evidence_node(event_id) if event_id else None
        if ev_node:
            self.add_edge(node_id, ev_node, "derived_from")
        asset_nodes = [nid for nid, node in self.nodes.items() if node["type"] == "asset"]
        if len(asset_nodes) == 1:
            self.add_edge(asset_nodes[0], node_id, "supported_by_kb")

    def finish(self) -> dict[str, Any]:
        nodes = list(self.nodes.values())
        edges = list(self.edges.values())
        stats: dict[str, int] = {
            "nodes": len(nodes),
            "edges": len(edges),
            "assets": 0,
            "hosts": 0,
            "ports": 0,
            "services": 0,
            "endpoints": 0,
            "findings": 0,
            "evidence": 0,
            "kb": 0,
            "sessions": 1,
            "events": self.event_count,
            "tool_calls": self.tool_calls,
        }
        type_to_key = {
            "asset": "assets",
            "host": "hosts",
            "port": "ports",
            "service": "services",
            "endpoint": "endpoints",
            "finding": "findings",
            "evidence": "evidence",
            "kb": "kb",
        }
        for node in nodes:
            key = type_to_key.get(node["type"])
            if key:
                stats[key] += 1
        return {"nodes": nodes, "edges": edges, "stats": stats}


def build_session_graph(
    snapshot: dict[str, Any], events: list[dict[str, Any]]
) -> dict[str, Any]:
    session_id = str(snapshot.get("id") or snapshot.get("session_id") or "session")
    builder = _GraphBuilder(session_id)
    builder.event_count = len(events)
    last_call: dict[str, Any] | None = None
    for event in events:
        name = str(event.get("event") or "")
        event_id = str(event.get("id") or "")
        if name == "tool_call":
            builder.tool_calls += 1
            last_call = event
            continue
        if name == "recon_result":
            payload = _parse_json(event.get("result_summary"))
            if isinstance(payload, dict):
                url = str(payload.get("url") or "")
                if payload.get("ok", True) is not False and url:
                    headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
                    tech = [
                        str(value)
                        for key, value in headers.items()
                        if str(key).lower() in {"server", "x-powered-by"}
                    ]
                    builder.add_http_observation(
                        url,
                        event_id,
                        status_code=payload.get("status_code"),
                        technologies=tech,
                        source_label="确定性 recon",
                    )
                elif url:
                    builder.add_finding(
                        f"确定性侦察失败：{url} — {str(payload.get('error') or '')[:160]}",
                        event_id,
                    )
            last_call = None
            continue
        if name == "operator_message":
            builder.add_kb(
                f"Operator 消息：{str(event.get('result_summary') or '')[:200]}",
                event_id,
            )
            continue
        if name in {"approval_required", "approval_decision"}:
            builder.add_kb(
                f"{name}: {str(event.get('tool') or '')} {str(event.get('args_summary') or '')[:80]} "
                f"{str(event.get('result_summary') or '')[:120]}",
                event_id,
            )
            continue
        if name == "verifier":
            builder.add_finding(
                f"Verifier: {str(event.get('result_summary') or '')[:200]}", event_id
            )
            continue
        if name == "kb_update":
            builder.add_kb(str(event.get("result_summary") or ""), event_id)
            continue
        if name not in {"tool_result", "task_end"}:
            continue
        if name == "task_end":
            builder.add_kb(str(event.get("result_summary") or ""), event_id)
            last_call = None
            continue
        tool = str(event.get("tool") or (last_call or {}).get("tool") or "")
        args_text = str((last_call or {}).get("args_summary") or "")
        result_text = str(event.get("result_summary") or "")
        if tool == "http_request":
            urls = _URL_RE.findall(args_text)
            url = urls[0] if urls else ""
            payload = _parse_json(result_text)
            if isinstance(payload, dict):
                url = url or str(payload.get("url") or "")
                headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
                tech = [
                    str(value)
                    for key, value in headers.items()
                    if str(key).lower() in {"server", "x-powered-by"}
                ]
                if not result_text.lower().startswith("error") and url:
                    builder.add_http_observation(
                        url,
                        event_id,
                        status_code=payload.get("status_code"),
                        technologies=tech,
                    )
            if result_text.lower().startswith("error"):
                builder.add_finding(f"HTTP 探测失败：{result_text[:200]}", event_id)
        elif tool == "run_shell":
            hosts = _IP_RE.findall(args_text) or _IP_RE.findall(result_text)
            host = hosts[0] if hosts else ""
            for line in result_text.splitlines():
                match = _NMAP_LINE.match(line)
                if match and host:
                    port, _proto, _state, service = match.groups()
                    builder.add_port_observation(host, int(port), service, event_id, line)
            if "error" == result_text.split(":", 1)[0].strip().lower():
                builder.add_finding(f"命令执行失败：{result_text[:200]}", event_id)
            elif not result_text.lower().startswith("error"):
                builder.add_kb(f"run_shell 观察：{result_text[:200]}", event_id)
        elif tool == "finish_task":
            payload = _parse_json(result_text)
            summary = (
                str(payload.get("summary") or "")
                if isinstance(payload, dict)
                else result_text
            )
            builder.add_finding(f"Agent 结论：{summary[:400]}", event_id)
        elif result_text.lower().startswith("error"):
            builder.add_finding(
                f"{tool or 'tool'} 调用失败：{result_text[:200]}", event_id
            )
        elif tool:
            builder.add_kb(f"{tool} 观察：{result_text[:200]}", event_id)
        # shell / generic URLs in results become endpoints
        if tool != "http_request":
            for url in _URL_RE.findall(args_text + " " + result_text):
                builder.add_http_observation(url, event_id, source_label=f"{tool} 输出")
        last_call = None
    return builder.finish()


def merge_graphs(graphs: list[dict[str, Any]]) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str, str], dict[str, Any]] = {}
    total_events = 0
    total_tool_calls = 0
    session_count = 0
    for graph in graphs:
        session_count += 1
        stats = graph.get("stats") or {}
        total_events += int(stats.get("events") or 0)
        total_tool_calls += int(stats.get("tool_calls") or 0)
        for node in graph.get("nodes", []):
            existing = nodes.get(node["id"])
            if existing is None:
                nodes[node["id"]] = {
                    "id": node["id"],
                    "type": node["type"],
                    "label": node.get("label", ""),
                    "meta": node.get("meta"),
                    "details": node.get("details", ""),
                    "evidence_ids": list(node.get("evidence_ids") or []),
                    "commands": [dict(item) for item in node.get("commands") or []],
                }
            else:
                if len(str(node.get("details") or "")) > len(str(existing.get("details") or "")):
                    existing["details"] = node.get("details", "")
                for evidence in node.get("evidence_ids") or []:
                    if evidence not in existing["evidence_ids"]:
                        existing["evidence_ids"].append(evidence)
                labels = {item.get("label") for item in existing["commands"]}
                for command in node.get("commands") or []:
                    if command.get("label") not in labels:
                        existing["commands"].append(dict(command))
                        labels.add(command.get("label"))
        for edge in graph.get("edges", []):
            key = (edge["source"], edge["target"], edge["relation"])
            if key not in edges:
                edges[key] = dict(edge)
    node_list = list(nodes.values())
    edge_list = list(edges.values())
    stats: dict[str, int] = {
        "nodes": len(node_list),
        "edges": len(edge_list),
        "assets": 0,
        "hosts": 0,
        "ports": 0,
        "services": 0,
        "endpoints": 0,
        "findings": 0,
        "evidence": 0,
        "kb": 0,
        "sessions": session_count,
        "events": total_events,
        "tool_calls": total_tool_calls,
    }
    type_to_key = {
        "asset": "assets",
        "host": "hosts",
        "port": "ports",
        "service": "services",
        "endpoint": "endpoints",
        "finding": "findings",
        "evidence": "evidence",
        "kb": "kb",
    }
    for node in node_list:
        key = type_to_key.get(node["type"])
        if key:
            stats[key] += 1
    return {"nodes": node_list, "edges": edge_list, "stats": stats}
