# 新 Windows 电脑部署清单（Mini Cochise 0.6.3）

> **适用范围**：把 Mini Cochise 0.6.3 部署到一台全新的 Windows 10/11 电脑，并在页面里启动本地演示或接入模型。  
> **版本事实（已核实）**：`pyproject.toml` 的 `version = "0.6.3"`，`src/mini_cochise/__init__.py` 的 `__version__ = "0.6.3"`，`web/package.json` 的 `version` 为 `0.6.3`。当前只有**源码目录**与**Windows 发布 ZIP**（`release/mini-cochise-0.6.3-windows.zip`），**没有 MSI/EXE 安装器，也没有随包 GUI 启动程序**。  
> **证据边界**：本文由仓库代码、脚本、清单、发布 ZIP 与已有文档/评测记录静态核对写成。标为 **已核实** 的内容有仓库文件或历史评测支撑；标为 **参考步骤（本次未执行）** 的内容是给新电脑/VMware 的操作步骤，本次编写没有在新电脑或新 VMware 上实际执行，也没有运行 `reset`、启动/停止服务或改靶场。仓库内路径均相对项目根目录（当前工作区为 `F:\homework\大语言模型\mini-cochise`）。

---

## 1. 先选部署形态

| 形态 | 产物 | 包含什么 | 不包含什么 | 适合谁 |
| --- | --- | --- | --- | --- |
| 源码目录 | 当前项目工作区 | 全部代码、`scripts/`（含 `demo.ps1`、`demo-ready.ps1`、`package_release.py`）、`tests/`、`lab/`（含 `lab/target` 靶场源码） | 需自行准备 `.env`、依赖与构建 | 开发、跑测试、复现 VM 靶场、要改配置/代码 |
| 发布包 | `release/mini-cochise-0.6.3-windows.zip` | Python 后端、已构建的 `web/dist`、`web/src`、`tasks/`、`configs/`、`docs/`、`demo/acme/`、`lab/attacker/`、`lab/attacker.compose.yml`、`lab/egress_proxy/` | **不含** `lab/target/`、`target.compose.yml`、DVWA/Audit API 镜像定义、`proof_seed`、真实日志、`.env`、`.venv`、`node_modules`、`tools_cache`、模型密钥 | 只想直接运行工作台、做 Acme 本地演示的人 |

**发布包实际内容（已核实，2026-12-23 对磁盘上 ZIP 与 `scripts/package_release.py` 的检查）**

- ZIP 共 151 个条目；包含 `web/dist/index.html` 与 `web/dist/assets/*`，所以运行时不需要重新构建前端。
- `scripts/` 只打包了 `common.ps1`、`start.ps1`、`start-agent.ps1`、`check_env.ps1`、`demo-target.ps1`、`demo-target.py` 六个文件。
- **`scripts/demo-ready.ps1` 与 `scripts/demo.ps1` 当前不在 ZIP 中**；需要它们时使用源码目录，或把脚本补进打包清单后重新生成发布包。`docs/release/README.md` 和 `docs/0.6.3-user-manual.md` 的正文提到过 `demo-ready`/`demo`，但以当前 `scripts/package_release.py` 复制清单与 ZIP 实测为准。
- 校验值见 `release/SHA256SUMS.txt`：`750f2a1daaf1b06040000a5a143603446db00625102e44a3c700f7e403ad58b3  mini-cochise-0.6.3-windows.zip`（当前磁盘文件）。

---

## 2. 必需与可选依赖

