# Mini Cochise 0.5.0 竞品/开源红队 Agent 调研与设计结论

> 调研日期：2026-12-20｜范围：15 个开源渗透测试智能体 + 本项目 0.4.0 基线
> 版本主题：**把"只读评审台"改造成项目制、聊天驱动、图上可点的真实红队工作台。**
> 说明：本文件只做调研与设计结论，不涉及代码改动；所有外部事实均来自文末信息源（README / 本地上轮调研资料 / 截图），未找到证据的能力记为"—"，不代表确定不存在。

---

## 0. 用户痛点 → 可落地设计结论（先给答案）

| # | 痛点 | 0.5.0 设计结论（落点） |
|---|---|---|
| 1 | 进入后先选"新项目 / 历史项目"，类似 DSH 选工作区 | 新增 `/` **项目门（ProjectGate）**：左"新建项目"表单（项目名、目标 URL、scope、授权说明、默认模型），右"历史项目"卡片列表（最近会话、目标、发现数、时间、搜索）。项目落 SQLite（`projects` 表），session 增加 `project_id`；`POST/GET /api/projects`。创建后进入 `/projects/:pid`。 |
| 2 | 进入项目后左侧侧栏始终保留，可切换 主页/项目/设置，能返回 | 新增 **`AppShell`** 包住所有 `/projects/:pid/*` 路由（含会话页）：左 248px 侧栏（顶部**项目切换器**，下分"项目：主页/会话/资产图谱/报告/人工复核/记忆"与"系统：工具管理/设置"，底部服务状态+当前模型）；侧栏顶部"← 所有项目"回 `/`；会话页不再是独立无侧栏外壳。 |
| 3 | Session 页：左侧侧栏，中间"检测到的资产链接节点气泡图"（气泡上直接下命令），右侧聊天软件式 Agent 对话框（不是 galgame 选项按钮） | 会话页三栏：`248px 侧栏 │ minmax(0,1fr) 气泡图 │ 420px（可拖 360–560、可折叠）聊天`。中栏 `AssetBubbleGraph`：气泡=主机/端口服务/端点/发现/证据，按连接度定大小，实时脉冲；单击气泡弹**节点上下文操作条**（如 [抓取响应头] [端口扫描] [问 Agent]），只读动作立即执行，主动动作过 RoE/确认门，结果以工具卡出现在右栏并回写气泡；气泡可拖进输入框变成 `@节点`。右栏 `AgentChatPanel`：消息时间线（用户气泡 / Agent 消息 / 可折叠 Thinking / 工具调用卡 / **内联 Allow·Deny·改参数审批卡**），底部多行输入框 + `@`节点 + `/`命令 + 模型下拉 + 预算条。Agent 提问只用普通消息，不弹固定选项按钮。 |
| 4 | 字号太小；按 27 寸 2K/4K 可读性设计，一级/多级菜单清晰 | 现状证据：`web/src/styles.css` 92 处 `font-size`，其中 **7px×16、8px×37、9px×19、10px×3（≤10px 共 75 处 = 82%）**；`console.css` 侧栏 224px / 一级 14px / 二级 13px / 标签 12px。0.5.0 建 **字号 token**：正文 16px、侧栏一级 16px（行高 46px）、二级 15px（42px）、标签/元数据**下限 13px**、等宽 14px、气泡标签 14–16px；H1 30px、H2 22px、H3 18px；设置里提供 UI 缩放 90/100/115/130%。验收基准：2560×1440 @100%、3840×2160 @150–200%。侧栏最多两级，分组标题 13px 大写字距，当前项左侧 4px 琥珀条，`aria-current`，折叠状态持久化。 |
| 5 | 设置页直接配模型/API（不是启动前 .env），模型管理 + 多厂商切换 + 连接测试 | 新增 `SettingsPage`（`/projects/:pid/settings`，默认标签"模型与 API"）：厂商卡片列表 + 添加向导（OpenAI / DeepSeek / Anthropic / OpenRouter / Ollama 本地 / 自定义 OpenAI 兼容）、base_url、模型列表（可刷新）、密钥只写不读（返回 `has_key`+末 4 位）、**测试连接**（结果分类：ok / unreachable / timeout / auth / model_not_found，带延迟）、设为默认、按角色分配（Planner / Executor / Compressor）。密钥存本机应用数据目录（不入仓库、不进日志、不入 release），后端 `LLMClient` **优先读 provider 配置，空时回退 `.env`**；会话创建时快照 provider/model；会话内模型下拉可切换下一轮模型。现状证据：`api.py` 仅有 `/api/settings` GET/PUT（只返回模型名与 `api_key_configured`），无 provider/models 接口。 |
| 6 | 要"真实可用的红队 Agent"而不是只读评审台 | 默认流程保持 **live 可执行**：新建会话 → 确定性 recon 先落图 → Planner/Executor 真调工具 → 危险工具在聊天里内联审批 → 结果/证据落图 → 报告。只读评审降为会话页次要标签（"评审"），绝不作为默认模式。现状缺口：`api.py` 无 `/api/sessions/{id}/message`、无报告/复核/确认门接口；`App.tsx` 只有 `/` 与 `/session/:id` 两条路由，session 页三栏是"节点详情/任务节点/实时事件"，没有侧栏与聊天。 |

---

## A. 功能矩阵（15 个系统 + 本项目基线）

图例：✓ 明确证据｜◐ 部分/间接（如仅 CLI 交互、仅配置级 RoE、仅单会话内）｜— 已读资料中未见证据｜`[n]` 来源见 E 节。

