# Mini Cochise 0.6.4

可在本机真实执行的红队 Agent 工作台：项目/历史项目工作区、资产气泡图、
聊天式 Agent 对话、多厂商模型设置、确定性 recon、工具审批/RoE、报告与人工复核、
跨会话项目记忆；0.6.0 新增会话管理（置顶/重命名/分叉/复制/归档）、推理等级、
三专家智能体团队协作、数据目录设置与工具启停/删除；0.6.1 完成审计修复：
会话级权限模式（仅问答 / 沙箱 / 完全权限）、工具白名单硬校验、recon 审批门、
角色中文化与工具四分类、数据目录校验与待重启展示、审批默认修复等；
0.6.2 落地：项目级数据目录与迁移、会话/项目删除、项目累计预算、每会话 workspace 与
容器级 egress 硬隔离、MCP stdio 接入、技能库、工具接入进度持久化。
0.6.3 加固 MCP 执行层：stdio 默认容器化、持久连接与崩溃恢复、按工具风险/审批策略、
JSON Schema 校验、大输出 artifact 与调用审计、mcpServers JSON 导入/模板/日志，并新增
Streamable HTTP 传输（JSON/SSE、session id、协议协商、会话 scope 预检）。
工作台同时提供人工签发的「控制终端」（仅实时 + 完全权限会话）：支持攻击机与多台已登记受控主机选择、气泡图主机节点直达、仿 Shell 交互、快捷剧本、**Tab 快捷指令补全**（9 个别名 / 循环切换 / 系统命令前缀兜底），以及类似蚁剑/哥斯拉的远程文件管理（浏览、上传、下载、编辑、重命名、删除）。Shell 以 `operator → run_shell` 事件写入时间线、关系图与报告；文件管理操作以 `control_file_*` 审计事件写入统一时间线，只记录主机、路径、大小、编码/截断与结果，不写入文件内容或上传载荷。报告页新增**攻击链**与**逐条人工复现步骤**（仅基于成功且有证据的事件，自动脱敏），每个章节可单独收起/展开或一键全部收起/展开；正文与发现列表中的 `#E7` 等证据编号可点击打开**证据回放**弹窗，查看参数、结果、Token/耗时并逐条前后翻看。**0.6.3 插件增强**：插件页新增「按需求找插件」，把中文/英文自然语言需求转为 GitHub 检索词并返回项目名、原地址、简介、Stars、许可证、初步兼容提示与匹配理由；用户确认后先创建待批准请求，批准才复用现有隔离构建流水线。自定义项目的 Agent 还自动获得 `search_github_plugins`（只读搜索）与 `request_plugin_install`（只为当前会话近期真实候选创建 pending 请求，审批前不安装/不启用）；未批准请求在插件页「待批准的接入请求」中处理。演示前可运行 `powershell -ExecutionPolicy Bypass -File scripts\demo-ready.ps1 -SessionId <会话ID>` 一键检查/拉起 Docker、攻击机、靶机容器、Web 后端与 live 配置。会话详情见 `docs/0.6.3-user-manual.md` 第 5.7、8.2、10 节；新电脑部署与 VMware 横移实验指南见 `docs/new-machine-deployment.md`、`docs/lateral-movement-vm-lab.md`。

**B 类网络层横移（实验能力，2026-12-24）**：自定义实时会话在原有工具外自动追加 `pivot_open`、`pivot_close`、`pivot_status`，通过 scope 限定的 egress HTTP CONNECT 建立到授权 SSH 跳板的 OpenSSH 动态 SOCKS5（仅监听 per-session attacker 容器回环）；`http_request(pivot_id=...)` 可经该隧道访问 scope 内的内网 HTTP 服务，`run_shell` 可用 `curl --socks5-hostname 127.0.0.1:<port>`，`nmap` 需清空 HTTP(S)_PROXY 后经 `proxychains4 -f <返回的配置> nmap -sT -Pn -n ...`。attacker 镜像新增 ssh/sshpass/socat/proxychains-ng；正式 P01–P12 四件套白名单未改。真实 VMware 双网卡跳板实验证据见 `docs/bclass-live-pivot-20261224.md`；当前限制：仅密码/无口令公钥 SSH、仅 IPv4、关闭后可能有僵尸 sshpass 记录直到容器销毁、不提供任意通用 VPN/多跳自动路由。0.6.4 修复后 P08/P09 已有 verifier accepted 的 live 复测（P09 的 live 路径为 Command Injection 替代立足点，严格 WebShell 自主全链另见报告），详见[实验报告](docs/p08-p09-live-report.md)。

