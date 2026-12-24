# Mini Cochise 课程 Pre / 期末报告交付指南

适用版本：**0.6.3**  
对应课程要求：每组 1–5 人，Pre 10–15 分钟；方向 **b：使用 AI 工具搭建 Agent 系统，需要有可运行的 demo，现场演示**；期末每组交一份报告，Pre 与报告均需标明分工。

配套材料：

- [完整使用说明书](../0.6.3-user-manual.md)
- [API 契约](../0.6.3-api-contract.md)
- [0.6.3 审计与优化总结](../audit-0.6.3.md)
- [发布说明](../release/README.md)
- 本地演示靶标：`demo/acme/` + `scripts/demo-target.ps1`
- 评测报告：`eval/eval_report.md`、`eval/failure_analysis.md`

---

## 1. 课程要求对照与结论

| 课程要求 | 当前项目 | 判定 |
| --- | --- | --- |
| 方向 b：使用 AI 工具搭建 Agent 系统 | Planner / Executor / Compressor / Verifier 真实闭环；支持内置工具、GitHub 插件、MCP stdio / Streamable HTTP、三专家团队会诊；采用 AI 编码工具辅助开发并在报告披露 | 符合 |
| 有可运行的 demo，现场演示 | React SPA + FastAPI + SSE；真实 Docker attacker 容器、scope 校验、工具审批、资产台账、报告与人工复核；本指南配套本地 Acme 靶标，无需 VMware | 符合（需彩排和启动 Docker） |
| 可围绕专业或生活/兴趣 | 若专业为网络安全/信息安全，直接对应；若专业不同，可用「LLM Agent 工程：规划—执行—验证 + 证据链 + 工具治理」作为主线，Acme 站点仅作本地演示靶标 | 符合/条件符合 |
| 1–5 人、10–15 分钟 | 功能面远超 15 分钟，需按本指南只讲一条主线：项目 → 实时会话 → 工具审批 → 资产证据 → 报告/复核 → 总结；其余功能一页带过 | 需裁剪演示范围 |
| Pre 与报告标明分工 | 本文第 6 节给出 1–5 人分工模板和独立完成声明 | 需填写真实姓名/学号 |
| 期末报告 | 本文第 5 节给出章节提纲、评测数据与局限口径 | 需撰写正文与 PPT |

**结论**：项目在“真实 Agent 系统 + 可运行 demo + 真实工具/模型/状态/证据链”这些实质要求上**符合方向 b**；是否“可直接上台”取决于是否完成彩排、启动 Docker/模型、准备本地靶标与备用录屏。本文与新增的本地静态靶标、启动脚本把演示依赖从 VM 缩短到一条命令。

---

## 2. 演示前准备（T-1 天 / T-60 分钟 / T-5 分钟）

### 2.1 一次性环境准备

1. 启动 Docker Desktop，确认引擎可用：

   ```powershell
   docker info --format "{{.ServerVersion}}"
   docker compose -f lab\attacker.compose.yml up -d --build
   docker exec mini-attacker sh -c "node --version; npm --version; python3 --version"
   ```

2. 启动本地 Acme 靶标（不需要 VMware）：

   ```powershell
   cd <项目目录>
   powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1
   ```

   脚本默认监听 `0.0.0.0:9999`，写入 `logs/demo-target.pid`，日志在 `logs/demo-target.*.log`。可用：

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1 -Status
   powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1 -Stop
   ```

   靶标入口：`/`、`/login.html`、`/about.html`、`/robots.txt`、`/healthz`；`/admin` 返回 403；`POST /login.html` 返回演示提示，不建立真实会话。

3. 启动 0.6.3 服务：

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild -NoBrowser
   ```

   打开 `http://127.0.0.1:9167/`。确认：

   ```powershell
   (Invoke-RestMethod http://127.0.0.1:9167/api/health).status                      # ok
   (Invoke-RestMethod http://127.0.0.1:9167/api/settings).api_version               # 0.6.3
   docker exec mini-attacker curl -sS -o NUL -w "%{http_code}" http://host.docker.internal:9999/  # 200
   ```