| 系统 | 项目/工作区 | 资产图 | 聊天式交互 | 报告 | RoE/审批 | 多模型 | 记忆 | 多 Agent | 浏览器 | 来源 |
|---|---|---|---|---|---|---|---|---|---|---|
| PentestGPT | ◐ 会话持久化/恢复 | — | ◐ 交互式 CLI（legacy 多 LLM 模式） | ◐ 分阶段产出报告 | — | ◐ legacy 多厂商；pipeline 可插拔 Claude Code/Codex backend | ◐ 会话恢复 | ◐ 可插拔 coding-agent backend | — | [1][8] |
| hackingBuddyGPT | — | — | ◐ 原生 tool-calling 保留真实 chat history（CLI 框架） | — | — | ✓ LiteLLM 统一接入任意厂商 | ◐ 会话内 chat history / state tracking | — | — | [8] |
| AutoPT | — | — | — | — | — | ✓ 模型注册与 provider 适配 | ◐ PSM 状态机（运行状态） | — | — | [8] |
| Incalmo | — | ✓ 攻击路径/网络状态图 | — | — | — | ◐ 多家 API Key（OpenAI/Anthropic/Google/DeepSeek） | ✓ 结构化网络状态/攻击图持续维护 | — | — | [8] |
| HPTSA | — | — | — | — | — | ◐ 单一 OpenAI 模型参数 | — | ✓ Supervisor + 专项子 Agent | — | [8] |
| VulnBot | — | — | — | — | — | ◐ 单一 OpenAI 兼容 LLM 配置 | ◐ RAG + Milvus 知识库 | ✓ 多 Agent 协同 | — | [8] |
| **PentAGI** | ✓ Flows（flow 页、Files 标签、上传/资源库） | ◐ 可选 Graphiti/Neo4j 知识图谱（主机/服务/发现） | ✓ Assistant 视图：来回对话、随时查看状态/停止/追加指令/改子任务 | ✓ Web 视图、复制、Markdown、PDF | — | ✓ 10+ 厂商 + 自定义 OpenAI 兼容 + Ollama/vLLM；设置内 Providers 增删改测、按 Agent 选模型 | ✓ 长期(pgvector)/工作/情景记忆 + 知识图谱 | ✓ 专家团队（Assistant/Pentester/Coder/Searcher 等） | ✓ 内置隔离 scraper 浏览器 | [5] |
| PentestLLMAgent | — | — | — | — | — | — | ◐ 可执行知识库 + 任务依赖图 | ✓ HMA 多智能体 | — | [1] |
| AWE | — | — | — | — | — | — | ✓ Memory 系统 | ◐ 按漏洞类型的专用 Agent Pipeline | ✓ 浏览器验证 | [8] |
| Pentest-R1 | — | — | — | — | — | — | — | — | — | [8] |
| **Pentest-AI** | ◐ 本地 SQLite 发现库 + MCP/CLI/CI 多入口 | — | ◐ 由 Claude Code/Codex 等 MCP 客户端驱动；自带静态 Web dashboard | ◐ SARIF 导出 + proof capsule | ✓ Scope fail-closed（自动执行，无人工审批门） | ✓ Anthropic/OpenAI/Ollama/LiteLLM | ◐ 本地 SQLite 持久化发现 | ✓ 20+ 专用 Agent | ✓ Playwright/Chromium | [7] |
| **RedAmon** | ✓ 多项目 + 顶栏 Projects + 项目切换器 + 每项目设置 | ✓ Neo4j 攻击面图，前端 2D 气泡图（按度数定大小）、类型过滤/图例 | ✓ AI Agent 对话面板：消息时间线 + 工具卡 + 内联 Allow/Deny；实时 chat 改向 | ✓ HTML 报告 11 节（可选 LLM 叙述） | ✓ RoE + per-tool Tool Confirmation + 多层 guardrail | ✓ LLM Providers 增改测 + 模型动态拉取 | ✓ EvoGraph 跨会话记忆 | ✓ Fireteam 并行子 Agent | ✓ Playwright | [2] |
| **Strix** | ◐ 运行产物 `strix_runs/<run>`，viewer 查看历史 run | — | ◐ CLI/TUI 交互 | ✓ 报告 + SARIF 2.1.0 | ◐ 系统侧授权范围 + Caido allow/deny（未见人工审批） | ✓ LiteLLM 任意厂商 + 自定义 base URL / 本地模型 | ◐ 云版基于历史发现持续学习（OSS 未见跨会话记忆） | ✓ Graph of Agents | ✓ Playwright | [3] |
| **Shannon** | ✓ 可命名、可恢复的 workspace | — | ◐ 实时终端体验（非聊天框） | ✓ PDF / Markdown / JSON / SARIF | ◐ 配置级 rules of engagement（未见人工审批门） | ✓ 多厂商 + 自定义 base URL / 本地模型 | ◐ 可恢复工作区（非记忆） | ✓ 多阶段 + 5 并行专项 Agent | ✓ 浏览器自动化 | [4] |
| **Cairn** | ✓ 每项目独立 Worker 容器/工作目录，数据持久化 | ◐ Fact–Intent 黑板图（非资产图） | — | — | ◐ Hint：人工判断随时注入（非审批门） | ✓ `dispatch.yaml` 配置多个 LLM endpoint | ✓ Blackboard Facts 持久化 | ✓ 每项目多 Worker 并发、无固定角色 | — | [6] |
| *Mini Cochise 0.4.0（基线）* | — Hub 临时填目标，无项目 | ◐ 资产台账抽屉 + `/api/assets/{id}/graph` | — 计划输入表单 + 事件流 | — 计划项 | — 计划项 | — `.env` 固定 3 角色模型，设置页只显示状态 | ◐ 单次运行 KB + 知识仓库（非项目级） | — 单 Planner/Executor | — | [9] |

