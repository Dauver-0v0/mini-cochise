# Mini Cochise Web（0.6.3）

[前端使用说明](USAGE.md)

独立 React 19 + TypeScript + Vite 前端，连接 FastAPI 后端（同源 `/api`）。
0.6.3：MCP 服务器支持 stdio/HTTP 表单、runtime 切换、`mcpServers` JSON 导入与模板、
测试连接、连接状态与 stderr 日志、工具 `enabled/risk/approval` 策略编辑与 schema 折叠；
审批卡展示 MCP 服务器/工具/风险/策略/传输元数据。接口字段以 `docs/0.6.3-api-contract.md` 为准。
0.6.2 以「项目 → 会话工作区（资产气泡图 + Agent 对话）→ 报告/人工复核」组织界面，左侧全局侧栏在所有页面常驻，移动端侧栏关闭时 `inert` 不可聚焦。所有页面调用真实接口，不在前端硬编码假结果。0.6.2 新增：项目级数据目录与旧数据迁移（`layout` / `migration` / 扫描 / 复制迁移二次确认与结果明细）、会话删除与项目数据删除 API 参数、项目累计预算（Token / 费用上限与用量展示）、新建会话勾选技能与插件 / MCP 附加工具、MCP 服务器真实管理（stdio 添加 / 编辑 / 探测 / 启停 / 删除）、技能管理（内置 / 自定义、启停 / 编辑 / 删除、指令可展开）、GitHub 插件接入任务持久化恢复（加载恢复最近 jobs 并轮询）、各工具 / 服务器 / 技能独立 busy 状态、会话头部技能名称徽标。0.6.1 已有：会话级权限模式（仅问答 / 沙箱 / 完全权限）与只读问答会话、工具与扩展四 tab 及真实 Agent 可用工具、数据目录运行值/待生效值双状态与切换确认、角色与界面术语中文化（`labels.ts`）、首页新项目审批默认值（`settings.approval_default`）、无目标项目默认模式（`settings.default_mode`）、run_end 后延迟刷新。

## 运行

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise\web"
npm install
npm run dev
```

构建与预览：

```powershell
npm run build      # tsc --noEmit && vite build，产物在 web/dist
npm run preview
```

开发服务器 `http://127.0.0.1:5173` 会把 `/api` 代理到 `http://127.0.0.1:9167`（后端默认工作台端口）。

## 本地联调

终端 1（后端，同时托管 `web/dist` 与 `/api`）：

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv run python -m mini_cochise.cli serve --host 127.0.0.1 --port 9167
```

终端 2（前端开发服务器，可选）：

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise\web"
npm run dev
```

打开 `http://127.0.0.1:9167`（或开发端口 `5173`）后，先在主页选择或新建项目，再进入项目工作区。8000 仅作为目标内网服务端口示例出现，不再是工作台端口。

## 路由

| 路由 | 页面 | 组件 |
| --- | --- | --- |
| `/` | 项目选择 + 新建项目 | `pages/HomePage.tsx` |
| `/projects/:id` | 项目工作区（自动打开最近会话或空画布） | `pages/ProjectWorkspace.tsx` |
| `/projects/:id/sessions/:sessionId` | 会话工作区（气泡图 + Agent 对话） | `pages/ProjectWorkspace.tsx` |
| `/sessions/:id` | 老链接兼容，解析后进入同一工作区 | `pages/ProjectWorkspace.tsx` |
| `/session/:id` | 重定向到 `/sessions/:id` | `App.tsx` |
| `/sessions/:id/report` | 报告、人工复核、只读问答 | `pages/ReportPage.tsx` |
| `/settings` | 供应商、角色（规划器/执行器/上下文压缩器）、预算、外观、默认模式、数据目录双状态与项目级存储迁移 | `pages/SettingsPage.tsx` |
| `/tools` | 四 tab：内置工具 / 插件（接入任务持久化）/ MCP 服务器（真实管理）/ 技能（真实管理）；Agent 可用工具 | `pages/ToolsPage.tsx` |
| `/assets` | 资产台账与关系气泡图 | `pages/AssetsPage.tsx` |
| `/history` | 会话、运行档案、失败记录、知识仓库 | `pages/HistoryPage.tsx` |

## 目录结构

