#!/usr/bin/env python3
"""Build the Windows "green full offline" release.

The archive bundles a portable CPython runtime, Python dependencies, the
pre-built web UI, the native Windows tools (Nmap, sqlmap, ffuf, curl), and
launchers.  Users unpack the ZIP and run Start-MiniCochise.cmd; Docker, uv,
Node/npm and a system Python installation are not required.

The generated release is intentionally ignored by git (/release/).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_NMAP = Path(r"C:\Program Files (x86)\Nmap")
DEFAULT_FFUF = Path(r"H:\Tool\Red_Security_Agent\security-tools\portable\ffuf")
DEFAULT_SQLMAP = Path(r"H:\Tool\Red_Security_Agent\security-tools\portable\sqlmap")
DEFAULT_CURL = Path(r"C:\Windows\System32\curl.exe")


def _version_from_pyproject() -> str:
    for line in (ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("version") and "=" in line:
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("could not read project version")


def _ignore_bytecode(_directory: str, names: list[str]) -> set[str]:
    ignored = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
    return {name for name in names if name in ignored or name.endswith((".pyc", ".pyo"))}


def _copy_tree(source: Path, target: Path, *, ignore_bytecode: bool = True) -> None:
    if not source.is_dir():
        raise SystemExit(f"required directory is missing: {source}")
    shutil.copytree(
        source,
        target,
        ignore=_ignore_bytecode if ignore_bytecode else None,
        dirs_exist_ok=True,
    )


def _copy_file(source: Path, target: Path) -> None:
    if not source.is_file():
        raise SystemExit(f"required file is missing: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _portable_python_root() -> Path:
    candidate = Path(sys.base_prefix)
    if (candidate / "python.exe").is_file() and (candidate / "Lib").is_dir():
        return candidate
    raise SystemExit(
        "could not locate the uv-managed standalone CPython from sys.base_prefix"
    )


def _copy_python_runtime(stage: Path, *, with_dev_packages: bool) -> None:
    base = _portable_python_root()
    runtime = stage / "runtime" / "python"
    runtime.mkdir(parents=True, exist_ok=True)
    for item in base.iterdir():
        # Tcl/Tk and include/libs are not needed by the headless web service.
        if item.name.lower() in {"tcl", "include", "libs", "idlelib", "ensurepip"}:
            continue
        target = runtime / item.name
        if item.is_dir():
            shutil.copytree(item, target, ignore=_ignore_bytecode, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)
    site_source = ROOT / ".venv" / "Lib" / "site-packages"
    if not site_source.is_dir():
        raise SystemExit(f"missing installed dependencies: {site_source}")
    site_target = runtime / "Lib" / "site-packages"
    site_target.mkdir(parents=True, exist_ok=True)

    def ignore_site(directory: str, names: list[str]) -> set[str]:
        ignored = _ignore_bytecode(directory, names)
        rel = Path(directory).resolve()
        if rel == site_source.resolve():
            ignored |= {
                "_editable_impl_mini_cochise.pth",
                "_virtualenv.pth",
                "__editable___mini_cochise_0_6_4_finder.py",
                "__editable___mini_cochise_0_6_4_finder.pyc",
            }
            if not with_dev_packages:
                for name in names:
                    lower = name.lower()
                    if (
                        lower in {"pytest", "_pytest", "pluggy"}
                        or lower.startswith(("pytest-", "pluggy-"))
                    ):
                        ignored.add(name)
        return ignored

    shutil.copytree(
        site_source,
        site_target,
        ignore=ignore_site,
        dirs_exist_ok=True,
    )
    for leftover in site_target.glob("*.pth"):
        if leftover.name.startswith("_editable") or leftover.name == "_virtualenv.pth":
            leftover.unlink(missing_ok=True)


def _copy_nmap(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    # Keep the CLI engine, NSE runtime/data and third-party notices.  Drop the
    # obsolete Zenmap GUI payload (py2exe) and installers.
    skip_dirs = {"py2exe"}
    skip_files = {
        "zenmap.exe",
        "zenmap.pyc",
        "uninstall.exe",
        "zenmap_readme",
        "ndiff.exe",
        "ndiff_readme",
        "nmap_performance.reg",
        "changelog",
    }
    for item in source.iterdir():
        if item.is_dir():
            if item.name.lower() in skip_dirs:
                continue
            shutil.copytree(item, target / item.name, dirs_exist_ok=True)
        elif item.name.lower() not in skip_files:
            shutil.copy2(item, target / item.name)


def _copy_sqlmap(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in ("sqlmap.py", "sqlmapapi.py", "sqlmap.conf", "sqlmapapi.yaml", "LICENSE", "README.md"):
        item = source / name
        if item.is_file():
            shutil.copy2(item, target / name)
    for dname in ("lib", "plugins", "tamper", "data", "thirdparty", "extra"):
        item = source / dname
        if item.is_dir():
            shutil.copytree(item, target / dname, ignore=_ignore_bytecode, dirs_exist_ok=True)


def _copy_native_tools(stage: Path, args: argparse.Namespace) -> dict[str, str]:
    tools = stage / "tools"
    nmap_dir = Path(args.nmap)
    ffuf_dir = Path(args.ffuf)
    sqlmap_dir = Path(args.sqlmap)
    curl = Path(args.curl)
    _copy_nmap(nmap_dir, tools / "nmap")
    _copy_file(ffuf_dir / "ffuf.exe", tools / "ffuf" / "ffuf.exe")
    _copy_file(ffuf_dir / "LICENSE", tools / "ffuf" / "LICENSE")
    if (ffuf_dir / "README.md").is_file():
        _copy_file(ffuf_dir / "README.md", tools / "ffuf" / "README.md")
    _copy_sqlmap(sqlmap_dir, tools / "sqlmap")
    _copy_file(curl, tools / "curl" / "curl.exe")
    bindir = tools / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    (bindir / "sqlmap.cmd").write_text(
        '@echo off\r\n"%~dp0..\\..\\runtime\\python\\python.exe" "%~dp0..\\sqlmap\\sqlmap.py" %*\r\n',
        encoding="ascii",
    )
    (bindir / "sqlmapapi.cmd").write_text(
        '@echo off\r\n"%~dp0..\\..\\runtime\\python\\python.exe" "%~dp0..\\sqlmap\\sqlmapapi.py" %*\r\n',
        encoding="ascii",
    )
    # Do not execute freshly staged native binaries during packaging: Nmap's
    # Windows executable can wait for console/service initialization when its
    # stdin is a pipe.  Versions are verified separately by the smoke test.
    return {
        "nmap": "Nmap CLI (tools\\nmap\\nmap.exe)",
        "ffuf": "ffuf CLI (tools\\ffuf\\ffuf.exe)",
        "sqlmap": "sqlmap (tools\\bin\\sqlmap.cmd via bundled Python)",
        "curl": "curl.exe (tools\\curl\\curl.exe)",
    }


def _write_templates(stage: Path, version: str, tool_versions: dict[str, str]) -> None:
    start_ps1 = r'''param(
    [int]$Port = 9167,
    [switch]$NoBrowser,
    [switch]$NoShell
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$runtime = Join-Path $root "runtime\python"
$python = Join-Path $runtime "python.exe"
$tools = Join-Path $root "tools"
$app = Join-Path $root "app"
$data = Join-Path $root "data"
$workspace = Join-Path $data "workspace"
$baseUrl = "http://127.0.0.1:$Port"

if (-not (Test-Path -LiteralPath $python)) {
    Write-Host "[FAIL] Bundled Python runtime is missing: $python" -ForegroundColor Red
    exit 1
}
New-Item -ItemType Directory -Path $data -Force | Out-Null
New-Item -ItemType Directory -Path $workspace -Force | Out-Null

# Portable, host-only execution mode.  No Docker/uv/Node/Python installation
# is needed.  This is an explicit green-build boundary, not container isolation.
$env:MINI_COCHISE_EXECUTION_MODE = "host"
$env:MINI_COCHISE_DATA_DIR = $data
$env:MINI_COCHISE_HOST_WORKSPACE = $workspace
$env:MINI_COCHISE_ALLOW_HOST_SHELL = if ($NoShell) { "0" } else { "1" }
$env:MINI_COCHISE_PER_SESSION_RUNTIME = "0"
$env:MINI_COCHISE_HOST_CURL = Join-Path $tools "curl\curl.exe"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUTF8 = "1"
$env:PYTHONPATH = Join-Path $app "src"
$env:PATH = @(
    $runtime,
    (Join-Path $tools "bin"),
    (Join-Path $tools "nmap"),
    (Join-Path $tools "ffuf"),
    (Join-Path $tools "sqlmap"),
    (Join-Path $tools "curl"),
    $env:PATH
) -join ";"

function Get-Health {
    try {
        $h = Invoke-RestMethod -Uri "$baseUrl/api/health" -TimeoutSec 2
        return ($h.status -eq "ok" -and $h.service -eq "mini-cochise-api")
    } catch {
        return $false
    }
}

if (Get-Health) {
    Write-Host "[OK] Mini Cochise is already running at $baseUrl" -ForegroundColor Green
    if (-not $NoBrowser) { Start-Process $baseUrl }
    exit 0
}

$listener = $null
try {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
    $listener.Start()
} catch {
    Write-Host "[FAIL] Port $Port is unavailable: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "       Retry with -Port 9177 or stop the process using $Port." -ForegroundColor Yellow
    exit 1
} finally {
    if ($listener) { $listener.Stop() }
}

$stdout = Join-Path $data "server.out.log"
$stderr = Join-Path $data "server.err.log"
$argumentList = @("-m", "mini_cochise.cli", "serve", "--host", "127.0.0.1", "--port", [string]$Port)
$process = Start-Process -FilePath $python -ArgumentList $argumentList -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru

$deadline = (Get-Date).AddSeconds(45)
$healthy = $false
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if ($process.HasExited) { break }
    if (Get-Health) { $healthy = $true; break }
}
if (-not $healthy) {
    Write-Host "[FAIL] Backend did not become healthy. See $stderr" -ForegroundColor Red
    if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue }
    exit 1
}
Set-Content -LiteralPath (Join-Path $data "server.pid") -Value $process.Id -Encoding ASCII
Write-Host ""
Write-Host "Mini Cochise $version - GREEN FULL OFFLINE is running" -ForegroundColor Green
Write-Host "  UI / API : $baseUrl/"
Write-Host "  Mode     : host-native (no Docker / uv / Node required)"
Write-Host "  Shell    : $(if ($NoShell) { 'disabled (read/HTTP/proof only)' } else { 'Windows PowerShell enabled for this release' })"
Write-Host "  Data     : $data"
Write-Host "  PID      : $($process.Id)"
Write-Host "  Stop     : run Stop-MiniCochise.cmd"
if (-not $NoBrowser) { Start-Process $baseUrl }
exit 0
'''.replace("$version", version)
    (stage / "Start-MiniCochise.ps1").write_text(start_ps1, encoding="utf-8-sig")
    (stage / "Start-MiniCochise.cmd").write_text(
        '@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-MiniCochise.ps1" %*\r\n',
        encoding="ascii",
    )
    stop_ps1 = r'''param()
$ErrorActionPreference = "SilentlyContinue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pidFile = Join-Path $root "data\server.pid"
if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Host "No server.pid found; Mini Cochise is probably not running."
    exit 0
}
$serverPid = [int](Get-Content -LiteralPath $pidFile -Raw)
$proc = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
if ($proc) {
    Stop-Process -Id $serverPid -Force
    Write-Host "Stopped Mini Cochise PID $serverPid"
} else {
    Write-Host "PID $serverPid is not running"
}
Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
exit 0
'''
    (stage / "Stop-MiniCochise.ps1").write_text(stop_ps1, encoding="utf-8-sig")
    (stage / "Stop-MiniCochise.cmd").write_text(
        '@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Stop-MiniCochise.ps1" %*\r\n',
        encoding="ascii",
    )
    readme = f"""# Mini Cochise {version} — 全量离线绿色版（Windows x64）