**矩阵读出的 4 个结论**
1. "项目/会话工作区"是工程化系统的标配（RedAmon、PentAGI、Shannon、Cairn），本项目 0.4.0 是唯一没有项目概念的——直接对应痛点 1/2。
2. 把**资产图 + 对话**放在同一屏的只有 RedAmon；PentAGI 是"Flow 页 + Assistant 视图"分栏。两者都证明"图是状态、聊天是驱动"可行——直接对应痛点 3。
3. 在设置页内做提供商增删改测 + 动态模型列表的有 RedAmon、PentAGI；Shannon/Strix 仍是 CLI/环境变量。本项目应对齐前两者——对应痛点 5。
4. "记忆（EvoGraph/pgvector/Blackboard）"与"确定性侦察先行"是真实 Agent 与只读评审台的分水岭（RedAmon、PentAGI、Cairn）——对应痛点 6。

---

## B. 5 个最值得借鉴的交互模式 → Mini Cochise 落点

### 模式 1：工作区门 → 项目作用域（DSH 工作区选择 + RedAmon Projects/项目切换器）
- **证据**：RedAmon 顶栏有 Projects 与项目切换下拉（截图 [2] image3），README："create a project, configure your target, and start scanning"；每项目独立 target/scope/设置/会话。
- **模式要点**：先在独立入口做"新建 or 历史"决策，进入后所有页面天然带项目作用域，项目上下文（目标、scope、RoE、默认模型、会话、报告）跟着人走。
- **Mini Cochise 落点**：
  - 新文件 `web/src/ProjectGate.tsx`（路由 `/`）：`NewProjectCard`（表单）+ `ProjectList`（卡片：名称、目标、最近会话状态、发现数、更新时间、继续/删除）。
  - 新文件 `web/src/AppShell.tsx`：`<ProjectSwitcher/>`（侧栏顶部，下拉显示最近项目 + "所有项目" → `/`）+ `<SidebarNav/>` + `<Outlet/>`。
  - 路由：`/` → 门；`/projects/:pid`（主页）、`/sessions`、`/sessions/:sid`（工作台）、`/assets`、`/reports`、`/reviews`、`/memory`、`/tools`、`/settings`。会话页也走 AppShell，侧栏常驻。
  - 后端：`projects` 表 + `/api/projects` CRUD；session 记录 `project_id`；项目主页显示"新建会话"主按钮 + 最近会话 + 关键指标（资产数、发现数、待确认数）。

### 模式 2：气泡图即操作面（RedAmon Graph Map + Cairn 黑板）
- **证据**：RedAmon 截图 image3：节点=彩色气泡（主机/服务/CVE/端点），**按连接度定大小**，底部类型图例过滤（BaseURL 1、CVE 22、CapeC 38、Endpoint 4…），顶部标签页（Graph Map / Recon Delta / Scans / Priority Board / RoE / Terminal），2D/3D 开关；README：agent 每次决策前先查图。Cairn：黑板是唯一共享状态。
- **模式要点**：图不是装饰，而是"可读的状态 + 可点的入口"；节点上直接发起动作，动作结果回到图与对话。
- **Mini Cochise 落点**：
  - 组件 `web/src/AssetBubbleGraph.tsx`：SVG + `d3-force`（不引 3D）；节点类型 `host | service | endpoint | finding | evidence`；半径 = 连接度/风险加权（host 44–72px，endpoint 18–32px，finding 16–26px 按严重级着色）；标签 14–16px 带深色描边光晕；新节点由 SSE `recon_*`/`tool_result` 驱动出现并脉冲一次；支持滚轮缩放、拖拽平移、适配视图、搜索定位、类型/严重级过滤条（复用 RedAmon 底部图例行样式）、图/列表切换（沿用现有列表视图给键盘与窄屏）。
  - 会话数据：默认展示"本会话 + 本项目已有（变暗）"，右上角切换"仅本会话 / 本项目全部"；数据来自现有 `assets`/`relations`/`observations`（按 `project_id`、`session_id` 过滤）。
  - 组件 `web/src/BubbleActionBar.tsx`：选中气泡后贴节点弹出（键盘 Tab 可聚焦、Enter 打开、Esc 关闭）。
    - 按类型给 2–4 个主动作：host → [端口扫描] [指纹识别] [问 Agent]；service/port → [抓 Banner] [查版本] [问 Agent]；endpoint → [请求此路径] [测试参数] [问 Agent]；finding → [查看证据] [验证 PoC] [问 Agent]；evidence → [查看原始事件]。
    - 执行分流：**只读确定性动作**（GET/HEAD、抓 Banner、读证据）直接 `POST /api/sessions/{sid}/actions` 执行，结果即时以工具卡进聊天、回写节点；**主动/利用类动作**（扫描、测试参数、验证 PoC）生成结构化消息给 Agent（`[节点:host:192.168.132.11] 对其做端口扫描`）并进入确认门；**问 Agent** 只把 `@节点` 徽标插进输入框，让用户补充后发送。
    - 气泡可拖到右栏输入框 → 生成 `@host:…` 可删除徽标；消息体带 `mentions:[{type,id}]`，后端把节点摘要注入该轮上下文。

