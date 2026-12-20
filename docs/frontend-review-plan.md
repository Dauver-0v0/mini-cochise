# Mini Cochise 前端工作台改版计划（执行版）

> **0.5.0 交付更新（2026-12-20）**：本计划的 P0/核心缺口已经落地，详见
> [0.5.0 竞品调研](research-0.5.0-benchmark.md) 与
> [0.5.0 接口契约](0.5.0-api-contract.md)。当前已实现：
> 项目/历史项目入口与持久化、全局持久侧栏、项目三栏工作区（资产气泡图 + 聊天式
> Agent 对话）、气泡直接下命令、SSE/轮询实时更新、设置内多厂商 Provider 与角色
> 模型分配/连接测试/密钥只写不读、预算/字号/主题、报告 Markdown 与下载、人工复核、
> 只读报告问答、确定性 recon、工具审批/RoE、跨会话项目记忆、会话续跑与重启持久化、
> 资产/历史/工具页面。原先的只读评审台目标已废弃；本文件以下内容保留为
> 0.4 → 0.5 的需求与架构记录。
>
> **0.6.0 交付更新（2026-12-20）**：独立新建会话弹窗、会话操作菜单
> （置顶/重命名/分叉/复制 ID/复制链接/其他应用打开/归档）、推理等级、
> 三专家智能体团队协作、数据目录配置（`MINI_COCHISE_DATA_DIR` /
> `configs/storage.json` / 设置页）、内置与外部工具启停/删除、资产页搜索区
> 排版修复、默认端口 9167。接口见 `docs/0.6.0-api-contract.md`。
>
> **0.6.1 审计修复更新（2026-12-20）**：由 3 个审计 agent 对后端、前端与
> 安全/产品设计做只读审计，报告见 `docs/audit-0.6.1-*.md`。0.6.1 落地
> `permission_mode` 三档（`qa`/`sandbox`/`full`）、qa 只读闭环、工具白名单与
> recon 审批门、工具四分类（MCP/技能标注未支持）、角色中文化、数据目录校验与
> 待重启展示、审批默认修复、通配 CORS 移除、日志脱敏、移动端侧栏不可聚焦等；
> 接口见 `docs/0.6.1-api-contract.md`。
>
> **0.6.2 后续项落地（2026-12-20）**：项目级数据布局与旧数据扫描/复制迁移、会话与项目
> 删除（项目数据移入 `_trash`）、项目累计 Token/费用预算、每会话独立 workspace 与
> 容器级 egress 硬隔离（internal 网络 + scope 限定代理）、MCP stdio 服务器真实接入、
> 技能库（内置 + 自定义）、工具接入任务持久化与恢复。接口见 `docs/0.6.2-api-contract.md`。

> 修订说明：Codex 原计划把工作台收敛为“只读评审版”，并明确排除了目标配置、实时执行、工具调用和自动化攻击组件。本版恢复这些能力：默认是**可执行的授权渗透工作台**，只读评审作为独立模式保留。前端、后端、打包脚本和发布流程都以本版为准。

## 1. 目标与现状

### 1.1 目标

- 用户可以在页面中配置**任意授权目标**（URL、主机、端口、scope、凭据、任务目标、工具白名单、步数/时间/token 预算），选择 live 或 demo 模式，启动一次真实的 Planner → Executor → Tool → Evidence → Report 会话。
- 运行中的工具调用、命令、HTTP 请求、外部工具结果、观察、证据和失败必须实时可见；停止、重试、刷新恢复和 SSE 断线重连必须可用。
- 同一份会话记录支持只读“评审对话”、报告生成、人工复核；评审对话不执行工具，但执行模式下的 Agent 可以直接调用受 scope 限制的工具。
- 工具管理支持内置工具和 GitHub 外部工具（ffuf 等）；模型管理支持 OpenAI 兼容接口、测试连接和默认配置，密钥只从后端环境变量读取。
- 发布包不包含 VM 靶场、DVWA 镜像、proof seed、历史运行日志、`.env`、模型密钥或开发缓存；目标在执行时由用户/Agent 指定。
- 发布流程：合并 → 干净目录验收 → Git 提交并推送 → 版本标签 → GitHub Release（ZIP + `SHA256SUMS.txt`）。

