# Mini Cochise Agent 0.6.2

Windows 上的单机红队 Agent 工作台。默认打开 **http://127.0.0.1:9167/**。

0.6.2 落地了此前 0.6.1 标注的全部后续项：

- **项目级数据目录**：新建/写入使用 `logs/projects/<project_id>/`（项目、会话、日志、KB、
  报告都在项目目录内）；旧 `logs/workspace/`、`logs/sessions/` 仍可读取，并可在
  **设置 → 数据目录 → 项目级存储 / 迁移** 先扫描再复制迁移（迁移后重启生效，旧文件保留）。
- **会话 / 项目删除**：会话菜单新增「删除会话」（终态可删，活动会话 409；清理 meta/JSONL/
  KB/报告/workspace/记忆引用）。删除项目时可勾选同时删除项目数据（项目目录移入
  `logs/_trash/`，不直接擦除）。
- **项目累计预算**：项目设置可填 Token 上限与费用上限（0=不限），展示累计用量；
  超限后创建/重试/续跑返回 409；运行中按剩余 Token 收敛本次预算。
- **每会话独立 workspace + 容器级 egress 硬隔离**：实时会话（`MINI_COCHISE_PER_SESSION_RUNTIME=1`，
  启动脚本默认开启）为每个会话创建独立 internal Docker 网络、scope 限定的 egress 代理容器
  与加固的 attacker 容器；attacker 容器只能通过代理访问会话 scope 内的 `host:port`，
  直接访问 scope 外地址会被网络层阻断。会话结束时自动清理容器、代理与网络。
- **MCP 服务器（真实 stdio 接入）**：工具与扩展 → MCP 服务器 可新增/编辑/启停/刷新/删除，
  后端以 stdio JSON-RPC 2.0（`initialize` → `tools/list` / `tools/call`）探测与调用工具。
  工具名 `mcp__<server_id>__<tool>`；新建会话可勾选启用为附加工具。env 值只存密钥存储，
  界面只显示键名。
- **技能（Skills）**：工具与扩展 → 技能 可管理可复用说明/清单，内置 Web 侦察清单、
  证据复核清单、报告摘要要点（可编辑/停用不可删）。新建会话勾选后注入规划器、执行器
  与问答上下文。
- **工具接入进度持久化**：最近 GitHub 接入任务在刷新/重启后恢复，运行中任务继续轮询；
  同仓库已有进行中任务时复用现有任务，不重复开线程。
- 0.6.1 已有能力保留：项目制工作区、资产气泡图、聊天式 Agent 对话、权限模式
  （仅问答 / 沙箱 / 完全权限）、推理等级、团队协作、设置内多厂商模型管理、报告与人工复核、
  工具启停/删除、审计修复（白名单硬校验、recon 审批门、角色中文化、日志脱敏等）。

发布包包含 FastAPI、构建好的 React 前端、Planner/Executor、团队协作、工具运行环境
（attacker 容器与 `lab/egress_proxy` 代理源码）、任务与配置；**不包含 VM 靶场、DVWA、
Audit API、proof seed、历史日志、模型密钥或任何目标镜像**。目标在页面里指定，请只对授权目标使用。

## 环境要求

- Windows 10/11
- Python 3.11+、`uv`
- Docker Desktop（Linux containers；首次启动需要能构建或已有
  `golang:1.26-alpine`、`alpine:latest` 基础镜像）
- 访问模型服务所需的网络/代理环境变量（可选；也可以完全在页面里配置供应商）

目标必须能从 Docker 容器访问；Windows 宿主上的服务可用
`http://host.docker.internal:PORT/`，局域网目标需要 Docker Desktop 能路由到。

## 启动（无需预先写 API Key）

```powershell
Expand-Archive .\mini-cochise-0.6.2-windows.zip -DestinationPath .\mini-cochise-0.6.2
Set-Location .\mini-cochise-0.6.2
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

默认端口 `9167`，可用 `-Port 9177` 改端口。`start-agent.ps1` 检查 Docker、
启动 `mini-attacker`、按需构建 `mini-cochise-egress-proxy:local` 镜像、启动 FastAPI
并托管前端，打开 `http://127.0.0.1:9167/`。首次启动不要求 `.env` 里已有模型 Key。
`start-agent.ps1` 默认设置 `MINI_COCHISE_PER_SESSION_RUNTIME=1` 开启每会话隔离运行；
在 `.env` 显式写 `MINI_COCHISE_PER_SESSION_RUNTIME=0` 可关闭（不建议，关闭后无容器级 egress 限制）。