### 模式 3：聊天时间线 + 内联工具卡与审批（RedAmon AI Agent 面板 + PentAGI Assistant 视图）
- **证据**：RedAmon 截图 image4：顶部 `AI Agent · Connected · Session · in/out token`、阶段徽标（INFORMATIONAL）、Todos、时间线里 `query_graph` 工具卡、`Thinking` 折叠块、`execute_curl` 卡片右侧直接 `Awaiting approval [Allow] [Deny]`，底部输入框 "Ask a question or type /skill…"。PentAGI README：Assistant 视图可查状态、停任务、追加指令、改剩余子任务。
- **模式要点**：一个滚动时间线承载"用户指令 → 思考 → 工具调用 → 审批 → 结果 → 结论"；审批不跳出模态框，就在工具卡上完成；输入框永远可打字。
- **Mini Cochise 落点**：
  - 组件 `web/src/session/AgentChatPanel.tsx`（右栏 420px，可拖宽 360–560、可折叠；标签页：**对话**（默认）｜轨迹（原始事件流，供调试））。
  - 头部：会话标题、状态徽标（running / awaiting_confirmation / completed…）、阶段、**模型下拉**（provider+model，切换作用于下一轮）、预算条（步数/token/时间）、[停止] [继续] [生成报告]。
  - 消息类型：`UserMessage`（右对齐）、`AssistantMessage`（Markdown）、`ThinkingBlock`（默认折叠）、`ToolCallCard`（工具名、参数 mono 14px、状态、耗时、观察摘要、证据 chips、展开原始结果）、`ApprovalCard`（风险标签 + [允许] [拒绝] [编辑参数]；编辑后 `args_override` 才恢复执行）、`SummaryCard`（[查看报告] [继续追问]）。
  - 组件 `web/src/session/ChatComposer.tsx`：多行输入，Enter 发送 / Shift+Enter 换行；`@` 弹资产选择；`/` 弹命令（`/recon`、`/report`、`/report 项目级`、`/skill`）；发送后先乐观显示用户消息，SSE 流式追加；运行中按钮变为 [停止]。
  - 删除所有"galgame 选项按钮"：Agent 的澄清问题只是文字 + 输入框；需要快捷回复时只在输入框上方给可编辑的提示 chip（点了是填入，不是发送）。
  - 后端：`POST /api/sessions/{sid}/message`（`text`、`mentions[]`、可选 `provider_id/model`），写入 `user_message` 事件并唤醒执行循环（终态会话可"续跑"，评审模式拒绝）；执行循环读取当前消息与图摘要生成下一轮计划。

### 模式 4：设置内 Provider 管理 + 连接测试 + 动态模型列表（RedAmon LLM Providers + PentAGI Settings→Providers）
- **证据**：RedAmon README：LLM Providers 可为 OpenAI/Anthropic/OpenRouter/Bedrock/任意 OpenAI 兼容端点添加 key，**保存前可测试**；项目设置中的模型选择器**动态拉取**可用模型。PentAGI README：Settings→Providers 创建/编辑/删除/测试用户自定义 provider 配置，控制按 Agent 的模型选择与推理参数。
- **模式要点**：模型配置是产品内的一等资源（不是部署前环境变量）；密钥只写不读；连接失败要分类可诊断；模型清单来自厂商而非硬编码。
- **Mini Cochise 落点**：
  - 页面 `web/src/SettingsPage.tsx`，标签：**模型与 API**（默认）｜RoE 与确认门｜工具管理（从抽屉迁入）｜外观与字号。
  - 组件 `ProviderCard`：厂商名/类型、base_url、状态点（上次测试结果+时间）、模型数、`has_key ···abcd`、默认标记；操作：[测试连接] [刷新模型] [设为默认] [编辑] [删除]。
  - `ProviderForm` 向导：厂商预设（OpenAI / DeepSeek / Anthropic / OpenRouter / Ollama 本地 / 自定义 OpenAI 兼容）→ base_url → API Key（password 输入，保存后不再显示）→ 拉取/手填模型 → 测试 → 保存。
  - 角色分配：Planner / Executor / Compressor 默认模型（或"跟随会话模型"）；会话创建与聊天头部可切换，切换写入 session 快照。
  - 测试逻辑：优先 `GET {base_url}/models`，否则 `max_tokens=1` 的最小对话，10s 超时，不带业务数据；结果分类 `ok/unreachable/timeout/auth/model_not_found`。
  - 后端：`providers` 表/JSON 存本机数据目录（Key 使用本地秘密存储；响应与日志永不带 Key）；`LLMClient` 解析顺序：会话快照 → 项目默认 → 全局默认 → `.env`。

### 模式 5：确定性侦察先于 Agent + 项目级跨会话记忆（RedAmon 6 阶段侦察 / EvoGraph + PentAGI Memory）
- **证据**：RedAmon：agent 运行前 6 阶段并行 fan-out/fan-in 侦察把子域/端口/端点/参数灌入 Neo4j；EvoGraph 让新会话自动加载历史发现与失败教训（"agent 永不从零开始"）。PentAGI：长期/工作/情景记忆 + 可选知识图谱。
- **模式要点**：把"能确定性拿到的"先拿到并落到图上，Agent 带着完整先验起步；每次会话的发现/失败沉淀为项目记忆，下个会话直接复用。
- **Mini Cochise 落点**：
  - 后端 `recon_prepass`（新建会话表单勾选"先跑确定性侦察"，默认开）：对 scope 内主机/端口做 TCP 连通探测 + HTTP GET/HEAD `/`（状态码、响应头、Title、Server、TLS/跳转链）+ 少量低成本路径（robots.txt、favicon hash），默认上限 ≤60s / ≤20 请求，全部走现有 scope 校验与 attacker 容器；逐条发 `recon_started/recon_asset/recon_done` 事件并写 `assets/relations/observations`（带 evidence）；失败只记 `recon_failed`，绝不造发现。完成后才把"图摘要 + 目标 + 指令"交给 Planner。
  - 项目记忆：`memory_items(project_id, session_id, kind[verified_finding|failure_lesson|hypothesis], title, body, asset_id, evidence_ids, status, created_at)`。会话结束时（及每个 verified finding 产生时）写入；新会话创建时取本项目记忆生成紧凑摘要（≤1200 tokens，按 已验证发现 > 失败教训 > 未验证假设 排序）注入 Planner 系统提示，并在聊天顶部显示 `ProjectContextCard`（"已加载项目记忆：3 条发现、2 条失败教训"，可展开/可关闭）。侧栏"记忆"页可查看来源会话与证据、可删除。严格按 `project_id` 隔离。