4. 设置供应商（若 `.env` 已配置可跳过）：**设置 → 新增供应商** → Base URL、API Key、模型（如 `deepseek-flash`）→ **测试连接** → **角色分配**（规划器/执行器/上下文压缩器）→ **保存设置**。现场演示使用 live 模式，不要用 mock 冒充真实执行。

5. 先完整跑一遍沙箱 live 会话（见第 3 节）作为**备用会话**，保留其报告页面与人工复核结果；这一步同时预热模型、Docker 镜像层与前端缓存。

### 2.2 现场前 60 分钟

- 启动 Docker Desktop 并执行上面的 Docker 检查；确认 `mini-attacker` 在运行、Acme 靶标在 9999 监听、9167 只有一个 0.6.3 后端。
- 提前打开固定标签页：主页、备用会话工作区、备用报告、`/tools?tab=mcp`（可选）。
- 关闭系统通知、休眠与自动更新；浏览器缩放 100%，使用 1920×1080 投影。
- 演练一次备用录屏 / 截图切换路径；确认 `logs/demo-target.pid` 不指向已退出进程。

### 2.3 现场前 5 分钟

- 再测 `/api/health`、`/api/settings` 的 `api_version=0.6.3`、`/api/mcp/templates`、Acme 靶标 `/healthz`。
- 确认当前没有未决审批的会话（审批默认 600 秒超时会自动驳回）。
- 确认浏览器能打开备用会话与报告；不要在台上首次构建镜像或首次安装依赖。

---

## 3. 推荐 13 分钟现场 Demo 剧本（另留 2 分钟问答）

主线：**创建项目 → 新建沙箱会话 → 首次工具审批 → 资产与证据 → 报告与人工复核 → 总结创新点**。  
演示重点是“真实 Agent 执行 + 人在环上 + 证据链闭环”，不是把 9 个页面全部点一遍。