| 组件 | 必需性 | 用途与证据 | 版本/检查 |
| --- | --- | --- | --- |
| Windows 10/11 + PowerShell | **必需** | 启动脚本、环境检查、桌面脚本均为 PowerShell（Windows PowerShell 5.1 与 PowerShell 7 均可）；`README.md`、`docs/release/README.md`、`docs/0.6.3-user-manual.md` §2.1 | 系统自带 Windows PowerShell 5.1 即可 |
| Docker Desktop（Linux containers） | **必需** | 首次启动会自动启动/重建 `mini-attacker` 容器，并按需构建 `mini-cochise-egress-proxy:local`；`start.ps1` 第 29–100 行、`check_env.ps1` 第 84–124 行 | `docker info --format "{{.ServerVersion}}"` 成功；WSL2/虚拟化按 Docker Desktop 安装要求启用 |
| `uv` | **必需** | 管理 Python 环境；`pyproject.toml` 要求 `requires-python = ">=3.11"`，`uv.lock` 已提交。`start.ps1` 在缺少 `.venv\Scripts\python.exe` 时尝试 `uv sync --offline`，失败后回退 `uv sync` | `uv --version`；`uv run python --version` 应为 Python ≥ 3.11 |
| Python ≥ 3.11 | **必需（可由 `uv` 管理）** | `pyproject.toml` 第 5 行。`check_env.ps1` 优先用 `uv run python --version` 判断版本，而不是依赖 Windows 应用商店的 `python.exe` 别名 | `uv run python --version` |
| Node.js ≥ 20 + npm | **必需（即使发布包 `-SkipBuild` 也需要已安装）** | 源码构建/重建前端需要；`web/package.json` 的 `build` 为 `tsc --noEmit && vite build`。`check_env.ps1` 第 68–82 行只检查 `node`/`npm` 是否存在，版本 ≥20 来自项目文档要求，并不会在脚本里强制比较 | `node --version`、`npm --version` |
| 模型 API（供应商、Base URL、API Key、模型） | **实时会话必需；仅启动 UI/演示可选** | 可在 `.env` 配置 `PLANNER_MODEL`、`EXECUTOR_MODEL`、`COMPRESSOR_MODEL`、`LITELLM_API_KEY`，也可只在页面 **设置 → 模型供应商 / 角色分配** 配置（页面配置优先）。`docs/0.6.3-user-manual.md` §2.5、§2.8；`docs/release/README.md` 第 51–77 行 | `GET /api/settings` 的 `live_configured=true` 且 `api_key_configured=true` |
| Git | **可选** | 使用 `git clone` 获取源码、或需要从 GitHub 接入外部工具/查看提交历史时使用；直接解压发布包或复制源码目录不依赖 Git | `git --version`；不装不影响核心启动 |
| `GITHUB_TOKEN` | **可选** | 提高 **Tool Rack GitHub 插件发现、接入**的 API 限额（`src/mini_cochise/tool_onboarding.py` 的 `_github_headers()`；自然语言搜索走 GitHub Search API，未认证限额更低；`README.md` 第 148–150 行；`docs/0.6.3-user-manual.md` §8.2）。不配置也能运行核心；不会是必需项 | 只写进 `.env`，不要提交；`GITHUB_PROXY`/`HTTPS_PROXY`/Windows 系统代理可用于 GitHub 网络；插件构建仍需 Docker 能拉取基础镜像/依赖 |
| VMware Workstation + Ubuntu 22.04/24.04 + Ubuntu 内 Docker Engine/Compose | **可选** | 只在复现 `P07`–`P10` 所依赖的 VM 内网靶场（以及更早的 P01–P12 VM 实验）时需要；本地 Acme 课程演示**不依赖 VMware**（`README.md` 第 57–63、230–248 行；`docs/0.6.3-user-manual.md` §2.3） | 详见 `docs/lateral-movement-vm-lab.md` |

### 2.1 硬件/磁盘/内存（建议值，不是硬门槛）

代码与脚本没有对 CPU 核数、内存或磁盘施加硬性门槛；下面是按依赖体积给的**建议预算**，不是安装前提：

| 场景 | CPU/内存建议 | 磁盘建议 | 说明 |
| --- | --- | --- | --- |
| 仅运行工作台 UI + 本地 Acme 演示 | 2–4 核、8 GB 内存可起步；16 GB 更宽裕 | 10 GB 以上空闲 | 主要占用：Python 虚拟环境、Node 依赖与构建缓存、Docker Desktop、`mini-cochise-attacker` 与 egress-proxy 镜像 |
| 同时跑 VMware Ubuntu 靶场（P07–P10） | 主机内存 16 GB 以上更稳；给 VM 建议 4 vCPU/8 GB（可按实际调整） | 另留约 25–40 GB 给 VM 与 Ubuntu 内镜像（DVWA、MariaDB、Python、Alpine/Golang 构建缓存） | 两套 Docker（Windows Docker Desktop + Ubuntu Docker Engine）分别在主机与 VM 内运行；首次构建/拉取镜像需要网络 |

> 本机现有环境只读观察（**不是新电脑验证结果**）：Windows 上当前可见 `uv 0.12.15`、`Node v24.21.0`、`npm 11.19.0`、项目 `.venv` 为 `Python 3.12.14`、`Docker 29.8.2`。它只能证明这些命令在本工作区当前机器上存在，不能代替目标新机的 `check_env.ps1` 结果。

---

## 3. 新电脑准备（参考步骤，本次未在目标新机执行）

1. **启用虚拟化并安装 Docker Desktop**
   - 在 BIOS/UEFI 启用虚拟化；Windows 功能按 Docker Desktop 要求启用 WSL2 / 虚拟机平台。
   - 安装 Docker Desktop（Windows 版），选择 Linux containers，登录/启动并等待引擎就绪。
   - 验证：
     ```powershell
     docker info --format "{{.ServerVersion}}"
     ```
2. **安装 `uv`**
   - 使用官方安装脚本或 `winget`（以下为参考命令）：
     ```powershell
     powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
     uv --version
     ```
   - 如需固定 Python 版本：`uv python install 3.12`（已有 Python ≥3.11 也可由 `uv` 直接使用）。
3. **安装 Node.js ≥ 20 与 npm**
   - 可用官方安装器或 `winget install OpenJS.NodeJS.LTS`。重新打开终端后验证：
     ```powershell
     node --version
     npm --version
     ```
4. **（可选）安装 Git**
   ```powershell
   git --version
   ```

---

## 4. 获取代码/发布包并完成首次安装