解压后无需安装 Docker、uv、Node/npm 或系统 Python。双击 `Start-MiniCochise.cmd`，默认打开 `http://127.0.0.1:9167/`。无需管理员权限、首次启动不联网安装依赖。

## 使用

- 启动：`Start-MiniCochise.cmd`（或 `powershell -ExecutionPolicy Bypass -File .\\Start-MiniCochise.ps1 -Port 9167 -NoBrowser`）。
- 停止：`Stop-MiniCochise.cmd`。
- 仅关闭本机 shell（保留 HTTP/read/proof）：`Start-MiniCochise.cmd -NoShell`。
- 模型 API Key/供应商在页面“设置”里配置并保存到本目录 `data\\`（或自行创建 `.env` 后重启）。实时推理仍需网络可达所配置的模型服务。
- 所有日志、项目、报告、Skill、设置都在本目录 `data\\`；备份此目录即可，删除此目录相当于重置数据。移动整个解压目录后重新启动即可继续使用。

## 随包运行时与工具

- 便携 CPython 3.12 x64 + 锁定的 Python 依赖 + 预构建前端（无需 Node）。
- 原生 Windows 工具（离线可用）：
  - Nmap：`tools\\nmap\\nmap.exe` — {tool_versions['nmap']}
  - ffuf：`tools\\ffuf\\ffuf.exe` — {tool_versions['ffuf']}
  - sqlmap：`tools\\sqlmap\\sqlmap.py`（`tools\\bin\\sqlmap.cmd` 包装器）— {tool_versions['sqlmap']}
  - curl：`tools\\curl\\curl.exe` — {tool_versions['curl']}
