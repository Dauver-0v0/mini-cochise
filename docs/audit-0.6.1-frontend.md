# Mini Cochise 0.6.1 前端 / UX 审计报告（只读）

- **审计日期**：2026-12-20
- **代码基线**：`main` @ `44cd6e3`（0.6.0 发布后两次环境修复），工作区干净
- **范围**：`web/src/**`、`web/USAGE.md`、`web/README.md`、`web/index.html`、`web/package.json`；为核对行为与契约，只读查阅了 `src/mini_cochise/` 中相关后端实现
- **只读验证**：GET `/api/settings`、`/api/storage`、`/api/tools`、`/api/projects`、`/`（不输出任何密钥、密钥末位、供应商凭据）
- **约束**：未修改任何代码/数据，仅新增本文件
- **说明**：本文所有 `文件:行号` 均指当前 `44cd6e3` 基线

---

## 0. 结论摘要

1. **1 个 P0**：设置页的「新项目默认开启工具审批」在 Web 新建项目流程中被硬编码的 `roe.require_confirmation: false` 覆盖，导致全局审批默认实际失效（审批门被静默关闭）。详见 E-01。
2. **数据目录**：已有基础能力（当前值、env 锁定、重启提示）方向正确，但存在三处必须修的问题——保存后把「待生效」值显示成「当前运行」值、刷新后丢失待生效路径、以及**没有任何"不迁移数据、新目录为空、供应商与密钥也在数据目录内"的警告**。建议用"正在使用 / 重启后切换为"双状态呈现，并折叠展示子目录结构；**项目级存储 0.6.1 不建议做**。
3. **工具分类**：改造为「内置工具 / 插件（外部 GitHub 工具）/ MCP 服务器 / 技能」tab 可行；MCP 与技能必须明确标注「尚未支持」，面板只读、无任何可操作控件、计数不误导。当前「Planner 可见工具」只包含已启用外部插件（不含内置工具），口径与标题不符。
4. **角色中文化**：推荐「规划器 / 执行器 / 上下文压缩器」为主标题，英文作为弱化小标签保留；英文更多残留在预算字段、工具页、新建会话说明、团队角色、事件名（Recon）、运行结束 stop_reason、工具页状态机与设置页原始字段名。建议建一份集中标签映射表（`labels.ts`）。
5. **权限模式**：当前前后端均没有 permission_mode，仅有项目级 RoE 审批与工具层 scope 硬校验；「仅问答」只有报告页 `/ask`。本报告给出「仅问答 / 沙箱 / 完全权限」的完整语义、入口、徽标、切换确认、只读问答呈现与最小后端契约。关键结论：**沙箱 = 可执行 + 强制审批；完全权限 = 跳过人工审批但绝不改变 scope / 工具白名单**；RoE 备注目前只写入报告、并不约束 Agent，必须如实标注或接入 Planner 提示。
6. **其他**：E 清单另有 5 项 P1（移动端侧栏关闭时仍可 Tab 聚焦、聊天时间线整块 `aria-live`、会话生效 RoE 快照不可见、默认会话模式设置无效、设置页离开丢未保存修改）与一批 P2。

---

## A. 项目数据目录设置

### A.1 现状（证据）

- 设置页已有「数据目录」卡片（`web/src/pages/SettingsPage.tsx:593-701`）：
  - 读取 `GET /api/storage`，展示 `data_dir / resolved_path / default_path / source` 四个 info 卡片（L612-629）。
  - 输入框 +「恢复默认」+「保存数据目录」（L630-670）。
  - `source === "env"` 时禁用输入与按钮，并在底部 hint 说明由 `MINI_COCHISE_DATA_DIR` 控制（L525、L645、L656、L664、L671-675）。
  - 保存后提示「已保存，重启后端后生效」（L271-275）。
- 后端：解析顺序 env > `configs/storage.json` > `logs`；`storage_info()` 返回的是**进程导入时**的 `DATA_DIR` 与运行值，`restart_required` 通过比较当前配置与导入值计算（`src/mini_cochise/storage_paths.py:119-136`）。`PUT /api/storage` 只写 `configs/storage.json`，**不做任何数据复制/迁移**（L139-188）。
- 数据目录实际内容（只读列举）：`sessions/`、`workspace/{projects,sessions,reports}`、`workspace/settings.json`（含 `providers/roles/...`）、`workspace/secrets.json`（供应商密钥）、`assets.sqlite3`、`ui_settings.json`、`lab.jsonl`、`run-*.jsonl`。与 `storage_paths.py:112-116` 及 `docs/0.6.0-api-contract.md:59-62` 一致。
- 只读验证：`GET /api/storage` → `source=default`、`data_dir=logs`、`restart_required=false`、`config_path=configs/storage.json`、`resolved_path=<项目根>\logs`。

### A.2 问题与改进（按严重级别）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| A-01 | P1 | `SettingsPage.tsx:258-269`、`612-629`；`storage_paths.py:119-136` | **「当前」与「待生效」混淆**：保存成功后前端用 PUT 返回的 `data_dir/resolved_path` 覆盖本地 `storage`，但 UI 标签仍是「当前 data_dir / 解析后路径」。此时进程实际仍使用旧目录；`restart_required=true`。 | `GET /api/storage` 增加 `running_data_dir / running_resolved_path / pending_data_dir / pending_resolved_path`（或 `configured_data_dir`）；PUT 后前端保留两组值。UI 双行：「正在使用：`A`」「重启后切换为：`B`（待重启）」；在未重启前禁用再次编辑或提示"将覆盖待生效配置"。 | 保存新目录→不重启：页面同时显示 A/B 与待重启徽标；刷新浏览器后仍能看到 B；重启后端后 B 变为「正在使用」。 |
| A-02 | P1 | `SettingsPage.tsx:593-601`、`250-281`；`storage_paths.py:112-116,139-188` | **没有迁移/备份警告**：切换数据目录不会复制数据；新目录中看不到原有项目、会话、资产库，且**供应商配置与 API 密钥也在数据目录内**（`workspace/settings.json`、`workspace/secrets.json`）。用户会误以为数据丢失或需要重新配置才发现。 | 保存前弹出二次确认 Modal，列明：①不迁移、不删除旧目录；②新目录初始为空，需重新配置模型供应商/密钥；③旧数据仍在旧路径可手动复制；④可加"我已了解"勾选。顶部页头在 `restart_required` 时显示全局待重启 banner。 | 在有数据的实例上保存新路径：出现确认弹窗；确认后不重启，旧项目仍可见；重启后项目列表为空且供应商为空（与提示一致）。 |
| A-03 | P2 | `SettingsPage.tsx:597-600`、`612-629` | 字段标签直接写 API 字段名：`当前 data_dir`、`解析后路径 resolved_path`、`默认路径 default_path`、`来源 source`，对中文用户生硬；4 个等权 info 卡信息过载。 | 中文主标签：`正在使用的目录`、`重启后生效的目录`、`默认目录`、`配置来源`；只把「正在使用」做大号主信息（含复制按钮），其余折叠进「高级信息」；原始字段名放 tooltip。 | 走查 + 中文用户可读性评审；复制按钮可用。 |
| A-04 | P1 | `SettingsPage.tsx:671-675`、`525-535` | **env 锁定状态不够显眼**：只在输入框下方 hint 里说明；标题旁无锁定徽标；「恢复默认」「保存」禁用原因不够明显。 | 标题右侧加「由环境变量锁定」徽标；输入框上方放说明条（当前值来自 `MINI_COCHISE_DATA_DIR`，修改后重启后端）；`恢复默认/保存`隐藏或禁用并加 title 说明；可给「复制环境变量设置方法」。 | `MINI_COCHISE_DATA_DIR` 启动后端：标题可见锁定徽标，按钮禁用且有说明。 |
| A-05 | P2 | `SettingsPage.tsx:630-670` | 路径输入没有校验与"解析后路径预览"；可填任意字符串（后端只拒绝 NUL），保存后要重启才发现不可用；「恢复默认」实际只是清空输入框，还需再点「保存数据目录」，命名易误解。 | 前端校验空字符/非法字符并给出行内错误；展示"保存后将解析为：<预览>"（相对路径相对项目根）；按钮改为「使用默认目录（保存后重启生效）」或一步完成并确认。 | 输入含 `\0`/空白/非法路径：出现行内错误且不发请求；点恢复默认有明确确认语义。 |
| A-06 | P2 | `SettingsPage.tsx:543-548`、`1109-1154` | 数据目录是"即时保存（待重启）"，与底部「保存设置」savebar 分离；底部显示"当前显示已保存的设置"而数据目录有未保存改动时，用户会困惑。 | 数据目录卡片内保留独立状态（未保存/已保存待重启）；savebar 旁注明"数据目录单独保存"；或把数据目录纳入统一未保存追踪（但仍在独立区块保存）。 | 修改数据目录输入：卡片出现"未保存修改"；底部 savebar 不误报。 |
| A-07 | P2 | `SettingsPage.tsx:572-589` | 顶部「当前配置状态」展示 `settings_source`、`config_source` 的原始路径（如 `logs/ui_settings.json`、`configs/eval.yaml#run`）与 API 版本，属开发诊断信息。 | 移到折叠「高级/诊断信息」；主区域只保留 Live 就绪、API Key、模拟可用、默认模式。 | 首屏不再出现原始配置文件路径。 |
| A-08 | P2 | `SettingsPage.tsx:612-629` | "没有项目级存储"这一点完全未说明；项目数据实际在 `<data_dir>/workspace/projects/<project_id>.json`。 | 在子目录说明里写明"所有项目共用该数据目录"；不要提供项目级目录入口。 | 文案核对。 |

### A.3 子目录结构说明：有必要做，但做成可折叠的"数据目录里有什么"

建议内容（后端可新增 `structure: [{key, path, purpose, sensitive, icon?}]`，前端不硬编码；0.6.1 也可先在前端静态映射 `resolved_path + 固定子项`）：

