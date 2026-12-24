# 全量离线绿色 Release 实测记录（0.6.4）

## 1. 产物

- 文件：`release/mini-cochise-0.6.4-green-full-windows-x64.zip`
- 大小：**135,629,066 bytes ≈ 129.35 MiB**
- SHA-256：`4ef3a20f0191c201e74301b8d7eb9d70c6ed0fe88a95a9973d57bfce0c376ab4`
- 构建信息：`release/green-release-0.6.4-build-info.json`；校验文件 `release/SHA256SUMS-green-full.txt`
- 打包命令：`uv run python scripts/package_green_release.py --skip-build`（前端已由 `npm run build` 更新）；无 `--skip-build` 会先构建前端。
- 解压到 `F:\homework\_tmp\mc-green-verify`：**约 366.2 MiB、14,721 个文件**；runtime 约 312.4 MiB，原生工具约 51.8 MiB，app 约 1.9 MiB。

## 2. 包内容

- `runtime\python\`：便携 CPython 3.12.14 x64 + `.venv` 的锁定 site-packages（排除 editable .pth、dev pytest/pluggy 与 pyc）。
- `app\src`、`app\tasks`、`app\configs`、`app\web\dist`、`app\demo`：应用源码/任务/预构建前端/本地 Acme 夹具；不含 Node 或 `node_modules`。
- `tools\nmap`：官方安装的 Windows Nmap CLI/NSE/数据/许可证（剔除 Zenmap 的 py2exe、卸载器等）。
- `tools\ffuf\ffuf.exe`、`tools\sqlmap` + `tools\bin\sqlmap.cmd`、`tools\curl\curl.exe`。
- `Start-MiniCochise.cmd/.ps1`、`Stop-MiniCochise.cmd/.ps1`、`README-GREEN.md`、`THIRD-PARTY-NOTICES.md`。
- 首次启动的数据全部在解压目录 `data\`，不写系统目录/注册表。

## 3. 干净解压启动验证

验证时把调用进程 PATH **裁剪为仅 `C:\Windows\System32;C:\Windows\System32\WindowsPowerShell\v1.0`**（不含 Docker、uv、Node/npm、系统 Python），再运行解压包：

- `Start-MiniCochise.ps1 -Port 9188 -NoBrowser`：退出码 0，输出 `Mini Cochise 0.6.4 - GREEN FULL OFFLINE is running`。
- 服务进程可执行路径为解压目录 `runtime\python\python.exe -m mini_cochise.cli serve --host 127.0.0.1 --port 9188`。
- `/api/health` → `ok`；`/api/settings.api_version=0.6.4`，`data_dir_resolved` 指向解压目录 `data`；`/` 返回 HTTP 200 且标题含 0.6.4；`/api/projects` 200；`agent_tools=[run_shell,read_file,http_request,submit_proof]`。
- `/api/tools` 健康：`run_shell` = `host shell enabled; host PowerShell ready`；`read_file` = host workspace readable；`http_request` = bundled `/tools/curl/curl.exe` ready；`submit_proof` ready。
- `Stop-MiniCochise.cmd` 成功停止 PID；再用 **`Start-MiniCochise.cmd -NoBrowser -Port 9188`**（同样最小 PATH、经由 cmd.exe）启动成功，健康 ok，随后正常停止。

## 4. 宿主机工具实测

用解压包的 `runtime\python\python.exe` 直接创建 `ToolRegistry(execution_mode='host')`（相同启动目录与最小 PATH + 包内工具目录）：

| 工具/能力 | 实测 |
| --- | --- |
| host `run_shell` | 成功；PowerShell `Set-Content` 写出 `green_probe.txt` 内容 `green-ok`，stdout 返回 host-shell-ok；cwd 为解压数据 workspace |
| host `read_file` | 读回 `green-ok`，路径 confinement 正常 |
| host `http_request` | 使用包内 `tools\curl\curl.exe` GET `http://127.0.0.1:9188/api/health` → 200 与 JSON ok |
| ffuf | `ffuf -V` → `ffuf version: 2.3.0`，0.34s |
| sqlmap | `sqlmap --version`（经 wrapper + 包内 Python）→ `1.10.9.12#dev`，1.18s |
| curl | `curl.exe --version` → `curl 8.13.0 (Windows) ... Schannel`，0.28s |
| nmap | 二进制/NSE/数据/许可证已随包；**本机自动探针 `nmap --version` 在 PowerShell/Python/cmd 下均超过 15s 未输出（进程线程停在 Initialized/Waiting，CPU=0）**，原始安装版同样如此，属于本机环境/驱动/安全软件交互问题，未能完成版本输出验收。工具文件保持官方安装未改；绿色 README 已标明应在干净目标机复测 Nmap，不应把本机结果写成 Nmap 扫描已验证。 |

提示：sqlmap 实际版本由随包 Python 运行，可能与本机早先估计值不同；构建信息不再硬编码工具版本。Nmap 原始安装 `C:\Program Files (x86)\Nmap\nmap.exe` 在本机也出现相同等待，未改动系统驱动/未卸载 Npcap。

## 5. 自动化与边界

- 新增 `tests/test_s28_host_mode.py` **15 passed**；后端全量 **480 passed, 2 skipped**（runtime dev 运行）；前端 `tsc --noEmit && vite build` 通过。
- host 模式环境开关：`MINI_COCHISE_EXECUTION_MODE=host`；绿色启动器设置 `MINI_COCHISE_ALLOW_HOST_SHELL=1`（`-NoShell` 可禁用）、`MINI_COCHISE_HOST_WORKSPACE=<root>\data\workspace`、`MINI_COCHISE_DATA_DIR=<root>\data`、`MINI_COCHISE_HOST_CURL=<root>\tools\curl\curl.exe`。
- 关键取舍：没有 Docker internal network/每会话容器，HTTP/read/proof 仅有应用层 scope/审批/审计；host shell 以启动用户权限运行。Docker 插件、容器态 stdio MCP、VM lab 与 B 类 pivot 在此模式不启用，相关工具 fail closed。全量离线工具指无需联网安装/启动，实时 Agent 调用模型 API 仍需网络可达。
