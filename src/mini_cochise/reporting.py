"""Session / project reports, read-only Q&A and final chat messages (0.5.0)."""

from __future__ import annotations

import json
import re
import shlex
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
                status_text = str(payload.get("status") or "")
                reason_text = _short(payload.get("reason"), 200, secrets)
                findings.append(
                    f"submit_proof {status_text}"
                    + (f"：{reason_text}" if reason_text else "")
                    + f"（证据 {_event_ref(event_id)}）"
                )
                if payload.get("accepted") is False or status_text.lower() in {"rejected", "failed", "error"}:
                    errors.append(
                        f"验证提交被驳回：{reason_text or status_text}"
                        f"（证据 {_event_ref(event_id)}）"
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


# ---------------------------------------------------------------------------
# Attack chain and human reproduction steps (derived only from observed events)
# ---------------------------------------------------------------------------

_STAGE_META: dict[str, dict[str, str]] = {
    "recon": {
        "phase": "侦察",
        "title": "目标探测与服务指纹",
        "goal": "确认授权目标可达并识别服务指纹，为后续验证建立基线。",
    },
    "traversal_read": {
        "phase": "初始访问",
        "title": "路径穿越文件读取",
        "goal": "验证路径穿越是否可读取目标上的文件，并核对实际返回内容。",
    },
    "rce_verify": {
        "phase": "命令执行",
        "title": "CGI 路径穿越命令执行",
        "goal": "验证可通过 CGI 路径穿越执行命令，并记录进程权限与主机上下文。",
    },
    "persistence_deploy": {
        "phase": "持久化",
        "title": "部署持久化脚本与网关",
        "goal": "在目标可写目录落地脚本与 HTTP 网关，检查权限、校验值与脚本语法。",
    },
    "persistence_launch": {
        "phase": "持久化",
        "title": "启动后台通道",
        "goal": "以脱离当前请求的方式启动后台通道，并核对启动标记。",
    },
    "persistence_verify": {
        "phase": "持久化",
        "title": "验证持久化网关与标记",
        "goal": "通过落地网关执行命令，确认网关可用并核对标记文件或目录状态。",
    },
    "persistence_reboot_check": {
        "phase": "持久化",
        "title": "重启后持久化存活验证",
        "goal": "在通道或目标重启后复用网关执行命令，确认持久化仍然生效。",
    },
    "persistence_other": {
        "phase": "持久化",
        "title": "配置额外持久化机制",
        "goal": "复现记录中的持久化配置，并核对相应配置项已经落地。",
    },
    "http_probe": {
        "phase": "探测",
        "title": "HTTP 请求探测",
        "goal": "按记录中的请求参数访问授权端点并核对响应。",
    },
    "remote_shell_verify": {
        "phase": "控制验证",
        "title": "受控主机 Shell 接入验证",
        "goal": "在控制终端选择已登记的受控主机执行 Shell 命令，确认可交互控制。",
    },
    "lateral_probe": {
        "phase": "横移探测",
        "title": "内网横移与端口探活",
        "goal": "从已受控主机探测同一授权范围内的下一跳目标与服务端口。",
    },
    "pivot_tunnel": {
        "phase": "横移隧道",
        "title": "建立 SSH SOCKS 横移代理",
        "goal": "使用授权 SSH 账号经会话 egress-proxy 建立仅绑定 container 回环的 SOCKS5 隧道，为 scope 内后续探测提供入口。",
    },
    "pivot_cleanup": {
        "phase": "横移收尾",
        "title": "关闭 SSH SOCKS 横移代理",
        "goal": "关闭会话内已建立的 SOCKS 横移隧道，并确认进程与本地监听端口均已释放。",
    },
    "connectivity_probe": {
        "phase": "端口探测",
        "title": "目标端口与连通性探活",
        "goal": "从当前执行环境向授权目标发起只读连通性探测，核对服务是否可建立连接。",
    },
    "proof_submission": {
        "phase": "验证",
        "title": "提交结构化结论并等待 verifier 判定",
        "goal": "将已确认的结论以结构化报告提交给确定性 verifier，并核对接受或驳回结果。",
    },
    "generic": {
        "phase": "操作",
        "title": "执行记录中的操作",
        "goal": "按事件记录中的参数重新执行该操作并核对实际输出。",
    },
}

_TRIVIAL_SHELL_COMMANDS = {
    "id",
    "whoami",
    "hostname",
    "pwd",
    "ls",
    "ll",
    "echo",
    "cat",
    "uname",
    "date",
    "true",
    "false",
    "env",
    "printenv",
    "head",
    "tail",
    "wc",
    "cut",
}


def _decode_partial_json_string(text: str, key: str) -> str:
    """Best-effort extraction of a string field from a truncated JSON summary."""

    match = re.search(rf'"{re.escape(key)}"\s*:\s*"', text)
    if not match:
        return ""
    start = match.end()
    cursor = start
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == '"':
            break
        cursor += 1
    fragment = text[start : min(cursor, len(text))]
    for candidate in (fragment, fragment.rstrip("\\")):
        try:
            value = json.loads(f'"{candidate}"')
            if isinstance(value, str):
                return value
        except (json.JSONDecodeError, ValueError):
            continue
    return fragment.replace("\\n", "\n").replace('\\"', '"')


def _partial_bool(text: str, key: str) -> bool | None:
    match = re.search(rf'"{re.escape(key)}"\s*:\s*(true|false)', text)
    if not match:
        return None
    return match.group(1) == "true"


def _partial_int(text: str, key: str) -> int | None:
    match = re.search(rf'"{re.escape(key)}"\s*:\s*(-?\d+)', text)
    return int(match.group(1)) if match else None


def _parse_execution_args(
    raw: str, secrets: tuple[str, ...] | list[str]
) -> tuple[dict[str, Any], bool]:
    payload = _parse_json(raw)
    if isinstance(payload, dict):
        return payload, False
    partial: dict[str, Any] = {}
    for key in ("host", "host_id", "transport", "command", "path", "url", "method"):
        value = _decode_partial_json_string(raw, key)
        if value:
            partial[key] = value
    return partial, bool(raw.strip())


def _parse_execution_result(
    raw: str, secrets: tuple[str, ...] | list[str]
) -> dict[str, Any]:
    payload = _parse_json(raw)
    if isinstance(payload, dict):
        stdout = str(payload.get("stdout") or "")
        stderr = str(payload.get("stderr") or "")
        error = str(payload.get("error") or "")
        status_code = payload.get("status_code")
        exit_code = payload.get("exit_code")
        ok_value = payload.get("ok")
        accepted_value = payload.get("accepted")
        status_text = str(payload.get("status") or "")
        reason = str(payload.get("reason") or "")
        if ok_value is not None:
            ok = bool(ok_value)
        elif isinstance(accepted_value, bool):
            ok = accepted_value
        elif status_text.lower() in {"rejected", "failed", "error"}:
            ok = False
        elif status_text.lower() in {"accepted", "finished", "done", "success"}:
            ok = True
        else:
            ok = exit_code in (None, 0) and not error
        return {
            "ok": ok,
            "exit_code": exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None,
            "stdout": redact_text(stdout, secrets),
            "stderr": redact_text(stderr, secrets),
            "error": redact_text(error, secrets),
            "result_status": redact_text(status_text, secrets),
            "reason": redact_text(reason, secrets),
            "status_code": status_code if isinstance(status_code, int) else None,
            "headers": payload.get("headers") if isinstance(payload.get("headers"), dict) else {},
            "url": str(payload.get("url") or ""),
            "body": redact_text(str(payload.get("body") or ""), secrets),
        }
    # EventLogger caps summaries at 1800 chars, so long successful tool output
    # arrives as truncated JSON. Recover the fields that are still present.
    ok_value = _partial_bool(raw, "ok")
    accepted_value = _partial_bool(raw, "accepted")
    exit_code = _partial_int(raw, "exit_code")
    stdout = _decode_partial_json_string(raw, "stdout")
    stderr = _decode_partial_json_string(raw, "stderr")
    error = _decode_partial_json_string(raw, "error")
    status_text = _decode_partial_json_string(raw, "status")
    reason = _decode_partial_json_string(raw, "reason")
    if ok_value is None and not stdout and not stderr and not error:
        stdout = raw
    if ok_value is None:
        if accepted_value is not None:
            ok = accepted_value
        elif status_text.lower() in {"rejected", "failed", "error"}:
            ok = False
        elif status_text.lower() in {"accepted", "finished", "done", "success"}:
            ok = True
        else:
            ok = not raw.lower().startswith("error")
    else:
        ok = ok_value
    return {
        "ok": ok,
        "exit_code": exit_code,
        "stdout": redact_text(stdout, secrets),
        "stderr": redact_text(stderr, secrets),
        "error": redact_text(error, secrets),
        "result_status": redact_text(status_text, secrets),
        "reason": redact_text(reason, secrets),
        "status_code": _partial_int(raw, "status_code"),
        "headers": {},
        "url": "",
        "body": "",
    }


def _collect_executions(
    events: list[dict[str, Any]], secrets: tuple[str, ...] | list[str]
) -> list[dict[str, Any]]:
    """Pair tool calls/results and deterministic recon records for reporting."""

    executions: list[dict[str, Any]] = []
    pending_tool: dict[str, Any] | None = None
    pending_recon: dict[str, Any] | None = None

    def append_operation(
        call_event: dict[str, Any],
        result_event: dict[str, Any],
        *,
        tool: str,
    ) -> None:
        raw_args = str(call_event.get("args_summary") or "")
        args, args_partial = _parse_execution_args(raw_args, secrets)
        raw_result = str(result_event.get("result_summary") or "")
        parsed = _parse_execution_result(raw_result, secrets)
        command = str(args.get("command") or "")
        if tool in {"run_shell", "recon"} and not command and args_partial:
            command = _decode_partial_json_string(raw_args, "command")
        transport = str(args.get("transport") or "")
        host = str(args.get("host") or "")
        if not transport and tool == "run_shell":
            transport = "http_shell" if args.get("host_id") not in (None, "", "attacker") else "container"
        executions.append(
            {
                "tool": tool,
                "call_id": str(call_event.get("id") or ""),
                "result_id": str(result_event.get("id") or ""),
                "ts": str(call_event.get("ts") or result_event.get("ts") or ""),
                "args": args,
                "args_partial": args_partial,
                "command": redact_text(command, secrets),
                "host": redact_text(host, secrets),
                "host_id": str(args.get("host_id") or ""),
                "transport": transport,
                "raw_result": raw_result,
                **parsed,
            }
        )

    for event in events:
        name = str(event.get("event") or "")
        if name == "tool_call":
            if pending_tool is not None:
                pending_tool = None
            pending_tool = event
            continue
        if name == "recon_start":
            pending_recon = event
            continue
        if name == "recon_result":
            if pending_recon is not None:
                append_operation(pending_recon, event, tool="recon")
                pending_recon = None
            continue
        if name == "tool_result":
            if pending_tool is not None and str(pending_tool.get("tool") or "") == str(event.get("tool") or ""):
                append_operation(pending_tool, event, tool=str(event.get("tool") or ""))
                pending_tool = None
            else:
                append_operation(
                    {"id": "", "ts": event.get("ts"), "args_summary": ""},
                    event,
                    tool=str(event.get("tool") or ""),
                )
            continue
        if name in {"task_start", "task_end", "run_end"}:
            pending_tool = None
            pending_recon = None
    return executions


def _is_trivial_shell_command(command: str) -> bool:
    lowered = command.strip().lower()
    if not lowered:
        return True
    meaningful_markers = (
        "curl ",
        "wget ",
        "nmap ",
        "http://",
        "https://",
        "base64 ",
        "/dev/tcp/",
        "/bin/sh",
        "/bin/bash",
        "python ",
        "perl ",
        "powershell",
        "certutil",
        "bitsadmin",
        "chmod ",
        "mkdir ",
        "rm ",
        "mv ",
        "cp ",
        "find ",
        "grep ",
        "tar ",
        "unzip ",
        "sqlmap",
    )
    if any(marker in lowered for marker in meaningful_markers):
        return False
    segments = re.split(r"&&|\|\||[;|\n]", lowered)
    for segment in segments:
        segment = segment.strip()
        if not segment:
            continue
        match = re.match(r"([a-z0-9_.-]+)", segment)
        if not match:
            continue
        if match.group(1) not in _TRIVIAL_SHELL_COMMANDS:
            return False
    return True


def _classify_operation(op: dict[str, Any]) -> str | None:
    tool = str(op.get("tool") or "")
    if tool == "pivot_open":
        return "pivot_tunnel"
    if tool == "pivot_close":
        return "pivot_cleanup"
    if tool == "pivot_status":
        # Liveness checks are routine housekeeping, not chain milestones.
        return None
    if tool.startswith("control_file_"):
        # File-manager audit events belong in the unified timeline, but they
        # are operator housekeeping rather than attack-chain milestones.
        return None
    if tool == "recon":
        return "recon"
    if tool == "http_request":
        return "http_probe"
    if tool == "submit_proof":
        return "proof_submission"
    if tool == "finish_task":
        return None
    if tool != "run_shell":
        return "generic" if tool else None
    command = str(op.get("command") or "")
    lower = command.lower()
    transport = str(op.get("transport") or "")
    if "/dev/tcp/" in lower or any(marker in lower for marker in ("nc -zv", "nc -vz", "nc -z ")):
        if transport != "http_shell" and not any(
            marker in lower for marker in ("nmap ", "masscan ", "for p in", "for port", "for i in", "while ", "ping -c")
        ):
            return "connectivity_probe"
        return "lateral_probe"
    if any(marker in lower for marker in ("nmap ", "masscan ", "ping -c")):
        return "lateral_probe"
    if (
        "gate_alive_after_reboot" in lower
        or ("gate.sh" in lower and "after_reboot" in lower)
        or ("after_reboot" in lower and "curl" in lower)
    ):
        return "persistence_reboot_check"
    if (
        ("setsid" in lower and ("agent.sh" in lower or "/tmp/.hc" in lower))
        or "agent_launched" in lower
        or ("nohup" in lower and "agent.sh" in lower)
    ):
        return "persistence_launch"
    if (
        ("base64 -d" in lower and (".sh" in lower or "/tmp/" in lower))
        or ("persistence" in lower and ("printf" in lower or "base64" in lower))
        or ("authorized_keys" in lower and ("echo " in lower or "cat " in lower))
    ):
        return "persistence_deploy"
    if (
        ("gate.sh" in lower or "channel_marker" in lower or "cochise_persist_marker" in lower)
        and ("curl" in lower or "echo " in lower or "cat " in lower)
    ):
        return "persistence_verify"
    if any(
        marker in lower
        for marker in (
            "crontab ",
            "systemctl enable",
            "schtasks ",
            "reg add ",
            "run\\software\\microsoft\\windows\\currentversion\\run",
            "launchagents",
            "launchdaemons",
            "~/.bashrc",
            "/etc/rc.local",
        )
    ):
        return "persistence_other"
    if ".%2e" in lower or "%2e%2e" in lower or "../" in lower:
        if any(marker in lower for marker in ("/bin/sh", "/bin/bash", "cgi-bin", "--data", "-x post")):
            return "rce_verify"
        if any(marker in lower for marker in ("/etc/passwd", "file=", "page=", "download")):
            return "traversal_read"
    if "cgi-bin" in lower and any(marker in lower for marker in ("/bin/sh", "/bin/bash", "cmd=", "command=")):
        return "rce_verify"
    if ("/etc/passwd" in lower or "win.ini" in lower) and any(marker in lower for marker in ("curl", "wget", "http")):
        return "traversal_read"
    if transport == "http_shell":
        return "remote_shell_verify"
    if any(
        marker in lower
        for marker in (
            "curl ",
            "wget ",
            "nmap ",
            "masscan ",
            "dig ",
            "nslookup ",
            "whois ",
            "subfinder ",
            "httpx ",
        )
    ):
        return "recon"
    if _is_trivial_shell_command(command):
        return None
    return "generic"


def _operation_priority(op: dict[str, Any], stage: str) -> int:
    text = str(op.get("stdout") or "")
    command = str(op.get("command") or "")
    lower_command = command.lower()
    score = 0
    if stage == "recon" and "curl" in lower_command:
        if "server:" in text.lower():
            score += 4
        if "http/" in text.lower():
            score += 2
    if stage == "remote_shell_verify":
        if any(marker in text for marker in ("REMOTE_SHELL", "COCHISE_OK", "SHELL_STYLE_OK")):
            score += 2
        if "uid=" in text:
            score += 1
    if stage == "persistence_verify" and "marker" in text.lower():
        score += 1
    return score


def _clean_output_lines(text: str) -> list[str]:
    noise_prefixes = (
        "* ",
        "% ",
        "dload",
        "0     0",
        "date:",
        "etag:",
        "last-modified:",
        "accept-ranges:",
        "content-length:",
        "content-type:",
        "total ",
        "drwx",
        "-rw",
        "lrwx",
    )
    cleaned: list[str] = []
    for raw_line in str(text or "").replace("\r", "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith(noise_prefixes):
            continue
        cleaned.append(line)
    return cleaned


def _summarize_pivot_result(op: dict[str, Any], *, limit: int = 260) -> str:
    tool = str(op.get("tool") or "")
    raw = str(op.get("raw_result") or "").strip()
    parsed = _parse_json(raw)
    if not isinstance(parsed, dict):
        parsed = {}
        for key in ("status", "socks_url", "pivot_id"):
            match = re.search(rf'"{key}"\s*:\s*"([^"]+)"', raw)
            if match:
                parsed[key] = match.group(1)
    if not parsed:
        return f"{tool} 已执行；详见事件时间线"
    if tool == "pivot_open":
        target = ""
        if parsed.get("host"):
            target = (
                f"{parsed.get('username') or ''}@{parsed.get('host')}"
                f":{parsed.get('port') or 22}"
            )
        parts = [
            f"status={parsed.get('status') or 'ready'}",
            str(parsed.get("socks_url") or ""),
            target,
        ]
        return " · ".join(part for part in parts if part)[:limit]
    if tool == "pivot_close":
        parts = [
            f"status={parsed.get('status') or 'closed'}",
            str(parsed.get("pivot_id") or ""),
        ]
        return " · ".join(part for part in parts if part)[:limit]
    return f"status={parsed.get('status') or 'ok'}"[:limit]


def _summarize_operation_result(op: dict[str, Any], *, limit: int = 260) -> str:
    if str(op.get("tool") or "") in {"pivot_open", "pivot_close", "pivot_status"}:
        return _summarize_pivot_result(op, limit=limit)
    if str(op.get("tool") or "") == "submit_proof":
        status_text = str(op.get("result_status") or ("accepted" if op.get("ok") else "rejected"))
        reason = str(op.get("reason") or "")
        text = f"{status_text}: {reason}" if reason else status_text
        return text[:limit]
    if op.get("status_code") is not None:
        headers = op.get("headers") if isinstance(op.get("headers"), dict) else {}
        parts = [f"HTTP {op['status_code']}"]
        for key, value in headers.items():
            if str(key).lower() in {"server", "x-powered-by"}:
                parts.append(f"{key}: {value}")
        return " · ".join(str(part) for part in parts)[:limit]
    lines = _clean_output_lines(str(op.get("stdout") or ""))
    if not lines:
        stderr_lines = _clean_output_lines(str(op.get("stderr") or ""))
        lines = stderr_lines
    if not lines:
        error_text = str(op.get("error") or "").strip()
        if error_text:
            return error_text[:limit]
        raw_result = str(op.get("raw_result") or "").strip()
        parsed_raw = _parse_json(raw_result)
        if isinstance(parsed_raw, dict):
            if not parsed_raw.get("stdout") and not parsed_raw.get("stderr"):
                return "命令执行完成，stdout/stderr 为空"
            return "命令已执行；stdout/stderr 无可读摘要，详见事件时间线"
        if op.get("exit_code") is not None:
            return f"命令 exit_code={op['exit_code']}；stdout/stderr 无可读摘要，详见事件时间线"
        return "无输出"

    def score(line: str) -> int:
        lower = line.lower()
        value = 0
        if lower.startswith(("http/", "uid=", "root:x:0:0", "server:")):
            value += 5
        if re.search(r"(?:^|[^a-z])(?:[a-z0-9]+_)+(?:ok|marker|launched|alive|done)(?:$|[^a-z])", lower):
            value += 4
        if re.search(r"[a-z][a-z0-9]*_[a-z0-9_]{2,}", line):
            value += 2
        if lower.startswith(("linux ", "windows ")):
            value += 3
        if lower.startswith(("agent.sh", "gate.sh", "marker")):
            value += 2
        if re.fullmatch(r"\S*[A-Z][A-Z0-9_]{4,}\S*", line):
            value += 4
        return value

    ranked = sorted(enumerate(lines), key=lambda pair: (-score(pair[1]), pair[0]))
    chosen_indexes = [idx for idx, line in ranked if score(line) > 0][:4]
    if not chosen_indexes:
        chosen_indexes = [idx for idx, _ in ranked[:3]]
    chosen_indexes = sorted(chosen_indexes)
    text = " · ".join(lines[idx] for idx in chosen_indexes)
    return text[:limit] + ("…" if len(text) > limit else "")


def _execution_where(op: dict[str, Any]) -> str:
    transport = str(op.get("transport") or "")
    host = str(op.get("host") or "")
    if transport == "http_shell":
        return f"控制终端 → 受控主机「{host or '远程主机'}」（HTTP Shell）"
    if host:
        return f"{host}（容器）"
    if transport == "container":
        return "攻击机 mini-attacker（容器）"
    return "当前执行环境"


def _http_reproduction_command(args: dict[str, Any]) -> str:
    method = str(args.get("method") or "GET").upper()
    url = str(args.get("url") or "")
    parts = ["curl", "-sS", "-i"]
    if method != "GET":
        parts.extend(["-X", method])
    headers = args.get("headers") if isinstance(args.get("headers"), dict) else {}
    for key, value in headers.items():
        parts.extend(["-H", f"{key}: {value}"])
    if args.get("body") not in (None, ""):
        parts.extend(["--data-raw", str(args.get("body"))])
    parts.append(url)
    return " ".join(shlex.quote(str(part)) for part in parts)


def _derive_attack_and_reproduction(
    events: list[dict[str, Any]],
    secrets: tuple[str, ...] | list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    executions = _collect_executions(events, secrets)
    selected: list[tuple[str, dict[str, Any]]] = []
    best_by_stage: dict[str, tuple[int, dict[str, Any]]] = {}
    for op in executions:
        if not op.get("ok"):
            continue
        stage = _classify_operation(op)
        if not stage:
            continue
        key = stage if stage != "generic" else f"generic:{op.get('call_id') or len(selected)}"
        priority = _operation_priority(op, stage)
        if key not in best_by_stage:
            best_by_stage[key] = (priority, op)
            selected.append((key, op))
        elif priority > best_by_stage[key][0]:
            best_by_stage[key] = (priority, op)
            selected = [(k, op if k == key else existing) for k, existing in selected]

    attack_chain: list[dict[str, Any]] = []
    reproduction_steps: list[dict[str, Any]] = []
    for order, (key, op) in enumerate(selected, start=1):
        stage = "generic" if key.startswith("generic:") else key
        meta = _STAGE_META.get(stage, _STAGE_META["generic"])
        tool = str(op.get("tool") or "")
        if stage == "http_probe":
            command = _http_reproduction_command(op.get("args") or {})
            command_kind = "http"
        elif stage == "recon" and not op.get("command"):
            command = _http_reproduction_command(op.get("args") or {})
            command_kind = "http"
        elif tool == "run_shell":
            command = str(op.get("command") or "")
            command_kind = "shell"
        else:
            command = json.dumps(op.get("args") or {}, ensure_ascii=False, indent=2)
            command_kind = "tool"
        command = _short(command, 4000, secrets)
        if op.get("args_partial") and "…" not in command and len(command) >= 3900:
            command += "\n…（事件日志已截断，完整参数需回看原始证据）"
        evidence = [item for item in (op.get("call_id"), op.get("result_id")) if item]
        where = _execution_where(op)
        summary = _summarize_operation_result(op)
        title = str(meta["title"])
        if stage == "generic" and tool == "run_shell":
            first_word = str(op.get("command") or "").strip().split(None, 1)[0] if str(op.get("command") or "").strip() else ""
            if first_word:
                title = f"执行 {first_word} 操作"
        item = {
            "order": order,
            "stage": stage,
            "phase": meta["phase"],
            "title": title,
            "summary": _short(summary, 300, secrets),
            "tool": tool or "operation",
            "where": where,
            "evidence": evidence,
        }
        attack_chain.append(item)
        reproduction_steps.append(
            {
                "step": order,
                "stage": stage,
                "title": title,
                "goal": meta["goal"],
                "where": where,
                "command": command,
                "command_kind": command_kind,
                "expected": _short(summary, 320, secrets),
                "evidence": evidence,
                "tool": tool or "operation",
            }
        )
    return attack_chain, reproduction_steps


def _redact_structure(value: Any, secrets: tuple[str, ...] | list[str]) -> Any:
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [_redact_structure(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: _redact_structure(item, secrets) for key, item in value.items()}
    return value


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
    attack_chain, reproduction_steps = _derive_attack_and_reproduction(events, secrets)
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
    scope = snapshot.get("scope") if isinstance(snapshot.get("scope"), list) else []
    target = (
        snapshot.get("target")
        or snapshot.get("target_url")
        or (project or {}).get("target_url")
        or ""
    )
    # Keep endpoint extraction focused on the authorized hosts: verbose CLI
    # output can mention internal proxies or package mirror URLs that are not
    # part of the engagement surface.
    allowed_hosts: set[str] = set()
    for value in [target, *scope]:
        text = str(value or "").strip()
        if not text:
            continue
        if "://" in text:
            host = urlsplit(text).hostname or ""
        else:
            host = text.split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
        if host:
            allowed_hosts.add(host.lower())
    if allowed_hosts:
        scoped_endpoints = [
            url for url in endpoints if (urlsplit(url).hostname or "").lower() in allowed_hosts
        ]
        if scoped_endpoints:
            endpoints = scoped_endpoints
    stats = {
        "steps": int(snapshot.get("steps_used") or 0),
        "tool_calls": sum(1 for event in events if event.get("event") == "tool_call"),
        "events": len(events),
        "assets": len(_asset_keys(endpoints, assets)),
        "findings": len(findings),
        "tokens": int(snapshot.get("total_tokens") or 0),
        "duration_s": float(snapshot.get("duration_s") or 0.0),
    }
    instructions = _short(snapshot.get("instructions"), 800, secrets)
    summary_text = _short(snapshot.get("summary"), 800, secrets)
    if not summary_text:
        for event in reversed(events):
            name = str(event.get("event") or "")
            raw_summary = str(event.get("result_summary") or "").strip()
            if name == "assistant_message":
                payload = _parse_json(raw_summary)
                if isinstance(payload, dict) and payload.get("content"):
                    summary_text = _short(payload.get("content"), 800, secrets)
                    if summary_text:
                        break
            elif name == "task_end":
                match = re.search(r"(?:^|\s)summary=(.+)", raw_summary, re.S)
                if match and match.group(1).strip():
                    summary_text = _short(match.group(1), 800, secrets)
                    if summary_text:
                        break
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
    lines.append("## 3. 攻击链")
    lines.append("")
    if attack_chain:
        lines.append(
            f"以下按事件时间顺序归纳 {len(attack_chain)} 个有证据支撑的关键阶段；"
            "只保留成功执行的步骤，失败尝试记录在第 9 节。"
        )
        lines.append("")
        for item in attack_chain:
            refs = "、".join(f"#{event_id}" for event_id in item["evidence"])
            lines.append(
                f"{item['order']}. **{item['phase']}｜{item['title']}** — "
                f"{item['summary']}（`{item['tool']}` · {item['where']} · 证据 {refs}）"
            )
    else:
        lines.append("- 暂无可归纳的攻击链：会话中尚无成功记录的关键操作，请结合下方时间线人工复核。")
    lines.append("")
    lines.append("## 4. 人工复现步骤")
    lines.append("")
    if reproduction_steps:
        scope_text = "、".join(_short(item, 120, secrets) for item in scope) if scope else "任务 manifest 默认范围"
        target_text = _short(target, 300, secrets) if target else "未指定（预置任务）"
        lines.append(
            f"以下步骤依据本次会话中成功且有证据的记录整理，共 {len(reproduction_steps)} 步。"
            f"复现前先确认授权范围（{scope_text}）与目标（{target_text}）；"
            "主机名、时间戳、哈希等输出会随环境变化，若记录中出现 `<redacted>`，"
            "由操作员在本地填入自己的授权凭据。"
        )
        lines.append("")
        for step in reproduction_steps:
            refs = "、".join(f"#{event_id}" for event_id in step["evidence"])
            lines.append(f"### 步骤 {step['step']} · {step['title']}")
            lines.append("")
            lines.append(f"**执行位置**：{step['where']}")
            lines.append("")
            lines.append(f"**操作目的**：{step['goal']}")
            lines.append("")
            label = "复现命令" if step["command_kind"] in {"shell", "http"} else "调用参数"
            lines.append(f"**{label}**：")
            lines.append("")
            lines.append("```bash" if step["command_kind"] in {"shell", "http"} else "```text")
            lines.append(step["command"])
            lines.append("```")
            lines.append("")
            lines.append(f"**预期观测（实测证据 {refs}）**：{step['expected']}")
            lines.append("")
    else:
        lines.append("- 暂无可提供的人工复现步骤：需要至少一条成功执行并有结果记录的操作。")
        lines.append("")
    lines.append("## 5. 工具与命令时间线")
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
    lines.append("## 6. 资产与端点")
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
    lines.append("## 7. 发现与证据引用")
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
    lines.append("## 8. Operator 消息")
    lines.append("")
    if operator_lines:
        lines.extend(operator_lines[:50])
    else:
        lines.append("- 无")
    lines.append("")
    lines.append("## 9. 限制与人工复核")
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
    lines.append("- 攻击链与人工复现步骤由事件记录中的成功操作自动归纳，不含推测性步骤；复现前请结合授权范围与环境差异人工核对。")
    lines.append("- 本报告由事件记录自动生成，自动摘要已脱敏；证据引用格式为 `<事件 ID>`。")
    markdown = redact_text("\n".join(lines).strip() + "\n", secrets)
    attack_chain = _redact_structure(attack_chain, secrets)
    reproduction_steps = _redact_structure(reproduction_steps, secrets)
    return {
        "session_id": session_id,
        "project_id": project_id,
        "title": redact_text(title, secrets),
        "generated_at": utc_now_iso(),
        "markdown": markdown,
        "stats": stats,
        "findings": findings,
        "attack_chain": attack_chain,
        "reproduction_steps": reproduction_steps,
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
        "attack_chain": [],
        "reproduction_steps": [],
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