| 子项 | 相对路径 | 用途 | 敏感 |
| --- | --- | --- | --- |
| 会话事件日志 | `sessions/` | 每个会话的 JSONL 事件、工具调用与审批记录 | 否（含扫描数据，按业务敏感处理） |
| 项目配置 | `workspace/projects/` | 项目名称、目标、scope、RoE、跨会话记忆 | 否 |
| 会话元数据 | `workspace/sessions/` | 会话状态、消息、审批、复核 | 否 |
| 报告 | `workspace/reports/` | 报告 JSON / Markdown | 否 |
| 应用设置 | `workspace/settings.json` | 模型供应商、角色分配、预算、默认模式 | 否（含供应商 Base URL） |
| 密钥 | `workspace/secrets.json` | 各供应商 API Key | **是，勿分享/公开备份** |
| 资产台账 | `assets.sqlite3` | 资产、关系、观察与证据 | 否 |
| 界面设置 | `ui_settings.json` | 主题、字号缓存 | 否 |
| 运行/实验日志 | `*.jsonl`、`lab.jsonl` | 历史运行与实验记录 | 否 |

呈现建议：主信息区只放「正在使用 / 重启后生效 / 来源徽标 / 复制路径」；下方 `<details>`「数据目录里有什么」展示上表，并在敏感项加警告标签；再下方放修改表单与确认。不要在每个子目录旁放"打开/迁移"按钮（后端没有这些能力）。

### A.4 项目级存储结论

- **0.6.1 不做项目级存储目录**。理由：后端当前是单数据根目录 + `workspace/projects/<id>.json`，无项目级路径迁移/导出/跨目录索引能力；单机单用户场景下拆项目目录会增加备份、切换、路径穿越（scope 外文件读取）与迁移复杂度。
- 0.6.1 只需在 UI 明确「所有项目共用该数据目录」。若用户确有需求，0.6.2+ 更合理的方向是**项目导出/导入包**（zip：项目 json + 相关 session/report/memory），而不是让每个项目指向不同目录。
- 若必须显示"项目数据位置"，可在项目设置里只读显示 `<data_dir>/workspace/projects/<project_id>.json`，不提供修改。

---

## B. 工具管理分类

### B.1 现状

- `web/src/pages/ToolsPage.tsx` 只有一个长页面：GitHub 接入表单（L358-398）→ 内置工具（L406-492）→ 外部工具（L494-619）→「Planner 可见工具」（L621-642）。
- 后端 `/api/tools` 只有三类数据：`tools`（4 个内置：run_shell / read_file / http_request / submit_proof）、`external_tools`（GitHub 接入的插件，当前 1 个：ffuf，ready+enabled）、`planner_tools`。
- **后端没有 MCP、技能、插件市场的任何实体、接口或数据模型**（`src/mini_cochise/`、`web/src/` 搜索无相关实现；`docs/research-0.5.0-benchmark.md:158` 把"插件 / MCP 生态"列为 P2-03 规划项）。
- `planner_tools` 实际只返回已启用的外部插件（`src/mini_cochise/tool_onboarding.py: planner_capabilities()`：`enabled = self.enabled_tools()`），不含内置工具。前端标题「Planner 可见工具」与显示内容口径不符。
- 只读验证：`GET /api/tools` → 内置 4（全部 enabled、health=ready）、外部 1（ffuf，ready，enabled，ready_to_enable）、planner_tools 1（仅 ffuf）。

### B.2 0.6.1 信息架构建议

**页面标题**：`工具与扩展`（路由保持 `/tools`，侧栏可保留「工具管理」或改「工具与扩展」）。

**顶部 Tab**（`role="tablist"`，支持 ←/→/Home/End，选中态写入 URL `?tab=builtin|plugins|mcp|skills`，刷新/分享保持）：

| Tab | 标签 | 可用性标识 | 内容 |
| --- | --- | --- | --- |
| `builtin` | 内置工具 `4` | 可用 | 内置工具卡片 + 启用/停用 |
| `plugins` | 插件（外部 GitHub 工具）`1` | 可用 | 「接入新插件」可折叠表单 + 接入进度 + 外部工具卡片（启用/停用/删除） |
| `mcp` | MCP 服务器 | **未支持** 徽标 | 只读说明面板：0.6.1 未提供 MCP 接入，当前不会连接/启用任何 MCP 服务器；列未来字段草案（全部不可操作） |
| `skills` | 技能 | **未支持** 徽标 | 只读说明面板：0.6.1 未提供技能包管理；无任何按钮 |

**可用性文案**（放在页头副标题与"关于分类"折叠中）：

> 0.6.1 可用：内置工具、插件（外部 GitHub 工具）。MCP 服务器与技能尚未支持，不会出现在 Agent 可用工具中。

### B.3 如何避免未实现的 MCP / 技能看起来可用

必须同时满足以下规则：

1. **Tab 标签带「未支持」徽标**（`pill` + `aria-label="尚未支持"`），不只是置灰；计数不显示 `0` 这种像"暂无数据"的数字。
2. **面板内容只读**：只有标题、说明、状态「尚未支持」与"计划字段"文本；**禁止**出现「新增」「添加服务器」「导入技能」「启用」「保存」等任何按钮/输入框/可聚焦控件。
3. **空态不能写成「暂无 MCP 服务器」**——这暗示可以添加。写成「本版本不提供 MCP 服务器接入」。
4. 不伪造任何示例服务器/技能卡；计划字段只放在 `<details>` 文本中并注明"仅规划，不可用"。
5. 页头/页脚"可用分类"只列真实可用的两类；搜索/筛选若以后加，也只对可用分类生效。
6. 如果 0.6.1 时间紧张，**更保守的做法**是只做两个 tab（内置工具 / 插件），在页脚放一个不可操作的「即将支持：MCP 服务器、技能」信息块——同样满足不误导。推荐采用四 tab + 只读说明，方便用户理解为何没有。

### B.4 0.6.1 各 Tab 字段建议

**内置工具卡片（来自 `/api/tools` → `tools[]`）**

| 字段 | 来源 | 展示建议 |
| --- | --- | --- |
| 名称 | `name` | 中文名为主（如「执行命令」「读取文件」「发送 HTTP 请求」「提交验证结果」）+ 技术名 `run_shell` 以 code/小字呈现 |
| 描述 | `description` | 原样中文，去掉末尾技术措辞 |
| 启用状态 | `enabled` | 「已启用 / 已停用」+ 主操作按钮（启用/停用） |
| 健康 | `health` + `health_detail` | 中文映射：`ready`=就绪、`degraded`=降级、其他=不可用；原始值放 tooltip |
| 分类 | `category` | 中文映射：`shell`=命令执行、`file`=文件、`http`=网络请求、`verify`=结果验证 |
| 超时 | `timeout_s` | `30 秒` |
| 来源 | `source` | 显示「内置」；`builtin:src/...` 放 tooltip/折叠 |
| 影响提示 | — | 保留「停用后新会话不会包含此工具」 |

**插件卡片（`external_tools[]`）**

| 字段 | 建议 |
| --- | --- |
| 名称 / 仓库 | `name` + `repo_url` 作为可点击外链 |
| 状态 | 中文映射：`metadata_only`=仅元数据、`building`=构建中、`ready`=已就绪、`needs_adapter`=需要适配器、`failed`=失败 |
| 启用 | `enabled`；`ready_to_enable && !enabled` 时显示「启用」；已启用显示「停用」；删除为危险操作（二次确认） |
| 版本 | `commit` 短哈希 + 复制按钮（标签「版本（commit）」） |
| 许可 / 语言 | `license`、`language` |
| 适配器 / 网络 / 超时 | 中文映射（如 `go_cli`=Go 命令行适配器、`network: none`=无外网）；原始值放 tooltip |
| 能力标签 | `capabilities` 可中文化（web-fuzzing=Web 目录模糊测试、scanning=扫描、http=HTTP、proxy=代理）；保留原标签 tooltip |
| 健康检查 | `healthcheck_passed`（通过/未通过）+ `error` + `healthcheck_output` 折叠 |
| 日志 | `log_path` 折叠显示 |
| 接入进度 | 阶段中文化：拉取代码 → 克隆仓库 → 识别项目 → 构建 → 健康检查 → 就绪；状态：排队中/进行中/已完成/失败；失败可重试；完成后可「启用该插件」 |
| 接入表单 | 标题「接入 GitHub 插件」；输入 placeholder 与校验保持；补充一句「仅支持公开仓库；需能识别入口并实现适配器，否则会停在 needs_adapter」 |

**MCP 服务器 / 技能面板（未支持，只读）**

- 标题 +「尚未支持」徽标 + 一段说明 + 计划字段草案（纯文本）：MCP：服务器名称、传输方式（stdio / HTTP）、启动命令或 URL、提供的工具清单、健康状态、启用开关；技能：技能名称、说明、适用场景、版本、启用状态。
- 明确写：以上字段 0.6.1 不提供录入与启停，不会影响 Agent 工具列表。
- 不读取、不调用任何相关 API。

**"Agent 可用工具"区（替换「Planner 可见工具」）**

- 口径修正二选一：
  - 前端合并展示：`内置 tools.filter(enabled)` + `外部 external_tools.filter(enabled)`，标题「Agent 可用工具（已启用）」，分组显示「内置」「插件」；不再把 `planner_tools` 当作全部；
  - 或保留 `planner_tools` 但标题改为「已启用的外部插件（Planner 可调用）」。
- 当前数据下应显示 4 个内置 + 1 个外部插件（ffuf），而不是只显示 1 个 ffuf。
- 芯片中文化 + tooltip 保留技术 id。

**其它结构建议**

- 把「接入新插件」表单折叠进 `<details>` 或作为插件 tab 顶部的「添加插件」按钮展开，避免首屏被长表单占据；接入进度与表单只存在于 `plugins` tab。
- 操作反馈从页面最顶部移到对应卡片下方或全局 toast；成功提示 3-5 秒自动消失；错误在卡片内可关闭。
- 外部工具按状态分组排序：已启用 → 可启用（ready）→ 构建中 → 失败/需要适配器 → 仅元数据。

---

## C. 角色分配中文化与全站英文标签

### C.1 结论

**改成中文更清晰，推荐立即做**：