### 4.1 路线 A：源码目录（推荐用于开发、测试、VM 靶场）

```powershell
Set-Location "<项目目录>"
uv sync
Set-Location .\web
npm ci
npm run build
Set-Location ..
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild -NoBrowser
```

- 若是通过 `git clone` 获取，先 `git clone <仓库地址> "<项目目录>"` 再进入目录；若从旧电脑复制源码，**不要复制 `.venv` 和 `web\node_modules`**，到新机重新 `uv sync` 与 `npm ci`。
- `scripts\start-agent.ps1` 默认把 `-AllowNoTarget` 设为 `$true` 并转调 `start.ps1`（`scripts/start-agent.ps1` 第 8–15 行），所以在**没有 VMware 靶机的新电脑**上也可以启动工作台；普通 `scripts\start.ps1` 默认要求 `TARGET_VM_IP`/`TARGET_WEB_PORT` 可达，仅做 Acme 演示或无靶场时用 `start-agent.ps1`。
- `-NoBrowser` 只是不自动开浏览器，可省略。

### 4.2 路线 B：发布 ZIP（当前 0.6.3）

```powershell
Expand-Archive .\mini-cochise-0.6.3-windows.zip -DestinationPath .\mini-cochise-0.6.3
Set-Location .\mini-cochise-0.6.3
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

- 发布包自带 `web/dist`，所以 `-SkipBuild` 跳过前端构建，不需要先执行 `npm ci`；但 `check_env.ps1` 仍会检查 `node` 与 `npm` 是否安装（见第 2 节）。
- 发布包不含 `.venv`；首次启动 `start.ps1` 会先跑 `uv sync --offline`，失败再跑 `uv sync`（`scripts/start.ps1` 第 102–128 行），因此首次需要网络/uv 缓存。
- 发布包不含 `demo-ready.ps1`、`demo.ps1`，所以路线 B 里没有这两个脚本可执行；需要时用源码目录。

### 4.3 首次启动时后台在做什么（已核实代码）

`scripts/start.ps1` 顺序为：

1. 导入 `.env`（存在则加载；不存在给 WARN，不阻止启动）。`scripts/common.ps1` 的 `Import-DotEnv` 不会覆盖进程中已存在的同名环境变量。
2. 检查 `docker info`；失败即 `[FAIL] Docker engine is not available` 并以退出码 1 结束。
3. 启动 `mini-attacker`（若不存在/未运行则 `docker compose -f lab\attacker.compose.yml up -d --build`；若正在运行但容器里没有 `node`，自动 `up -d --build` 重建以补 0.6.3 MCP 所需的 nodejs/npm）。
4. 若 `mini-cochise-egress-proxy:local` 镜像不存在且 `lab\egress_proxy` 存在，则 `docker build -t mini-cochise-egress-proxy:local lab\egress_proxy`（构建镜像用 `golang:1.26-alpine` 与 `alpine:latest`）。
5. 若 `.venv\Scripts\python.exe` 不存在则 `uv sync`。
6. 运行 `check_env.ps1`（`start-agent.ps1` 传入 `-AllowMock -AllowNoTarget`，所以无 VM 时是 WARN 不是 FAIL；但 Docker、attacker、隔离、Node/uv、Python 版本等失败仍会阻止启动）。
7. 非 `-SkipBuild` 时进入 `web`：缺 `node_modules` 先 `npm ci`（无 `package-lock.json` 则 `npm install`），再 `npm run build`。
8. 检查端口是否被监听；用 `.venv\Scripts\python.exe -m mini_cochise.cli serve --host 127.0.0.1 --port <Port>` 后台启动 FastAPI，等待 `/api/health` 和 `/` 返回 HTTP 200；写入 `logs\server.pid`、`logs\server.out.log`、`logs\server.err.log`。
9. 默认用 `Start-Process http://127.0.0.1:<Port>/` 打开浏览器。

> 首次构建可能耗时数分钟（Docker 拉取基础镜像、apk/pip 安装 sqlmap、Go 编译代理、Python/Node 依赖安装）。耐心等待脚本输出 `Mini Cochise is running:`；不要在中间重复运行多个 `start.ps1`。

---

## 5. 首次模型与数据配置

### 5.1 页面配置（推荐，也是启动脚本的默认预期）

1. 打开 `http://127.0.0.1:9167/`（或实际端口）。
2. 左下角 **设置 → 模型供应商 → 新增供应商**：填写名称、Base URL（OpenAI 兼容，例如 `https://api.deepseek.com/v1`）、API Key（只写不读）、模型列表、默认模型、API 风格（`openai` / `litellm`）。
3. 点 **测试连接**；在 **角色分配** 为规划器 / 执行器 / 上下文压缩器选择供应商与模型。
4. 点底部 **保存设置**；之后新建会话使用所选配置。

### 5.2 `.env` 回退配置（可选）

```powershell
Copy-Item .env.example .env
notepad .env
```

`.env.example` 关键字段：