| 时间 | 操作（按真实 UI 路径） | 讲解要点 | 预期/备用 |
| --- | --- | --- | --- |
| 0:00–1:00 | 停在主页 `/` | 一句话定位：“Mini Cochise 是把项目、会话、工具、证据、报告、复核串起来的本机 Agent 工作台”；说明选择方向 b 与分工 | 侧栏：主页 / 项目 / 报告 / 资产台账 / 历史记录 / 设置 |
| 1:00–2:30 | 打开 `/tools`（可选，快速扫过） | 架构：React ↔ FastAPI/SSE；Planner→Executor→Verifier；ToolRegistry=内置工具+插件+MCP；Docker attacker 容器 + scope + 审批；事件 JSONL→资产 SQLite→报告/复核 | 如时间紧，改用 PPT 架构图；不要展开 MCP 连接池细节 |
| 2:30–4:00 | 回到主页，右侧 **新建项目**：名称“课程演示 · Acme”；目标 URL `http://host.docker.internal:9999/`；scope 两行 `host.docker.internal:9999` 与 `http://host.docker.internal:9999/`；检测指令粘贴；勾选“开启工具审批（沙箱模式）”；创建并进入工作区；顶栏 **项目设置** → **RoE 与工具审批** → 在“需要审批的工具”加入 `http_request` → 保存 | 项目聚合目标、scope、RoE、预算、记忆；RoE 只对该项目的沙箱会话生效 | 若时间紧直接进入预置备用项目；表单报错时不要现场排障，切备用 |
| 4:00–5:30 | 点击“新建会话”（或空态“新建会话并开始检测”）；标题“课程演示 · 只读侦察”；检测指令：`对目标做一次轻量只读侦察：确认首页、登录入口和 robots.txt，读取响应头，输出带证据的发现；不要执行破坏性测试。`；执行权限选“沙箱”；推理“自动”；技能勾选「Web 侦察清单」；不选附加工具；关闭团队协作；**创建并开始检测** | 三档权限：仅问答只读；沙箱需审批；完全权限跳过审批但仍受 scope/白名单/容器边界。技能注入规划/执行/问答上下文 | 进入 `/projects/<id>/sessions/<sid>`；顶栏“实时检测”“沙箱·需审批”；对话区“实时连接” |
| 5:30–7:00 | 等待审批卡（`http_request`）→ 在审批卡点“允许”（可填写理由）；观察侦察完成、规划中、工具调用/工具返回、知识库、最终回复 | 审批卡只显示脱敏参数摘要；审批超时 600 秒自动驳回；停止会话会中断等待；人在环上，模型只提议、工具在容器内执行 | 若 15 秒未出审批卡，RoE 的 `http_request` 未生效：切备用会话；90 秒无进展：点“停止”并切备用 + 录屏 |
| 7:00–8:30 | 点会话中间气泡图的“发现/证据”节点 → 查看节点 ID、主机/端口/服务、证据、原始元数据；再打开侧栏 **资产台账** `/assets` → 选 `host.docker.internal:9999` → 看端口/服务/技术栈/发现/端点/证据 ID/关系图 | 发现由确定性抽取写入资产台账，每条发现带 evidence 事件 ID；live 才有资产，mock 不产生；证据链可回溯 | 若气泡图未刷新，刷新页面或直接看 `/assets`；仍异常切备用 |
| 8:30–9:45 | 打开 `/tools?tab=mcp`（若预置了演示 MCP；没有则跳过）或打开预置的团队会话 | MCP：stdio 默认容器化、持久连接与崩溃重连、按工具风险/审批策略、JSON Schema、大输出 artifact、审计 JSONL；HTTP MCP 支持 Streamable HTTP（JSON/SSE、Mcp-Session-Id），由后端直接发起并做应用层 URL scope 预检 | 团队备选：新建会话时开启“启用智能体团队协作 Agent Team”；展示侦察员/渗透测试员/复核员与综合卡；本段是可选项，时间紧直接进入报告 |
| 9:45–10:30 | 点顶栏“报告” → `/sessions/<sid>/report`；看摘要统计、发现列表、Markdown 正文；点“下载 .md” | 报告由事件与资产确定性生成、脱敏、可重复；自定义目标没有固定 proof verifier，`success=false` 不等于运行失败，`stop_reason=agent_finished` 才是完成 | 打不开时直接开预置备用报告标签页；找 `reports/` 下 md |
| 10:30–11:15 | 右侧 **人工复核**：状态选“已确认”；备注“已对照首页、login.html 与 robots.txt 响应复核”；标签 `confirmed, passive-recon`；点“保存复核结果” | 复核结论（状态/备注/标签）独立存入会话元数据，与报告正文分离，可随时更新；体现证据复核闭环 | 保存失败时展示备用报告已 confirmed 的状态；“向报告提问”可选，若 15 秒内无响应就跳过 |
| 11:15–13:00 | 停在报告页/主页 | 总结三点：①证据链闭环（事件→资产→发现→报告→复核→知识仓库）；②工具治理与隔离（scope、沙箱审批、MCP 按工具风险策略、每会话容器 + egress 代理）；③诚实的技术评估与局限（S9 60 次 live 对比与负结果归因；0.6.3 治理层未重跑 formal，演示为本地靶标）。说明分工与 AI 工具使用声明 | 留 2 分钟 Q&A；可提 `/history` 失败记录与回放、`/assets` 关系图作为后续扩展 |

### 3.1 10 分钟压缩版

- 0:00–0:30 开场与定位；0:30–1:30 架构一页；
- 1:30–4:00 创建项目 + 新建沙箱会话 + 审批（直接使用预置项目）；
- 4:00–5:30 资产气泡/资产台账；
- 5:30–6:30 报告 + 人工复核；
- 6:30–8:30 创新点、评测负结果、局限；
- 8:30–10:00 Q&A。
- MCP、团队协作、历史记录、数据迁移作为“已实现但本次不展开”的一页清单。

