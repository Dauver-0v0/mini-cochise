# Mini Cochise Agent 0.6.4

Windows 上的单机红队 Agent 工作台。默认打开 **http://127.0.0.1:9167/**。

完整功能与模块说明见 `docs/0.6.3-user-manual.md` 与 `docs/0.6.4-release-notes.md`。
课程 Pre / 期末报告交付指南见 `docs/course/README.md`；本地演示靶标用
`scripts\demo-target.ps1`（fixture 在 `demo/acme/`）。

**0.6.4 更新重点**：自然语言 GitHub 插件发现/候选选择/审批后接入；自定义会话的 `search_github_plugins`、`request_plugin_install` 与实验性 `pivot_open`/`pivot_close`/`pivot_status` SSH SOCKS 网络 pivot；P08/P09 相关修复（token_hash 候选自动捕获提交、带 Cookie/CSRF/提交按钮自动补全的 `http_request(auto_form=True)`）；新增 VMware B 类实验与绿色 release 估算文档。完整清单见 `docs/0.6.4-release-notes.md`。

**主推全量离线绿色包**：`release/mini-cochise-0.6.4-green-full-windows-x64.zip`（Windows x64，约 129.35 MiB，解压约 366 MiB）。解压后直接运行 `Start-MiniCochise.cmd`，不需要安装 Docker Desktop、uv、Node/npm 或系统 Python。包内包含便携 CPython 3.12/依赖、预构建前端、Nmap、ffuf、sqlmap、curl，以及宿主机 `host` 执行模式。它没有容器隔离，`run_shell` 为可选 PowerShell 直执行；Docker 插件、容器态 MCP 和 VM/B 类 pivot 不在绿色包内启用。旧的 `package_release.py` 生成的是需要 Docker/uv/Node 的源码维护发布 ZIP，不等同于该绿色包。

以下为 0.6.3 基线能力（0.6.4 继续保留）：

0.6.3 在 0.6.2 基础上重点把 MCP 升级为可治理的持久执行层，并接入 Streamable HTTP：

- **MCP stdio 容器化**：stdio MCP 默认 `runtime=container`，经 `docker exec -i` 在会话
  attacker 容器内运行，只挂载该会话 workspace；env 用 `-e` 注入，不回退宿主机。
  `runtime=host` 仅保留为显式调试选项。attacker 镜像新增 nodejs/npm，支持 `npx` 型 MCP。
- **持久 MCP 会话与恢复**：按 `(server, session)` 懒启动、只 initialize 一次、并发请求复用、
  超时/取消、崩溃后指数退避重连（最多 3 次）、空闲回收、接口容量淘汰、stderr 环形日志与
  连接健康状态。
- **Streamable HTTP 传输**：支持 `type=http` 的远程 MCP、JSON/SSE 响应、`Mcp-Session-Id`、
  `MCP-Protocol-Version`、协议版本协商；会话内每次请求都做 URL scope 预检，禁重定向。
  创建/编辑/刷新页的「测试连接」会实时探测并显示工具、协议与延迟。
- **按服务器 + 按工具治理**：工具可独立启用/禁用、设置风险等级
  `read / active / exploit`、审批策略 `inherit / always / never`；危险工具默认禁用。
  `sandbox` 下按风险与策略触发审批，`qa` 全拒，`full` 跳过审批但仍受 scope/白名单/容器边界约束。
- **JSON Schema 校验与审计**：调用前校验参数；大输出截断并把完整脱敏文本落 artifact；
  每次 MCP 调用写入项目 `sessions/mcp/audit.jsonl`（管理端 `mcp_audit.jsonl`）。
- **MCP 工具页体验**：粘贴 `mcpServers` JSON 批量导入、内置模板、tools/list 与
  inputSchema 折叠查看、连接状态/stderr 日志、工具策略即时编辑。
- **审批卡**：MCP 工具审批增加服务器名、MCP 工具名、风险等级、审批策略、传输类型。
- **已知边界**：Streamable HTTP MCP 请求由后端进程直接发起（经应用层 URL scope 预检，
  不经过会话容器 egress 代理转发），不跟随宿主环境代理；OAuth 交互式授权与旧版
  HTTP+SSE 传输未包含在本版本。stdio MCP 才默认在会话容器内执行。
- 0.6.2 已落地并保留：项目级数据布局与迁移、会话/项目删除、项目累计预算、每会话
  workspace 与容器级 egress 硬隔离、技能库、工具接入任务持久化；以及项目制工作区、
  资产气泡图、聊天式 Agent 对话、权限模式（仅问答 / 沙箱 / 完全权限）、推理等级、
  团队协作、多厂商模型管理、报告与人工复核、工具启停/删除、审计修复等。