### 1.2 当前基线

- `web/src` 已有新的深色控制台界面：左侧导航、工作台、会话详情、资产台账、运行档案、工具/设置抽屉；FastAPI 已在同一端口托管 `web/dist`。
- 后端已有会话创建/停止/重试/SSE、资产台账与关系图、失败与 replay、KB、工具接入、设置读取、`/api/lab/reset`。
- 缺口：
  1. `POST /api/sessions` 已扩展出 `target_url`、`instructions`、`scope`、`allowed_tools`、`max_steps`，可以启动自定义目标的无 verifier 检测会话；预置任务的 target override 尚未实现。
  2. 工作台已增加目标地址和检测指令输入框，能够启动自定义目标的 live 会话；任务预设选择、预算表单和续跑消息入口尚未实现。
  3. 报告、人工复核、评审对话、模型管理仍是计划项，没有前后端接口。
  4. 任务 manifest 的 `target` 是静态地址，无法在运行期覆盖为另一个靶场；没有“无 verifier 的开放式检测”会话。
  5. 发布脚本尚未把后端、前端、攻击运行环境和离线资源拆成可移植 release；现有 `scripts/start.ps1` 仍会检查 VM 靶场。
  6. GitHub 推送、版本标签和 Release 附件尚未完成。

## 2. 页面与功能

| 页面 | 功能（执行版） | 验收点 |
| --- | --- | --- |
| 工作台 / Agent 控制台 | 目标 URL/主机与端口、scope、授权说明、目标描述/自然语言指令、任务预设（P01–P12 或自定义）、live/演示模式、工具白名单、预算。点击“启动检测”创建真实会话并跳到会话页；输入校验失败在表单内提示。 | 可用任意可达目标启动会话；scope 之外的 URL 被后端拒绝；刷新后仍在同一会话；停止/重试/预算终止可用。 |
| 会话执行 | 左侧节点详情，中间任务节点，右侧实时事件；显示 planner、tool_call、tool_result、verify、run_end。支持自然语言“继续/改变检测方向”的 Agent 指令，后端按 scope 重新规划。 | live 会话能出现真实 `http_request`/`run_shell`/外部工具事件；真实证据写入日志；SSE 断开后自动重连；停止后终态可恢复。 |
| 会话评审 | 选择历史会话或导入记录，自然语言追问、筛选证据、生成复核摘要；回答带可点击证据 ID。评审模式只读，不向目标发请求。 | 刷新后继续同一对话；删除/缺失证据时明确显示缺少依据；评审对话不调用执行工具。 |
| 资产台账 | “图谱 / 列表”切换；以资产为中心展示资产 → 服务 → 发现 → 证据；搜索、类型过滤、缩放、适配视图；选中节点/边显示来源、时间和证据 ID。 | 所有边必须有 evidence 或明确标注 seed/scope 来源；无证据时不补造；窄屏用列表视图。 |
| 报告 | 会话完成或手动生成草稿；支持预览和 Markdown 下载。正文包含范围、数据来源、结果摘要、发现、证据索引、处置建议、待确认项；演示会话明确标记为“演示”。 | 每条结论有证据 ID；证据缺失写“未验证”；重复生成去重；不包含密钥、密码或原始敏感内容。 |
| 人工复核 | 报告附复核清单：确认范围、打开证据、核对预期/观察、记录差异、复查修复后的配置/日志。 | 成立与证据缺失样例都能复核；复核结论与原始记录分离可追踪。 |
| 设置 → 模型管理 | 维护 OpenAI 兼容厂商、模型、别名、默认配置和连接状态；测试连接；密钥只从后端环境变量注入。 | 未配置/不可达/认证失败/超时分别提示；响应和日志不回显密钥；连接测试不携带业务数据。 |
| 工具管理 | 内置工具状态与外部工具接入；GitHub URL 接入、进度、healthcheck、启用/重试；显示 Planner 可见工具。 | 未启用工具不出现在 Planner；外部工具可被 Executor 实际调用；失败不覆盖旧版本。 |