> 附带一条（不计入 5 条）：**证据链闭环**（Shannon "No exploit, no report"；RedAmon Reports/Priority Board）：聊天里每个工具卡与证据 chip 可点回气泡；报告只把有 evidence 的 finding 标"已验证"，其余单列"未验证"；人工复核结论独立存储。落到 `ReportDrawer`/报告页与 `reviews` 表（见 C/D）。

---

## C. Mini Cochise 0.5.0 功能清单与优先级

### C.0 先冻结的数据与接口（实现依据；现有 `/api/*` 之外的新增）

| 对象 | 字段/接口（要点） |
|---|---|
| `projects` | `id, name, target_url, scope[], authorization_note, roe_json, default_provider_id, default_model, created_at, updated_at, archived`；`GET/POST /api/projects`、`GET/PATCH/DELETE /api/projects/{pid}` |
| `sessions` 扩展 | `project_id, provider_id, model, recon(bool), roe_snapshot`；`GET/POST /api/projects/{pid}/sessions`；旧 `POST /api/sessions` 兼容（自动归入默认项目或拒绝无项目 live） |
| `providers` | `id, name, kind(openai_compatible|anthropic|gemini|ollama), base_url, api_key(只存不读), models[], enabled, last_test{ok,at,latency_ms,error_code}, created_at`；`GET/POST /api/providers`、`PATCH/DELETE /api/providers/{id}`、`POST /api/providers/{id}/test`、`POST /api/providers/{id}/refresh-models`、`PUT /api/providers/defaults`（全局默认 + 角色默认） |
| `memory_items` | 见 B-模式 5；`GET /api/projects/{pid}/memory`、`DELETE /api/memory/{id}` |
| `reports` | `id, project_id, session_id, version, format(md|html), path, sha256, created_at`；`POST /api/sessions/{sid}/report`、`POST /api/projects/{pid}/report`、`GET /api/reports?project_id=`、`GET /api/reports/{id}`、`GET /api/reports/{id}/download` |
| `reviews` | `id, report_id, reviewer, checks_json, verdict, notes, created_at`；`GET/POST /api/reviews`、`GET /api/reports/{rid}/reviews` |
| 会话交互 | `POST /api/sessions/{sid}/message {text, mentions[]}`；`POST /api/sessions/{sid}/actions {action, node_id, args}`（气泡只读动作）；`GET /api/sessions/{sid}/confirmations`、`POST /api/sessions/{sid}/confirmations/{cid} {decision: allow|deny, args_override?}` |
| 新事件 | `user_message, assistant_message, project_memory_loaded, recon_started, recon_asset, recon_done, recon_failed, tool_confirmation_required, tool_confirmation_decided, node_action_started, report_generated`（全部写 JSONL，SSE 可重放） |

### C.1 P0（0.5.0 必须交付，缺一不算发布）