发布包包含 FastAPI、构建好的 React 前端、Planner/Executor、团队协作、MCP 传输与管理
模块、工具运行环境（attacker 容器与 `lab/egress_proxy` 代理源码）、任务与配置；**不包含
VM 靶场、DVWA、Audit API、proof seed、历史日志、模型密钥或任何目标镜像**。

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
Expand-Archive .\mini-cochise-0.6.3-windows.zip -DestinationPath .\mini-cochise-0.6.3
Set-Location .\mini-cochise-0.6.3
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

默认端口 `9167`，可用 `-Port 9177` 改端口。`start-agent.ps1` 检查 Docker、
启动/重建 `mini-attacker`（0.6.3 需要镜像内 nodejs/npm，旧容器缺少 node 时启动脚本会自动
`docker compose up -d --build`）、按需构建 `mini-cochise-egress-proxy:local` 镜像、启动 FastAPI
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
   - MCP 服务器：
     - 新增/编辑：选择 stdio（命令、参数、env、runtime）或 HTTP（URL、headers），支持超时、
       启用与探测镜像；`runtime=container` 为默认，`host` 仅显式选择。
     - 「导入 JSON」：粘贴 `{"mcpServers": {...}}` 批量导入，支持模板、probe 选项与逐条错误；
     - 每张服务器卡片显示 transport/runtime、连接状态、延迟/重启次数、协议与 serverInfo；
       「测试连接 / 刷新工具」重新探测，「日志」查看 stderr/通知；
     - 工具列表可展开 inputSchema，并就地切换启用、风险等级与审批策略；
     - 保存后立即探测工具，失败显示 last_error；env/header 值只存密钥存储，界面仅显示键名。
   - 技能：新增/编辑/启用/停用/删除（内置技能不可删）
8. 会话结束后点击顶部 **报告**：查看摘要/统计/发现/Markdown 正文，下载 `report.md`，
   填写人工复核，以及向报告只读提问。

## 数据目录与项目级布局

默认数据根目录是 `logs/`（相对项目目录）。0.6.2 起：

```text
logs/
  settings.json / secrets.json / ui_settings.json / assets.sqlite3 / lab.jsonl
  skills.json / mcp_servers.json / mcp_audit.jsonl
  mcp_artifacts/<server_id>/<call_id>.txt       # 管理端大输出 artifact（会话内写入 sessions/mcp/）
  projects/<project_id>/
    project.json
    sessions/<session_id>.json
    sessions/<session_id>.jsonl
    sessions/<session_id>/kb.json, compression.json
    sessions/mcp/audit.jsonl, <server_id>/*.txt # 0.6.3 会话 MCP 审计与大输出 artifact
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
- 0.6.3 的 MCP stdio 默认在同一个会话 attacker 容器内运行（`runtime=container`），使用
  该会话 workspace 与容器环境；会话结束时先关闭 MCP 连接再清理容器。
- Streamable HTTP MCP 在会话内按任务 scope 对 URL 做预检；管理端创建/刷新时允许任意
  http(s) URL 作为配置探测。HTTP 请求不遵循宿主 HTTP(S)_PROXY、不跟随重定向。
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
scripts/             start-agent / start / check_env / demo-target
demo/acme/           课程演示用本地静态 Acme 靶标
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
- MCP 服务器 status=failed：检查 `last_error`、命令/参数在 attacker 镜像内是否存在
  （例如 `python3`/`node`/`npx`）、超时是否足够；容器内探测使用受限一次性
  `docker run`（无网络，默认不挂载宿主工作区；探测本地 `/workspace/*.py` 脚本时需设置
  `MINI_COCHISE_MCP_PROBE_WORKSPACE` 为可信目录，只读挂载）。
  修改后点「刷新工具 / 测试连接」。env/header 值不回显，编辑时留空保持、勾选清空才会清空。
- MCP 容器探测提示镜像不存在：先重新运行 `scripts/start-agent.ps1`，或执行
  `docker compose -f lab/attacker.compose.yml up -d --build`，确认
  `mini-cochise-attacker:local` 已有 nodejs/npm；也可以为服务器配置 `image` 或设置
  `MINI_COCHISE_MCP_IMAGE`。
- MCP HTTP 调用提示 `MCP URL is outside the session scope`：把该 MCP 端点 `scheme://host:port`
  加入会话/项目 scope；管理端「测试连接」不受此限制。
- MCP 工具在 sandbox 下不弹审批：检查工具策略；`read + inherit` 与 `never` 会自动放行，
  `active/exploit + inherit` 或 `always` 会要求审批。可在工具列表里调整风险/审批策略。
- 技能/工具会话未生效：确认新建会话时勾选了对应技能/附加工具；已创建会话的 `allowed_tools`
  与技能列表不会事后改变。
- 修改数据目录后数据没变：重启后端；确认没有设置 `MINI_COCHISE_DATA_DIR`；迁移完成后需重启。

## 版本

`0.6.3`：MCP stdio 容器化、持久连接与崩溃恢复、按工具风险/审批治理、JSON Schema 校验、
大输出 artifact 与调用审计、mcpServers JSON 导入/模板/日志、Streamable HTTP 传输。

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