### 2.1 执行模式（恢复的核心能力）

- 输入：`target_url`、`target_host`、`target_port`、`scope[]`、`objective`、`instructions`、可选凭据、`allowed_tools[]`、`max_steps` / 时间 / token 预算、`mode=live|demo`。
- 后端把这些字段合成为本次运行的临时 `TaskManifest`，保存到运行记录；不修改仓库里的正式 P01–P12 manifest。
- 开放式检测没有固定 proof 时，运行结束条件为“Planner 结束 / 达到预算 / 用户停止”，结果写入 `report.json`/`report.md`，不能伪造 `verifier_accepted`。
- 有正式 preset 的任务仍走原有 verifier（token/report/behavior）；preset 的 target 可被本次运行的 target override 覆盖，但 scope 必须重新校验。
- `run_shell`、`http_request` 和外部 CLI 工具只接受当前会话 scope 内的目标；越界 URL、宿主路径、Docker socket 和 proof_seed 一律拒绝。
- Agent 对话在 live 模式下可触发重新规划/继续执行；在评审模式下只读，不调用工具。

### 2.2 参考 RedAmon 的优化（真实红队 Agent 必须具备）

参考材料：`H:\研究生项目\20261017 渗透测试智能体调研\RedAmon` 中的
`RedAmon_源码深读.md`、`RedAmon_资料收集.md` 和 RedAmon 控制台截图。
RedAmon 采用 MIT 许可；这里参考产品结构和控制机制，不复制其代码。

| RedAmon 能力 | 本项目落地方式 |
| --- | --- |
| Project/Target 工作区：一个项目绑定一个目标与范围 | 工作台增加项目/目标卡片，保存 target_url、scope、授权说明、创建时间；一个项目可创建多个 session；自定义 target 已是 S1/S2 的基础。 |
| 确定性侦察先于 Agent | 启动 live 检测时可选择“先跑一轮 recon”：用限定的 `run_shell`/`http_request`/外部工具收集端口、URL、端点和响应头，把结构化结果写入资产台账，再交给 Planner。失败时保留原始工具证据，不把失败当发现。 |
| 攻击面图承载跨阶段状态 | 继续使用 SQLite `assets`/`relations`/`observations`，在图谱中展示资产、服务、发现、证据、会话和发现项；不引入 Neo4j，避免增加部署门槛。 |
| SG-ReAct / 有界循环 | 在现有 Planner → Executor → KB 循环上增加检测阶段、重复调用熔断和每轮进度；先做单 Agent，不引入 Fireteam 并行，避免超出本项目规模。 |
| Tool Confirmation / RoE / 阶段门控 | 新增会话级 RoE 配置（排除目标、时间窗、是否允许主动扫描/利用类工具）和危险工具确认门：未获得确认的工具调用返回 `awaiting_confirmation`，用户 Allow 后继续；scope 检查仍在执行层硬拦截。 |
| Findings / 证据 / 流量留痕 | 每条 finding 关联 session、tool_call、evidence ID、输出摘要和来源工具；保留 JSONL 原始事件和可重放链接，报告中列出证据索引。 |
| 跨会话记忆（EvoGraph） | 在 KB 之外增加项目级历史摘要：新会话开始时只加载本项目的历史发现、失败原因和未验证假设；不加载其他项目数据。 |
| 模型管理、报告、Publish/Release | 与 RedAmon 的 LLM Providers/Reports 类似：模型连接测试、报告预览与导出、版本标签/Release 清单；密钥只在后端环境变量中。 |