| ID | 功能 | 落地要点（文件/接口/组件） | 验收 |
|---|---|---|---|
| P0-01 | 项目与历史项目入口 | `ProjectGate.tsx`、`projects` 表、`/api/projects`、session 带 `project_id`；新建表单含目标 URL/scope/授权说明/默认模型；历史列表带搜索与最近会话 | US-01 |
| P0-02 | 持久侧栏 AppShell + 路由 | `AppShell.tsx`、`ProjectSwitcher`、`SidebarNav`；`/projects/:pid/*` 全部路由；会话页并入；"← 所有项目"；`aria-current`；折叠态持久化 | US-02 |
| P0-03 | 可读性改版（27 寸 2K/4K） | 字号 token 写进 `styles.css`（正文16/侧栏16/二级15/下限13/等宽14/气泡14–16），替换 75 处 ≤10px 声明；侧栏 248px、行高 46/42、命中区 ≥40px；UI 缩放 90–130%；`console.css` 与 `styles.css` 两套外壳合并为一套 | US-13 |
| P0-04 | 聊天式 Session（三栏） | `SessionWorkspace` 重构为 `AppShell` 内 `AssetBubbleGraph │ AgentChatPanel`；`ChatTimeline`、`ToolCallCard`、`ApprovalCard`、`ChatComposer`；消息/工具/审批/停止/继续/刷新恢复；无 galgame 选项按钮；原"实时事件"降为右栏"轨迹"标签 | US-03、US-05 |
| P0-05 | 资产气泡图 | `AssetBubbleGraph.tsx`（SVG + d3-force）：主机/服务/端点/发现/证据；按度数定半径、严重级着色；实时新增脉冲；缩放/平移/适配/搜索/过滤；图例计数；图/列表切换 | US-03 |
| P0-06 | 气泡直接命令 | `BubbleActionBar.tsx` + `/api/sessions/{sid}/actions` + `mentions`；按节点类型的动作菜单；只读动作即时执行、主动动作进确认门、问 Agent 填输入框；气泡拖入输入框生成 `@节点` | US-04 |
| P0-07 | 设置内模型/API 管理 + 多 provider + 连接测试 | `SettingsPage.tsx`（标签：模型与 API / RoE / 工具 / 外观）、`ProviderCard/ProviderForm`、`providers` API、密钥只写不读存本机数据目录、测试分类、刷新模型、角色默认、会话内模型下拉；`LLMClient` 读 provider 优先、`.env` 回退 | US-06 |
| P0-08 | 确定性 recon（先于 Agent） | 新建会话勾选（默认开）；`recon_prepass`：连通/HTTP 根路径/头/标题/TLS/少量低成本路径；事件驱动气泡逐个出现；失败不造发现；再交 Planner | US-09 |
| P0-09 | Tool Confirmation + RoE 最小闭环 | RoE：scope/排除主机/工具风险等级(read/active/exploit)/速率/预算；执行层 scope 硬拒绝（不可被 Allow 覆盖）；active/exploit 工具发 `tool_confirmation_required` 并挂起，聊天内联 [允许][拒绝][编辑参数]；决定后恢复；刷新/重启恢复待确认；事件记录决定人与参数 | US-07、US-08 |
| P0-10 | 报告 v1 | `POST /api/sessions/{sid}/report`：MD + 可打印 HTML；章节：范围与授权、执行摘要、时间线、资产、发现（已验证/未验证分列，带证据 ID 与来源工具）、失败记录、处置建议、证据索引；重生成去重（同 report 递增 version）；脱敏（无 Key/密码/原始敏感内容）；报告页列表 + 预览 + 下载 | US-10 |
| P0-11 | 浏览器 E2E 验收 | Playwright：本地 stub provider（OpenAI 兼容 `/models`、`/chat/completions`，脚本化发出工具调用）+ 本地测试目标 + 单端口 8000 构建产物；覆盖 US-01～US-13 主链；2560×1440 截图；断言计算字号无 <13px；`scripts/e2e.ps1` 一条命令 | US-14 |

### C.2 P1（0.5.x 紧随其后，0.5.0 可先留接口与占位）

| ID | 功能 | 落地要点 | 验收 |
|---|---|---|---|
| P1-01 | 人工复核 | 报告附复核清单（确认范围 / 打开证据 / 核对预期与观察 / 记录差异 / 复查项）；`reviews` 独立存储；报告页显示复核状态；复核结论不改写原始事件 | US-11 |
| P1-02 | 跨会话项目记忆 | `memory_items` 写入/读取/注入/隔离；聊天顶部 `ProjectContextCard`；侧栏"记忆"页（来源会话+证据，可删） | US-12 |
| P1-03 | 多模型角色分配 + 会话内切换 | Planner/Executor/Compressor 各自模型或跟随；每轮可在聊天头部切换 provider/model；会话快照记录实际使用模型 | US-06 扩展 |
| P1-04 | 历史会话管理 | 项目内会话列表（状态、目标、时间、发现数）、重命名、归档、搜索；从主页/侧栏进入任意历史会话（只读回放 + 可续跑） | US-02 扩展 |
| P1-05 | 报告增强 | 项目级报告（聚合多会话）、证据 chip 从报告跳回气泡/轨迹、打印样式/PDF、复核状态内嵌 | US-10 扩展 |
| P1-06 | 气泡图增强 | 按主机聚类、CVE/严重级过滤、节点搜索定位、发现数量徽标、recon 增量（相对上次快照新增高亮） | US-03 扩展 |
| P1-07 | 只读评审模式 | 会话页"评审"标签：基于记录问答、证据筛选、复核摘要；评审对话禁调工具、拒绝对目标发请求 | US-15 |
| P1-08 | E2E 扩展 + 视觉回归 | 异常路径（API 离线、目标不可达、确认被拒、provider 失败）、4K 缩放、键盘导航；截图基线对比 | US-14 扩展 |

### C.3 P2（0.6+，本题只列方向不做）

| ID | 功能 | 说明 |
|---|---|---|
| P2-01 | 多 Agent / Fireteam 并行 | 在单 Agent 闭环稳定后做有界子 Agent（RedAmon SG-ReAct 思路），复用确认门，不引入新数据库 |
| P2-02 | 流量捕获与回放 | 参考 RedAmon TrafficMind：代理留痕、请求重放、与 finding/证据关联 |
| P2-03 | 插件 / MCP 生态 | 外接 MCP server 与工具市场；外部工具接入 UI 完善 |
| P2-04 | 自动修复建议 / PR | 参考 RedAmon CypherFix、Shannon fix PR，从 finding 生成修复建议（先只出补丁建议，不自动提交） |
| P2-05 | 多用户 / RBAC / 审计 | 项目共享、角色、追加式审计日志 |
| P2-06 | 记忆向量检索 | 项目记忆量大后做 embedding 检索（当前先全文 + 时间排序） |
| P2-07 | 其他 | 3D 图、报告模板定制、服务端 PDF、小屏/移动布局 |

**建议实施顺序**：项目与接口骨架（P0-01/02/07 后端）→ 外壳与字号（P0-02/03）→ 会话三栏 + 气泡图 + 气泡命令（P0-04/05/06）→ recon + 确认门/RoE（P0-08/09）→ 报告（P0-10）→ E2E（P0-11）→ P1。每一步保持 `uv run pytest -q`、`cd web && npm run build` 绿。

---

## D. 0.5.0 验收检查表（可测试用户故事）

