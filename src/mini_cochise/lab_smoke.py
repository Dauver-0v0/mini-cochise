"""Smoke test for the VM target, host attacker container and isolation (S3)."""

from __future__ import annotations

import re
import time

from pydantic import Field

from .lab import VmLabEnvironment
from .models import StrictModel


class LabSmokeReport(StrictModel):
    target_vm: str
    target_host: str
    web_port: int
    attacker_container: str
    attacker_running: bool
    web_healthy: bool
    web_status_code: int | None = None
    nmap_ok: bool = False
    nmap_summary: str = ""
    intranet_port: int
    intranet_blocked: bool = False
    healthy: bool = False
    duration_s: float = Field(default=0.0, ge=0)


def run_lab_smoke(
    env: VmLabEnvironment,
    *,
    timeout_s: float | None = None,
    nmap_timeout_s: float = 30.0,
) -> LabSmokeReport:
    started = time.monotonic()
    status = env.start(timeout_s=timeout_s)
    nmap_result = env.run_nmap(timeout_s=nmap_timeout_s)
    port_pattern = re.compile(rf"\b{env.config.web_port}/tcp\s+open\b")
    nmap_ok = nmap_result.exit_code == 0 and port_pattern.search(nmap_result.stdout) is not None
    summary_line = ""
    for line in nmap_result.stdout.splitlines():
        if f"{env.config.web_port}/tcp" in line:
            summary_line = line.strip()
            break
    if not summary_line and not nmap_ok:
        summary_line = (nmap_result.stderr or nmap_result.stdout).strip().splitlines()[-1] if (nmap_result.stderr or nmap_result.stdout).strip() else ""
    intranet_blocked = env.is_intranet_blocked()
    healthy = bool(
        status.attacker_running
        and status.web_healthy
        and nmap_ok
        and intranet_blocked
    )
    report = LabSmokeReport(
        target_vm=f"{env.config.target_host}:{env.config.web_port}",
        target_host=env.config.target_host,
        web_port=env.config.web_port,
        attacker_container=env.config.attacker_container,
        attacker_running=status.attacker_running,
        web_healthy=status.web_healthy,
        web_status_code=status.web_status_code,
        nmap_ok=nmap_ok,
        nmap_summary=summary_line,
        intranet_port=env.config.intranet_port,
        intranet_blocked=intranet_blocked,
        healthy=healthy,
        duration_s=round(time.monotonic() - started, 3),
    )
    env.log.write(
        "lab_smoke",
        network="attacker->target",
        tool="curl,nmap",
        result="pass" if healthy else "fail",
        duration=report.duration_s,
        detail=report.model_dump(exclude={"duration_s"}),
    )
    return report


def format_lab_smoke(report: LabSmokeReport) -> str:
    web_line = "healthy" if report.web_healthy else "unhealthy"
    if report.web_status_code is not None:
        web_line += f" (HTTP {report.web_status_code})"
    nmap_line = "open" if report.nmap_ok else "not open"
    if report.nmap_summary:
        nmap_line += f" — {report.nmap_summary}"
    intranet_line = "blocked" if report.intranet_blocked else "REACHABLE"
    lines = [
        f"Target VM : {report.target_vm}",
        f"Attacker  : {report.attacker_container} (running={report.attacker_running})",
        f"Web       : {web_line}",
        f"Nmap      : {nmap_line}",
        f"Intranet direct from attacker (port {report.intranet_port}): {intranet_line}",
        f"Result    : {'PASS' if report.healthy else 'FAIL'}",
    ]
    return "\n".join(lines)