本轮不盲目复刻 RedAmon 的 7 容器、Neo4j、Metasploit MCP、CypherFix 自动开 PR 或 Fireteam 并行；先保证单机可安装、目标可配置、真实工具可执行、证据可追溯。

## 3. 后端接口契约（实现时冻结）

| 接口 | 用途 | 关键字段 |
| --- | --- | --- |
| `GET /api/tasks` | 列出 P01–P12 预设 | `id`, `title`, `target`, `allowed_tools`, `verifier_type` |
| `POST /api/sessions` | 扩展现有接口，支持 preset 或自定义目标 | `task_id?`, `mode`, `target?`, `scope?`, `objective?`, `instructions?`, `allowed_tools?`, `budget?` |
| `POST /api/sessions/{id}/message` | live Agent 续跑/改向指令 | `message`；仅写事件/KB，不绕过 scope |
| `GET /api/sessions/{id}` / `events` | 状态、事件、SSE | 保持现有格式 |
| `POST /api/sessions/{id}/report` | 生成/刷新报告 | `format=markdown` |
| `GET /api/reports` / `GET /api/reports/{id}` | 报告列表与详情 | 关联 session/evidence |
| `GET/POST /api/reviews` | 人工复核清单与结论 | report_id, checks, reviewer, timestamp |
| `POST /api/sessions/{id}/review-chat` | 只读评审问答 | `question`, `record_id`；禁止工具调用 |
| `GET/PUT /api/models`、`POST /api/models/test` | 模型配置与测试 | alias/model/base_url/key_env；不返回密钥 |
| `GET /api/tools`、`POST /api/tools/{id}/enable`、`from-github`、重试 | 现有工具管理 | 保持兼容 |

- 所有新增接口要有 pydantic 请求/响应模型、错误码、空数据和权限/scope 校验。
- 运行日志继续使用 JSONL；报告、复核、评审问答作为独立记录保存，避免污染原始执行事件。
- 目标变更和新会话必须产生新的 run/session，不覆盖历史。

## 4. 前端结构

- 使用现有 React 19 + React Router + Vite；不引入新的后端语言或图数据库。
- 左侧导航：工作台、Agent 控制台、资产台账、运行档案（历史/失败/知识）、报告、人工复核、工具管理、设置。
- 工作台保留深色黑白橙视觉；控制台表单采用两栏，移动端堆叠；运行中显示预算条、SSE 状态和当前工具。
- 会话页：节点详情、任务节点、实时事件三栏；增加“发给 Agent”输入框（live 模式）和“生成报告”按钮。
- 资产图：优先 React Flow 或同等 2D 图；保留列表/键盘访问；图中关系边必须带 evidence 来源。
- 评审对话、报告、复核、模型管理在独立页面或抽屉中完成，不混入执行事件流。
- 所有请求处理 loading / empty / error；不显示 API Key。

## 5. 发布与打包（VM 靶场不打包）

### 5.1 Release 内容

必须包含：

- `src/mini_cochise/` 后端与 `pyproject.toml` / `uv.lock`
- `web/` 源代码与已构建的 `web/dist`（或 release 构建步骤产物）
- `scripts/start.ps1` / `check_env.ps1` / `demo.ps1`（目标改为可配置的外部目标；没有 VM 时给出明确说明）
- 攻击运行环境定义（当前 `lab/attacker/`：Dockerfile、compose、workspace 的 `.gitkeep`）；**只保留 attacker，不保留 DVWA、Audit API、proof_seed、target.compose.yml**
- `.env.example`、`README.md`、`docs/`、`tasks/` 的正式任务 manifest 与 verifier
- 合成评审样例/截图序列/演示备份日志（不含真实密钥与原始敏感内容）

不得包含：