**全量离线绿色 Release（Windows x64）**：`uv run python scripts/package_green_release.py --skip-build` 生成 `release/mini-cochise-0.6.4-green-full-windows-x64.zip`（约 **129.35 MiB**，解压约 **366 MiB**）。内含便携 CPython 3.12、锁定依赖、预构建前端、Nmap/ffuf/sqlmap/curl 原生工具与 `Start-MiniCochise.cmd`，用户解压后无需安装 Docker、uv、Node/Python 即可启动宿主 `host` 执行模式（`MINI_COCHISE_EXECUTION_MODE=host`）。`run_shell` 是可选 PowerShell 权限（启动器默认启用，`-NoShell` 可关闭），没有容器隔离；Docker 插件、容器态 MCP、VM/B 类 pivot 不在此绿色模式启用。验证记录见 `docs/green-release-validation-20261224.md`。

## 0.6.3 快速开始

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv sync
cd web; npm ci; npm run build; cd ..
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

打开 `http://127.0.0.1:9167/`：

1. 首次使用进入左下角 **设置 → 模型供应商**，添加 Base URL / API Key / 模型，
   测试连接，并在 **角色分配** 指定 Planner / Executor / Compressor；无需预先改 `.env`。
2. 回到主页，在右侧 **新建项目** 填写目标 URL、scope、检测指令与是否开启工具审批。
3. 进入项目工作区后点击 **新建会话**：每次填写独立的会话标题、首条检测指令、
   推理等级与是否启用团队协作，不会复用上一个会话的指令。
4. 中间气泡图查看资产并直接在气泡上下命令；右侧聊天窗口给 Agent 发指令、
   审批工具调用；会话菜单可置顶/重命名/分叉/复制会话 ID/其他应用打开/归档；
   顶部 **报告** 查看/下载报告并做人工复核。
5. 0.6.3：**工具与扩展 → MCP 服务器** 支持 stdio/HTTP 新增与编辑、粘贴
   `mcpServers` JSON 导入、模板、测试连接、连接状态/stderr 日志、工具
   `enabled/risk/approval` 策略编辑；stdio MCP 默认在会话容器内运行，
   `runtime=host` 仅显式调试；HTTP MCP 会话调用受任务 scope 限制。
   0.6.2 已有：技能管理、新建会话勾选技能/附加工具、数据目录迁移、会话/项目删除、
   项目 Token/费用累计上限。

调研与设计：[docs/research-0.5.0-benchmark.md](docs/research-0.5.0-benchmark.md)；
前后端契约：[docs/0.6.3-api-contract.md](docs/0.6.3-api-contract.md)；
实现契约：[docs/0.6.3-implementation-plan.md](docs/0.6.3-implementation-plan.md)；
完整使用说明书：[docs/0.6.3-user-manual.md](docs/0.6.3-user-manual.md)；
课程 Pre / 报告指南：[docs/course/README.md](docs/course/README.md)；
0.6.3 审计与优化总结：[docs/audit-0.6.3.md](docs/audit-0.6.3.md)；
发布说明：[docs/release/README.md](docs/release/README.md)。

数据默认落在 `logs/`；0.6.2 起项目、会话、日志与报告按 `logs/projects/<project_id>/`
存放（旧 `logs/workspace/`、`logs/sessions/` 仍可读取，并可在设置里迁移）。
可在 **设置 → 数据目录** 修改，或设置环境变量 `MINI_COCHISE_DATA_DIR`；保存后重启后端生效。
实时会话默认启用每会话隔离容器与 scope 限定的 egress 代理（`MINI_COCHISE_PER_SESSION_RUNTIME=1`，
由 `start-agent.ps1` 自动设置并构建 `mini-cochise-egress-proxy:local` 镜像）。
发布包不包含 VM 靶场；目标在页面中指定，只对授权目标使用。

## 课程演示与历史基线