| 编号 | 用户故事（操作 → 期望） | 通过标准（证据） |
|---|---|---|
| US-01 | 首次打开 `http://127.0.0.1:8000/`，看到"新建项目 / 历史项目"；填写项目名、目标 URL、scope、授权说明，点创建 → 进入项目主页。刷新页面仍在 `/projects/:pid`。重建后端后项目与目标还在。 | 项目出现在历史列表；`GET /api/projects` 返回该项目；`projects` 表有记录；新会话带 `project_id` |
| US-02 | 在项目内任意页面（主页/会话/资产/报告/设置）都能看到左侧 248px 侧栏；点"会话"进会话页侧栏还在；点侧栏顶部"← 所有项目"回到 `/`；浏览器后退回到上一页；直接粘贴 `/projects/:pid/sessions/:sid` 刷新后外壳与页面正常；历史项目卡片能再次进入。 | 所有路由截图侧栏可见；`aria-current` 正确；无侧栏消失路由；刷新不 404 |
| US-03 | 新建 live 会话（目标=本地授权 HTTP 服务，勾选确定性 recon）→ 会话页为三栏；中栏在 Planner 开始前依次冒出 host/port/service/endpoint 气泡（有标签、按度数大小不同、颜色按类型/严重级）；过滤"只看端点"后只剩端点；点气泡选中并出现操作条；图/列表切换正常。 | SSE 有 `recon_*` 事件；`/api/assets` 出现对应节点与带 evidence 的边；气泡标签计算字号 ≥14px |
| US-04 | 点 endpoint 气泡 → [请求此路径] → 右栏时间线出现工具卡（参数、状态、结果摘要），气泡关联观察更新；点 host 气泡 → [端口扫描] → 进入待确认而非直接执行；点 [问 Agent] → 输入框出现 `@host:…` 徽标，补充文字发送后 Agent 收到节点上下文；把气泡拖进输入框同样生成徽标。 | 工具卡与事件日志对应；待确认期间无工具执行事件；消息事件含 `mentions` |
| US-05 | 在右栏输入框发送自然语言指令（如"检查 /login.php 的登录表单"）→ 消息右对齐出现，Agent 消息流式出现，工具卡依次更新为 running→done；页面上没有 A/B/C 固定选项按钮；运行中点 [停止] 会话终止；终态再发消息可续跑；运行中刷新页面，时间线、状态、输入框都恢复。 | `user_message/assistant_message/tool_call/tool_result` 事件成对；`EventSource` 断线自动重连；刷新后待回复内容不丢 |
| US-06 | 设置 → 模型与 API → 添加 DeepSeek（或自定义 OpenAI 兼容）provider：填 base_url、key、模型 → [测试连接] 显示成功与延迟；再填错误 key → 显示"认证失败"而非笼统错误；保存后界面只显示 `has_key` 与末 4 位；刷新/重启后端配置仍在且无需改 `.env`；把它设为默认后在会话头部切换模型并新建/续跑一轮，`logs/` 记录实际使用的 provider/model；日志与接口响应中都搜不到完整 key。 | 测试接口返回分类结果；`grep` 日志无 key；`.env` 未改；新建会话使用新 provider |
| US-07 | live 会话中 Agent 请求主动工具（端口扫描/ffuf；PoC 用 stub 模型触发）→ 会话状态 `awaiting_confirmation`，聊天内出现审批卡（工具、参数、风险等级），**确认前**执行日志无该工具事件；点 [拒绝] → 工具未执行且 Agent 继续；另一会话点 [编辑参数] 改参数后 [允许] → 以修改后的参数执行；在待确认时刷新页面 → 审批卡仍在；重启后端 → 仍可确认。 | 事件 `tool_confirmation_required/decided`；拒绝时无对应 `tool_call`；编辑后的参数出现在执行事件中 |
| US-08 | 在项目 RoE 里把某主机加入排除名单/禁用某类工具；Agent 尝试该目标 → 直接硬拒绝并记录，不出现审批卡；即使在审批卡点 [允许] 也不能使越界请求执行。 | 拒绝事件含原因 `roe`/`scope`；无越界网络请求 |
| US-09 | 目标不可达时创建会话 → 出现 `recon_failed` 与失败记录，不产生任何资产/发现；目标可达时 recon 在 Planner 首个 `plan` 事件之前完成；未勾选 recon 则不跑 recon。 | 事件顺序断言；失败时 `/api/assets` 无伪造节点 |
| US-10 | 会话结束点 [生成报告] → 报告预览含范围、资产、发现（已验证均带证据 ID，缺证据的进"未验证"）、失败记录、建议；下载 `.md` 与 `.html`；再点一次生成不产生重复报告条目而 version 递增；报告文本不含 API key/密码；从报告的证据 ID 能跳回对应气泡或轨迹事件。 | 报告文件存在；`reports` 表版本递增；脱敏断言；证据 ID 可解析 |
| US-11 | 打开报告的人工复核清单，逐项勾选并写"有异议"备注 → 保存后显示复核状态与备注；原始会话事件 JSONL 未被修改；换一个复核人再提交互不覆盖。 | `reviews` 表两条记录；JSONL 哈希不变 |
| US-12 | 项目 A 会话 1 产生 1 条已验证发现与 1 条失败教训；在项目 A 新建会话 2 → 聊天顶部出现"项目记忆"卡，Agent 的规划引用该发现/失败；在项目 B 新建会话 → 看不到 A 的任何记忆。 | `memory_items` 按 `project_id` 过滤；项目 B 请求返回空 |
| US-13 | 在 2560×1440、浏览器 100% 缩放下打开主页、会话页、设置页：用脚本遍历可见文本元素，计算字号最小 13px；侧栏一级 16px/行高 ≥44px；气泡标签 ≥14px；H1 ≥28px；切到 3840×2160 @200% 缩放后布局无横向滚动、侧栏与聊天仍可读；UI 缩放切到 130% 后整体等比放大且不破版。 | Playwright 计算样式断言 + 2560×1440 与 4K 缩放截图 |
| US-14 | 在干净目录执行 `scripts/e2e.ps1`：构建前端 → 启动单端口 8000 → 启动本地 stub provider 与测试目标 → 无头跑完 US-01～US-13 主链 → 输出截图与报告。 | 退出码 0；截图产物归档；不使用真实 API Key |
| US-15 | 切换到会话"评审"标签，用自然语言追问历史记录 → 回答带证据 ID，期间不产生任何工具调用事件、不对目标发请求；在评审标签发"继续执行" → 明确拒绝并提示切回对话。 | 评审请求的事件日志只有评审消息；无 `tool_call` |