| 现英文 | 建议中文主标签 | 英文保留方式 |
| --- | --- | --- |
| Planner | **规划器** | 卡片标题下方小字 `Planner`；API/事件名保持 `planner` |
| Executor | **执行器** | 同上 `Executor` |
| Compressor | **上下文压缩器** | 同上 `Compressor`（"压缩器"太泛，必须带"上下文"） |

规则：

- **中文为主、英文为辅**：`<h3>规划器 <span class="term-en">Planner</span></h3>`；小标签用 muted、小字号、`title` 或 `aria-label` 保留英文；表单校验/错误消息统一用中文名。
- 预算字段、工具页、新建会话说明、团队卡片等同一术语全部统一，不能一半「规划器」一半「Planner」。
- 后端字段、事件 `event` 值、SSE 数据、日志、API 文档继续保持英文，不做迁移；只在 UI 层映射。
- 建议新建 `web/src/labels.ts`（或扩展现有 `ui.tsx`）集中导出：`roleLabel`、`toolDisplayName`、`sessionStatusLabel`（已有）、`stopReasonLabel`、`healthLabel`、`externalStatusLabel`、`stageLabel`、`teamRoleLabel`、`permissionLabel` 等。

### C.2 角色相关位置修改清单

| 文件:行 | 现状 | 建议 |
| --- | --- | --- |
| `SettingsPage.tsx:34-50` | `ROLES` 的 `label` = Planner / Executor / Compressor；desc 用"规划者/执行者/压缩者" | `label` 改「规划器 / 执行器 / 上下文压缩器」；desc 统一"规划器：拆解目标……""执行器：……""上下文压缩器：上下文过长时生成摘要，保留关键证据。"；新增 `enLabel` 字段做小标签 |
| `SettingsPage.tsx:60-67` | `Planner 最大轮数`、`Planner 最多规划多少轮`；`Executor 最大步数` | 「规划器最大轮数」「执行器最大步数」，hint 同步；英文小标签可放 label 后的 `<span class="term-en">` |
| `SettingsPage.tsx:351-365` | 校验错误用 `role.label` | `label` 中文化后自动变中文；无需额外改动 |
| `SettingsPage.tsx:728` | `为 Planner / Executor / Compressor 分别分配模型` | `为规划器 / 执行器 / 上下文压缩器分别分配模型`（括号保留英文亦可） |
| `SettingsPage.tsx:857` | `Planner、Executor、Compressor 各自选择供应商与模型` | 同上中文；卡片标题保留英文小标签 |
| `SettingsPage.tsx:891` | `未指定（回退 .env 配置）`；L927-936「使用 .env 回退配置」 | 「未指定（使用默认模型配置）」；说明可写"回退到 `configs/eval.yaml` / 环境变量中的默认模型"（与实际后端一致，`.env` 说法不准确） |
| `ToolsPage.tsx:258,296,323,339,363,624,628,681` | `Planner 可见工具`、`Planner 的工具列表`、`Planner 与 Executor 工具列表` | 统一改「规划器可见工具」→ 按 B 节改为「Agent 可用工具」；提示语「工具列表与 Agent 可用工具已刷新」「从规划器与执行器可用工具中移除」 |
| `NewSessionModal.tsx:187` | `Planner 第一轮前并行运行 Scout / Pentester / Reviewer 三个专家角色……确定性简报` | 「首次规划前并行运行 侦察员 / 渗透测试员 / 复核员 三个专家角色……模拟会话使用内置简报」；英文小标签保留在括号中 |
| `ChatPanel.tsx:208-210,617,634` | `Scout · 侦察面`、`Pentester · 利用与漏洞假设`、`Reviewer · 证据与风险复核`；pill `Scout / Pentester / Reviewer` | 中文主标签「侦察员 · 侦察面」「渗透测试员 · 利用与漏洞假设」「复核员 · 证据与风险复核」，英文放括号或 tooltip；pill 改「侦察员 / 渗透测试员 / 复核员」或中文+英文小字 |
| `ChatPanel.tsx:1015` | tooltip `Planner 第一轮前并行运行 Scout / Pentester / Reviewer 团队会诊（live 会话）` | 「开启后，规划器在第一轮规划前并行运行侦察员 / 渗透测试员 / 复核员团队会诊（仅实时会话）」 |

### C.3 全站其余过于技术化的英文标签

| 级别 | 文件:行 | 现状 | 建议 |
| --- | --- | --- | --- |
| P1 | `ChatPanel.tsx:333-366`、`ProjectWorkspace.tsx:724`、`HistoryPage.tsx:332,378` | `describeRunEnd` 直接把 `stop_reason` 原样拼进界面（如 `stop_reason` 代码）；会话切换下拉 `<option>` 用 `{item.status}` 英文；历史页回退显示 `success/failed` | 新增 `stopReasonLabel`（completed=已完成、max_steps=达到步数上限、max_tokens=达到 Token 上限、max_seconds=达到时长上限、stopped=已停止、llm_error=模型调用失败、config_error=配置错误、runner_error=运行器错误、format_error=输出格式错误，未知值保留原文）；下拉改用 `sessionStatusLabel` |
| P1 | `ProjectWorkspace.tsx:681`、`ReportPage.tsx:244`、`HistoryPage.tsx:237` | `tokens` / `Token` 混用 | `Token 用量`、`会话总 Token`；说明中 `Prompt 与 Completion Token` → `输入与输出 Token 合计` |
| P1 | `ToolsPage.tsx:431-434,446-452,514-529,546-556,80-83,93-100` | 健康 `ready/degraded`、分类 `shell/file/http/verify`、来源 `builtin:src/...`、外部状态 `metadata_only/building/needs_adapter/ready/failed`、适配器 `go_cli`、网络 `none`、阶段 `fetching...ready`、任务状态 `queued/running/completed/failed` 全部英文 | 全部加中文映射（见 B.4 表），原始值放 tooltip/折叠"技术详情" |
| P1 | `ToolsPage.tsx:429-430`、`ChatPanel.tsx:574`、`ProjectSettingsModal.tsx:336-338`、`HomePage.tsx:383` | 工具以 `run_shell` / `read_file` / `http_request` / `submit_proof` 原名呈现；审批工具提示只给英文名 | 中文名为主 + 原技术名 code/小标签；`confirm_tools` hint 用中文解释每个工具 |
| P2 | `ChatPanel.tsx:459,468` | 系统事件标签 `Recon 开始` / `Recon 结果` | 「侦察开始 / 侦察结果（Recon）」 |
| P2 | `ChatPanel.tsx:988` | tooltip `SSE 实时连接状态` | 「实时连接状态」 |
| P2 | `ProjectSettingsModal.tsx:23,342`、`HomePage.tsx:466,555`、`SessionActionsMenu.tsx:545`、`SettingsPage.tsx:1103` | `RoE`、`Allow / Deny` | 首次出现「授权规则（RoE）」，之后可用 RoE；审批按钮/说明统一用「允许 / 拒绝」；`RoE 备注` 写清作用（见 D） |
| P2 | 全站 `实时 Live` / `模拟 Mock`（`ProjectWorkspace.tsx:655`、`ChatPanel.tsx:979`、`NewSessionModal.tsx:94-97`、`SettingsPage.tsx:583`、`ReportPage.tsx:276`、`HistoryPage.tsx:222`） | 中英混排重复 | 主标签「实时检测 / 模拟演示」或「实时 / 模拟」，英文作为次级小字；保持一致 |
| P2 | `SettingsPage.tsx:543-546,572-589,728,857` | `PUT /api/settings`、`settings_source`、`config_source`、`API 版本`、`openai / litellm` | 删除实现细节；`api_style` 显示「接口类型：OpenAI 兼容 / LiteLLM 代理」；配置来源与 API 版本收进「高级/诊断信息」折叠区；原始字段名只作 tooltip |
| P2 | `HomePage.tsx:58,267`、`ProjectWorkspace.tsx:675`、`ChatPanel.tsx:1060` 等 | `P01 演示` / `P01 模拟演示` | 「内置演示任务（P01）」或「模拟演示」；如用户无需感知任务编号则去掉 |
| P2 | `ProjectSettingsModal.tsx:277-283`、`AssetsPage.tsx:359-365` | 「检测范围 scope」、关系名 `vulnerable_to` / `evidenced_by` 原样 | 「检测范围（scope）」首次出现即可；关系名映射中文（存在漏洞、由…证实等）并保留原文 tooltip |
| P2 | `AppShell.tsx:246`、`index.html:9-11`、各页 eyebrow（`系统 · Tools`、`数据 · Assets`、`工作区 · Projects`） | 英文副标题/版本 | eyebrow 可中文化或去掉英文；页脚版本应与 0.6.1 同步（见 F） |
| P2 | `ChatPanel.tsx:945` | `activityText` 在未知事件时回退到原始事件名（如 `planner`） | 补全 `EVENT_LABELS` 映射，未知值显示「处理中（事件名）」 |

**保留不译**：API 字段/事件名/URL/路径/模型名/供应商名/工具技术标识/GitHub/HTTP/Token/API Key/Base URL/Agent（可写"Agent（智能体）"）。代码块、日志与 JSON 不译。

---

## D. 权限模式：仅问答 / 沙箱 / 完全权限

### D.1 现状与缺口（代码证据）