---

## 4. 演示可靠性：降级方案与备份

| 级别 | 触发条件 | 做法 |
| --- | --- | --- |
| L0 全实时 | Docker、模型网络、API Key、Acme 靶标全部正常 | 按第 3 节现场新建并执行 live 会话 |
| L1 实时降级 | 模型慢/限流/波动、审批未出现 | 停止当前会话；切换到彩排时预跑的 live 备用会话与报告；现场仍可操作报告复核，说明证据来自本轮预跑 |
| L2 局部 mock | Docker 起不来但后端可启动 | 直接 `uv run python -m mini_cochise.cli serve --host 127.0.0.1 --port 9167`；展示 UI、新建无目标项目的 mock 会话、工具页/设置页；明确标注 mock 仅 UI 冒烟，不冒称 live |
| L3 离线录屏 | 现场机器/网络/投影故障 | 播放新录制的 3–5 分钟完整录屏 + PDF/截图报告 + 评测表 + 架构图 |
| L4 纯材料 | 只能使用静态材料 | 报告/截图/指标表/代码仓库与测试记录，按第 3 节口播脚本讲解 |

**必须准备的备份包**（U 盘 + 云盘各一份）：

- 0.6.3 发布 zip 与 SHA256、当前 commit（如已提交）；
- 3–5 分钟新录屏（1920×1080，含审批、报告、复核）；
- 6–8 张 0.6.3 新截图：主页、新建项目、新建会话、会话工作区+审批卡、资产气泡图、资产台账、MCP 工具策略（若有）、报告+人工复核；
- 备用会话报告 Markdown、`eval/eval_report.md`、`eval/results.csv`、架构图；
- 若使用旧版截图/GIF（`web/screenshots/`），只在讲解版本演进时标注“旧版 UI”，不要当作 0.6.3 当前界面。

**离线能力说明**：live 需要本机 Docker 镜像、模型服务网络与可达靶标（Acme 走 `host.docker.internal:9999`）；离线时可用 mock（不产生真实资产）、已完成 live 会话/报告/复核（本地读取）或事件回放（`/api/replay/{run_id}`），不要把这些说成现场 live。

---

## 5. 期末报告提纲与素材映射

建议 8–15 页（不含附录），结构：

1. **摘要与关键词**：3–5 句；点明方向 b；列出三个数字：当前测试 `pytest -q` 结果（以运行当天为准，当前 372 passed / 2 skipped）、S9 评测 60 次 live、真实 live 参考运行指标。
2. **背景与目标**：LLM Agent 的规划—执行—验证；可观测/可治理/证据链缺口；为什么做本机红队工作台（专业相关或兴趣相关）。
3. **系统设计**：架构图（浏览器 → FastAPI/SSE → Planner/Executor/Compressor/Verifier → ToolRegistry → Docker 运行面 → 项目/会话/资产/报告存储）；权限三档、scope、RoE、每会话隔离、MCP 执行层、项目级存储。
4. **关键实现**：
   - Planner/Executor/Compressor/KB/Verifier 闭环与 JSONL 事件；
   - ToolRegistry（内置工具 + GitHub 插件 + MCP）与 scope 校验；
   - 每会话容器 + internal 网络 + scope egress 代理 + 审批；
   - MCP stdio 容器化 / 持久连接 / 崩溃重连 / JSON Schema / artifact / 审计 / Streamable HTTP；
   - 资产抽取与 SQLite 台账、关系图、确定性报告、人工复核；
   - React 前端路由按需加载、SSE 实时时间线、工具/审批/MCP 页面；
   - 数据目录与迁移/删除语义。