---

## E. 信息源

**本地资料（本地上轮调研，2026-10）**
- `H:\研究生项目\20261017 渗透测试智能体调研\渗透测试智能体调研报告_开源智能体框架调研.md`（15 系统总览、技术分层、GitHub 入口）[1]
- `H:\研究生项目\20261017 渗透测试智能体调研\RedAmon\RedAmon_资料收集.md`、`RedAmon_源码深读.md`、`RedAmon_人工复现文档.md`[2]
- `H:\研究生项目\20261017 渗透测试智能体调研\RedAmon\截图\image3.png`（Graph Map 气泡图与顶栏/Projects/图例）、`image4.png`（AI Agent 时间线、工具卡、内联 Allow/Deny、输入框）、`image5.png`（报告 CVE 表格样式）[2]
- `H:\研究生项目\20261017 渗透测试智能体调研\Strix\Strix_资料收集.md`[3]
- `H:\研究生项目\20261017 渗透测试智能体调研\Shannon\Shannon_资料收集.md`[4]
- `H:\研究生项目\20261017 渗透测试智能体调研\pentest-ai\Pentest-AI_资料收集.md`[7]

**本地项目现状（0.4.0，本次只读）**
- `F:\homework\大语言模型\mini-cochise\README.md`（S10–S13、自定义目标 live、0.4.0 发布）
- `F:\homework\大语言模型\mini-cochise\docs\frontend-review-plan.md`（已规划未实现的 projects/reports/reviews/models/confirmation）
- `F:\homework\大语言模型\mini-cochise\web\src\App.tsx`（仅 `/`、`/session/:id`；会话页三栏=节点详情/任务节点/实时事件）
- `F:\homework\大语言模型\mini-cochise\web\src\styles.css`（92 处 font-size：7px×16、8px×37、9px×19、10px×3）
- `F:\homework\大语言模型\mini-cochise\web\src\console.css`（侧栏 224px、一级 14px、二级 13px、标签 12px）
- `F:\homework\大语言模型\mini-cochise\web\src\DataDrawer.tsx`（设置面板仅显示模型名与 API Key 是否配置）
- `F:\homework\大语言模型\mini-cochise\src\mini_cochise\api.py`（现有路由清单，无 projects/models/reports/reviews/message/confirmations）[9]

**外部 README / 仓库（2026-12-20 通过 raw.githubusercontent.com 读取）**
- RedAmon：https://github.com/samugit83/redamon （README.md；LLM Providers/动态模型测试、chat 实时操控、chat 时间线内联 Allow/Deny、EvoGraph、2D 攻击面图、HTML 报告 11 节）[2]
- Strix：https://github.com/usestrix/strix （README.md；`strix view` 本地 Web viewer：findings、agent team 地图、past runs；Graph of Agents；Playwright/Caido；SARIF）[3]
- Shannon：https://github.com/KeygraphHQ/shannon （README.md；workspaces 可恢复、rules of engagement 配置、PDF/Markdown/JSON/SARIF、5 并行 exploit agents、多 provider/BYOK、custom base URL）[4]
- PentAGI：https://github.com/vxcontrol/pentagi （README.md；Flows/Assistant 视图/Report 菜单、Settings→Providers 增删改测、10+ 厂商、pgvector 记忆、Graphiti 知识图谱、scraper 浏览器）[5]
- Cairn：https://github.com/oritera/Cairn （README.md；per-project Worker 容器与隔离工作目录、Blackboard Fact/Intent/Hint、OODA Worker、`dispatch.yaml` LLM endpoints）[6]
- Pentest-AI：https://github.com/0xSteph/pentest-ai [7]
- PentestGPT：https://github.com/GreyDGL/PentestGPT ｜ hackingBuddyGPT：https://github.com/ipa-lab/hackingBuddyGPT ｜ AutoPT：https://github.com/Dizzy-K/AutoPT ｜ Incalmo：https://github.com/cylabcyberautonomy/Incalmo ｜ HPTSA：https://github.com/uiuc-kang-lab/HPTSA ｜ VulnBot：https://github.com/KHenryAegis/VulnBot ｜ PentestLLMAgent：https://github.com/sanbai123/PentestLLMAgent_code-and-videos ｜ AWE：https://github.com/stuxlabs/AWE ｜ Pentest-R1：https://github.com/KHenryAegis/Pentest-R1 [8]

**许可提示**：RedAmon MIT；Strix Apache-2.0；PentAGI 见仓库 LICENSE；Shannon AGPL-3.0；Cairn AGPL-3.0。本文只借鉴产品结构、交互模式与机制思路，不复制上述项目代码。

---

*本文件不包含任何真实 API Key、Token 或密码。*