| 事实 | 证据 |
| --- | --- |
| 会话无 permission_mode 字段；创建会话只传 `mode: mock/live`、`task_id: "P01"`、`instructions`、`title`、`reasoning_effort`、`team_enabled` | `api.ts:131-188`；`NewSessionModal.tsx:58,71-79` |
| 项目无默认权限字段（只有 `roe: {require_confirmation, confirm_tools, notes}`） | `api.ts:31-58`；`projects.py` |
| 后端审批门：仅当 `roe.require_confirmation` 为真且工具在 `confirm_tools` 时才创建审批卡；否则直接执行 | `sessions.py:876-890`（`if not roe.get("require_confirmation"): return (True, "")`） |
| 项目 RoE 在创建会话时快照进会话；fork/续跑继承快照 | `api.py:1276`；`sessions.py:510,762-821`（`source_roe`） |
| 会话快照里实际返回 `roe`，但前端 `SessionRecord` 类型没有它，页面也不展示会话生效的 RoE | `sessions.py:390`；`api.ts:131-174`；`ProjectWorkspace.tsx:902-906`（只有项目级） |
| **scope 是独立的硬边界**：`http_request` 与外部工具的 URL 参数在 ToolRegistry 校验 scope；`run_shell` 在 attacker 容器内执行 | `tools/registry.py:352-353,533-558,88,213-226` |
| **RoE notes 不约束 Agent**：全仓只有 `reporting.py:369-375,536-549` 读取 notes 写入报告；planner/executor/controller 不读取 roe | 后端 grep 结果；`ProjectSettingsModal.tsx:349` 的 placeholder 却暗示约束行为 |
| 「仅问答」目前只存在于报告页：`POST /api/sessions/{id}/ask`（只读，不调用工具） | `ReportPage.tsx:477-573`；`api.ts:707-711` |
| 设置 `default_mode` 没有被会话创建流程使用 | `api.py:614-620`（仅返回） vs `api.py:1224-1276`（使用 `payload.mode`） |

### D.2 推荐语义模型（0.6.1 最小闭环）

新增会话字段 `permission_mode: "ask" | "sandbox" | "full"`（建议 enum 值用英文，界面中文）：

| 值 | 中文名 | 是否执行工具/访问目标 | 人工审批 | scope / 工具白名单 | 典型场景 |
| --- | --- | --- | --- | --- | --- |
| `ask` | **仅问答**（只读） | 否；只读取已有项目/会话/报告/资产记录，复用只读问答能力 | 不适用 | 不调用工具 | 复盘报告、问"目前有哪些高价值发现"、给客户演示时避免误触 |
| `sandbox` | **沙箱**（受控执行） | 是；调用已启用工具 | 强制开启：`confirm_tools` 内工具（默认 `run_shell`，可含 `http_request`、外部插件名）逐个弹审批卡 | **不改**；照常受 scope 与允许工具限制 | 默认模式；需要人盯着执行 |
| `full` | **完全权限**（自动执行） | 是；调用已启用工具 | 跳过人工审批（`require_confirmation=false`） | **不改**；范围外目标仍会被工具层拒绝 | 自动化回归、已知可信靶场、批量重跑 |

**防误解定义（写给用户看的）**：完全权限 = "自动执行已启用工具，不再逐次请求确认"，**不是**"突破项目检测范围/解锁所有工具"。

### D.3 与现有 RoE 审批的关系（必须写清）

1. **两层模型**：
   - 项目 RoE（`require_confirmation`、`confirm_tools`、`notes`）继续是项目级配置；
   - 会话 `permission_mode` 是会话级执行策略，创建时与 RoE 快照一起固化进会话元数据。
2. **映射（建议）**：
   - `sandbox`：会话快照 `roe.require_confirmation = true`；审批工具取项目 `confirm_tools`（空则默认 `run_shell`）。
   - `full`：会话快照 `roe.require_confirmation = false`；`confirm_tools` 保留记录但目前不触发。
   - `ask`：不启动执行循环，`roe` 不适用。
3. **项目设置 UI 调整**：把 `ProjectSettingsModal` 的「执行工具前需要人工审批」改为说明"沙箱模式下需审批的工具列表"，并新增「默认执行权限」；`SettingsPage` 的"新项目默认开启工具审批"要么并入「新项目默认权限 = 沙箱」、要么保留但必须修好 E-01 的失效问题。
4. **会话内切换**：
   - `ask → sandbox/full`：不允许原地放宽；提供「基于此问答新建检测会话」（fork 历史 + 选择权限）。
   - `sandbox → full`：需要二次确认（列出将被跳过的确认工具 + 强调 scope 不变）；对进行中的会话在下一轮/下一次工具调用前生效，并写入 `approval_decision`/事件便于审计。
   - `full → sandbox`：可立即生效（下一轮）；给出"已恢复逐次审批"提示。
   - 终态会话不可切换（需新会话/续跑）。
5. **审批卡的来源说明**：审批卡标题下加小字「沙箱模式 · 工具需要人工确认」，让用户明白为什么被拦截；审批决定后保留"来自沙箱模式"标记。
6. **RoE 备注的诚实呈现（0.6.1 必须做之一）**：
   - 方案 A（推荐）：把 `roe.notes` 与 scope 摘要传给 Planner/Executor 系统提示词，作为"授权范围备注"，并在 UI 标注"提示给 Agent，非硬性拦截"；报告继续记录。
   - 方案 B：若后端不改，UI 必须把「RoE 备注」改名为「报告备注（仅记录，不约束 Agent）」，删掉"仅允许在工作时间测试"这类像强制约束的占位示例。
   - 绝不能继续让用户以为备注会拦截行为。

### D.4 入口与可视化

#### D.4.1 新建会话弹窗（`NewSessionModal.tsx`）

在「首条检测指令」之后、「推理等级」之前插入「执行权限」radiogroup（3 张卡片，键盘方向键可切换）：

```
执行权限 *
┌─────────────────────────────────────────────────────┐
│ ● 仅问答（只读）                                      │
│   只读取项目、历史会话与报告来回答问题；不调用工具，也不访问目标。 │
├─────────────────────────────────────────────────────┤
│ ○ 沙箱（受控执行）   [默认 · 推荐]                    │
│   在项目范围内执行已启用工具；需要确认的工具会先弹出审批卡片。       │
│   需审批：run_shell（来自项目 RoE，可在项目设置修改）                 │
├─────────────────────────────────────────────────────┤
│ ○ 完全权限（自动执行）                                │
│   自动执行已启用工具，不再逐次确认。仍然只能在项目范围内活动；        │
│   范围外的请求依旧会被拒绝。                           │
└─────────────────────────────────────────────────────┘
```

- 默认值：项目 `default_permission_mode`，没有则 `sandbox`。
- 选 `ask`：隐藏/禁用「启用智能体团队协作」（并注明"仅问答不运行团队会诊"）、隐藏「推理等级」（或保留但禁用）；提交按钮文案改「创建并提问」；输入框占位改「例如：总结这个项目目前的高风险发现」。
- 选 `full`：卡片下方显示警示条（琥珀色、非阻断）："将跳过 `run_shell` 等工具的逐次确认；检测范围与工具白名单保持不变"。
- 选 `sandbox`：显示冲突提示：若项目 RoE 当前 `require_confirmation=false`，提示"沙箱模式会临时开启审批，不影响项目默认配置"。
- 现有 `mode` 行为（项目有目标=实时，否则模拟）保持，但不再与权限模式混淆；副标题同时显示"实时/模拟 · 权限名"。

#### D.4.2 项目默认

- **新建项目表单**（`HomePage.tsx:321-401`）：在「检测指令」后加「默认执行权限」（三选 seg/radio，默认「沙箱」）；「开启工具审批」复选框改为「需审批工具（沙箱模式下）」，默认值读取 `settings.approval_default`（同时修复 E-01）；提交 `ProjectCreateInput` 增加 `default_permission_mode`。
- **项目设置弹窗**（`ProjectSettingsModal.tsx`）：在「RoE 与工具审批」tab 顶部加「默认执行权限」；下方审批工具列表的说明改为"仅沙箱模式生效"；RoE 备注下加"仅作为报告与 Agent 提示记录，不构成硬性拦截"（配合 D.3-6）。
- 项目卡片/详情（可选）：显示权限徽标"默认：沙箱"，不抢眼。

#### D.4.3 会话头部提示 + 当前权限徽标

- 位置：`ProjectWorkspace.tsx:640-669` 的 `.ws-header__title` pill 组（状态、模式之后）新增权限徽标；`ChatPanel.tsx` 头部（L969-984）在"实时检测/模拟演示 · 会话进行中"后追加同款小字。
- 三态样式（`pill` + 图标 + 文字 + `title`）：

| 模式 | 徽标文案 | 颜色/图标 | hover/点击说明 |
| --- | --- | --- | --- |
| 仅问答 | `仅问答 · 只读` | 中性蓝灰 / 书本或盾 | 「只读取已有记录，不调用工具、不访问目标」 |
| 沙箱 | `沙箱 · 需审批` | 绿色 / shield | 「在项目范围内执行；run_shell 等工具需逐次审批」 |
| 完全权限 | `完全权限 · 自动执行` | 琥珀 / 警示三角 | 「自动执行已启用工具；仍受项目范围与工具白名单限制」 |

- 点击徽标打开权限说明 popover（或在会话操作菜单加「执行权限…」项）；popover 内显示：当前模式说明、生效审批工具列表（来自会话快照 `roe`）、「切换权限」按钮（仅沙箱↔完全权限）。
- 等待审批时：徽标可切换为「沙箱 · 等待审批（1）」，点击跳转到对应审批卡（解决 E 中审批卡滚出视野的问题）。
- 会话列表（侧栏/切换下拉）：仅在标题后显示极简前缀/icon（如"只读"小标），避免每条都挤三个 pill；`ask` 会话隐藏「停止」按钮。

#### D.4.4 切换限制 / 确认

| 当前 → 目标 | 行为 |
| --- | --- |
| 仅问答 → 沙箱 / 完全权限 | 不允许原地切换；弹窗提供「基于此会话新建检测会话」→ 复制历史/上下文，打开新建会话弹窗并预选目标权限（不继承原会话的运行时状态） |
| 沙箱 → 完全权限 | 二次确认 Modal：标题「切换到完全权限？」；列出将被跳过的确认工具；正文"之后 Agent 会自动执行这些工具，不再逐次询问。检测范围与工具白名单保持不变，范围外请求仍会被拒绝。"；按钮「取消」/「确认切换」；确认后 `PATCH /api/sessions/{id} {permission_mode:"full"}`，toast「已切换为完全权限，下一轮生效」 |
| 完全权限 → 沙箱 | 可直接切换（或轻确认）；toast「已切换为沙箱，后续工具调用需要审批」；若下一轮生效需在徽标 tooltip 说明 |
| 终态会话 | 禁止切换；提示"会话已结束，请新建会话或续跑" |
| 进行中且有待审批 | 不允许 sandbox→full；先处理待审批；full→sandbox 可立即生效 |
| 切换失败 | 回滚 UI 到原模式，显示后端错误（复用 `Feedback error`） |