```dotenv
PLANNER_MODEL=provider/strong-model
EXECUTOR_MODEL=provider/cheap-model
COMPRESSOR_MODEL=provider/cheap-model
LITELLM_API_KEY=your-key
MINI_COCHISE_MODE=live
MINI_COCHISE_PORT=9167
MINI_COCHISE_PER_SESSION_RUNTIME=1
TARGET_VM_IP=192.168.56.101
TARGET_WEB_PORT=8080
TARGET_WEB_SCHEME=http
# 可选：让 demo.ps1 / lab-smoke 通过 SSH 重置 VM 靶机
TARGET_VM_SSH_HOST=
TARGET_VM_SSH_USER=
TARGET_VM_SSH_KEY=
TARGET_VM_LAB_DIR=/opt/mini-cochise-lab
TARGET_INTRANET_PORT=8000
# 可选：提高 GitHub 插件接入 API 限额
GITHUB_TOKEN=
```

- 真实 Key/Token 只放 `.env` 或环境变量，不要提交到 Git（`.gitignore` 忽略 `.env`、`.env.*` 但保留 `.env.example`）。
- 修改 `.env` 后要重新运行 `scripts\start-agent.ps1` 让后端进程重新加载。
- 页面配置的供应商与密钥保存在数据根目录（默认 `logs/`，即 `logs/settings.json`、`logs/secrets.json` 等，布局见 `docs/0.6.3-user-manual.md` §12 与 `docs/release/README.md` 第 117–147 行）。备份数据目录会连带密钥，按敏感资料保管。

### 5.3 数据目录

- 默认数据根为 `<项目目录>/logs`；解析优先级：环境变量 `MINI_COCHISE_DATA_DIR` > `configs/storage.json` 的 `data_dir` > 默认 `logs/`。
- 可在 **设置 → 数据目录** 修改，保存后需重启后端生效；切换目录不会自动迁移旧数据，旧数据在 **项目级存储 / 迁移** 区域处理。
- 0.6.2 起项目数据在 `logs/projects/<project_id>/`；旧 `logs/workspace/`、`logs/sessions/` 仍可读。迁移/备份细节见 `docs/0.6.3-user-manual.md` §12。

---

## 6. 本地 Acme 演示（不依赖 VMware）

**已核实**：`scripts/demo-target.ps1` 会启动 `scripts/demo-target.py`，优先用项目 `.venv\Scripts\python.exe`，否则用系统 `python`；默认绑定 `0.0.0.0:9999`，提供 `/`、`/login.html`、`/about.html`、`/robots.txt`、`/healthz`；`/admin` 返回 403，`POST /login.html` 只返回演示提示，不建立真实会话（`docs/audit-0.6.3.md` 第 43、51 行；`docs/course/README.md` 第 58 行）。

**参考步骤（新电脑上执行）**：

```powershell
# 一个终端启动本地靶标
powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1

# 另一个终端（或同一终端 Ctrl+C 后）按需启动工作台
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

- 靶标状态：`powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1 -Status`；停止：`... -Stop`。
- 在页面新建项目时，目标 URL 填 `http://host.docker.internal:9999/`（容器访问宿主机服务用；不要填 `127.0.0.1`，在 attacker 容器里那是容器自己）。scope 按页面提示填目标 host/port 或完整 URL。
- 13 分钟演示剧本、分工与报告提纲见 `docs/course/README.md`。
- 只做课程演示时不需要 `.env` 里的 `TARGET_VM_IP`、不需要 VMware、不需要 `lab/target`。

---

## 7. 可选：VMware + Ubuntu 内网横移靶场

只有要复现 `P07`–`P10` 的 VM 内网横移（以及更早的 P01–P12 靶场任务）时才需要：

- VMware Workstation（Windows 上）+ Ubuntu 22.04/24.04 虚拟机（VM 内装 Docker Engine + Compose 插件，不是 Docker Desktop）。
- 把 `lab/`（必须来自源码目录；发布 ZIP 不含 `lab/target`）放到 VM 的 `/opt/mini-cochise-lab`，在 VM 内运行 `bash target/reset.sh up` / `reset`。
- 主机 `.env` 填 `TARGET_VM_IP`、`TARGET_WEB_PORT=8080`、`TARGET_VM_SSH_*` 等；`scripts/demo.ps1` 需要源码目录，且默认先 `POST /api/lab/reset`，这要求配置 SSH。
- 完整步骤、网络模式、验证命令、历史评测证据与能力边界见 **`docs/lateral-movement-vm-lab.md`**。
- 发布 ZIP 的局限：不含 `lab/target`、`target.compose.yml`、`proof_seed`，所以解压路线 B 不能直接搭出 VM 靶场，需要从源码目录复制 `lab/` 与 `scripts/demo.ps1` 等。

---

## 8. 新电脑离线时哪些步骤会失败

