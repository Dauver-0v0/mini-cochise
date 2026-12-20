# Mini Cochise Web（0.6.0）

[前端使用说明](USAGE.md)

独立 React 19 + TypeScript + Vite 前端，连接 FastAPI 后端（同源 `/api`）。
0.6.0 起以「项目 → 会话工作区（资产气泡图 + Agent 对话）→ 报告/人工复核」组织界面，左侧全局侧栏在所有页面常驻。所有页面调用真实接口，不在前端硬编码假结果；0.6.0 增加新建会话弹窗、会话操作菜单（置顶/重命名/分叉/复制/分享/归档）、推理等级与智能体团队协作、数据目录设置、工具启停与删除。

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
| `/settings` | 供应商、角色、预算、外观、默认模式、数据目录 | `pages/SettingsPage.tsx` |
| `/tools` | 内置/外部工具、GitHub 接入、启停与删除 | `pages/ToolsPage.tsx` |
| `/assets` | 资产台账与关系气泡图 | `pages/AssetsPage.tsx` |
| `/history` | 会话、运行档案、失败记录、知识仓库 | `pages/HistoryPage.tsx` |

## 目录结构

```text
web/src/
  api.ts                      # 0.6.0 契约类型 + 全部 API 客户端（含旧数据接口）
  state.tsx                   # 全局上下文：设置/主题/字号、API 在线状态、当前项目与会话缓存
  App.tsx                     # 路由表
  main.tsx                    # 入口（只引入 styles.css）
  styles.css                  # 全部样式与主题变量（obsidian / amber / mint）
  shell/AppShell.tsx          # 常驻侧栏、项目会话列表、多级菜单、移动端抽屉
  pages/
    HomePage.tsx
    ProjectWorkspace.tsx      # 会话加载、SSE、停止/重试/新建/续跑、图与对话联动
    SettingsPage.tsx
    ReportPage.tsx
    ToolsPage.tsx
    AssetsPage.tsx
    HistoryPage.tsx
  components/
    AssetBubbleGraph.tsx      # 力导向布局气泡图：拖拽/缩放/复位/过滤/图例/详情/气泡命令
    ChatPanel.tsx             # IM 风格对话、工具折叠卡片、输入与排队/续跑
    ApprovalCard.tsx          # 允许/拒绝 + 原因
    Modal.tsx                 # 可访问弹窗（Esc、焦点循环、焦点恢复）
    NewSessionModal.tsx       # 共享「新建会话」弹窗（标题/首条指令/推理等级/团队协作）
    SessionActionsMenu.tsx    # 会话操作菜单（置顶/重命名/分叉/复制/分享/归档）
    Markdown.tsx              # 无依赖安全 Markdown 渲染
    ProjectSettingsModal.tsx  # 项目基本信息 / RoE / 跨会话记忆
    ProviderFormModal.tsx     # 供应商新增/编辑
    ui.tsx                    # 图标、格式化、状态/空态组件
```

旧版 `DataDrawer.tsx`、`Glyph.tsx`、`ConsoleArtwork.tsx`、`mock.ts`、`workspace.ts`、`console.css` 已移除，由上述页面与组件替代。

## 0.6.0 接口对应

- 项目：`GET/POST /api/projects`、`GET/PUT/DELETE /api/projects/{id}`、`/sessions`、`/memory`、`/graph`。
- 会话：`POST /api/sessions`（带 `project_id` 与 `instructions / title / reasoning_effort / team_enabled`）、`PATCH /api/sessions/{id}`、`POST /api/sessions/{id}/fork`、`GET /api/sessions/{id}`、`/message`、`/stop`、`/retry`、`/graph`、`/report`、`/report.md`、`/review`、`/ask`、`/approvals`、`/approvals/{approval_id}`、`/events`（SSE，含 `team_start / team_result / team_synthesis`）。
- 设置与模型：`GET/PUT /api/settings`（含 `disabled_builtin_tools` 等）、`GET/PUT /api/storage`（数据目录）、`GET/POST /api/providers`、`PUT/DELETE /api/providers/{id}`、`POST /api/providers/{id}/test`。
- 工具：`GET /api/tools`（`tools / external_tools / planner_tools`）、`POST /api/tools/{id}/toggle`、`DELETE /api/tools/{id}`，以及 GitHub 接入、重试、启用。
- 旧数据能力保留：`/api/assets` 与 `/api/assets/{id}/graph`、`/api/records` 与 `/api/records/export`、`/api/failures`、`/api/replay/{run_id}`、`/api/knowledge`。

字段严格按 `docs/0.6.0-api-contract.md`。密钥只按后端返回的 `api_key_set / api_key_hint` 显示（已配置 + 末 4 位），编辑时留空不更新；SSE 实时更新事件、审批、团队卡片与气泡图。

## 设计要点

- **高可读性**：基准字号 `17px × font_scale`，正文与聊天 17px、侧栏菜单约 17.7px、一级标题 30–40px、行高 1.6；所有按钮/图标按钮/图例芯片最小高度 44px。
- **三栏工作区**：桌面端侧栏固定、气泡图占据剩余主空间、右侧为对话面板；窄屏侧栏变为可展开抽屉（`aria-expanded` / Esc / 遮罩关闭），工作区纵向堆叠。
- **气泡图**：确定性力导向布局；SVG 实现平移、滚轮缩放、节点拖拽、复位、重新布局；按类型着色；边带箭头和关系标签；搜索与类型过滤；空/加载/错误态；选中节点显示 host/port/service/evidence 与命令输入。
- **对话**：用户右气泡、Agent 左气泡、系统提示、可折叠工具卡片、审批卡片、打字与 SSE 连接状态；`Enter` 发送、`Shift+Enter` 换行；运行中排队，终态发送自动续跑并切换会话。
- **会话管理**：侧栏与工作区顶栏共用 `SessionActionsMenu`；置顶优先排序，归档默认折叠可切换显示；新建会话使用共享弹窗，每次打开都是空白表单，不复用上一个会话的指令。
- **推理与团队**：对话头部可选择推理等级（自动/低/中/高）并开关「团队协作」，保存调用 `PATCH /api/sessions/{id}`；`team_*` 事件渲染为团队卡片（Scout / Pentester / Reviewer 与综合会诊）。
- **数据目录**：设置页读取 `GET /api/storage`、保存 `PUT /api/storage`，提示重启后端生效；`source=env` 时锁定输入并说明由 `MINI_COCHISE_DATA_DIR` 控制。
- **主题**：`obsidian`（深蓝黑 + 冰蓝）、`amber`（暖黑 + 琥珀）、`mint`（墨绿 + 薄荷）；主题与字号来自设置并实时预览。

## 构建检查

```powershell
cd web
npm run build
```

当前依赖仅 `react`、`react-dom`、`react-router-dom` 与 Vite/TypeScript 开发依赖，未引入新的运行时依赖。

## 截图

`screenshots/` 中保留的是旧版本界面截图，仅作历史参考；0.6.0 界面可在本地启动后查看。