- 绿色启动器把这些目录放到当前进程 PATH；Agent 的 `run_shell` 是 **Windows PowerShell** 语义，示例：`nmap -sT -Pn -p 80,443 TARGET`、`ffuf -h`、`sqlmap --version`、`curl.exe --version`。

## 必须了解的边界

1. **无 Docker 即无容器隔离**：HTTP/read/proof 仍有应用层 scope、审批、审计；`run_shell` 以启动用户的 Windows 权限直接运行 PowerShell，可读写该用户可访问的资源并直接使用宿主网络。`-NoShell` 可关闭它。不要将此绿色版当作与 Docker 版等价的强隔离沙箱。
2. 全量离线工具指打包与启动离线；实时模型、外部目标访问仍取决于网络。Nmap 的原始 socket/驱动行为受 Windows 权限/防火墙影响；sqlmap 通过随包 Python 运行，部分依赖/环境与 Linux 版可能不同。
3. Docker 型第三方插件、容器态 stdio MCP、lab/VM 控制和 B 类 SSH pivot 在此绿色 host 模式不启用；HTTP MCP 与显式 `runtime=host` 的 stdio MCP 属高级用法，需自行确认可信与适用范围。
4. 仅支持 Windows 10/11 x64。不同 Windows 安全软件对未签名可执行文件可能提示，属分发签名问题，不改变离线功能。