- `.env`、任何真实 API Key / GitHub Token
- `lab/target/`、VM 镜像、DVWA 数据卷、proof seeds、`TARGET_VM_*` 运行状态
- `logs/`（除明确放入 release 的脱敏演示备份）、`tools_cache/`、`.venv/`、`node_modules/`、`web/dist` 中间缓存、`.pytest_cache/`、`.pytest-tmp/`
- 用户 home、SSH key、Docker socket、凭证管理器内容

### 5.2 打包与发布

1. 在干净副本执行 `uv sync`、`cd web && npm ci && npm run build`、`uv run pytest -q`。
2. 从干净副本生成 release 目录，运行 `scripts/check_env.ps1 -Release`（只检查核心运行条件，不要求 VM 靶场）。
3. 生成 `mini-cochise-<version>-windows.zip` 和 `SHA256SUMS.txt`。
4. `git status` 确认无密钥/缓存/靶场状态；提交到 `main` 并 `git push origin main`。
5. 创建版本标签（例如 `v0.4.0`）并推送；通过 GitHub Actions 或本机 GitHub Release API 上传 ZIP、`SHA256SUMS.txt` 和变更说明。
6. 验证：从 release ZIP 解压到空目录，按 README 只启动核心服务；不给任何 VM 靶场也能进入 Hub。

## 6. Step 步骤表

| Step | 内容 | 主要文件/接口 | 验收 | 状态 |
| --- | --- | --- | --- | --- |
| S0 | 固化基线：跑通当前 `pytest`、`npm run build`、同源 8000 页面；记录 git 远程与忽略规则 | `git status`, `pytest`, `web/dist` | 当前基线可复现；`.env`/日志/缓存不入库 | 已完成；pytest 156 passed, 1 skipped；npm build 成功 |
| S1 | 设计并冻结自定义目标与执行会话模型 | `models.py`, `api.py`, `planner.py`, `executor.py` | 支持 target override、scope 校验、无 verifier 的开放式会话及失败状态 | 部分完成：自定义目标/无 verifier/live 已实现；正式任务 target override 待做 |
| S2 | 实现 `GET /api/tasks`、扩展 `POST /api/sessions`、目标表单校验与预算 | API + 新测试 | 任意可达目标可启动；越界 URL 拒绝；P01–P12 兼容 | 大部分完成：GET /api/tasks 和自定义 target 已实现；预算表单待做 |
| S3 | 实现 live Agent 续跑/改向消息，保证 scope 与预算不绕过 | `POST /api/sessions/{id}/message` | 运行中可追加指令；终态/评审模式拒绝执行；日志可追踪 | 待执行 |
| S4 | 新建 Agent 控制台页面与目标/任务/预算表单 | `web/src` | 页面可启动自定义目标；错误/加载/空态；刷新恢复 | 部分完成：目标地址/检测指令表单已接入；任务选择和预算待做 |
| S5 | 会话页加入实时工具、预算、Agent 指令、报告入口 | `App.tsx`, `workspace.ts` | live 运行真实工具事件可见；停止/重试/SSE 正常 | 部分完成：已有 live 节点/工具/事件/停止/重试/SSE；Agent 指令和报告待做 |
| S6 | 报告生成与导出、人工复核页 | 后端 reports/reviews + 前端页面 | 每条结论有 evidence；演示标记；重复生成去重；复核清单可保存 | 待执行 |
| S7 | 只读评审对话与模型管理 | review-chat/chat + models API + UI | 评审不触发工具；模型连接错误分类；密钥不回显 | 待执行 |
| S8 | 资产图谱增强与证据链联动（搜索/过滤/节点边详情） | assets API + 前端图组件 | 边带 evidence；无来源标“未核实”；窄屏列表可用 | 待执行 |
| S8a | RedAmon 风格项目/目标工作区：项目内保存目标、scope、说明并复用 | `api.py`, `models.py`, 新项目表/JSON 存储 | 一个项目可创建多个 session；刷新后项目仍在；未配置目标不能启动 live | 待执行 |
| S8b | 工具确认门 + RoE：危险工具调用进入待确认，Allow/Deny 后可继续 | `executor.py`, `api.py`, `App.tsx` | 未确认不执行工具；越界/被禁工具始终拒绝；事件流记录确认结果 | 待执行 |
| S8c | 确定性 recon 预扫描与证据落图 | `executor.py`/专用 preprocessing + assets | 目标可达时先收集端口/端点/响应头并写入资产与 evidence；失败不编造发现 | 待执行 |
| S8d | 项目级跨会话记忆与 finding 汇总 | KB + SQLite 项目摘要 + 报告 | 新会话加载本项目历史发现/失败；其他项目不可见 | 待执行 |
| S9 | 浏览器端到端验收：干净目录构建、同源 8000、真实 live 目标、异常路径 | Playwright/Chrome CDP + `check_env.ps1` | 目标可配置；真实工具可运行；无 VM 依赖 | 进行中：已用 API 在 `host.docker.internal:9999` 跑通自定义 live 目标；浏览器表单待正式验收 |
| S10 | 拆分 release 内容，排除 VM 靶场；实现打包器和 release check | `scripts/package_release.py`, `lab/attacker`, `.github/workflows` | ZIP 无 `.env`/日志/VM/密钥；解压后可启动 | 完成：本地 ZIP 0.4.0 已生成并验证启动；CI workflow 已加入 |
| S11 | Git 提交、推送 `main`、打 tag、创建 GitHub Release 与校验和 | `git`, GitHub Release | 仓库和 Release 可从 GitHub 看到；ZIP 可下载 | 完成：main 已推送；`v0.4.0` Release 已发布 ZIP 与 `SHA256SUMS.txt` |
| S12 | 最终彩排：按 README 从 Release ZIP 解压启动并跑一次真实 live 会话 | release ZIP + README | 现场单端口可用；备份日志/截图齐全 | 待执行 |