| 步骤 | 离线 + 全新缓存时 | 说明/例外 |
| --- | --- | --- |
| `uv sync`（含 `start.ps1` 自动准备 `.venv`） | **失败** | `start.ps1` 先试 `uv sync --offline`，失败后回退 `uv sync`；两者都需可解析的 uv 缓存或网络。新机 uv 缓存为空时离线即失败。已有完整 `.venv` 也不应直接从旧机拷贝（见故障表） |
| `cd web; npm ci` / `npm run build` | **失败** | 需要 npm 缓存或 registry。使用发布 ZIP + `-SkipBuild` 可跳过该步骤（ZIP 自带 `web/dist`），但 Node/npm 仍必须安装以通过 `check_env.ps1` |
| Docker 首次构建/启动 | **失败** | `lab/attacker/Dockerfile` 基于 `alpine:3.20` 并 `apk add` + `pip install sqlmap`；`lab/egress_proxy/Dockerfile` 需要 `golang:1.26-alpine` 与 `alpine:latest`；全部首次需网络或本地镜像/缓存。离线且无缓存时 `mini-attacker` 或 egress-proxy 构建失败，实时隔离会话无法启动 |
| 模型 API 调用（实时会话） | **失败** | 工作台 UI 与 mock 可启动；没有供应商网络就无法完成 live 推理。`check_env.ps1 -AllowMock` 只警告 API 配置；`-RequireLive`/live 演示会阻止；`/api/settings` 的 `live_configured` 反映真实配置状态 |
| GitHub 插件接入（Tool Rack） | **失败（无元数据缓存时）** | 需要访问 `api.github.com` 并克隆公开仓库；`tool_onboarding.py` 仅在已有 `tools_cache/metadata/` 缓存时可在限流/离线场景回退；`GITHUB_TOKEN` 只提高限额，不提供离线连通性 |
| 页面仅配置供应商、不写 `.env` | **实时调用仍失败** | 离线只能打开界面、保存设置或使用 mock；需要网络才能调用模型。若 `.env` 也缺失，`check_env.ps1` 只报 API WARN（`-AllowMock` 时） |
| VMware 靶场首次部署 | **失败** | Ubuntu `apt` 安装 Docker、VM 内 `docker compose up --build` 拉取 `ghcr.io/digininja/dvwa:latest`、`mariadb:10`、`python:3.12-alpine` 等都需要网络或已缓存镜像 |

> 结论：真正“全新离线电脑”只能做到先装好本地安装介质/缓存后的部分启动；按仓库默认路径首次部署需要 Internet 或内网镜像源（uv/PyPI、npm registry、Docker registry、模型 API）。

---

## 9. 从零验证命令与期望

以下命令在**实际部署到新电脑时**执行；本轮文档编写只读取了仓库，未在当前机器执行它们（只读版本查询除外）。

### 9.1 CLI、测试与前端构建

```powershell
Set-Location "<项目目录>"
uv sync
uv run python -m mini_cochise.cli --help
uv run python -m mini_cochise.cli --version

uv run pytest -q

Set-Location .\web
npm ci
npm run build
Set-Location ..
```

期望：

- `--version` 输出 `mini-cochise 0.6.3`（`cli.py` 第 490 行）。
- `pytest`：**历史记录** `docs/audit-0.6.3.md` 第 49 行记录 2026-12-21 全量后端测试为 **372 passed, 2 skipped**；`README.md` 的 S13 记录为 150 passed, 4 skipped（旧基线）。新电脑请以实际输出为准，不把历史数字当作本次执行结果。
- `npm run build`：exit code 0，生成/更新 `web/dist/index.html` 与 `web/dist/assets/*`。

### 9.2 启动与 HTTP 健康检查

启动（无 VM 的新电脑推荐）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild -NoBrowser
```

另开终端验证：

```powershell
Invoke-RestMethod http://127.0.0.1:9167/api/health | ConvertTo-Json
# 期望：{ "status": "ok", "service": "mini-cochise-api" }