## 第三方许可

Python 运行时附带 PSF LICENSE；Python 依赖的许可证/元数据保留在 `runtime\\python\\Lib\\site-packages\\*.dist-info`。Nmap、ffuf、sqlmap、curl 的许可文件保留在各自 `tools` 子目录；更完整说明见 `THIRD-PARTY-NOTICES.md`。
"""
    (stage / "README-GREEN.md").write_text(readme, encoding="utf-8-sig")
    notices = """# Third-party notices (green full offline bundle)

This package redistributes third-party software. Original license files remain with the components:

- Python 3.12 x64 portable runtime: see `runtime/python/LICENSE.txt` (PSF License).
- Python packages: license files and metadata in `runtime/python/Lib/site-packages/*.dist-info`.
- Nmap: GPLv2/Nmap Public Source License and bundled third-party licenses under `tools/nmap/COPYING`, `tools/nmap/licenses/`, `tools/nmap/3rd-party-licenses.txt`.
- ffuf: MIT, `tools/ffuf/LICENSE`.
- sqlmap: GPLv2, `tools/sqlmap/LICENSE` (local portable copy; included for authorized testing only).
- curl: see `tools/curl/curl.exe --version`; system redistributable curl executable copied from this Windows installation. Its license is curl/MIT-like; refer to upstream curl license text.