5. **测试与评估**：
   - 自动化测试：当前 `pytest -q` 结果与关键回归（可用 `tests/` 下 40 个测试文件、具体测试数量以实际运行输出为准）；前端 `npm run build`。
   - S9 正式评测（对应 0.4 核心，**不是 0.6.3 全量评测**）：60 次 live，同模型 deepseek-flash；B0 1/12（8.3%）、B1 11/24（45.8%）、B2 8/24（33.3%）；B2 平均 51,854 tokens/94.6s，总成本约 B1 的 7.5×；负结果归因（压缩阈值 100 触发 103 次压缩、占 B2 tokens 25.1%；预算/规划轮耗尽；planning_loop）。
   - 0.6.3 单次 live 参考：当前彩排会话的步数/工具数/tokens/耗时（写入报告时如实记录日期、版本和项目）。
   - 版本边界：S9 对应旧版核心；0.5–0.6.x 主要增加项目工作台/前端/治理/MCP/隔离，未重跑 formal 评测。不要将 S9 指标写成 0.6.3 新测结果。
   - 负结果不是污点：说明为什么 B2 没超过 B1，以及下一步如何做消融/优化。
6. **现场演示**：第 3 节剧本摘要、截图、录屏路径、降级方案；说明靶标为本地 Acme 静态站点。
7. **分工与贡献**：第 6 节贡献矩阵 + AI 工具使用声明。
8. **局限与改进**：本地单用户、无登录鉴权；HTTP MCP 宿主直连/app 层 URL 预检边界；隔离运行时原始 socket 工具限制；自定义目标 `success=false` 语义；评测版本边界；团队会诊 token 成本；后续工作（小规模 0.6.3 复测、MCP 独立容器/密钥隔离、SSE 背压与限流、更多真实任务验证）。
9. **参考文献与材料索引**：Mini Cochise 仓库/README/手册/API 契约/评测报告；MCP 规范；模型与工具使用说明。
10. **附录**：运行命令、数据目录结构、任务与测试清单、截图、分工表、AI 使用声明。

**可复用素材**：`README.md`、本指南、`docs/0.6.3-user-manual.md`（第 1.2 架构图、第 11 节权限/隔离、第 15.3 边界）、`docs/0.6.3-api-contract.md`、`eval/eval_report.md`、`eval/failure_analysis.md`、`eval/results.csv`、`docs/research-0.5.0-benchmark.md`、`/.github` 与 release zip。

---

## 6. 分工与 AI 使用声明模板

### 6.1 贡献矩阵

| 姓名（学号） | 角色 | 负责模块/文件/页面 | 交付物 | 工作量% | Pre 讲解分钟段 | 报告章节 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |  |  |

### 6.2 1–5 人分配建议

- **1 人（独立完成）**：Pre 首页与结尾页写“本项目由本人独立完成（1 人）：选题与设计、后端与前端实现、测试与评测、演示与报告均由本人承担”。报告封面后单独设“分工与贡献”页，写明真实姓名/学号与 GitHub ID。
- **2 人**：A 后端/Agent 核心（planner/executor/verifier/tools/MCP/测试/评测）；B 前端/交付（React 页面、报告复核、演示脚本/PPT/录屏、现场点击）。
- **3 人**：A 核心与评测；B 前端与体验；C 演示/报告/答辩/素材与备份。
- **4 人**：+ D 环境与治理（Docker、Acme 靶标、scope/RoE/隔离审计、测试记录）。
- **5 人**：+ E 现场导播/计时/录屏/备份切换 + Q&A 记录。
- Pre 时间切分建议：按角色 2–4 分钟/人，但保留完整主线连贯；Pre 首页与结束页各标一次分工；报告中单独一页贡献矩阵，两处口径保持一致。

### 6.3 独立完成声明（1 人组）

> 本项目由本人独立完成（1 人）。选题与需求分析、系统设计、后端与前端实现、测试与评测、现场演示与报告撰写均由本人承担。Git 仓库提交记录、运行日志与演示材料可佐证。

### 6.4 AI 工具使用声明（按课程要求如实披露）

> 本项目在开发阶段使用 AI 编码工具辅助编写与重构代码；系统运行时调用大模型（如 DeepSeek-Flash）作为规划器、执行器与上下文压缩器，并支持 MCP 工具。所有设计取舍、代码审核、测试验证、演示与报告由本人/本组负责；AI 生成内容均已通过本地测试（当前 `pytest -q` 372 passed / 2 skipped，`npm run build` 通过）与人工核对。