### 首次配置模型

1. 打开页面左下角 **设置**。
2. 在 **模型供应商** 点击 **新增供应商**：名称、Base URL（OpenAI 兼容接口，
   例如 `https://api.deepseek.com/v1`）、API Key（只写不读）、模型列表、默认模型、
   API 风格（OpenAI 兼容 / LiteLLM）。
3. **测试连接** 确认可用，再在 **角色分配** 为规划器 / 执行器 / 上下文压缩器
   选择供应商与模型（可以来自不同厂商）。
4. 点击底部 **保存设置**。之后启动/续跑会话立即使用所选配置。

`.env` 仍可作为回退配置（`PLANNER_MODEL` / `EXECUTOR_MODEL` /
`COMPRESSOR_MODEL` / `LITELLM_API_KEY` 等），但不是启动前提。

## 使用

1. 打开 `http://127.0.0.1:9167/`，在 **工作区 · Projects** 选择历史项目，或
   在右侧 **新建项目** 填写：项目名称、目标 URL、scope（每行一个）、检测指令、
   是否开启工具审批。
2. 进入项目工作区后点击 **新建会话**。弹窗中填写：
   - 会话标题（可选）
   - 首条检测指令（必填；每次空白，不复用上一个会话）
   - 执行权限：仅问答 / 沙箱（默认）/ 完全权限
   - 推理等级：自动 / 低 / 中 / 高
   - 技能（可选）：勾选已启用技能，说明注入规划/执行/问答上下文
   - 附加工具（插件 / MCP，可选）：默认不选；勾选后加入本会话 `allowed_tools`
   - 是否启用智能体团队协作
3. 中间气泡图展示项目检测到的资产、主机、端口、服务、端点、发现、证据与知识节点：
   - 点击气泡查看详情与证据；滚轮缩放、拖拽平移、复位、重新布局
   - 顶部可按类型过滤、搜索；“全部类型”可展开证据/知识
   - 选中气泡后可在浮层中 **直接输入命令** 或点击快捷命令发给右侧 Agent
4. 右侧 **Agent 对话** 是聊天式时间线：用户消息、Agent 最终回复、可折叠工具卡、
   Recon 事件、团队卡片、审批卡；底部输入框 Enter 发送、Shift+Enter 换行。
   运行中发送会排队，终态发送会自动创建续跑会话并切换到新会话。
5. 会话操作菜单：置顶 / 取消置顶、重命名、分叉、复制会话 ID / 链接、
   在其他应用打开、归档 / 取消归档、**删除会话**（活动会话需先停止）。
6. 对话头部可选择 **推理等级** 与 **团队协作**；项目设置可修改项目累计 Token/费用上限、
   RoE 与跨会话记忆。
7. **工具与扩展** 页面：
   - 内置工具 / 插件：启停、删除插件、GitHub 仓库接入与进度恢复
   - MCP 服务器：新增（名称、命令、参数、环境变量、超时）、编辑、刷新工具列表、
     启用/停用、删除；保存后立即探测工具，失败显示 last_error
   - 技能：新增/编辑/启用/停用/删除（内置技能不可删）
8. 会话结束后点击顶部 **报告**：查看摘要/统计/发现/Markdown 正文，下载 `report.md`，
   填写人工复核，以及向报告只读提问。

## 数据目录与项目级布局

默认数据根目录是 `logs/`（相对项目目录）。0.6.2 起：

```text
logs/
  settings.json / secrets.json / ui_settings.json / assets.sqlite3 / lab.jsonl
  skills.json / mcp_servers.json
  projects/<project_id>/
    project.json
    sessions/<session_id>.json
    sessions/<session_id>.jsonl
    sessions/<session_id>/kb.json, compression.json
    reports/<session_id>.json|md, project-<project_id>.json|md
  _trash/                       # delete_data=true 删除项目时移入
  workspace/                    # 0.6.1 旧布局（迁移前/迁移后副本，仍可读）
  sessions/                     # 0.6.1 旧事件日志（仍可读）
```

数据根目录解析顺序：

1. 环境变量 `MINI_COCHISE_DATA_DIR`（优先级最高）
2. 配置文件 `configs/storage.json` 的 `data_dir`
3. 默认 `<项目目录>/logs`