#### D.4.5 只读问答如何呈现

- 新建会话选择「仅问答」并提交 → 新会话页面：
  - 头部 pill「仅问答 · 只读」+ 一条常驻说明条（非模态）："仅问答：只基于项目、历史会话、报告与资产记录回答；不会调用工具，也不会向目标发起请求。"
  - 不显示「停止 / 重试」（或只保留「新建检测会话」入口）；不显示 SSE 连接状态（显示「只读」或隐藏），不出现工具审批/工具卡。
  - 输入区：placeholder「输入问题，例如：目前有哪些高优先级发现？」；按钮「提问」；Enter 发送、Shift+Enter 换行；运行中显示"正在整理回答…"。
  - 回答内容：支持 Markdown（复用报告页的渲染方式更佳）；下方显示引用来源（会话/资产/报告标题或 ID）；没有依据时明确写"现有记录中没有找到依据"。
  - 空状态：示例问题 3 条（"总结最高优先级的发现""这些发现有哪些证据支持？""下一步建议检测什么？"），点击即提问。
  - 可提供「基于此问答开启检测会话」按钮：跳转新建会话弹窗，继承项目与首条问题作为指令，权限默认沙箱。
  - 后端最小实现：新增只读会话类型或 `createSession(permission_mode:"ask")` 后立即完成（或 `status=completed`），消息通过独立的 `ask` 路径走现有只读问答逻辑；严禁进入 Planner/Executor。
  - 报告页现有「向报告提问」保留，标题可统一为「只读问答」，与仅问答会话共用视觉语言（"只读"徽标）。
- **若 0.6.1 后端无法提供只读会话执行路径**：前端不要放出可点的「仅问答」选项；只先做「沙箱 / 完全权限」，并在设计稿/文档里保留「仅问答」为下一迭代。绝不能出现选了"仅问答"却仍调用工具的情况。

#### D.4.6 审批与提示

- 审批卡标题：「需要审批：run_shell（沙箱模式）」；正文保留工具参数、审批说明；按钮「允许本次执行」/「拒绝」；拒绝后说明"Agent 会继续规划其他步骤或结束本轮"。
- 待审批时输入区提示可加「查看待审批」按钮滚动定位到卡片。

### D.5 后端最小契约变更（供 0.6.1 排期）

| 变更 | 说明 |
| --- | --- |
| `SessionCreateInput.permission_mode?: "ask"\|"sandbox"\|"full"` | 缺省推导：`roe.require_confirmation ? "sandbox" : "full"`（兼容旧调用）；旧会话展示时同样推导 |
| `SessionRecord.permission_mode`、`SessionRecord.roe`（前端类型补齐） | 会话快照；fork/续跑继承；`PATCH /api/sessions/{id}` 接受 `permission_mode`（切换规则见 D.4.4：终态禁止、待审批时禁止放宽、`ask` 不允许原地转执行） |
| 创建会话时按模式覆盖会话 `roe.require_confirmation` | sandbox→true，full→false；工具回调（`sessions.py:876-890`）不变即可生效；`ask` 会话走只读路径，不进入 runner |
| 只读问答会话 | 新建 `ask` 会话不启动 Planner/Executor；提问/回答走现有 `/api/sessions/{id}/ask` 的只读实现（或扩展其支持项目级记录）；返回 `messages`、`status=completed` |
| `Project.default_permission_mode`、`ProjectCreateInput/UpdateInput` 字段 | 新建会话弹窗默认值来源；`ProjectSettingsModal` 可改 |
| `GET /api/storage` 扩展 | 见 A-01（running/pending 双值） |
| `GET /api/tools` 的 `planner_tools` | 建议与前端口径统一（含已启用内置工具）或前端合并计算；不阻塞 |
| RoE notes | 传入 Planner/Executor 提示词（或按 D.3 方案 B 改文案） |

### D.6 验收清单

- [ ] 新建会话弹窗默认选中项目默认权限；切换三选项时提交 payload 含正确 `permission_mode`。
- [ ] 沙箱会话调用 `run_shell`：出现审批卡；拒绝后不执行；允许后执行。完全权限会话调用 `run_shell`：不出现审批卡，直接执行。
- [ ] 完全权限会话访问 scope 外 URL：工具层仍返回 scope 拒绝（可用 `GET` 只读验证或现有测试）。
- [ ] 仅问答会话：不产生工具事件、不出现审批卡、不访问目标；回答带来源；"基于此问答开启检测会话"可用。
- [ ] 会话头部三态徽标与 tooltip 文案正确；等待审批时计数正确。
- [ ] 切换权限的确认/禁用规则符合 D.4.4 表；失败回滚。
- [ ] 修改项目 RoE 不影响旧会话快照，但旧会话头部仍显示其真实生效审批配置。
- [ ] `roe.notes` 若未接入 Planner，UI 明确写"仅记录"；若接入，提示词测试断言包含 notes。

---

## E. 其他 UI/UX 问题清单

> 说明：C 节已单列的纯英文标签问题此处不重复；本期审计**未发现崩溃、数据破坏或越权类 P0**，唯一 P0 是 E-01 的审批默认失效。每条给出「级别 / 位置 / 问题 / 建议修复 / 验证方法」。

### E.1 跨页面：审批默认失效（P0）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-01 | **P0** | `SettingsPage.tsx:1091-1106`、`HomePage.tsx:125,187-198`、`api.py:1727-1746` | 设置「新项目默认开启工具审批」永不生效：HomePage 新建项目始终显式发送 `roe.require_confirmation: requireConfirm`（默认 `false`）；后端只在请求**未包含**该键时才套用 `approval_default`。用户开启全局默认后从 Web 建项目，审批仍默认关闭（沙箱/审批门被静默跳过）。 | ① HomePage 复选框初始值读取 `settings.approval_default`（`useApp` 已有 settings）；② 请求仅在用户显式改动时带 `require_confirmation`，或直接发送 `require_confirmation: checked` 但初始值来自设置；③ 若 0.6.1 引入权限模式，改为「默认执行权限」默认「沙箱」。 | 设置页开启「新项目默认开启工具审批」→ 刷新 → 主页新建项目（不改审批框）→ 创建后 `GET /api/projects/{id}` 的 `roe.require_confirmation` 应为 `true`；关闭后再建应为 `false`。 |

### E.2 AppShell（`web/src/shell/AppShell.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-02 | P1 | `AppShell.tsx:232-235`；`styles.css:4825-4840` | ≤1080px 移动端抽屉关闭时仅 `transform: translateX(-104%)`，侧栏内所有链接/按钮仍在 Tab 顺序与无障碍树中；键盘用户会连续聚焦到屏幕外的导航，焦点"消失"。 | 抽屉关闭时给 `<aside>` 加 `inert` / `aria-hidden="true"`（并配合 CSS `visibility:hidden` 延迟过渡）；打开时把焦点移到侧栏首项并做焦点陷阱，Esc/遮罩关闭后焦点回到菜单按钮。 | 1000px 宽度下关闭抽屉，用 Tab 遍历：焦点不进入侧栏；打开后 Tab 只在侧栏内循环；Esc 后焦点回到菜单按钮。 |
| E-03 | P2 | `AppShell.tsx:57-59,274-285` | 没有活动会话时「报告」导航指向 `/history?tab=sessions`，且 `NavLink` 匹配 `/history`，导致历史页上「报告」与「历史记录」同时高亮，菜单名与落点不符。 | 无活动会话时把「报告」渲染为禁用项（`aria-disabled` + tooltip「先打开一个会话」）；或保留跳历史但自定义 active 判定（仅在 `/report` 路径高亮）。 | 清空 localStorage 后进 `/history`：只有「历史记录」高亮；点「报告」有明确提示或落到报告页。 |
| E-04 | P2 | `AppShell.tsx:56,257-265` | 没有当前项目时 `projectLink="/"` 且 `end={false}`，`NavLink` 对任意路径都 `isActive`，导致每个页面「项目」和「主页」同时高亮。 | `projectLink === "/"` 时让 className 强制不带 `is-active`（或 `end`），并把「项目」做成禁用/提示"先在主页选择或创建项目"。 | 清空 localStorage 后访问 `/settings`：导航无「项目」高亮。 |
| E-05 | P2 | `AppShell.tsx:71-73,354-366` | 「历史记录」分组按钮同时承担导航与折叠：折叠后点它跳到 `/history`（丢掉当前 `?tab=records`）；在 `/history` 点它又只是折叠，不回到会话历史。 | 拆成：标题行=`NavLink` 到 `/history`，右侧独立 chevron 按钮只做展开/收起；或折叠时点击始终导航到 `/history` 并保留最近 tab。 | 在 `/history?tab=records`：折叠再展开，仍停在 records（或至少导航行为可预测）。 |
| E-06 | P2 | `AppShell.tsx:188-189`；`state.tsx:98-117,119-121` | `apiOnline` 只在初始化/保存设置时更新；后端中途掉线后侧栏仍显示「服务在线」，直到手动刷新。 | 在 `api.ts` 请求层对 `ApiError.status===0` 触发全局离线事件，或每 30s 轮询 `GET /api/settings`（轻量健康检查）；恢复后自动清除离线 banner。 | 打开页面后停止后端进程：30s 内出现「服务离线」banner 与红点；重启后自动恢复。 |
| E-07 | P2 | `AppShell.tsx:301-340` | 侧栏会话列表全量渲染、无"当前会话滚入视野"；会话多时当前会话可能在滚动区外，查找困难。 | 进入会话时 `scrollIntoView({block:"nearest"})`；超过 N 条显示"最近 N 条/查看全部"或虚拟化；列表项 `content-visibility:auto`。 | 造 100+ 会话，切到最旧会话：侧栏自动滚动到高亮项；首屏渲染不卡顿。 |
| E-08 | P2 | `AppShell.tsx:246` | 侧栏硬编码 `Agent Console · 0.6.0`，0.6.1 会过期。 | 从 `settings.api_version` 读取（或构建时注入 `__APP_VERSION__`），一处维护。 | 页面显示与 `/api/settings` 的 `api_version` 一致。 |