本项目可作为课程方向 b（使用 AI 工具搭建 Agent 系统并有可运行现场 demo）的完整案例。
当前 0.6.3 的推荐演示路径见 [docs/course/README.md](docs/course/README.md)：
使用本地 Acme 静态靶标（`scripts/demo-target.ps1`，目标填 `http://host.docker.internal:9999/`）
即可现场演示，**不依赖 VMware**。以下 S13、P01–P12 与 VM 靶场说明保留为 0.4 之前的历史实验参考；
只做 0.6.3 课程演示与报告时，以课程指南和 [docs/0.6.3-user-manual.md](docs/0.6.3-user-manual.md) 为准。

## 环境要求

- Python >= 3.11
- `uv`
- Docker Desktop（运行宿主 attacker 容器）
- VMware Workstation（**可选**，仅复现 0.4 之前 P01–P12 VM 靶场时使用；0.6.3 课程演示用本地 Acme 靶标）

## 快速开始

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv sync
uv run python -m mini_cochise.cli --help
uv run pytest -q
```

## S13：一键启动与现场演示

S13 后演示只开一个端口：`npm run build` 的产物由 FastAPI 在 `/` 托管，
API 仍使用同一端口的 `/api/*`。正常演示不再需要单独运行 Vite。

### 环境要求

- Windows 10/11，PowerShell 7 或 Windows PowerShell 5.1
- Python >= 3.11（建议由 `uv` 管理）
- `uv`
- Node.js >= 20 与 npm
- Docker Desktop（Docker Engine 已启动）
- VMware Workstation，目标 VM 为 Ubuntu 22.04/24.04，运行 DVWA + 内网 Audit API
- 目标 VM 上已把 `lab/` 放到 `/opt/mini-cochise-lab` 并执行过 `bash target/reset.sh up`

网络拓扑见 [lab/README.md](lab/README.md)：Windows 运行 attacker 容器和
Mini Cochise 后端；目标 VM 只暴露 DVWA 的 `8080`，Audit API `8000` 只在 VM
内部 `back_net`，不发布到宿主机。attacker 容器不挂 Docker socket，也看不到
`proof_seed`。

### 目标 VM 网络配置

- 推荐 VMware **Bridged** 模式；NAT 也可用，但 Docker Desktop 必须能路由到
  VM 地址。
- 给目标 VM 固定 IP，并在 `.env` 写入 `TARGET_VM_IP`（例如本机实验环境是
  `192.168.132.11`）。
- 从 Windows 验证：
  ```powershell
  Test-NetConnection 192.168.132.11 -Port 8080
  ```
- 在 VM 内验证：
  ```bash
  cd /opt/mini-cochise-lab
  bash target/reset.sh up
  bash target/reset.sh reset
  ```
- 若要 `demo.ps1` 自动重置目标 VM，配置 SSH：
  ```dotenv
  TARGET_VM_SSH_HOST=192.168.132.11
  TARGET_VM_SSH_USER=target
  TARGET_VM_SSH_KEY=C:\Users\yourname\.ssh\id_ed25519
  TARGET_VM_LAB_DIR=/opt/mini-cochise-lab
  ```
  SSH 用户需要能执行 VM 内的 `docker compose`。未配置 SSH 时，
  `scripts/demo.ps1` 的重置会失败并给出提示；可以手动在 VM 中执行
  `bash target/reset.sh reset`，再运行 `demo.ps1 -SkipReset`。

### 配置 `.env`

复制 `.env.example` 为 `.env`，填入模型服务配置。一个可用的示例：

```dotenv
PLANNER_MODEL=deepseek/deepseek-flash
EXECUTOR_MODEL=deepseek/deepseek-flash
COMPRESSOR_MODEL=deepseek/deepseek-flash
LITELLM_API_KEY=your-model-provider-key
MINI_COCHISE_MODE=live
MINI_COCHISE_PORT=9167

TARGET_VM_IP=192.168.132.11
TARGET_WEB_PORT=8080
TARGET_VM_SSH_HOST=192.168.132.11
TARGET_VM_SSH_USER=target
TARGET_VM_SSH_KEY=C:\Users\yourname\.ssh\id_ed25519
TARGET_VM_LAB_DIR=/opt/mini-cochise-lab
```

可选：`GITHUB_TOKEN` 用于 Tool Rack 接入公开 GitHub 仓库时的 API 额度；
`GITHUB_PROXY` 或系统代理用于 GitHub 网络。真实 Key/Token 只放 `.env` 或
环境变量，不提交到 Git。

### 启动命令

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv sync
powershell -ExecutionPolicy Bypass -File scripts\check_env.ps1
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
powershell -ExecutionPolicy Bypass -File scripts\demo.ps1 -TaskId P01 -Mode live
```

`start.ps1` 会检查 Docker 和目标 VM、启动 attacker 容器（若未运行）、读取
`.env`、执行 `npm run build`、在 `127.0.0.1:9167` 启动 FastAPI 并打开浏览器。
如果 9167 被占用，先停止旧进程，或使用 `-Port 9177`。单端口模式下：

```text
http://127.0.0.1:9167/       -> 前端 SPA
http://127.0.0.1:9167/api/   -> FastAPI
```

`demo.ps1` 默认使用正式任务 `P01` 和 `live` 模式；它会调用
`POST /api/lab/reset` 重置 attacker 容器与目标 VM，再创建固定任务 session，
打印并打开 `http://127.0.0.1:9167/session/<session-id>`。脚本会拒绝
非 `P01`–`P12` 的任务，并在 `live_configured=false` 时阻止 live 演示，
避免用 mock 或预录结果冒充现场运行。

### Demo 输入与预期输出

输入：任务 `P01`（来自 `tasks/manifest.json` 的正式测试集），模式 `live`；
目标 VM 的 `8080` Web 服务。

预期输出：

```text
Mini Cochise is running:
  UI + API : http://127.0.0.1:9167/
  ...
Demo session started.
  Task     : P01 (...)
  Mode     : live
  Session  : sess-...
  URL      : http://127.0.0.1:9167/session/sess-...
```

在 Session Workspace 中应看到 `run_start`、Planner 规划、`http_request` /
`submit_proof` 的 `tool_call`/`tool_result`、`verifier` 事件，最终
`success=true`、`stop_reason=verifier_accepted`。完整轨迹写入
`logs/sessions/sess-*.jsonl`。

现场演示的备用轨迹：`logs/demo_backup.jsonl`（取自 S13 实时 P01 live demo，
`verifier_accepted`，不是 mock，也不是预录冒充实时；源 session 为
`sess-20261219-145251-d0e94a`）。
30 秒截图序列：`web/screenshots/demo-sequence/demo-30s.gif`，说明见
[storyboard.md](web/screenshots/demo-sequence/storyboard.md)。

### 故障处理

- **目标 VM 不可达**：确认 VM 已启动；`Test-NetConnection <IP> -Port 8080`；
  检查 VMware 网络模式、VM 防火墙和 `bash target/reset.sh up`。
- **attacker 容器不在运行**：
  `docker compose -f lab/attacker.compose.yml up -d`，然后
  `uv run python -m mini_cochise.cli lab-smoke`。
- **容器隔离检查失败**：确认 `mini-attacker` 未挂载 `/var/run/docker.sock`，
  且容器内不存在 `/opt/mini-cochise-lab/target/proof_seed`；重新创建容器。
- **Live 演示被阻止**：`.env` 缺少模型或 Key，或修改 `.env` 后未重启后端；
  重新运行 `scripts/start.ps1`，并确认 `/api/settings` 的
  `live_configured=true`。
- **端口 9167 被占用**：停止旧服务，或用
  `scripts/start.ps1 -Port 9177`，并把 `demo.ps1` 的 `-BaseUrl` 改为
  `http://127.0.0.1:9177`。
- **前端空白或 `/` 返回 503**：在 `web/` 执行 `npm run build`，再重启后端。
- **demo 重置失败**：检查 `.env` 中的 `TARGET_VM_SSH_*`、SSH 用户是否能执行
  VM 内 Docker；也可以手动 `bash target/reset.sh reset` 后使用
  `demo.ps1 -SkipReset`（仅用于已手动重置的情况）。
- **GitHub 获取 metadata 返回 403**：在 `.env` 配置 `GITHUB_TOKEN`，并确认
  代理（`GITHUB_PROXY` 或 Windows 系统代理）可用。

## 真实红队 Agent：自定义目标

工作台不再局限于 `P01`。`start-agent.ps1` 不要求预先配置 VM 靶场，启动后在
页面填写目标地址和检测指令即可启动真实 live 会话：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1
```

- 目标地址必须是 `http://` 或 `https://` 的绝对 URL；默认 scope 从该 URL 的
  host/port 生成。
- 页面选择“实时”，填写“检测指令”，点击“启动检测”。请求会创建 `C-xxxxxxxx`
  类型的自定义任务，Planner/Executor 会真实调用 `run_shell`、
  `http_request`、`read_file` 或已启用外部工具。
- 目标必须能从 `mini-attacker` 容器访问；Windows 宿主上的临时服务可用
  `http://host.docker.internal:PORT/`。
- 开放式检测没有固定 proof verifier，结束后显示“检测结束”，`success` 字段为
  `false`；正式 `P01`–`P12` 才使用 `verifier_accepted`。
- 目标配置、指令、预算和执行事件写入 session JSONL；后续的报告、人工复核、
  工具确认门、RoE 和 RedAmon 风格项目工作区见
  [docs/frontend-review-plan.md](docs/frontend-review-plan.md)。

发布包可通过 `uv run python scripts/package_release.py --version 0.4.0` 生成；
默认放在 `release/`，不包含 VM 靶场、`.env`、日志、缓存和密钥。Git 标签
`v*` 会触发 `.github/workflows/release.yml` 创建 GitHub Release。
当前发布页：<https://github.com/Dauver-0v0/mini-cochise/releases/tag/v0.4.0>。

## 当前状态

S2/S2.5：已实现 pydantic 任务/运行模型、`tasks/manifest.json` 加载与路径校验、确定性 SHA-256 verifier，以及 3 个合成 smoke 任务（T00–T02）。任务模型支持本地任务与 VM 靶机任务（`TargetSpec`，含 host、web_port、scheme、base_url、scope、reset），verifier 类型支持 `sha256`、`token_hash`、`report_fields`、`behavior`。

S3：已实现 VM 靶场与工具层。目标 VM（VMware Workstation）内运行 DVWA + 内网 Audit API，Windows 主机运行 attacker 容器；提供 `VmLabEnvironment`、`ToolRegistry`（`run_shell`、`read_file`、`http_request`、`submit_proof`）和 `lab-smoke` 命令。靶场部署见 [lab/README.md](lab/README.md)。

S4：已实现 `LLMClient`（LiteLLM 实时调用、usage/token/cost/耗时记录、API Key 脱敏、离线 mock）与 `Planner`（prompt、PlannerTaskSpec 校验、非法 JSON 修复重试 1 次、format_error）。CLI `plan` 支持 `--mock` / `--live`。

S5：已实现 Executor、Controller、最小 Knowledge Base、事件日志与 `run` 命令，支持 `--task`、`--config`、`--mock`、`--live`、`--max-steps`。T00 的 mock 与 DeepSeek live 纵向闭环均可完成并写入 `logs/run-*.jsonl`。

S6：已扩展 Knowledge Base（按 type/keyword/最近 N 条查询、重复尝试去重、每次运行持久化到 `logs/<run_id>/kb.json`），并实现基于阈值或每 6 轮的上下文压缩器；压缩结果保留 `evidence_event` 可追溯性，写入 `context_compaction` 事件和压缩前后 token 数。

S7：已实现 `replay`（按时间重放 JSONL，不调用 LLM）与 `analyze`（成功率、平均步数/工具调用/token/耗时、成本、人工干预、失败分类和 CSV 导出）。

S8：已定义正式授权渗透任务 P01–P12（DVWA + 内网 Audit API），扩展 `TaskManifest`（objective/credentials/reset/estimated_steps），实现 `token_hash`、`report_fields`、`behavior` verifier，以及目标 VM 上的 DVWA 初始化、低权限账号、proof seeds 和数据库 proof 注入脚本。P03–P09 已补齐低权限测试账号；P12 的 `submit_proof` 事件回环已修复；`run --reset` 可在运行前重置共享靶场。

S9：已实现 B0（单次 LLM，无工具）、B1（扁平 ReAct，有工具循环，无 Planner/KB/压缩）、B2（Mini Cochise）三套共用 manifest、verifier 和 JSONL 格式的评测系统；新增 `eval` CLI、5 题 pilot、正式重复次数、CSV/报告/元数据输出和任务/verifier 冻结哈希校验。已完成 live pilot（15 次）和 formal（60 次）评测：B0 1/12、B1 11/24、B2 8/24；B2 未超过 B1，失败分析见 [eval/failure_analysis.md](eval/failure_analysis.md)。实现说明见 [docs/s9-evaluation.md](docs/s9-evaluation.md)。

S10：已在 [web/](web/) 创建独立的 React + TypeScript + Vite 战术终端 Hub 原型（全 mock 数据，不接后端）。首页包含居中的 SESSION 主按钮、六个可打开 Drawer 的小入口、切角面板、状态环、网格与扫描线；`/session/:id` 为占位工作区。说明见 [web/README.md](web/README.md)。

S11：已实现 FastAPI + SSE 后端和 Session Workspace。`serve` 提供会话创建/状态/事件流/停止/重试及 tools、artifacts、failures、knowledge、settings API；前端 SESSION 按钮调用 `POST /api/sessions`，工作区显示任务节点图、节点输入/工具/观察/证据 ID、实时事件流，并支持停止、重试、刷新恢复与空状态。mock 与 live 两种会话模式均已验证。说明见 [docs/s11-api.md](docs/s11-api.md)。

S12：六个入口已接入真实后端数据：工具注册表与健康检查、scope/种子/日志资产、历史 session 与 JSONL 轨迹、日志生成失败记录及 replay、KB 事实搜索、运行配置与持久化偏好。设置页只显示 API Key 的配置状态。说明见 [docs/s12-data.md](docs/s12-data.md)。

S12A：新增 SQLite AssetRegistry 与 AssetExtractor（scope、compose、nmap/curl/HTTP/工具输出抽取，observation 历史保留，关系边和 finding 带 evidence）以及 GitHub 工具接入服务。`tools_cache/` 固定缓存 clone/build/metadata，构建与 healthcheck 在隔离容器内完成；支持 Dockerfile、Go/Python/Node CLI、HTTP API 与预构建镜像，启用后的外部工具会进入 Planner/Executor。ffuf 已真实接入、启用并完成一次真实调用；接入失败保留旧版 ready manifest，支持 `GITHUB_TOKEN`、代理和离线 metadata 缓存。说明见 [docs/s12a-platform.md](docs/s12a-platform.md)。

S13：已实现单端口部署和现场演示脚本：FastAPI 托管 `web/dist` 并提供 SPA
回退；`scripts/start.ps1` 一键检查环境、构建前端、启动后端并打开浏览器；
`scripts/demo.ps1` 重置靶场并启动正式任务 `P01` 的 live session；
`scripts/check_env.ps1` 检查 Python/uv/Node/Docker、attacker 隔离、目标 VM
Web 端口和 API 配置。备用轨迹与 30 秒截图序列见 `logs/demo_backup.jsonl`
和 `web/screenshots/demo-sequence/`。验证记录：S13 实时 P01 demo 完成
`verifier_accepted`（2 steps，12.343s）；在干净目录完成 `uv sync`、
`check_env.ps1`、`start.ps1`（单端口 200）、`demo.ps1` 机制冒烟和测试
（150 passed, 4 skipped；无历史日志时日志型测试跳过）。

```powershell
uv run python -m mini_cochise.cli list-tasks
uv run python -m mini_cochise.cli lab-smoke
uv run python -m mini_cochise.cli serve --host 127.0.0.1 --port 9167
uv run python -m mini_cochise.cli plan --task P01 --mock
uv run python -m mini_cochise.cli run --task P01 --config configs/demo.yaml --mock
uv run python -m mini_cochise.cli run --task P12 --config configs/demo.yaml --mock --reset
uv run python -m mini_cochise.cli eval --config configs/eval.yaml --limit 5 --pilot --mock
uv run python -m mini_cochise.cli replay logs/run_example.jsonl
uv run python -m mini_cochise.cli analyze logs --out eval/smoke_results.csv
```

## 目录结构

```text
mini-cochise/
├─ .env.example
├─ pyproject.toml
├─ configs/
├─ docs/
├─ eval/
├─ lab/                # 目标 VM Compose、Audit API、attacker 容器
├─ logs/
├─ scripts/
├─ src/mini_cochise/
├─ tasks/
└─ tests/
```

## 配置

复制 `.env.example` 为 `.env` 后填入自己的模型、API Key 与 `TARGET_VM_IP` 等靶场变量；不要提交 `.env`。