### 6.1 实施顺序与提交点

- **Commit A（S1–S3）**：后端自定义目标/执行会话 + API 测试。
- **Commit B（S4–S5）**：Agent 控制台、会话页执行/预算/续跑。
- **Commit C（S6–S8）**：报告、复核、评审对话、模型管理、资产图谱增强。
- **Commit D（S9–S10）**：浏览器验收、release 打包和 clean-run 文档。
- **Commit E（S11）**：tag + GitHub Release 附件；本 step 只做发布，不改业务代码。
- 每个 Commit 前必跑：`uv run pytest -q`、`cd web && npm run build`、`scripts/check_env.ps1`（有目标环境时）。
- 任何一轮交付不完，就在本文件对应 Step 的“状态”列填写 `进行中/阻塞原因/下一命令`，不把未验证项标成完成。

## 7. 开工前待确认/约定

- 仓库：`git@github.com:Dauver-0v0/mini-cochise.git`，分支 `main`。
- GitHub Release 认证方式：使用 GitHub Actions（推送 tag 后由仓库 Token 创建 Release）；本机没有 `gh`，不保存 PAT 到仓库。
- 已发布 Release：`https://github.com/Dauver-0v0/mini-cochise/releases/tag/v0.4.0`。
- 正式任务 P01–P12 保留现有 verifier；开放式“任意靶场检测”使用无 verifier 的 `detect` 会话，报告字段与成功判定和正式评测分开记录。
- 目前 Codex 的前端页面先作为基线，不推倒重写；在既有 `App.tsx`/`DataDrawer.tsx` 上增量接入。

### 6.2 本轮已经推进的实现

- 已接通 `POST /api/sessions` 的自定义目标路径、`GET /api/tasks` 和前端目标地址/检测指令表单。
- 已用本地 HTTP 目标 `http://host.docker.internal:9999/` 启动真实 live 会话，Planner/Executor 执行了 4 次工具调用并正常结束。
- 已建立 RedAmon 参考优化项（项目工作区、确定性 recon、Tool Confirmation/RoE、跨会话记忆）；这些仍属于后续 Step，当前版本不冒充已完成。