### E.3 ProjectWorkspace（`web/src/pages/ProjectWorkspace.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-09 | P1 | `api.ts:131-174`；`ProjectWorkspace.tsx:902-906`；`sessions.py:390` | 会话创建时 RoE 被快照，但前端 `SessionRecord` 未声明 `roe`，工作区「项目概览」展示的是**项目当前 RoE** 而非本会话生效值。项目改 RoE 后旧会话实际仍按旧配置执行，界面却显示新配置。 | `SessionRecord` 增加 `roe?: RoePolicy`；会话头部或「项目概览」改显示「本会话审批（创建时快照）」并在与项目当前配置不一致时提示"项目设置已变更，仅影响新会话"。 | 建会话（审批关）→ 项目设置打开审批 → 旧会话头部仍显示"本会话：未开启审批"，并出现差异提示。 |
| E-10 | P2 | `ProjectWorkspace.tsx:723-726` | 会话切换下拉的 `<option>` 直接显示英文 `item.status`（running/completed/failed），侧栏与状态 pill 却是中文。 | 使用 `sessionStatusLabel(item.status)`。 | 下拉中显示「运行中 / 已完成」等中文。 |
| E-11 | P2 | `ProjectWorkspace.tsx:752-767` | 「停止」一键立即终止运行中的会话，无二次确认；与「重试」「报告」并排且用警示色，容易误触。Stop 后正在等待的审批也会被拒绝。 | 弹轻量确认 Modal："停止后本轮运行结束，等待中的工具审批将自动拒绝"；或 3 秒内可撤销型 toast（需后端支持则用确认框）。 | 点击停止出现确认；取消后会话继续运行。 |
| E-12 | P2 | `ProjectWorkspace.tsx:333-376,147-210,380-386` | ① `useEffect` 依赖 `sessionStatus`，状态变化（running→stopping）会关闭并重建 EventSource，可能漏事件；② 每个 SSE 事件（350ms 节流）触发 `reloadData`，每次都拉 `getSession + getApprovals + getProjectGraph + getProject + listProjectSessions`，再叠加 5s 轮询；长会话/大图时请求量与后端开销偏高，`reloadData` 内 graph 请求还没有 requestId 保护（`loadGraphFor` 有）。 | EventSource 只在 `session.id` 变化时重建；事件到达只刷新 session+approvals（必要时延迟刷 graph）；graph 仅在 `run_end`、资产/工具相关事件或 3-5s 节流后刷新；SSE `live` 时暂停 5s 轮询（仅保留低频兜底）；`reloadData` 的 graph 也走 requestId 或复用 `loadGraphFor`。 | DevTools Network：运行中稳定时每 5s 请求数显著下降（目标 ≤2 个/5s）；`stopping` 时 EventSource 不重建；控制台无旧数据覆盖。 |
| E-13 | P2 | `ProjectWorkspace.tsx:797-801` | `actionError`（停止/重试失败）固定在顶部、无关闭按钮、不会自动消失，也不随滚动保持可见。 | 改为页面内 toast + 可关闭，或在对应按钮附近显示错误条；新操作开始时清除。 | 断网点击停止：顶部/按钮旁出现可关闭错误；网络恢复后自动消失或手动关闭。 |
| E-14 | P2 | `ProjectWorkspace.tsx:631-638` | 面包屑当前会话只显示 `会话 <短ID>`，不显示会话标题；多会话时难以确认在哪。 | 显示 `sessionTitle(session)`（CSS 截断）+ ID 放 tooltip。 | 面包屑显示自定义标题；超长时不撑破布局。 |
| E-15 | P2 | `ProjectWorkspace.tsx:405-415,511-520` | 新建/续跑成功后只更新本地 sessions 并导航，路由 effect 会再次全量加载（loading 闪烁）；非阻塞但产生一次多余的全量请求。 | 可接受；或在 handleSessionCreated 后把 created 作为预填数据传给子页面避免闪烁（优化项）。 | 新建会话：从点击到内容出现无明显白屏闪烁。 |

### E.4 ChatPanel（`web/src/components/ChatPanel.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-16 | P1 | `ChatPanel.tsx:1046-1052` | 整个 `chat-scroll` 设了 `aria-live="polite"`：每次 SSE/消息/打字状态变化，屏幕阅读器都会重新播报整个滚动区内容（长会话尤其灾难）。 | 去掉滚动容器的 `aria-live`；改为独立视觉隐藏的 `role="status" aria-live="polite"` 区域，只播报"新消息：<前 100 字>"或"等待审批：<工具>"；消息列表可用 `role="log" aria-live="off"`。 | NVDA/VoiceOver 打开会话：新消息仅播报一次摘要，不重读历史。 |
| E-17 | P2 | `ChatPanel.tsx:368-522,391-420,1078-1105` | `buildTimeline` 对每个 `tool_call` 线性扫描 `tool_result`（O(n²)），且每次 render 全量重建；时间线全量渲染无分页/虚拟化。长会话（数千事件）会明显卡顿。 | 用 `Map<toolName, index[]>` 队列做 O(n) 配对；把 timeline 构建放 `useMemo`（已 memo，但配对算法优化）；超过 N 条（如 200）时折叠最早事件「加载更早」，或用 `content-visibility:auto`。 | 导入 2000 事件会话：首屏可交互时间与滚动帧率达标；配对状态正确。 |
| E-18 | P2 | `ChatPanel.tsx:333-366,940-946` | `describeRunEnd` 直接输出英文 `stop_reason`；`activityText` 对未映射事件回退原始事件名。 | 增加 `stopReasonLabel` 与完整 `EVENT_LABELS`（见 C.3）；未知值保留原文但加"（原始值）"样式。 | 三种结束原因（max_steps/token/人工停止）均显示中文。 |
| E-19 | P2 | `ChatPanel.tsx:1142-1147,1135-1141` | 有待审批时提示条写"请先在上方卡片选择"，但审批卡位于时间线中可能已滚出视野，且输入框仍可发送消息，提示与行为不一致。 | 提示条加「定位到审批卡」按钮（滚动 + 聚焦卡片）；或在待审批时禁用发送并明确说明；至少文案改为"请先处理待审批（可点击定位）"。 | 审批卡在顶部、滚动到底部：提示条可一键滚动并聚焦审批卡。 |
| E-20 | P2 | `ChatPanel.tsx:118-123` | 工具状态 `pending` 显示「未完成」，含义模糊（是未返回、被取消、还是失败？）。 | 改为「未返回结果」；终态未配对的 tool_call 可显示「无结果」。 | 构造无 tool_result 的终态会话，卡片标签语义清晰。 |
| E-21 | P2 | `ChatPanel.tsx:552-556` | `<time>` 没有 `dateTime` 属性，仅显示 HH:mm；跨天会话无法判断日期。 | `<time dateTime={message.ts}>`；跨天时显示日期。 | DOM 检查 `dateTime` 存在。 |

### E.5 NewSessionModal（`web/src/components/NewSessionModal.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-22 | P1 | `NewSessionModal.tsx:58`；`SettingsPage.tsx:1042-1075`；`api.py:614-620,1224-1276` | 设置页「默认会话模式（mock/live）」对新建会话无效：弹窗只按 `project.target_url` 是否为空决定 mock/live；后端也只是返回该值。用户把默认设为 live，无目标项目新建仍是 mock。 | 二选一：① 让弹窗在无目标项目时读取 `settings.default_mode`（有目标固定实时）；② 若产品坚持"无目标只能模拟"，删除该设置项或把文案改为只读的"当前默认环境（由环境变量决定）"。 | 设置默认 live → 无目标项目新建会话 → 模式为 live（或 UI 不再提供该设置）。 |
| E-23 | P2 | `NewSessionModal.tsx:176-190` | 团队协作说明堆叠英文角色名与技术词（"确定性简报"）；且没有任何"仅问答/权限"选择（见 D）。 | 按 C.2 中文化并精简：一句话说明"首次规划前并行咨询侦察员、渗透测试员、复核员"；权限选择按 D.4.1 加入。 | 文案评审 + 新建弹窗键盘可完整操作。 |
| E-24 | P2 | `web/src/components/ui.tsx:522-544`；`NewSessionModal.tsx:127-159` 等 | `Field` 的 hint 没有 id，也不通过 `aria-describedby` 关联输入；错误提示也没有 `aria-invalid` / 关联，屏幕阅读器聚焦输入时读不到说明。 | `Field` 内部 `useId()` 生成 hint id 并克隆/渲染 `aria-describedby`（或让 children 接受 props）；校验失败时加 `aria-invalid` 与 `aria-errormessage`。 | axe/Lighthouse 无相关告警；SR 聚焦"首条检测指令"能读到必填与说明。 |

### E.6 SessionActionsMenu（`web/src/components/SessionActionsMenu.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-25 | P2 | `SessionActionsMenu.tsx:47,110-124` | 菜单高度按固定 `330px` 估算定位；当字号缩放 1.25× 或菜单项换行时真实高度更大，菜单可能超出视口底部/顶部被裁切。 | 打开后先渲染再测量 `menuRef` 实际高度（`useLayoutEffect` 两段式），据实计算 top；或使用 CSS `max-height: calc(100vh - 16px); overflow:auto` + `position-try` 兜底。 | 设置字号 1.25×，在页面底部打开会话菜单：菜单完整可见且可滚动。 |
| E-26 | P2 | `SessionActionsMenu.tsx:175-193` | 菜单仅处理 ↑/↓，缺少 Home/End 与首字母跳转；`role="menu"` 模式不完整。 | 增加 Home/End；可选 typeahead；保持焦点循环与 Esc 返回触发器。 | 键盘测试：Home 到首项、End 到末项、Esc 回触发器。 |
| E-27 | P2 | `SessionActionsMenu.tsx:126-129,236-242,267-274`；`Modal.tsx:30-44` | 从菜单项打开「重命名/分叉」时菜单先卸载，模态记录 `previousActive` 可能是已被移除的菜单按钮，关闭后焦点可能落到 `body`。 | 打开模态前先 `triggerRef.current?.focus()`（或让 Modal 接受 `returnFocusRef`）。 | 键盘打开重命名→Esc：焦点回到会话菜单触发按钮（或可预测位置）。 |
| E-28 | P2 | `SessionActionsMenu.tsx:220-234` | `navigator.share` 失败后异步调用 `window.open`，可能被浏览器弹窗拦截；且 `navigator.share` 在桌面端行为不一致。 | 先同步 `window.open(url, "_blank")` 再关闭/或仅保留"复制链接 + 新窗口打开"；需分享时先 `window.open` 占位再 `location` 赋值。 | 断开 share 支持（DevTools 删除 navigator.share）点击"在其他应用打开"：新窗口成功打开或给出明确失败提示。 |