> 注：如果课程对“方向 b”中“使用 AI 工具搭建”的定义特指低代码 Agent 平台（Coze/Dify 等），请在 Pre 开场明确本项目选择的是**代码级 AI 辅助 + LLM Agent 运行时**，并展示可运行 demo、真实工具调用与评测结果；如老师另有规定，以老师口径为准。

---

## 7. 常见 Q&A 准备

1. **为什么算 Agent，不是普通脚本？** Planner 根据目标与上下文决定下一步，Executor 选择工具、读取结果并继续，KB 累积事实，Verifier 检查证据；LLM 只提议，工具执行、范围校验、审批、容器隔离与日志都由系统完成。
2. **怎么保证模型不“编”？** 发现来自确定性抽取（HTTP/工具输出/scope）并绑定 evidence 事件 ID；报告可追溯到事件，关键结论需要人工复核；人工复核与报告正文分离存储。
3. **为什么 S9 的 B2 不如 B1？** 这是正式 60 次 live 评测：压缩阈值 100 触发 103 次压缩、占 B2 tokens 25.1%，叠加预算/规划轮耗尽；报告保留负结果并给出改进方向，不粉饰。
4. **自定义目标为什么 `success=false`？** 没有固定 proof verifier，`stop_reason=agent_finished` 表示 Agent 完成；成功标记依赖任务验证器，演示时看停止原因和报告复核。
5. **隔离怎么实现？** 每会话 workspace + internal Docker 网络 + egress 代理（按 scope 的 host:port allowlist，越界 403）+ 加固 attacker（只读根、cap-drop、no-new-privileges、资源限制）；原始 socket 工具在隔离模式下受限，这是已知边界。
6. **MCP 有什么亮点？** 0.6.3 把 MCP 做成可治理执行层：stdio 默认会话容器内运行、连接持久/崩溃重连、按工具风险/审批、JSON Schema、大输出 artifact、审计；HTTP 支持 Streamable HTTP，但由后端直接发起、仅应用层 URL scope 预检（不经过容器 egress 代理）。
7. **为什么需要 Docker？** 工具在隔离网络和容器中执行；无 Docker 时可启动后端做 mock/旧会话只读、事件回放，live 执行需要容器。
8. **怎么证明不是 mock？** 看会话事件里的 `llm_call`（真实 token usage）、`tool_call`/`tool_result`、`kb_update`、`recon_result`，以及报告摘要和运行时间；mock 使用内置演示序列且不产生真实资产。
9. **10–15 分钟讲不完怎么办？** 本指南只讲一条主线（项目→会话→审批→资产→报告→复核→总结），其余功能用一页“已实现清单”带过；细节放报告与代码仓库。
10. **能不能公网部署/多人用？** 当前是本地单用户工具，默认仅监听回环地址、无登录鉴权；不要直接暴露公网。课程演示在本机运行。

---

## 8. 提交前检查清单

- [ ] 已按第 2 节启动 Docker、Acme 靶标、0.6.3 服务，并通过三条健康检查。
- [ ] 已彩排 2 次（至少 1 次断网/模型慢的降级演练），记录 live 时长/步数/tokens。
- [ ] 已录制 3–5 分钟新录屏、截 6–8 张 0.6.3 新图，并拷入备份包。
- [ ] Pre PPT 与报告首页/结尾均标明分工；1 人组使用独立完成声明；AI 使用声明如实填写。
- [ ] 报告中的 S9 指标注明对应 0.4 核心，没有冒充 0.6.3 复测结果。
- [ ] 所有 demo 目标为本地 Acme 靶标，不使用外部未授权站点。
- [ ] `pytest -q` 与 `npm run build` 当天结果已记录并写入报告/附录。
- [ ] 演示现场固定标签页、关闭通知/休眠，备用会话与报告已验证可打开。