(Invoke-RestMethod http://127.0.0.1:9167/api/settings).api_version
# 期望：0.6.3

(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9167/).StatusCode
# 期望：200

$tools = Invoke-RestMethod http://127.0.0.1:9167/api/tools
$tools.agent_tools
$tools.groups.builtin | Select-Object -First 3
$tools.groups.plugins
$tools.groups.mcp
```

`GET /api/tools` 的返回结构（`src/mini_cochise/api.py` 第 2049–2084 行）包含 `tools`（内置工具）、`external_tools`（插件清单）、`groups`（`builtin`/`plugins`/`mcp`）、`agent_tools`、`planner_tools`、`unsupported`。内置工具默认应包含 `run_shell`、`read_file`、`http_request`、`submit_proof` 等（以该响应为准）。

### 9.3 可选：Acme 靶标从零验证

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1
powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1 -Status
Invoke-RestMethod http://127.0.0.1:9999/healthz
docker exec mini-attacker curl -sS -o NUL -w "%{http_code}" http://host.docker.internal:9999/
# 期望：200
powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1 -Stop
```

### 9.4 仅在完整 VM 靶场/源码环境：`demo-ready.ps1`

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\demo-ready.ps1 -SessionId <会话ID>
```

- `scripts/demo-ready.ps1` 是源码目录里的预检/自愈脚本：自动尝试启动 Docker Desktop（候选路径 `D:\SOF\Docker\Docker Desktop.exe`、`C:\Program Files\Docker\Docker\Docker Desktop.exe`、开始菜单快捷方式）、检查/重建 `mini-attacker`、要求目标 VM 22 端口可达且 SSH key 存在、检查/拉起 VM `target.compose.yml` 服务、检查 8081 和 8080 HTTP、复用或启动 Web 后端（候选端口 9167、9170–9180，并用真实 TCP 绑定避开被 VMware 保留的 9167）、检查页面配置的 live 模型配置。全部通过最后一行输出 `DEMO ENVIRONMENT READY` 与实际 URL。
- **没有 VMware 靶机/没有 8081、8080 的新电脑上，`demo-ready.ps1` 会在 Target VM、Target services 等检查项按设计失败**；它不能作为 Acme-only 部署的验收命令。Acme-only 用 9.2/9.3 的检查。
- 当前发布 ZIP 不含 `demo-ready.ps1`；在源码目录运行。
- 注意：`check_env.ps1` 只读 `.env` 判断 API 配置；如果只在页面配置了供应商、`.env` 没有模型/Key，直接手动运行 `check_env.ps1` 会显示 API `WARN`，但后端 `/api/settings` 的 `live_configured` 仍可能为 true。以运行中的 `/api/settings` 和 `demo-ready.ps1` 的检查为准。

### 9.5 桌面启动器

**已核实**：仓库根目录、`scripts/` 与 0.6.3 发布 ZIP 中没有 `.exe`、`.bat`、`.cmd`、`.vbs` 或 `.lnk` 形式的随包启动器；没有安装器。现有入口就是 PowerShell 脚本。

如希望从桌面图标启动，可在新电脑上**手动创建快捷方式**（参考步骤，本次未在桌面创建或测试）：

```powershell
$root = "<项目目录，例如 D:\Tools\mini-cochise-0.6.3>"
$wsh = New-Object -ComObject WScript.Shell
$lnk = $wsh.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) "Mini Cochise 0.6.3.lnk"))
$lnk.TargetPath = "powershell.exe"
$lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$root\scripts\start-agent.ps1`" -SkipBuild"
$lnk.WorkingDirectory = $root
$lnk.IconLocation = "powershell.exe,0"
$lnk.Save()
```

- 该快捷方式等价于在项目目录执行第 4 节的 `start-agent.ps1 -SkipBuild`（默认打开浏览器；想不自动开浏览器可在参数里加 `-NoBrowser`）。
- 双击后等待脚本打印 `Mini Cochise is running:`；若安全软件拦截 PowerShell 脚本，需要在本机策略允许后重试（参考步骤）。
- 桌面已有旧快捷方式时，检查其指向的目录是否仍存在、参数是否带 `-SkipBuild`、以及是否指向正确的 `.venv`；不要直接复制旧电脑的快捷方式路径。

---

## 10. 常见故障与处理