### E.7 SettingsPage（`web/src/pages/SettingsPage.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-29 | P1 | `SettingsPage.tsx:298-304,333-405`；无路由拦截 | 设置页修改后直接点击导航/浏览器后退会**静默丢失未保存修改**（主题/字号只是预览还原则已）；用户在大表单里改了很多项容易白改。 | 增加 `beforeunload` 提示；用 React Router `useBlocker`（数据路由/`unstable_usePrompt`）在 `dirty` 时弹确认；或改为即时保存+撤销 toast。 | 改主题后点「主页」：出现"有未保存修改"确认；取消后仍留在设置页且修改保留。 |
| E-30 | P2 | `SettingsPage.tsx:1163-1187` | 删除供应商弹窗在 `deleteBusy` 期间，Esc 与点击遮罩仍会关闭弹窗（`onClose` 未检查 busy），请求失败后错误展示在已关闭的弹窗内，用户看不到。 | `onClose={() => { if (!deleteBusy) setDeletingProvider(null); }}`；与其它弹窗一致加 busy 守卫。 | 慢网下点确认删除后按 Esc：弹窗不关闭；失败错误可见。 |
| E-31 | P2 | `SettingsPage.tsx:999-1018` | 主题选择用 `role="radiogroup"` + `button role="radio"`，但没有方向键切换与 roving tabindex，不符合 ARIA radio 键盘模型。 | 改为原生 `<input type="radio">`（复用下方 `.radio-row` 样式）或补 `onKeyDown` 方向键与 `tabIndex`。 | 键盘聚焦主题组：←/→ 切换主题并更新 `aria-checked`。 |
| E-32 | P2 | `SettingsPage.tsx:572-589,728,857` | 信息架构技术化（字段名/接口路径/原始 source 路径/英文角色名）——详见 C.3；首屏信息密度高。 | 按 C.3 与 A.3/A.4 调整：角色中文化；API 路径删除；诊断信息折叠。 | 首屏只保留用户可理解的配置状态。 |
| E-33 | P2 | `SettingsPage.tsx:334-350,1115-1119` | 保存设置时预算等字段校验失败只在底部 savebar 显示错误文本，不聚焦/高亮出错字段，也不滚动到对应输入框；长页面里用户需要自己寻找。 | 给出错字段加 `aria-invalid` + 行内错误，保存失败后 `scrollIntoView` 并聚焦首个错误字段；savebar 错误可点击定位。 | 把「Planner 最大轮数」清空后保存：页面滚动到该字段并聚焦，字段有红色错误提示。 |

### E.8 ToolsPage（`web/src/pages/ToolsPage.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-34 | P2 | `ToolsPage.tsx:243-264,280-303,453-480,570-596` | 并发操作反馈缺失：`toggleTool`/`enableTool` 用单一 `togglingId/enablingId` 做全局互斥，但只禁用"同 id"的按钮；快速点击另一张卡片会被 `if (togglingId) return` 静默忽略，没有任何反馈。 | 全局忙时禁用所有相关按钮（`disabled={Boolean(togglingId) || ...}`），或改为按 id 的独立 busy 状态与队列；被忽略的点击至少给 toast。 | 连续点击两个内置工具的启用/停用：第二个点击要么排队执行，要么按钮明确禁用，不出现"点了没反应"。 |
| E-35 | P2 | `ToolsPage.tsx:43-152,161,389-397` | 接入任务仅保存在组件 state：刷新页面即丢失进度视图（后端 job 仍在）；`STAGES.indexOf(job.stage)` 在未知阶段返回 -1 时，步骤条无任何高亮/失败态。 | 把 `job_id` 写入 URL/localStorage，刷新后用 `GET /api/tools/onboarding/{id}` 恢复轮询；`current` 计算对未知 stage 兜底（全部待定 + 显示原始阶段中文映射）；组件卸载/切 tab 保持进度。 | 开始接入后刷新页面：进度自动恢复；模拟未知 stage 时步骤条有合理状态。 |
| E-36 | P2 | `ToolsPage.tsx:621-642`；`tool_onboarding.py: planner_capabilities` | 「Planner 可见工具」只返回已启用外部插件，不含已启用内置工具；当前页面显示 1 个（ffuf），而实际内置 4 个也可被调用，数量与标题误导。 | 按 B.4 改为「Agent 可用工具」并合并内置+插件；或改标题为「已启用的外部插件」。 | 打开工具页：可用工具区显示 4 内置 + 1 插件（或标题明确为外部插件）。 |
| E-37 | P2 | `ToolsPage.tsx:355-356` | 错误/成功反馈统一放在页面顶部，页面较长（内置+外部+Planner 区）时操作点远离反馈；成功提示不会自动消失。 | 卡片内反馈或 toast（复用 `session-toast` 样式），3-5 秒自动消失，错误可手动关闭。 | 在页面底部启用外部工具：操作点附近可见结果/错误。 |
| E-38 | P2 | `ToolsPage.tsx:428-487` | 内置工具卡片以原始工具名与技术字段为主（见 C）；停用按钮无二次确认；卡片不说明这些工具是否受 RoE 审批保护（实际由各项目 `roe.confirm_tools` 决定，用户在工具页无从得知）。 | 中文化；停用前轻确认并保留影响提示；卡片加一行说明「是否需审批取决于项目 RoE（沙箱模式下由项目设置决定），默认 run_shell」。 | 卡片中文可读；停用有确认；用户能在工具页理解审批关系。 |

### E.9 AssetsPage（`web/src/pages/AssetsPage.tsx`）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-39 | P2 | `AssetsPage.tsx:140-144` | 点「刷新资产」把整个页面换成 `LoadingBlock`，详情与关系图全部卸载重建，滚动位置与选中节点丢失。 | 只在首次加载显示整页 loading；刷新时保留旧内容 + 顶部/按钮内 busy（`aria-busy`）；选择保持由 `loadAssets` 已处理，但 `graphNodeId` 会被 effect 重置（L65），刷新时保留。 | 选中某资产并滚动到关系图→刷新：页面不闪白、选中与滚动位置保留。 |
| E-40 | P2 | `AssetsPage.tsx:150-195,228-317,355-367` | 无分页/虚拟化：资产列表与详情里的发现、端点、证据 ID 全部一次性渲染；资产多或端点数百时 DOM 很大、移动端卡顿。 | 资产列表超过阈值（如 100）分页/虚拟化；详情中 endpoints/findings 默认显示前 20 条 +「展开全部」；关系明细已折叠（OK）。 | 造 300 个资产、单资产 500 端点：首屏渲染时间与内存可接受。 |
| E-41 | P2 | `AssetsPage.tsx:85-101` | 搜索只覆盖 name/host/services/technologies/tags/findings，不包含 `endpoints`、`scope`、`source`；placeholder 也未说明。 | 把 endpoints、scope 纳入搜索；placeholder 改为"搜索名称、主机、服务、端点、标签或发现"。 | 搜索某端点路径（如 `/api/login`）能命中对应资产。 |
| E-42 | P2 | `AssetsPage.tsx:54-83,335-368` | 切换资产时 `setGraph(null)`，图区域先显示空态/加载闪烁；关系名（`relation`）直接英文展示（见 C.3）。 | 切换时保留旧图并叠加 loading 遮罩（并用 requestId 防串台）；关系名加中文映射。 | 快速切换资产：不出现"暂无关系数据"闪屏；最终图正确。 |

### E.10 通用组件（Modal / Field / 文档）

| 编号 | 级别 | 位置 | 问题 | 建议修复 | 验证方法 |
| --- | --- | --- | --- | --- | --- |
| E-43 | P2 | `Modal.tsx:30-86,90-126` | 仅 `aria-modal="true"`，背景未设 `inert/aria-hidden`：部分屏幕阅读器仍能浏览/聚焦背景（焦点陷阱只拦截 Tab 键路径，程序化聚焦/虚拟光标不受控）。 | 打开时对 `#root`（或 portal 外层）加 `inert` 与 `aria-hidden`，关闭时恢复；保留现有焦点循环与恢复逻辑。 | VoiceOver/NVDA 虚拟光标在弹窗打开时无法读到背景内容。 |
| E-44 | P2 | `Modal.tsx:46-51` | Esc 无条件调用 `onClose`，各调用方靠闭包自行判断 busy；容易遗漏（例如 E-30 删除供应商弹窗），在提交中误关闭。 | Modal 增加 `closeDisabled` 或 `dismissible` 属性；统一由各调用方传入 busy 状态；Esc/遮罩/关闭按钮都走同一守卫。 | 任一提交中弹窗按 Esc 不关闭。 |
| E-45 | P2 | `web/USAGE.md:120` 与 `styles.css:5007-5014,5031-5037,5076-5091` | 文档宣称"所有按钮高度 ≥ 44px"，但 `.session-row__menu` 为 38px、`.session-archive-toggle` 与 `.session-menu__item` 为 40px。 | 要么把这三处提升到 44px，要么修正 USAGE 文案为"主要操作按钮 ≥ 44px，紧凑菜单项 ≥ 40px"。 | 样式核对与文档一致。 |
| E-46 | P2 | `web/src/styles.css`、`components/ui.tsx`（新增） | 目前没有可复用的英文小标签样式/组件；若按 C 方案在各处手写 `<span class="term-en">`，字号、颜色、间距会不一致。 | 在 `styles.css` 增加 `.term-en`（muted、0.72em、letter-spacing），在 `ui.tsx` 提供 `TermEn` 组件，并补 `labels.ts` 集中标签映射。 | 角色卡/预算字段/工具页英文小标签视觉一致，不抢中文主标题；搜索 `.term-en` 无散落内联样式。 |