```text
web/src/
  api.ts                      # 0.6.2 契约类型 + 全部 API 客户端（含旧数据与 0.6.1/0.6.0 兼容）
  labels.ts                   # 权限模式、停止原因、工具/插件/MCP/阶段/团队角色等中英文标签映射
  state.tsx                   # 全局上下文：设置/主题/字号、API 在线状态、当前项目与会话缓存
  App.tsx                     # 路由表
  main.tsx                    # 入口（只引入 styles.css）
  styles.css                  # 全部样式与主题变量（obsidian / amber / mint）
  shell/AppShell.tsx          # 常驻侧栏、项目会话列表、多级菜单、移动端抽屉
  pages/
    HomePage.tsx
    ProjectWorkspace.tsx      # 会话加载、SSE、停止/重试/新建/续跑/删除会话、技能徽标、项目用量、图与对话联动
    SettingsPage.tsx
    ReportPage.tsx
    ToolsPage.tsx             # 工具与扩展：四 tab、?tab= 深链、MCP / 技能管理、接入任务恢复与轮询、独立 busy
    AssetsPage.tsx
    HistoryPage.tsx
  components/
    AssetBubbleGraph.tsx      # 力导向布局气泡图：拖拽/缩放/复位/过滤/图例/详情/气泡命令
    ChatPanel.tsx             # IM 风格对话、权限徽标、只读问答、工具折叠卡片、输入与排队/续跑
    ApprovalCard.tsx          # 允许/拒绝 + 原因 + 沙箱模式标记
    Modal.tsx                 # 可访问弹窗（Esc、焦点循环、焦点恢复）
    NewSessionModal.tsx       # 共享「新建会话」弹窗（标题/指令/三张权限卡/推理等级/技能/插件与 MCP 附加工具/团队协作）
    SessionActionsMenu.tsx    # 会话操作菜单（置顶/重命名/分叉/复制/分享/归档/删除会话）
    Markdown.tsx              # 无依赖安全 Markdown 渲染
    ProjectSettingsModal.tsx  # 项目基本信息（含 Token / 费用预算与累计用量）/ RoE / 跨会话记忆
    ProviderFormModal.tsx     # 供应商新增/编辑
    ui.tsx                    # 图标、格式化、状态/空态组件
```

旧版 `DataDrawer.tsx`、`Glyph.tsx`、`ConsoleArtwork.tsx`、`mock.ts`、`workspace.ts`、`console.css` 已移除，由上述页面与组件替代。

## 0.6.2 接口对应（兼容 0.6.1 / 0.6.0）

- 项目：`GET/POST /api/projects`（创建/更新支持 `budget_tokens`、`budget_cost`）、`GET/PUT/DELETE /api/projects/{id}`（`DELETE` 支持 `?delete_data=true`）、`/sessions`、`/memory`、`/graph`；`Project` 读取 `budget_tokens / budget_cost / usage {total_tokens, total_cost, session_count, running_sessions}`（旧响应缺失时用量显示占位提示）。
- 会话：`POST /api/sessions` 支持 `skill_ids` 与 `allowed_tools`；`DELETE /api/sessions/{id}` 会话删除（运行中 409 错误原样展示）；`SessionRecord.skills` 用于头部技能名称徽标。保留 `permission_mode: "qa" | "sandbox" | "full"`、`/fork`、`GET /api/sessions/{id}`、`/stop`、`/retry`、`/graph`、`/report`、`/report.md`、`/review`、`/ask`、`/approvals`、`/approvals/{approval_id}`、`/events`（SSE）。
- 设置与存储：`GET/PUT /api/settings`、`GET/PUT /api/storage`（读取 `layout: "project-scoped"` 与 `migration {available, legacy_projects, legacy_sessions, legacy_logs, legacy_reports}`，以及 0.6.1 的运行值 / 待重启值）、`POST /api/storage/migrate`（`{dry_run?: bool = true, mode?: "copy"|"move" = "copy"}`；结果 `{dry_run, mode, copied, skipped, conflicts, errors, scanned, restart_required}`，计数或列表均可展示）、`GET/POST /api/providers`、`PUT/DELETE /api/providers/{id}`、`POST /api/providers/{id}/test`。
- 技能：`GET/POST /api/skills`、`PUT/DELETE /api/skills/{id}`、`POST /api/skills/{id}/toggle`（`{enabled}`）；内置技能删除按钮禁用。
- MCP：`GET/POST /api/mcp/servers`、`PUT/DELETE /api/mcp/servers/{id}`、`POST /api/mcp/servers/{id}/toggle`、`POST /api/mcp/servers/{id}/refresh`；编辑时 `env` 留空省略（保持原值），勾选清空则提交 `{}`。
- 工具：`GET /api/tools` 优先读取 `groups.builtin / groups.plugins / groups.mcp / agent_tools / unsupported`，兼容旧响应 `tools / external_tools / planner_tools`（缺 `groups.mcp` 时回退 `GET /api/mcp/servers`）；`GET /api/tools/onboarding` 恢复最近接入 jobs（缺失时显示可读错误），`GET /api/tools/onboarding/{id}` 每秒轮询进行中任务；保留 `POST /api/tools/{id}/toggle`、`DELETE /api/tools/{id}`、GitHub 接入、重试、启用。
- 旧数据能力保留：`/api/assets` 与 `/api/assets/{id}/graph`、`/api/records` 与 `/api/records/export`、`/api/failures`、`/api/replay/{run_id}`、`/api/knowledge`。

字段严格按 `docs/0.6.2-api-contract.md`（基于 0.6.1 兼容）。密钥只按后端返回的 `api_key_set / api_key_hint` 显示（已配置 + 末 4 位），编辑时留空不更新；MCP 环境变量只显示 `env_keys`；SSE 实时更新事件、审批、团队卡片与气泡图。

## 设计要点