可在 **设置 → 数据目录** 修改并保存（留空恢复默认），保存后重启后端生效；切换目录不会自动
迁移旧数据，供应商配置与密钥也在数据目录内。**项目级存储 / 迁移** 区域可「扫描旧数据」
（dry-run）和「迁移旧数据（复制）」；迁移结果写 `logs/migration-report.json`，迁移后需重启生效。
旧布局文件在复制模式中保留。

## 每会话隔离运行说明

`MINI_COCHISE_PER_SESSION_RUNTIME=1` 时，每个实时会话：

- 使用独立 workspace `lab/attacker/workspace/sessions/<session_id>`（挂载到容器 `/workspace`）；
- 创建 internal Docker 网络、scope 限定的 egress 代理容器（`mc-proxy-*`）与加固的
  attacker 容器（`mc-attacker-*`）；
- attacker 容器设置 `HTTP_PROXY/HTTPS_PROXY=http://egress-proxy:3128`，只能通过代理访问
  会话 scope 内的目标 `host:port`；直接访问 scope 外地址会被网络层阻断。
- 支持 HTTP/HTTPS 代理类工具（`http_request`、curl 等）；绕过代理的原始 socket 工具
  （如 nmap 直接扫描目标）在该隔离模式下无法直接到达目标，这是隔离带来的预期限制。
- 会话结束、失败或被停止时自动清理该会话容器、代理与内部网络。

如关闭该开关，则回退到共享 `mini-attacker` 容器（仍使用每会话 workspace 子目录与 scope 校验，
但没有容器级网络隔离）。

## 包内容

```text
src/                 Python 后端
web/dist/            已构建前端
web/src/             前端源码
tasks/               正式任务 manifest
configs/             运行配置
scripts/             start-agent / start / check_env
lab/attacker/        Docker 攻击运行环境
lab/attacker.compose.yml
lab/egress_proxy/    会话 egress 代理 Go 源码与 Dockerfile
docs/                调研、接口契约、审计报告与发布说明
```

不包含：VM 靶场、target.compose.yml、DVWA、proof_seed、真实日志、`.env`、
`tools_cache/`、`node_modules/`、`.venv/`、模型密钥或开发缓存。

## 故障处理

- `Docker engine is not available`：启动 Docker Desktop 后重试。
- `Attacker container` 不运行：`docker compose -f lab/attacker.compose.yml up -d`。
- 实时会话启动失败并提示 egress proxy：执行
  `docker build -t mini-cochise-egress-proxy:local lab/egress_proxy`，或重新运行
  `scripts/start-agent.ps1`（会自动构建）；检查 `logs/server.err.log`。
- 目标通过代理不可达：确认目标在会话 scope 内、在 attacker 网络可达，且 scope 使用
  `host:port` 或完整 URL；从代理容器可 `docker exec <mc-proxy-*> ...` 排查。
- 页面提示“服务离线”：检查 `logs/server.err.log`，并确认 9167 端口没有被占用。
- 端口冲突：`scripts/start-agent.ps1 -Port 9177`。
- MCP 服务器 status=failed：检查 `last_error`、命令/参数是否本机可执行、超时是否足够，
  修改后点「刷新工具」。env 值不回显，编辑时留空保持、勾选清空才会清空。
- 技能/工具会话未生效：确认新建会话时勾选了对应技能/附加工具；已创建会话的 `allowed_tools`
  与技能列表不会事后改变。
- 修改数据目录后数据没变：重启后端；确认没有设置 `MINI_COCHISE_DATA_DIR`；迁移完成后需重启。

## 版本

`0.6.2`：项目级数据布局与迁移、会话/项目删除、项目累计预算、每会话 workspace 与容器级
egress 硬隔离、MCP stdio 真实接入、技能库、工具接入任务持久化。

`0.6.1`：权限模式三档、工具白名单与 recon 审批门、工具四分类、数据目录校验与
待重启展示、角色中文化、审批默认修复、通配 CORS 移除、日志脱敏等审计修复。

`0.6.0`：独立新建会话弹窗、会话操作菜单、推理等级、三专家智能体团队协作、数据目录配置、
工具启停/删除、资产页搜索区修复、默认端口 9167。

`0.5.0`：项目/历史项目工作区、持久侧栏、聊天式 Agent 对话、资产气泡图与气泡命令、
设置内多厂商模型/API 管理、确定性 recon、工具审批/RoE、报告与人工复核、只读报告
问答、跨会话项目记忆、会话续跑与历史持久化。

`0.4.0`：可配置目标、实时 Agent 会话、真实工具调用、FastAPI 单端口前端、资产台账、
工具管理和自定义目标执行。