| 现象/报错 | 根因 | 处理 |
| --- | --- | --- |
| `[FAIL] Port 9167 is already in use (PID ...)` 或访问 9167 无响应/后端报 `WinError 10013` | 9167 被旧 Mini Cochise 进程占用，或被 VMware 等进程保留（甚至只有已建立回环连接，无 LISTEN） | 先查占用：`Get-NetTCPConnection -LocalPort 9167 -State Listen` 与 `Get-Process -Id <PID>`；旧后端可用 `logs\server.pid` 找到后停止。或换端口：`scripts\start-agent.ps1 -Port 9177`，URL 改为 `http://127.0.0.1:9177/`；`demo.ps1` 加 `-BaseUrl http://127.0.0.1:9177`。`demo-ready.ps1` 会在 9167 不可绑定时自动选 9170 等并打印实际地址（`docs/0.6.3-user-manual.md` §13；`scripts/demo-ready.ps1` 第 200–219 行） |
| `[FAIL] Docker engine is not available` | Docker Desktop 未启动或引擎未就绪 | 启动 Docker Desktop，等托盘/引擎就绪后重试 `docker info --format "{{.ServerVersion}}"`，再运行启动脚本 |
| `check_env.ps1` 报 Node.js/npm/uv/Python FAIL | 未安装或 PATH 未刷新 | 安装对应组件；新开 PowerShell 窗口使 PATH 生效；`uv sync` 后重试 `start-agent.ps1`。Node 版本需 ≥20（脚本仅检查存在性） |
| 直接复制旧电脑 `.venv` 后启动/导入异常 | `.venv` 内路径、解释器与旧机绑定 | **不要拷 `.venv`**；在新机项目目录运行 `uv sync` 重建虚拟环境 |
| 复制旧电脑 `web\node_modules` 后 `npm run build`/vite 报原生模块错误 | `node_modules` 含平台/架构相关原生包（本机可见 `web\node_modules\@esbuild\win32-x64\esbuild.exe` 等），不同 OS/架构或 npm 状态不一致 | **不要拷 `node_modules`**；在新机 `cd web; npm ci` 重装；或使用发布 ZIP 的预构建 `web/dist` + `-SkipBuild` |
| 首次启动前端空白、`/` 返回 503 | `web/dist/index.html` 缺失或未构建 | 在 `web/` 执行 `npm ci; npm run build`，确认 `web\dist\index.html` 存在后重启后端（`-SkipBuild` 前必须先有构建产物） |
| `Attacker container` 未运行或镜像缺 node/npm | Docker 未运行、旧镜像缺 0.6.3 依赖或网络拉取失败 | 启动 `scripts\start-agent.ps1` 会自动重建；也可手动 `docker compose -f lab\attacker.compose.yml up -d --build`，再验证 `docker exec mini-attacker node --version` |
| 实时会话启动失败并提示 egress proxy/镜像缺失 | `mini-cochise-egress-proxy:local` 构建失败或缺失 | 手动 `docker build -t mini-cochise-egress-proxy:local lab\egress_proxy`（需要 `golang:1.26-alpine`、`alpine:latest` 或本地缓存），然后重新启动；看 `logs\server.err.log` |
| Live 演示被阻止 / `live_configured=false` | `.env` 缺少模型/Key、Key 仍是占位符，或页面设置未保存，或改 `.env` 后后端未重启 | 页面 **设置 → 模型供应商** 保存并测试连接；或编辑 `.env` 后重新 `start-agent.ps1`；用 `Invoke-RestMethod http://127.0.0.1:9167/api/settings` 确认 `live_configured` 与 `api_key_configured` |
| `check_env.ps1` 手动运行显示 API `WARN: missing ...`，但页面能 live | `check_env.ps1` 只看 `.env`（`Test-ApiConfig`），不读取页面供应商/角色设置 | 属预期差异；用 `/api/settings` 与 `demo-ready.ps1` 判断页面配置；或同时在 `.env` 写入回退配置 |
| `demo-ready.ps1` 在 Target VM / 8081 / 8080 处失败 | 该脚本面向完整 VM 靶场（要求 SSH key、VM 22 可达、8081 CVE/Apache 与 8080 DVWA 容器） | 没搭 VM 靶场就改用 9.2/9.3 的 Acme-only 检查；搭了 VM 则按 `docs/lateral-movement-vm-lab.md` 排查网络与 SSH |
| 首次 `check_env` 误报 Python < 3.11 | 首次 `uv run` 同步依赖的输出混入版本检测 | 先手动 `uv sync` 成功，再重试 `scripts\start-agent.ps1`（`docs/0.6.3-user-manual.md` §13 第 949 行） |
| `scripts\demo-ready.ps1` 找不到命令 | 当前解压的是发布 ZIP，ZIP 未包含该脚本 | 使用源码目录运行；或不要依赖它，按 9.2/9.3 验证 |
| 页面数据不在默认 `logs/` | 设置了 `MINI_COCHISE_DATA_DIR` 或 `configs/storage.json` 的 `data_dir` | 用 `GET /api/storage` 查看解析后的数据目录与来源；修改后需重启后端 |

---

## 11. 部署完成验收清单

- [ ] `docker info --format "{{.ServerVersion}}"` 成功；`docker ps` 中 `mini-attacker` 运行中。
- [ ] `docker exec mini-attacker node --version`、`npm --version`、`python3 --version` 均可用（0.6.3 镜像含 nodejs/npm/python3）。
- [ ] `docker image inspect mini-cochise-egress-proxy:local` 成功。
- [ ] `uv sync` 完成；`uv run python -m mini_cochise.cli --version` 输出 `mini-cochise 0.6.3`。
- [ ] `uv run pytest -q` 在新电脑通过（以本机实际输出记录，不能照抄历史 372 passed）。
- [ ] `cd web; npm run build` 成功（源码路线）；或发布 ZIP 解压后 `web/dist/index.html` 存在。
- [ ] 启动脚本输出 `Mini Cochise is running:`，`/api/health`、`/`、`/api/settings`（`api_version=0.6.3`）、`/api/tools` 正常。
- [ ] 在页面 **设置** 中新增供应商并测试连接，三个角色模型已保存；`/api/settings` 的 `live_configured` 与 `api_key_configured` 为 true。
- [ ] 在「工具与扩展 → 插件」输入一条中文需求可返回真实 GitHub 候选；候选卡有项目名、原地址、兼容性提示；确认弹窗取消不会新建任务；`GET /api/tools/install-requests` 可读取待批准请求。
- [ ] 新建项目并把目标设为 `http://host.docker.internal:9999/`（Acme 演示），在页面新建会话能完成一次沙箱/审批流程（参考 `docs/course/README.md`）。
- [ ] 如搭了完整 VM 靶场：`lab-smoke` 报告 `PASS`，`demo-ready.ps1 -SessionId <会话ID>` 输出 `DEMO ENVIRONMENT READY`，且确认 8000 端口不对宿主/attacker 直连开放。
- [ ] 如创建了桌面快捷方式：双击可启动并打开工作台；记录实际端口（默认 9167）。