- **高可读性**：基准字号 `17px × font_scale`，正文与聊天 17px、侧栏菜单约 17.7px、一级标题 30–40px、行高 1.6；主要操作按钮/图标按钮/图例芯片最小高度 44px，紧凑菜单项 ≥ 40px。
- **三栏工作区**：桌面端侧栏固定、气泡图占据剩余主空间、右侧为对话面板；窄屏侧栏变为可展开抽屉（`aria-expanded` / Esc / 遮罩关闭，关闭时 `inert` + `visibility:hidden` + `pointer-events:none` 不可 Tab 聚焦，打开聚焦首项、关闭归还焦点），工作区纵向堆叠。
- **气泡图**：确定性力导向布局；SVG 实现平移、滚轮缩放、节点拖拽、复位、重新布局；按类型着色；边带箭头和关系标签；搜索与类型过滤；空/加载/错误态；选中节点显示 host/port/service/evidence 与命令输入。
- **权限模式**：新建会话三张卡默认「沙箱」；会话头部只读权限徽标（仅问答·只读 / 沙箱·需审批 / 完全权限·自动执行）；仅问答会话不启动规划器/执行器/团队，状态显示「问答会话」，输入框为只读问答提示，发送后原地刷新回答、不创建 follow-up；沙箱审批卡标注「沙箱模式」；完全权限仅跳过审批，不影响 scope/白名单/容器隔离。
- **对话**：用户右气泡、Agent 左气泡、系统提示、可折叠工具卡片（中文工具名 + 技术名小标签）、审批卡片、打字与 SSE 连接状态；`Enter` 发送、`Shift+Enter` 换行；运行中排队，终态发送自动续跑并切换会话（qa 除外）。聊天滚动区 `role="log" aria-live="off"`，由独立视觉隐藏的 `role="status"` 区域播报新消息摘要；`run_end` 后 500ms 再刷新一次避免漏最终回复。
- **会话管理**：侧栏与工作区顶栏共用 `SessionActionsMenu`（含「删除会话」二次确认，运行中禁用并提示先停止，409 显示后端错误）；侧栏与项目工作区都传入 `onDeleted`，删除后从列表移除并在当前会话被删时回到项目 / 主页；置顶优先排序，归档默认折叠可切换显示；新建会话使用共享弹窗，每次打开都是空白表单，不复用上一个会话的指令；弹窗内可多选已启用技能与启用插件 / MCP 工具（默认不选，qa 不选工具）。
- **项目预算**：项目设置基本信息页可编辑 Token 上限与费用上限（0=不限）并显示累计用量；首页项目卡片、项目详情、工作区空态概览显示用量摘要。
- **推理与团队**：对话头部可选择推理等级（自动/低/中/高）并开关「团队协作」，保存调用 `PATCH /api/sessions/{id}`；`team_*` 事件渲染为团队卡片（侦察员 / 渗透测试员 / 复核员与综合会诊，英文作为辅助）；仅问答会话隐藏团队开关。
- **数据目录**：双状态显示正在使用与重启后切换为（`pending_*`），显著警告不迁移旧数据且供应商配置/密钥在数据目录内；保存前确认弹窗（需勾选已知晓）；env 锁定时标题「由环境变量控制」徽标；字段中文化，「数据目录里有什么」可折叠；保存后提示重启生效并重新读取后端状态。卡片内「项目级存储 / 迁移」区显示 `layout` 与 `migration` 统计，提供「扫描旧数据」（dry_run）与「迁移旧数据（复制）」（二次确认、需重启、旧文件保留）并展示 copied / skipped / conflicts / errors 与明细。
- **工具与扩展**：内置工具 / 插件 / MCP 服务器 / 技能四 tab（URL `?tab=` 深链，←/→/Home/End 键盘切换）；MCP 服务器真实管理（列表、增改、探测刷新、启停、删除、探测结果与工具列表）；技能真实管理（内置/自定义、标签、指令可展开、增改、启停、内置不可删）；插件「最近接入任务」从 `GET /api/tools/onboarding` 恢复并每秒轮询，刷新页面不丢进度；各卡片操作独立 busy 并显示反馈；「Agent 可用工具」使用后端 `agent_tools`（内置 + 插件 + MCP）并显示真实数量与类型标签。
- **角色中文化**：设置页角色分配主标题为规划器 / 执行器 / 上下文压缩器，英文作为弱化小标签；预算、工具分类/健康/状态/阶段、停止原因、团队角色等映射集中在 `src/labels.ts`。
- **审批默认修复**：首页新建项目的审批复选框初始值来自 `settings.approval_default`（异步加载后在用户未改动时同步），提交 `roe.require_confirmation` 使用该值。
- **主题**：`obsidian`（深蓝黑 + 冰蓝）、`amber`（暖黑 + 琥珀）、`mint`（墨绿 + 薄荷）；主题与字号来自设置并实时预览。

## 构建检查

```powershell
cd web
npm run build
```

当前依赖仅 `react`、`react-dom`、`react-router-dom` 与 Vite/TypeScript 开发依赖，未引入新的运行时依赖。

## 截图

`screenshots/` 中保留的是旧版本界面截图，仅作历史参考；0.6.2 界面可在本地启动后查看。
