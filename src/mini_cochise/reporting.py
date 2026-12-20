"""Session / project reports, read-only Q&A and final chat messages (0.5.0)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .storage import atomic_write_json, atomic_write_text, redact_text, utc_now_iso

_URL_RE = re.compile(r"https?://[^\s\"'\\;<>]+", re.I)


def _parse_json(text: str | None) -> Any:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _short(text: Any, limit: int = 300, secrets: tuple[str, ...] | list[str] = ()) -> str:
    return redact_text(str(text if text is not None else ""), secrets)[:limit]


def _event_ts(event: dict[str, Any]) -> str:
    return str(event.get("ts") or "")


def _collect_timeline(events: list[dict[str, Any]], secrets: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    timeline: list[dict[str, Any]] = []
    pending_tool: dict[str, Any] | None = None
    pending_recon: dict[str, Any] | None = None
    for event in events:
        name = str(event.get("event") or "")
        event_id = str(event.get("id") or "")
        if name == "tool_call":
            if pending_tool is not None:
                timeline.append(pending_tool)
            pending_tool = {
                "kind": "tool",
                "tool": str(event.get("tool") or ""),
                "call_id": event_id,
                "ts": _event_ts(event),
                "args": _short(event.get("args_summary"), 300, secrets),
                "result": "",
                "result_id": "",
                "ok": None,
            }
        elif name == "tool_result":
            if pending_tool is not None and (
                not pending_tool["tool"]
                or pending_tool["tool"] == str(event.get("tool") or "")
            ):
                pending_tool["result"] = _short(event.get("result_summary"), 400, secrets)
                pending_tool["result_id"] = event_id
                pending_tool["ok"] = not pending_tool["result"].lower().startswith("error")
                timeline.append(pending_tool)
                pending_tool = None
            else:
                timeline.append(
                    {
                        "kind": "tool",
                        "tool": str(event.get("tool") or ""),
                        "call_id": "",
                        "ts": _event_ts(event),
                        "args": "",
                        "result": _short(event.get("result_summary"), 400, secrets),
                        "result_id": event_id,
                        "ok": not str(event.get("result_summary") or "")
                        .lower()
                        .startswith("error"),
                    }
                )
        elif name == "recon_start":
            pending_recon = {
                "kind": "recon",
                "tool": str(event.get("tool") or "http_request"),
                "call_id": event_id,
                "ts": _event_ts(event),
                "args": _short(event.get("args_summary"), 300, secrets),
                "result": "",
                "result_id": "",
                "ok": None,
            }
        elif name == "recon_result":
            payload = _parse_json(event.get("result_summary"))
            if pending_recon is not None:
                pending_recon["result"] = _short(event.get("result_summary"), 500, secrets)
                pending_recon["result_id"] = event_id
                pending_recon["ok"] = bool(payload.get("ok")) if isinstance(payload, dict) else True
                timeline.append(pending_recon)
                pending_recon = None
            else:
                timeline.append(
                    {
                        "kind": "recon",
                        "tool": str(event.get("tool") or "http_request"),
                        "call_id": "",
                        "ts": _event_ts(event),
                        "args": _short(event.get("args_summary"), 300, secrets),
                        "result": _short(event.get("result_summary"), 500, secrets),
                        "result_id": event_id,
                        "ok": bool(payload.get("ok")) if isinstance(payload, dict) else True,
                    }
                )
        elif name in {"approval_required", "approval_decision"}:
            timeline.append(
                {
                    "kind": name,
                    "tool": str(event.get("tool") or ""),
                    "call_id": event_id,
                    "ts": _event_ts(event),
                    "args": _short(event.get("args_summary"), 200, secrets),
                    "result": _short(event.get("result_summary"), 300, secrets),
                    "result_id": "",
                    "ok": None,
                }
            )
        elif name == "operator_message":
            timeline.append(
                {
                    "kind": "operator_message",
                    "tool": "",
                    "call_id": event_id,
                    "ts": _event_ts(event),
                    "args": _short(event.get("result_summary"), 400, secrets),
                    "result": "",
                    "result_id": "",
                    "ok": None,
                }
            )
        elif name in {"verifier", "task_start", "task_end"}:
            timeline.append(
                {
                    "kind": name,
                    "tool": str(event.get("tool") or ""),
                    "call_id": event_id,
                    "ts": _event_ts(event),
                    "args": _short(event.get("args_summary"), 200, secrets),
                    "result": _short(event.get("result_summary"), 400, secrets),
                    "result_id": event_id if name == "verifier" else "",
                    "ok": None,
                }
            )
    if pending_tool is not None:
        timeline.append(pending_tool)
    if pending_recon is not None:
        timeline.append(pending_recon)
    return timeline


def _event_ref(event_id: str) -> str:
    return f"#{event_id}" if event_id else ""


def _derive_findings(
    events: list[dict[str, Any]], secrets: tuple[str, ...] | list[str]
) -> tuple[list[str], list[str], list[str]]:
    """Return (findings, errors, endpoints) derived from observed events."""

    findings: list[str] = []
    errors: list[str] = []
    endpoints: list[str] = []
    url_refs: dict[str, str] = {}

    def add_endpoint(url: str, event_id: str) -> None:
        clean = url.rstrip(".,;:)]}>\"'")
        if not clean:
            return
        if clean not in url_refs:
            url_refs[clean] = event_id
            endpoints.append(clean)
        elif event_id and event_id not in url_refs[clean]:
            url_refs[clean] = f"{url_refs[clean]},{event_id}"

    last_call: dict[str, Any] | None = None
    for event in events:
        name = str(event.get("event") or "")
        event_id = str(event.get("id") or "")
        if name == "tool_call":
            last_call = event
            continue
        if name == "verifier":
            text = _short(event.get("result_summary"), 300, secrets)
            if text:
                findings.append(f"Verifier {text}（证据 {_event_ref(event_id)}）")
            continue
        if name == "recon_result":
            payload = _parse_json(event.get("result_summary"))
            if isinstance(payload, dict):
                url = str(payload.get("url") or "")
                if url:
                    add_endpoint(url, event_id)
                if payload.get("ok"):
                    headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
                    tech = "、".join(
                        str(value)
                        for key, value in headers.items()
                        if str(key).lower() in {"server", "x-powered-by"}
                    )
                    suffix = f"，技术标识：{tech}" if tech else ""
                    findings.append(
                        f"确定性侦察：{url} 返回 HTTP {payload.get('status_code')}{suffix}"
                        f"（证据 {_event_ref(event_id)}）"
                    )
                else:
                    errors.append(
                        f"确定性侦察 {url} 失败：{_short(payload.get('error'), 200, secrets)}"
                        f"（证据 {_event_ref(event_id)}）"
                    )
            continue
        if name != "tool_result":
            if name in {"task_start", "task_end"}:
                last_call = None
            continue
        tool = str(event.get("tool") or (last_call or {}).get("tool") or "")
        args_text = str((last_call or {}).get("args_summary") or "")
        result_text = str(event.get("result_summary") or "")
        call_id = str((last_call or {}).get("id") or "")
        for url in _URL_RE.findall(args_text) + _URL_RE.findall(result_text):
            add_endpoint(url, event_id)
        if result_text.lower().startswith("error"):
            errors.append(
                f"{tool or 'tool'} 调用失败：{_short(result_text, 260, secrets)}"
                f"（证据 {_event_ref(event_id)}）"
            )
        elif tool == "http_request":
            payload = _parse_json(result_text)
            url = ""
            for candidate in _URL_RE.findall(args_text):
                url = candidate.rstrip(".,;:)]}>\"'")
                break
            if isinstance(payload, dict):
                status = payload.get("status_code")
                headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
                url = url or str(payload.get("url") or "")
                tech = "、".join(
                    str(value)
                    for key, value in headers.items()
                    if str(key).lower() in {"server", "x-powered-by"}
                )
                if url and status is not None:
                    suffix = f"，技术标识：{tech}" if tech else ""
                    findings.append(
                        f"HTTP 探测 {url} 返回 {status}{suffix}（证据 {_event_ref(event_id)}）"
                    )
            elif url:
                findings.append(
                    f"HTTP 探测 {url} 得到响应（证据 {_event_ref(event_id)}）"
                )
        elif tool == "finish_task":
            payload = _parse_json(result_text)
            if isinstance(payload, dict) and payload.get("summary"):
                findings.append(
                    f"Agent 结论：{_short(payload.get('summary'), 400, secrets)}"
                    f"（证据 {_event_ref(event_id)}）"
                )
        elif tool == "submit_proof":
            payload = _parse_json(result_text)
            if isinstance(payload, dict) and payload.get("status"):
                findings.append(
                    f"submit_proof {payload.get('status')}（证据 {_event_ref(event_id)}）"
                )
        last_call = None
    # dedupe while preserving order
    findings = list(dict.fromkeys(findings))[:30]
    errors = list(dict.fromkeys(errors))[:15]
    return findings, errors, endpoints


def _asset_keys(endpoints: list[str], assets: list[dict[str, Any]] | None) -> set[str]:
    keys: set[str] = set()
    for url in endpoints:
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if not parsed.hostname:
            continue
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        keys.add(f"{parsed.hostname.lower()}:{port}")
    for asset in assets or []:
        host = str(asset.get("host") or "").lower()
        ports = asset.get("ports") if isinstance(asset.get("ports"), list) else []
        if host and ports:
            for port in ports:
                keys.add(f"{host}:{port}")
        elif host:
            keys.add(host)
    return keys


def generate_report(
    snapshot: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    project: dict[str, Any] | None = None,
    assets: list[dict[str, Any]] | None = None,
    extra_secrets: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    secrets = tuple(extra_secrets or ())
    session_id = str(snapshot.get("id") or snapshot.get("session_id") or "")
    project_id = snapshot.get("project_id")
    task_title = _short(snapshot.get("task_title") or snapshot.get("task_id") or session_id, 120, secrets)
    project_name = snapshot.get("project_name") or (project or {}).get("name")
    title = f"{project_name} · {task_title}" if project_name else str(task_title)
    review = snapshot.get("review") if isinstance(snapshot.get("review"), dict) else {
        "status": "pending",
        "notes": "",
        "tags": [],
    }
    timeline = _collect_timeline(events, secrets)
    findings, errors, endpoints = _derive_findings(events, secrets)
    messages = snapshot.get("messages") if isinstance(snapshot.get("messages"), list) else []
    operator_lines: list[str] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = _short(message.get("content"), 500, secrets)
        if content:
            ts = str(message.get("ts") or "")[:19]
            operator_lines.append(f"- [{ts}] {content}")
    for event in events:
        if event.get("event") == "operator_message":
            content = _short(event.get("result_summary"), 500, secrets)
            if content and not any(content[:80] in line for line in operator_lines):
                operator_lines.append(f"- [{_event_ts(event)[:19]}] {content}")
    stats = {
        "steps": int(snapshot.get("steps_used") or 0),
        "tool_calls": sum(1 for event in events if event.get("event") == "tool_call"),
        "events": len(events),
        "assets": len(_asset_keys(endpoints, assets)),
        "findings": len(findings),
        "tokens": int(snapshot.get("total_tokens") or 0),
        "duration_s": float(snapshot.get("duration_s") or 0.0),
    }
    scope = snapshot.get("scope") if isinstance(snapshot.get("scope"), list) else []
    target = snapshot.get("target") or ""
    instructions = _short(snapshot.get("instructions"), 800, secrets)
    summary_text = _short(snapshot.get("summary"), 800, secrets)
    status = snapshot.get("status") or "unknown"
    stop_reason = snapshot.get("stop_reason") or ""
    success = bool(snapshot.get("success"))

    lines: list[str] = [f"# Mini Cochise 报告 — {title}", ""]
    lines.append(f"- 会话：`{session_id}`")
    if project_id:
        lines.append(f"- 项目：`{project_id}`" + (f"（{project_name}）" if project_name else ""))
    lines.append(f"- 生成时间：{utc_now_iso()}")
    lines.append(f"- 模式：{snapshot.get('mode', '')} · 状态：{status} · stop_reason：{stop_reason}")
    lines.append("")
    lines.append("## 1. 目标与范围")
    lines.append("")
    if target:
        lines.append(f"- 目标：{_short(target, 300, secrets)}")
    else:
        lines.append("- 目标：未指定（预置任务）")
    if scope:
        lines.append("- 授权范围：" + "、".join(_short(item, 120, secrets) for item in scope))
    else:
        lines.append("- 授权范围：任务 manifest 默认范围")
    if instructions:
        lines.append(f"- 检测指令：{instructions}")
    if project:
        roe = project.get("roe") if isinstance(project.get("roe"), dict) else {}
        lines.append(
            "- RoE：需要工具确认="
            + ("是" if roe.get("require_confirmation") else "否")
            + "；需确认工具="
            + (", ".join(roe.get("confirm_tools") or []) or "无")
            + (f"；备注：{_short(roe.get('notes'), 300, secrets)}" if roe.get("notes") else "")
        )
    lines.append("")
    lines.append("## 2. 执行摘要")
    lines.append("")
    lines.append(f"- 成功标记：{success}；结果摘要：{summary_text or '（无）'}")
    lines.append(
        f"- 步数 {stats['steps']} · 工具调用 {stats['tool_calls']} · 事件 {stats['events']} · "
        f"资产 {stats['assets']} · 发现 {stats['findings']} · tokens {stats['tokens']} · "
        f"耗时 {stats['duration_s']}s"
    )
    if snapshot.get("error"):
        lines.append(f"- 错误：{_short(snapshot.get('error'), 300, secrets)}")
    lines.append("")
    lines.append("## 3. 工具与命令时间线")
    lines.append("")
    if timeline:
        for item in timeline[:200]:
            label = item.get("kind")
            tool = item.get("tool") or ""
            ref = _event_ref(item.get("call_id") or "")
            if label == "tool":
                result_ref = _event_ref(item.get("result_id"))
                ok_text = "" if item.get("ok") is None else ("成功" if item.get("ok") else "失败")
                lines.append(
                    f"- [{item.get('ts', '')[:19]}] `{tool}` {item.get('args', '')} → "
                    f"{item.get('result', '')} {ok_text} （证据 {ref}{',' + result_ref if result_ref and result_ref != ref else ''}）".rstrip()
                )
            elif label == "recon":
                lines.append(
                    f"- [{item.get('ts', '')[:19]}] 确定性 recon `{tool}` {item.get('args', '')} → "
                    f"{item.get('result', '')} （证据 {ref}）"
                )
            elif label in {"approval_required", "approval_decision"}:
                lines.append(
                    f"- [{item.get('ts', '')[:19]}] 审批 `{tool}` {item.get('args', '')} {item.get('result', '')} （证据 {ref}）"
                )
            elif label == "operator_message":
                lines.append(
                    f"- [{item.get('ts', '')[:19]}] Operator 消息：{item.get('args', '')} （证据 {ref}）"
                )
            else:
                lines.append(
                    f"- [{item.get('ts', '')[:19]}] {label} {item.get('result', '')} （证据 {ref}）"
                )
    else:
        lines.append("- 暂无工具调用记录")
    lines.append("")
    lines.append("## 4. 资产与端点")
    lines.append("")
    if assets:
        for asset in assets[:50]:
            ports = asset.get("ports") if isinstance(asset.get("ports"), list) else []
            ports_text = ", ".join(str(port) for port in ports) if ports else "—"
            asset_endpoints = asset.get("endpoints") if isinstance(asset.get("endpoints"), list) else []
            evidence_ids = asset.get("evidence_ids") if isinstance(asset.get("evidence_ids"), list) else []
            lines.append(
                f"- {_short(asset.get('name') or asset.get('asset_id') or asset.get('host'), 120, secrets)}"
                f"（{_short(asset.get('host'), 100, secrets)}:{ports_text}）"
                + (f" 端点：{', '.join(_short(item, 160, secrets) for item in asset_endpoints[:8])}" if asset_endpoints else "")
                + (f" 证据：{', '.join(str(item) for item in evidence_ids[:4])}" if evidence_ids else "")
            )
    elif endpoints:
        for url in endpoints[:80]:
            ref = url_refs_ref(endpoints, url)
            lines.append(f"- {_short(url, 300, secrets)}")
    else:
        lines.append("- 未从事件中抽取到端点或资产")
    lines.append("")
    lines.append("## 5. 发现与证据引用")
    lines.append("")
    if findings:
        for finding in findings:
            lines.append(f"- {finding}")
    else:
        lines.append("- 暂无经证据确认的发现（未验证项不应视为结论）")
    if endpoints and assets:
        lines.append("")
        lines.append("### 端点")
        for url in endpoints[:80]:
            lines.append(f"- {_short(url, 300, secrets)}")
    lines.append("")
    lines.append("## 6. Operator 消息")
    lines.append("")
    if operator_lines:
        lines.extend(operator_lines[:50])
    else:
        lines.append("- 无")
    lines.append("")
    lines.append("## 7. 限制与人工复核")
    lines.append("")
    if snapshot.get("custom"):
        lines.append("- 自定义目标为开放式检测，无固定 proof verifier；以上发现需人工确认。")
    if stop_reason:
        lines.append(f"- 停止原因：{stop_reason}")
    if errors:
        lines.append("- 错误与失败尝试：")
        for error in errors:
            lines.append(f"  - {error}")
    lines.append(
        f"- 人工复核状态：{review.get('status', 'pending')}"
        + (f"；备注：{_short(review.get('notes'), 500, secrets)}" if review.get("notes") else "")
        + (f"；标签：{', '.join(str(tag) for tag in review.get('tags') or [])}" if review.get("tags") else "")
        + (f"；更新时间：{review.get('updated_at')}" if review.get("updated_at") else "")
    )
    lines.append("- 本报告由事件记录自动生成，自动摘要已脱敏；证据引用格式为 `<事件 ID>`。")
    markdown = redact_text("\n".join(lines).strip() + "\n", secrets)
    return {
        "session_id": session_id,
        "project_id": project_id,
        "title": redact_text(title, secrets),
        "generated_at": utc_now_iso(),
        "markdown": markdown,
        "stats": stats,
        "findings": findings,
    }


def url_refs_ref(endpoints: list[str], url: str) -> str:
    return url if url in endpoints else ""


def generate_project_report(
    project: dict[str, Any],
    sessions: list[tuple[dict[str, Any], list[dict[str, Any]]]],
    *,
    assets: list[dict[str, Any]] | None = None,
    extra_secrets: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    secrets = tuple(extra_secrets or ())
    reports: list[dict[str, Any]] = []
    for snapshot, events in sessions:
        reports.append(
            generate_report(snapshot, events, project=project, assets=assets, extra_secrets=secrets)
        )
    stats = {
        "steps": 0,
        "tool_calls": 0,
        "events": 0,
        "assets": 0,
        "findings": 0,
        "tokens": 0,
        "duration_s": 0.0,
    }
    findings: list[str] = []
    for report in reports:
        for key in ("steps", "tool_calls", "events", "tokens"):
            stats[key] += int(report["stats"].get(key) or 0)
        stats["duration_s"] += float(report["stats"].get("duration_s") or 0.0)
        stats["assets"] = max(stats["assets"], int(report["stats"].get("assets") or 0))
        for finding in report["findings"]:
            if finding not in findings:
                findings.append(finding)
    stats["findings"] = len(findings)
    stats["duration_s"] = round(stats["duration_s"], 3)
    last_session_id = project.get("last_session_id") or (reports[-1]["session_id"] if reports else "")
    title = f"{project.get('name', 'Project')} — 项目报告"
    lines: list[str] = [f"# Mini Cochise 项目报告 — {_short(project.get('name'), 100, secrets)}", ""]
    lines.append(f"- 项目：`{project.get('id')}`")
    lines.append(f"- 生成时间：{utc_now_iso()}")
    lines.append(f"- 会话数量：{len(reports)}")
    roe = project.get("roe") if isinstance(project.get("roe"), dict) else {}
    lines.append("")
    lines.append("## 1. 目标与范围")
    lines.append("")
    lines.append(f"- 目标：{_short(project.get('target_url'), 300, secrets) or '未指定'}")
    scope = project.get("scope") or []
    lines.append("- 授权范围：" + ("、".join(_short(item, 120, secrets) for item in scope) if scope else "未指定"))
    if project.get("instructions"):
        lines.append(f"- 检测指令：{_short(project.get('instructions'), 800, secrets)}")
    lines.append(
        "- RoE：需要工具确认="
        + ("是" if roe.get("require_confirmation") else "否")
        + "；需确认工具="
        + (", ".join(roe.get("confirm_tools") or []) or "无")
    )
    lines.append("")
    lines.append("## 2. 执行摘要")
    lines.append("")
    lines.append(
        f"- 步数 {stats['steps']} · 工具调用 {stats['tool_calls']} · 事件 {stats['events']} · "
        f"资产 {stats['assets']} · 发现 {stats['findings']} · tokens {stats['tokens']} · "
        f"耗时 {stats['duration_s']}s"
    )
    lines.append("")
    lines.append("## 3. 会话与发现")
    lines.append("")
    if reports:
        for report in reports:
            lines.append(f"### {report['session_id']} — {_short(report['title'], 120, secrets)}")
            lines.append("")
            lines.append(
                f"- 统计：步数 {report['stats']['steps']}，工具 {report['stats']['tool_calls']}，"
                f"事件 {report['stats']['events']}，发现 {report['stats']['findings']}"
            )
            for finding in report["findings"][:8]:
                lines.append(f"- {finding}")
            if not report["findings"]:
                lines.append("- 暂无经证据确认的发现")
            lines.append("")
    else:
        lines.append("- 项目下暂无会话")
    lines.append("## 4. 限制与人工复核")
    lines.append("")
    lines.append("- 项目报告聚合自各会话事件记录，所有摘要已脱敏。")
    lines.append("- 自定义目标检测不提供 proof verifier 成功判定，请逐条人工复核。")
    markdown = redact_text("\n".join(lines).strip() + "\n", secrets)
    return {
        "session_id": last_session_id,
        "project_id": project.get("id"),
        "title": redact_text(title, secrets),
        "generated_at": utc_now_iso(),
        "markdown": markdown,
        "stats": stats,
        "findings": findings[:60],
    }


def build_final_message(
    snapshot: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    extra_secrets: tuple[str, ...] | list[str] = (),
) -> str:
    secrets = tuple(extra_secrets or ())
    findings, errors, _ = _derive_findings(events, secrets)
    status = snapshot.get("status") or "unknown"
    stop_reason = snapshot.get("stop_reason") or ""
    summary = _short(snapshot.get("summary"), 400, secrets)
    lines = [
        f"检测{session_status_text(status)}（stop_reason={stop_reason or 'unknown'}）。"
    ]
    if summary:
        lines.append(f"摘要：{summary}")
    if findings:
        lines.append("要点：")
        for finding in findings[:5]:
            lines.append(f"- {finding}")
    if errors:
        lines.append(f"失败/限制：{errors[0]}")
    lines.append(
        f"统计：步数 {int(snapshot.get('steps_used') or 0)}，工具调用 "
        f"{sum(1 for event in events if event.get('event') == 'tool_call')}，"
        f"tokens {int(snapshot.get('total_tokens') or 0)}。"
    )
    return redact_text("\n".join(lines), secrets)[:1500]


def session_status_text(status: str) -> str:
    return {
        "completed": "已完成",
        "failed": "失败",
        "stopped": "已停止",
        "running": "进行中",
    }.get(status, status)


def build_memory_text(
    snapshot: dict[str, Any],
    events: list[dict[str, Any]],
    *,
    extra_secrets: tuple[str, ...] | list[str] = (),
    max_chars: int = 500,
) -> str:
    secrets = tuple(extra_secrets or ())
    findings, _, _ = _derive_findings(events, secrets)
    summary = _short(snapshot.get("summary"), 260, secrets)
    head = (
        f"[{snapshot.get('task_id', '')}] {session_status_text(str(snapshot.get('status') or ''))}"
        f"（{snapshot.get('stop_reason', '')}）：{summary}"
    )
    if findings:
        head += "；发现：" + "；".join(f[:120] for f in findings[:3])
    return redact_text(head, secrets)[:max_chars]


def save_report(
    data_dir: Path | str,
    report: dict[str, Any],
    key: str,
    project_id: str | None = None,
    *,
    data_root: Path | str | None = None,
) -> tuple[Path, Path]:
    """Persist a report.

    With ``project_id`` the files go to ``<data_root>/projects/<pid>/reports/``
    (``data_root`` defaults to the global data directory; when the caller
    passes the legacy workspace directory its parent is used). Without a
    project the legacy ``<data_root>/workspace/reports/`` location is kept.
    """

    base = Path(data_dir)
    if data_root is not None:
        root = Path(data_root)
    elif base.name == "workspace":
        root = base.parent
    else:
        root = base
    if project_id:
        from .layout import DataLayout, require_safe_id

        require_safe_id(project_id, "project id")
        reports_dir = DataLayout(root).project_reports_dir(project_id)
    else:
        reports_dir = root / "workspace" / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    safe_key = re.sub(r"[^A-Za-z0-9._-]+", "-", key) or "report"
    json_path = reports_dir / f"{safe_key}.json"
    md_path = reports_dir / f"{safe_key}.md"
    atomic_write_json(json_path, report)
    atomic_write_text(md_path, str(report.get("markdown") or ""))
    return json_path, md_path


def deterministic_answer(
    question: str,
    report: dict[str, Any],
    snapshot: dict[str, Any] | None = None,
) -> str:
    """Deterministic read-only answer grounded in the session report."""

    snapshot = snapshot or {}
    question_text = (question or "").strip()
    lowered = question_text.lower()
    tokens = [token for token in re.split(r"[\s,，。？?、;；:：()（）\[\]\"']+", lowered) if token]
    cjk = re.findall(r"[\u4e00-\u9fff]+", question_text)
    for chunk in cjk:
        for index in range(max(0, len(chunk) - 1)):
            bigram = chunk[index : index + 2]
            if bigram not in tokens:
                tokens.append(bigram)
    lines = [
        line.strip()
        for line in str(report.get("markdown") or "").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    scored: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        low = line.lower()
        score = sum(1 for token in tokens if token and token in low)
        if score > 0:
            scored.append((score, index, line))
    scored.sort(key=lambda item: (-item[0], item[1]))
    stats = report.get("stats") or {}
    answer_lines = [
        "（确定性降级回答：当前未调用模型，仅基于本会话报告内容）",
        f"会话 {report.get('session_id', '')}：状态 {snapshot.get('status', 'unknown')}，"
        f"stop_reason={snapshot.get('stop_reason', '')}；步数 {stats.get('steps', 0)}，"
        f"工具调用 {stats.get('tool_calls', 0)}，发现 {stats.get('findings', 0)}。",
    ]
    if scored:
        answer_lines.append("与问题最相关的报告条目：")
        for _, _, line in scored[:8]:
            answer_lines.append(f"- {line[:300]}")
    elif report.get("findings"):
        answer_lines.append("报告中的主要发现：")
        for finding in report["findings"][:6]:
            answer_lines.append(f"- {finding[:300]}")
    else:
        answer_lines.append("报告中暂无与问题直接匹配的发现或证据。")
    review = snapshot.get("review") if isinstance(snapshot.get("review"), dict) else None
    if review:
        answer_lines.append(
            f"人工复核状态：{review.get('status', 'pending')}"
            + (f"（{review.get('notes')}）" if review.get("notes") else "")
        )
    answer_lines.append("以上内容仅为只读问答，未触发任何工具调用。")
    return "\n".join(answer_lines)