---

## 12. 主要证据索引（相对项目根目录）

| 文件 | 支撑的结论 |
| --- | --- |
| `pyproject.toml`、`src/mini_cochise/__init__.py`、`web/package.json` | 版本 0.6.3、Python >=3.11、前端依赖与 `npm run build` |
| `README.md`、`docs/0.6.3-user-manual.md` §2/§3/§12/§13/§15 | 官方启动步骤、环境变量、首次配置、数据目录、已知边界、故障排查 |
| `docs/release/README.md`、`scripts/package_release.py`、`release/SHA256SUMS.txt` | 发布包内容与不含项、脚本复制清单、ZIP 校验值 |
| `scripts/start.ps1`、`scripts/start-agent.ps1`、`scripts/check_env.ps1`、`scripts/common.ps1` | 启动时序、Docker/attacker/egress 构建、环境检查项、端口占用、模型回退判定 |
| `scripts/demo-target.ps1`、`scripts/demo-target.py`、`docs/audit-0.6.3.md` | Acme 本地靶标行为、端口 9999、已验证的 200/403 行为 |
| `scripts/demo-ready.ps1` | 预检/自愈逻辑、VM 检查项、自动选端口范围、live 配置检查 |
| `.env.example`、`.gitignore` | 可用环境变量、必须忽略的密钥/生成文件 |
| `lab/attacker/Dockerfile`、`lab/egress_proxy/Dockerfile` | 首次构建镜像依赖（`alpine:3.20`、`golang:1.26-alpine`、`alpine:latest`、apk/pip） |
| `lab/target.compose.yml`、`lab/target/reset.sh` | VM 靶场范围与发布包不含项 |
| `src/mini_cochise/api.py` 第 1476–1478、2049–2084、2417 行附近 | `/api/health`、`/api/tools`、`/api/settings`（含 `api_version`）响应 |
| `src/mini_cochise/tool_onboarding.py`、`docs/s12a-platform.md` | GitHub 插件接入与 `GITHUB_TOKEN` 的作用范围 |
| `eval/eval_report.md`、`docs/p12-live/README.md`、`eval/live-showcase-report.md` | 历史评测/当前 live 证据；VMware 端口占用与 9170 实际用例 |

---

## 13. release 能否做“不需要外部工具”的版本

先把“外部工具”拆成三种口径：

| 口径 | 当前事实 | 结论 |
| --- | --- | --- |
| 不依赖 GitHub 插件 / MCP / 第三方工具包 | Agent 默认内置工具就是 `run_shell`、`read_file`、`http_request`、`submit_proof`；插件与 MCP 都是可选增强。`tasks/manifest.json` 的 P08–P10 `allowed_tools` 也都只列这四个内置工具。当前源码与 release ZIP 都不预置真实插件注册表（旧 ZIP 不含 `tools_cache/`）。 | **已经可以只靠内置工具运行核心与 P08–P10 清单**；GitHub 搜索/接入只是可选扩展，断网时该扩展不可用，但内置工具调用不依赖它。历史 P08–P10 失败是规划/预算问题，不是缺 GitHub 插件。 |
| 新电脑免装 Docker / uv / Node 的绿色单文件版 | 当前启动仍要求 Docker Desktop 提供 attacker 容器与 egress 隔离；release 不含 `.venv`，首次要 `uv sync`；即使 `-SkipBuild`，`check_env.ps1` 仍检查 `node`、`npm` 命令存在。首次 Docker 镜像/依赖还需网络或离线缓存。 | **当前 release 不是零依赖绿色版。** 可以另做“离线内置版”：随包/旁带 wheelhouse、Docker 镜像 tar、跳过预构建 release 的 Node 检查，但仍需 Docker Desktop；若连 Docker 也不用，则要把工具执行/隔离改为宿主进程或内置沙箱，是更大改造。 |
| 只拿 release ZIP 单独跑 P08–P10 | release ZIP 有意不含 `lab/target/`、DVWA/Audit API 镜像与 proof seed，也没有冻结任务所需的原 `audit_token`；源目录的 VM 靶场需按 `docs/lateral-movement-vm-lab.md` 单独部署。 | **release ZIP 可运行工作台，但 P08–P10 还必须有外部 VM 靶场与原/对齐后的 seed。** 要一体交付应另做 full-lab 实验包并明确隔离与敏感数据边界。 |

**当前磁盘上的发布 ZIP 更新状态**：`release/mini-cochise-0.6.3-windows.zip` 是 2026-12-21 的旧快照，未包含 12-23 的 GitHub 自然语言发现/审批改动、更新后的文档，也没有 `scripts/demo-ready.ps1`。若要用 release 形态交付最新源码，应由维护者在完成测试后运行 `uv run python scripts/package_release.py` 重新生成并核对 SHA256；旧 ZIP 不代表当前 HEAD 的全部能力。