### E.11 界面性能与状态一致性补充（非文件级）

- **图表请求**：`ProjectWorkspace.reloadData` 每次都拉项目级 graph（`L167-179`），而图表数据随项目资产增长；建议与 E-12 合并处理。
- **会话切换**：`sessionOptions` 每次渲染都对整个 sessions 重新 `sortSessions`（`L585-590`），列表大时可记忆化；影响很小，随侧栏优化一起做。
- **只读问答状态**：`ReportPage` 的 `asks` 仅存在组件 state（`ReportPage.tsx:71`），刷新后丢失问答记录；报告页只读问答如需保留应写入会话事件或 localStorage（P2，可延后）。

---

## F. 文档与版本同步（0.6.1 发布前必须）

| 文件:行 | 现状 | 建议 |
| --- | --- | --- |
| `web/src/shell/AppShell.tsx:246` | `Agent Console · 0.6.0` | 0.6.1 / 动态读取 `settings.api_version` |
| `web/index.html:9-11` | description/title 含 0.6.0 | 改 0.6.1（或构建时注入） |
| `web/package.json:3` | `"version": "0.6.0"` | 0.6.1（同步 `web/dist` 重建；当前 `dist/index.html` 仍是 0.6.0 构建） |
| `web/README.md:1,6,53-56,89-99` | 标题 0.6.0；工具页/设置页/路由说明为旧版 | 0.6.1：工具分类 tab、数据目录双状态与子目录说明、权限模式、角色中文名；目录结构补 `labels.ts`（若新增） |
| `web/USAGE.md:1,14-17,39,76-88,98-104,120` | 标题 0.6.0；角色/工具/数据目录/按钮高度描述 | 同步新交互（权限选择、工具 tab、MCP/技能未支持、数据目录警告与子目录结构、角色中文名）；修正"所有按钮 ≥44px"表述（见 E-45） |
| `web/src/api.ts:2-3` | 注释写 0.6.0 API | 升 0.6.1 时更新注释；新增字段（permission_mode、storage running/pending 等）补类型 |
| `docs/0.6.0-api-contract.md` | 现有契约 | 新增 `docs/0.6.1-api-contract.md` 记录本报告 D.5/A-01 的增量；旧契约保留 |

---

## G. 0.6.1 建议清单

### G.1 必须做（按优先级）

1. **P0 修复审批默认失效（E-01）**：新建项目表单的审批默认值取 `settings.approval_default`，不再无条件覆盖；与权限模式联动（沙箱=审批）。
2. **数据目录可信化（A-01~A-04、A-06）**：
   - 后端返回运行值/待生效值，前端双状态显示 + 未重启全局 banner；
   - 保存前二次确认（不迁移、新目录为空、供应商与密钥在数据目录内、旧数据仍在旧路径）；
   - env 锁定徽标化；
   - 主信息中文化，原始字段名折叠。
3. **角色与术语中文化（C）**：
   - 规划器 / 执行器 / 上下文压缩器（英文小标签保留）；
   - 预算字段、工具页、新建会话、团队角色、Recon、Live/Mock、RoE、tokens、工具名/分类/健康/状态/阶段、stop_reason、会话下拉状态全部映射中文；
   - 建 `labels.ts` 集中维护，禁止再散落英文硬编码。
4. **权限模式最小闭环（D，需前后端配套）**：
   - 会话 `permission_mode` + 项目 `default_permission_mode` + 类型/接口；
   - 沙箱/完全权限分别映射 `roe.require_confirmation=true/false`，`ask` 走只读路径且不启动执行器；
   - 新建会话三选一（仅问答不可用时先不放出，绝不误导）；
   - 会话头部权限徽标/tooltip；沙箱→完全权限二次确认（说明 scope 不变）；仅问答只读呈现；
   - 审批卡说明来源（沙箱）与"完全权限不突破 scope/白名单"文案。
5. **RoE 真实性与可见性（E-09 + D.3-6）**：
   - `SessionRecord` 补齐 `roe`，展示本会话生效审批快照及与项目当前配置的差异提示；
   - RoE 备注要么接入 Planner 提示并标注"提示非硬拦截"，要么改名"报告备注（仅记录）"。
6. **默认模式接线或移除（E-22）**：无目标项目的新建会话遵循 `settings.default_mode`，或删除该设置避免无效开关。
7. **工具页 0.6.1 结构（B）**：
   - 四个 tab + URL 深链；插件改名「插件（外部 GitHub 工具）」；
   - MCP/技能只读"尚未支持"面板（无操作控件、无"暂无…"误导空态、无计数）；
   - 「Agent 可用工具」口径修正（内置+插件）并中文化；外部接入状态/阶段/健康/网络/适配器中文化；
   - 操作反馈就近显示 + 并发按钮禁用。
8. **两项关键可访问性修复**：移动端侧栏关闭时 `inert` + 焦点管理（E-02）；聊天时间线移除整块 `aria-live`（E-16）。
9. **离开设置页未保存提示（E-29）**。
10. **版本与文档同步（F）**：0.6.1 版本号、USAGE/README、重建 `web/dist`、新增 0.6.1 API 契约文档。

### G.2 可延后（P2，不阻塞 0.6.1）

- 工具页：并发操作独立排队、接入任务刷新恢复/未知阶段兜底、错误提示自动消失。
- 性能：SSE 重连与刷新请求收敛（E-12）、聊天时间线 O(n²)/虚拟化（E-17）、资产页分页/虚拟化（E-40）、侧栏会话列表滚动定位/虚拟化（E-07）。
- 交互细节：停止会话二次确认（E-11）、审批定位按钮（E-19）、面包屑标题（E-14）、可关闭错误条（E-13）、资产刷新不闪屏（E-39）、关系名中文映射（E-42）、资产搜索补字段（E-41）。
- 键盘/无障碍细节：菜单 Home/End 与高度测量（E-25/E-26）、模态焦点返回（E-27）、`Field` aria-describedby（E-24）、Modal 背景 inert 与统一 closeDisabled（E-43/E-44）、主题 radiogroup 方向键（E-31）、time dateTime（E-21）。
- 导航状态：报告导航/项目导航高亮（E-03/E-04）、历史分组按钮语义（E-05）、服务在线状态自动检测（E-06）。
- 设置页：删除供应商 busy 守卫（E-30）、诊断信息折叠与 API 字段清理的剩余部分（E-32）、数据目录路径校验/预览（A-05）、设置页 savebar 与数据目录关系（A-06）、数据目录大小统计/复制路径。
- 报告页只读问答历史持久化、`navigator.share` 兜底（E-28）。
- `.term-en` 样式与组件化重构（E-46）。

### G.3 明确不建议在 0.6.1 做

- **项目级存储目录**（无后端迁移/索引能力；如需隔离用项目导出/导入，0.6.2+ 评估）。
- **给 MCP 服务器 / 技能做"看起来可配置"的入口**（空表单、禁用开关、示例服务器都不行；只做只读"尚未支持"说明）。
- **在无后端 enforcement 的情况下放出「仅问答」选项**（会变成只读名义、实际仍执行工具的安全误导）。
- **把"完全权限"实现为放宽 scope / 工具白名单**（scope 始终是工具层硬边界；权限模式只控制人工审批）。
- **在 UI 文案中保留"无限制/解锁/绕过"等表述**。

---

## 附录：只读验证记录（不含任何密钥）

| 接口 | 关键结果 |
| --- | --- |
| `GET /api/settings` | `api_version=0.6.0`、`default_mode=live`、`live_configured=true`、`api_key_configured=true`、`mock_available=true`、`approval_default=false`、`budgets.max_total_steps=25`、`providers` 1 个、`roles` 三角色均指向同一 provider；响应中无明文密钥（本报告未摘录密钥或末位提示） |
| `GET /api/storage` | `data_dir=logs`、`source=default`、`restart_required=false`、`config_path=configs/storage.json`、`default_path=resolved_path=<项目根>\logs` |
| `GET /api/tools` | `tools` 4（`run_shell`/`read_file`/`http_request`/`submit_proof`，均 `enabled=true`、`health=ready`）；`external_tools` 1（`ffuf`，`status=ready`、`enabled=true`、`ready_to_enable=true`）；`planner_tools` 1（仅 `ffuf`） |
| `GET /api/projects` | 2 个项目；RoE 一个 `require_confirmation=false`，一个 `true`（`confirm_tools=["run_shell"]`） |
| `GET /` | 200；托管页面标题 `Mini Cochise · Agent Console 0.6.0`（`web/dist` 为 0.6.0 构建） |
| 数据目录只读列举 | `sessions/`、`workspace/{projects,sessions,reports,settings.json,secrets.json}`、`assets.sqlite3`、`ui_settings.json`、`lab.jsonl`、`run-*.jsonl`（未读取密钥内容） |

**后端相关代码取证行号**

- `src/mini_cochise/api.py:614-620`（default_mode 只读返回）、`1213-1300`（创建会话按 `payload.mode`）、`1727-1746`（approval_default 仅在缺省时生效）
- `src/mini_cochise/sessions.py:390`（会话快照含 roe）、`876-890`（审批门逻辑）、`510`（roe 快照）
- `src/mini_cochise/storage_paths.py:112-116`（数据子目录常量）、`119-136`（storage_info）、`139-188`（update 不迁移）
- `src/mini_cochise/reporting.py:369-375`（RoE 仅写入报告）
- `src/mini_cochise/tools/registry.py:352-353,533-558`（scope 校验）、`88,213-226`（run_shell 走容器）
- `src/mini_cochise/tool_onboarding.py`（`planner_capabilities()` 只遍历 `enabled_tools()` 外部插件）

**结论**：0.6.1 的前端优先事项是"审批默认不可静默失效"、"数据目录切换不误导/不丢数据感知"、"权限模式语义与 scope 边界说清楚"、"中文术语与状态统一"；工具页分类与文档/版本同步紧随其后。其余为体验与性能优化，可按迭代排期。