No warranty is provided for third-party components. Review each license before external redistribution, especially GPL/sqlmap and Nmap obligations.
"""
    (stage / "THIRD-PARTY-NOTICES.md").write_text(notices, encoding="utf-8-sig")


def build_green_release(
    version: str,
    output_dir: Path,
    args: argparse.Namespace,
) -> tuple[Path, Path, dict[str, str]]:
    if not (ROOT / "web" / "dist" / "index.html").is_file():
        raise SystemExit("web/dist is missing; build the frontend first")
    stage_root = Path(tempfile.mkdtemp(prefix="mini-cochise-green-"))
    stage = stage_root / f"mini-cochise-{version}-green-full"
    try:
        stage.mkdir(parents=True)
        app = stage / "app"
        _copy_tree(ROOT / "src", app / "src")
        _copy_tree(ROOT / "tasks", app / "tasks")
        _copy_tree(ROOT / "configs", app / "configs")
        shutil.copytree(
            ROOT / "web" / "dist",
            app / "web" / "dist",
            ignore=_ignore_bytecode,
            dirs_exist_ok=True,
        )
        # Keep a tiny optional local demo target script as pure Python source.
        if (ROOT / "scripts" / "demo-target.py").is_file():
            _copy_tree(ROOT / "demo", app / "demo")
            _copy_file(ROOT / "scripts" / "demo-target.py", app / "scripts" / "demo-target.py")
        _copy_python_runtime(stage, with_dev_packages=args.include_dev)
        versions = _copy_native_tools(stage, args)
        _write_templates(stage, version, versions)
        output_dir.mkdir(parents=True, exist_ok=True)
        archive = output_dir / f"mini-cochise-{version}-green-full-windows-x64.zip"
        archive.unlink(missing_ok=True)
        with zipfile.ZipFile(
            archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True
        ) as bundle:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(stage_root))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksums = output_dir / "SHA256SUMS-green-full.txt"
        checksums.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
        stats = {
            "archive": str(archive),
            "archive_bytes": archive.stat().st_size,
            "archive_mib": round(archive.stat().st_size / (1024 * 1024), 2),
            "staged_bytes": sum(p.stat().st_size for p in stage.rglob("*") if p.is_file()),
            "staged_files": sum(1 for p in stage.rglob("*") if p.is_file()),
            "sha256": digest,
            "tools": versions,
            "version": version,
        }
        stats_path = output_dir / f"green-release-{version}-build-info.json"
        stats_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
        return archive, checksums, stats
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=_version_from_pyproject())
    parser.add_argument("--output-dir", default=str(ROOT / "release"))
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--include-dev", action="store_true")
    parser.add_argument("--nmap", default=str(DEFAULT_NMAP))
    parser.add_argument("--ffuf", default=str(DEFAULT_FFUF))
    parser.add_argument("--sqlmap", default=str(DEFAULT_SQLMAP))
    parser.add_argument("--curl", default=str(DEFAULT_CURL))
    args = parser.parse_args()
    if not args.skip_build:
        subprocess.run(["npm", "run", "build"], cwd=ROOT / "web", check=True)
    archive, checksums, stats = build_green_release(args.version, Path(args.output_dir), args)
    print(f"green_full_archive: {archive}")
    print(f"green_full_size_mib: {stats['archive_mib']}")
    print(f"green_full_sha256: {stats['sha256']}")
    print(f"green_full_checksums: {checksums}")
    for name, version in stats["tools"].items():
        print(f"tool_{name}: {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
