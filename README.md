# Mini Cochise 0.6.4

> **本地运行、可观察、可约束、可复核的红队 Agent 工作台。**
>
> 把项目范围、实时规划、真实工具执行、证据链、资产知识与人工复核放进同一条闭环，让 Agent 的每一步既能做出来，也能讲清楚、查得到。

`当前版本 0.6.4` · `Python ≥ 3.11` · `Windows 优先` · `Docker live / 离线 host` · `React + FastAPI`

**Mini Cochise** 不是只会聊天的安全问答壳。它面向授权实验床、CTF、自有靶场和 Agent 系统工程研究：给定目标、scope 与检测指令，Planner 拆解下一步，Executor 调用真实工具，确定性程序抽取资产与证据，报告把成功操作归纳为攻击链与人工复现步骤。人在沙箱模式可以逐次审批；在完全权限模式可以观察自动执行，同时保留范围、白名单、审计与容器边界。

> **使用范围**：仅用于明确授权的本地实验、教学和自有靶场。默认服务监听回环地址 `127.0.0.1:9167`，定位为单用户本机工作台；它不是多租户公网 SaaS，也不是面向任意目标的自动攻击服务。

---

## 目录

- [为什么是 Mini Cochise](#为什么是-mini-cochise)
- [当前能做什么](#当前能做什么)
- [快速开始](#快速开始)
- [第一次使用：从模型配置到报告](#第一次使用从模型配置到报告)
- [架构：一次任务如何留下证据](#架构一次任务如何留下证据)
- [工具与扩展治理](#工具与扩展治理)
- [两种执行形态与绿色离线版](#两种执行形态与绿色离线版)
- [主演示：从网页到内网目标控制](#主演示从网页到内网目标控制)
- [验证结果与已知边界](#验证结果与已知边界)
- [文档地图](#文档地图)
- [项目结构](#项目结构)
- [开发、测试与发布](#开发测试与发布)
- [数据、隐私与许可](#数据隐私与许可)

---

## 为什么是 Mini Cochise

| 设计诉求 | 在项目里的落点 |
| --- | --- |
| **真实执行，而非模拟对话** | Planner → Executor → `run_shell` / `read_file` / `http_request` / `submit_proof`；外部插件、MCP 与受控网络能力可按会话配置进入工具集。 |
| **过程可观察** | SSE 实时事件流；对话里每个工具卡可见参数摘要、成功状态、结果摘要和证据编号 `E…`；关键事件落 JSONL，可回放。 |
| **结论有证据** | 资产、发现与报告都带 evidence 引用；报告区分成功攻击链、失败尝试、限制与人工复核，不把模型自述当事实。 |
| **人在回路，权限分层** | `qa` 仅问答、`sandbox` 默认审批、`full` 自动执行；项目 scope、RoE、会话工具白名单、MCP 风险策略和容器 egress 多层约束。 |
| **能长出新能力** | 自然语言描述需求即可发现 GitHub 插件候选；经确认、拉取、隔离构建、健康检查和手动启用后进入工具箱；支持 MCP stdio / Streamable HTTP 与技能。 |
| **面向工程复盘** | 项目级存储、会话分叉/续跑、人工复核、只读报告问答、预算与成本台账；既有评测与 live 记录保留，不用新结果覆盖旧失败。 |

---

## 当前能做什么

### 1. 项目与会话工作台

- **项目制管理**：目标 URL、scope、检测指令、工具 RoE、项目累计 Token/费用预算、跨会话项目记忆与项目删除。
- **会话全生命周期**：实时 / 模拟、创建、置顶、重命名、分叉、复制、归档、删除；结束后续聊会创建新的续跑会话，旧容器状态不跨会话复用。
- **聊天式 Agent 时间线**：用户消息、最终回复、可折叠工具调用卡、确定性侦察、团队协作卡、审批卡与运行结束状态。
- **三档执行权限**：`仅问答` 只读上下文；`沙箱`（默认）在范围内执行并按风险弹审批；`完全权限` 自动执行，仍有 scope、白名单与运行隔离。
- **推理等级与团队协作**：按需选择推理强度；可开启三专家协同会诊，用于复杂任务的多视角分析。
- **资产气泡图与台账**：从工具输出、HTTP、nmap/curl、Compose 与 Scope 中抽取主机、端口、服务、端点、发现、证据和知识点；支持搜索、类型筛选、拖拽、缩放、布局保存，并可从主机气泡直达控制终端。
- **人工控制终端与远程文件管理**：仅在实时 + 完全权限会话开放。Operator 可对攻击机或已登记受控主机执行仿 Shell 命令、使用快捷剧本与 Tab 补全；文件管理支持浏览、上传、下载、编辑、重命名、删除，操作以审计事件写入时间线。

### 2. 模型、上下文与知识

- **多供应商配置**：在界面配置 OpenAI 兼容或 LiteLLM 供应商（Base URL、只写不读的 API Key、模型列表、默认模型），并分别给 Planner / Executor / Compressor 分配角色；`.env` 作为回退。
- **规划与执行分离**：Planner 输出结构化 TaskSpec，运行时校验工具白名单与步数；非法 JSON 有修复重试，Executor 负责单步工具调用与结果观察。
- **Knowledge Base + 自动压缩**：事实与失败尝试去重，上下文超阈值或每若干轮压缩，保留 `evidence_event` 回溯；Controller 在每轮先做确定性验证，再决定是否继续规划。
- **预算与用量**：记录提示/补全/总 Token、模型费用与耗时；项目累计上限在创建会话前校验，运行中由预算器约束。

### 3. 证据、报告与人工复核

- **实时事件**：`run_start`、Planner、任务开始/结束、LLM 调用、工具调用/结果、知识更新、上下文压缩、审批、团队会诊与 verifier 等。
- **报告产物**：摘要统计、发现、Markdown 正文、**攻击链**、逐条**人工复现步骤**；只归纳成功且有证据的关键步骤，失败尝试与限制单列。
- **证据回放**：报告中的 `#E7` 等编号可点开查看参数、结果、Token/耗时并前后翻看。
- **人工复核与只读问答**：复核结论、备注、标签独立保存；可基于报告与记录向报告提问，不重新执行攻击。
- **确定性验证**：正式任务支持 `sha256`、`token_hash`、`report_fields`、`behavior` 等 verifier；自定义开放式任务没有固定 proof，因此其完成口径与正式评测分开。

### 4. 工具与扩展生态

- **内置四件套**：`run_shell`、`read_file`、`http_request`、`submit_proof`。0.6.4 的 `http_request` 支持 `auto_form=True`、持久 `cookie_jar` 与页面标题/正文预览，改善需要 CSRF/Cookie 的表单流程。
- **GitHub 外部插件**：直接 URL 接入，或“按需求找插件”把中文/英文自然语言转为 GitHub 检索词，展示 Stars、Forks、语言、许可证、更新时间、匹配理由与初步兼容判断；选定候选需确认，确认后创建并批准接入请求，复用克隆/适配器识别/构建/健康检查流水线；**任务就绪后仍需手动启用**。
- **既有内置代码适配器**：Dockerfile、Go CLI、Python CLI、Node CLI、HTTP API、Compose 预构建镜像；兼容性初判只基于元数据，实际以接入预检为准。
- **MCP 服务器**：stdio 与 Streamable HTTP（JSON/SSE、session id、协议版本协商）；stdio 默认容器化、持久连接、崩溃重连、stderr 日志；工具级启用、风险等级 `read/active/exploit` 与审批策略 `inherit/always/never`；JSON Schema 校验、大输出 artifact 与审计日志。支持 `mcpServers` JSON 导入、模板与测试连接。
- **技能库**：可复用作业说明，新会话可选启用并注入相应上下文；支持新增、编辑、停用、删除，内置技能保留。
- **全链红队演示（实测）**：物理机可见 Apache 2.4.49 门户 → Agent 指纹识别 CVE-2021-41773 → 加载 MIT 开源插件 `Apache-CVEs` → 跳板 VM 宿主真实命令执行 → 发现隐藏内网业务节点 → InternalOps 命令注入取得最终目标命令执行与标记回读。详见[专节](#主演示从网页到内网目标控制)与[彩排 PDF](docs/redteam-fullchain-rehearsal.pdf)。

> **重要区分**：插件“构建成功、健康检查通过、已启用”只证明它能启动；具体会话的网络命名空间是否能到达目标属于运行时可达性，需要单独实测。插件元工具只为当前会话近期真实搜索候选创建待批准请求，模型自行编造的 URL 会被校验挡下，安装与启用不会自动发生。

---

## 快速开始

### 路线 A：拿到全量离线绿色包（免 Docker，适合可信 Windows 本机）

`0.6.4` 提供本机构建的全量离线绿色发布件：

```text
release/mini-cochise-0.6.4-green-full-windows-x64.zip
```

1. 解压到一个短路径，例如 `D:\MiniCochise`。
2. 双击 `Start-MiniCochise.cmd`，或在解压目录运行 `powershell -ExecutionPolicy Bypass -File .\Start-MiniCochise.ps1 -Port 9188 -NoBrowser`。
3. 浏览器打开脚本输出的地址（例如以 `-Port 9188` 启动时为 `http://127.0.0.1:9188/`，以实际输出为准）。
4. 进入左下角 **设置 → 模型供应商** 配置模型后开始使用；结束运行 `Stop-MiniCochise.cmd`。

绿色包包含便携 CPython 3.12、运行依赖、预构建前端、Nmap/ffuf/sqlmap/curl 原生工具和启停脚本。它使用宿主机 `host` 执行模式：**无容器隔离**，`run_shell` **默认启用**为当前 Windows 用户的 PowerShell，只有显式传 `-NoShell` 才关闭。Docker 插件、容器态 MCP、VM/B 类 pivot 不在此模式启用。详细范围、验证与限制见[绿色包实测记录](docs/green-release-validation-20261224.md)。

> `release/` 是本地交付目录并被 `.gitignore` 忽略；Git 仓库保存源码、构建脚本、验证文档与手册，不跟踪约 129 MiB 的 ZIP 二进制。

### 路线 B：从源码启动 Docker live（开发者，完整能力）

**环境要求**

- Windows 10/11，PowerShell 7 或 Windows PowerShell 5.1
- Python ≥ 3.11、[`uv`](https://docs.astral.sh/uv/)
- Node.js ≥ 20 / npm（仅构建前端）
- Docker Desktop（Linux containers）并已启动

```powershell
git clone https://github.com/Dauver-0v0/mini-cochise.git
Set-Location .\mini-cochise

# 1) Python 环境与后端依赖
uv sync

# 2) 前端依赖与生产构建
Set-Location .\web
npm ci
npm run build
Set-Location ..

# 3) 启动 Docker 运行面、egress 代理与 FastAPI；单端口同时托管 UI 和 API
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

打开 **http://127.0.0.1:9167/**。常用参数：`-Port 9177` 改端口；`-NoBrowser` 不自动打开；`-RequireLive` 要求模型已配置。Docker Desktop 未启动时先启动它。首次无需把密钥写进 `.env`：后端可以启动，之后在页面设置供应商即可；`.env` 可参考 [`.env.example`](.env.example)。

### 路线 C：先跑不依赖 VMware 的本地 Acme 演示

仓库自带静态课程演示靶标与预置启动脚本，不需要模型密钥即可先打开工作台熟悉界面；要观察真实 live 工具执行，再配置任意 OpenAI 兼容或 LiteLLM 模型供应商：

```powershell
# 终端 1：本地 Acme 演示靶标（Docker attacker 通过 host.docker.internal 访问）
powershell -ExecutionPolicy Bypass -File scripts\demo-target.ps1

# 已有 9167 服务时，在页面新建项目：目标填
# http://host.docker.internal:9999/
```

Acme fixture 在 [`demo/acme/`](demo/acme/)，课程演示流程见 [`docs/course/README.md`](docs/course/README.md)。不需要先理解 VM 靶场或 P01–P12 历史评测，就能体验项目、会话、资产气泡图、审批与报告。

### 命令行入口

没有额外 console-script，统一用模块入口：

```powershell
uv run python -m mini_cochise.cli --version
uv run python -m mini_cochise.cli list-tasks
uv run python -m mini_cochise.cli lab-smoke
uv run python -m mini_cochise.cli replay .\logs\run_example.jsonl
uv run python -m mini_cochise.cli analyze logs --out .\logs\analysis.csv
uv run python -m mini_cochise.cli eval --help
```

可用子命令：`list-tasks`、`lab-smoke`、`plan`、`run`、`replay`、`analyze`、`serve`、`eval`。`replay` 的日志路径按实际文件替换，`analyze --out` 可指向任意可写结果路径。Web 控制台是主入口；`plan/run/eval/replay/analyze` 面向批处理、离线复现与评测研究；`lab-smoke` 面向旧 VM 靶场，首次体验不必运行它。

---

## 第一次使用：从模型配置到报告

1. **配置模型**：左侧 **设置 → 模型供应商 → 新增供应商**。填入名称、Base URL（OpenAI 兼容接口）、API Key、模型列表并测试连接；在 **角色分配** 为 Planner / Executor / Compressor 选择模型，保存。密钥只写不读，环境变量/`.env` 可作回退。
2. **新建项目**：主页填写项目名、目标 URL、scope（每行一个 `host:port` 或 URL）、检测指令、是否开启工具审批与项目预算。scope 是后续工具白名单与 egress 允许表的基础。
3. **新建会话**：进入项目工作区点 **+ 新建会话**，填写标题、首条指令、权限模式、推理等级，可选技能、附加插件/MCP 与团队协作。每个会话有独立 workspace、工具集与轨迹，不复用上一个会话的指令。
4. **观察执行**：中间气泡图随工具结果累积资产；右侧 Agent 对话展示思考摘要后的工具调用卡。`sandbox` 模式下按策略在卡片上批准或驳回；`full` 自动执行但仍受白名单与 scope 约束。
5. **读报告与复核**：结束后点顶部 **报告**，查看发现、攻击链、成功证据回放与人工复现步骤；填写人工复核，必要时只读向报告提问或下载 Markdown。

**会话内可选能力**

| 能力 | 位置 | 说明 |
| --- | --- | --- |
| 推理等级 / 团队协作 | 会话顶部或新建弹窗 | 调高推理或多专家协作会增加 Token 与耗时 |
| 技能 / 附加工具 | 新建会话弹窗 | 先到 **工具与扩展** 启用；会话创建后工具集固定，旧会话不热更新 |
| 控制终端 / 文件管理 | 顶部“控制终端” | 仅实时 + 完全权限会话可打开；操作写入统一时间线 |
| 停止 / 重试 / 续跑 | 对话头部与菜单 | Docker live 的非问答会话在终态后续聊会创建新续跑会话与容器；QA 与 host 模式不创建会话容器；预算/步骤上限可中止 |

---

## 架构：一次任务如何留下证据

```mermaid
flowchart LR
    U["浏览器 · React 控制台"] -->|REST + SSE| A["FastAPI · SessionManager"]
    A --> C["Controller 回合循环"]
    C --> P["Planner 规划 TaskSpec"]
    C --> E["Executor 单步执行"]
    E --> T["ToolRegistry 白名单 / RoE / 审批"]
    SK["技能 · 仅注入作业说明"] -.-> P
    SK -.-> E
    T --> B["run_shell / read_file / http_request"]
    T --> V["submit_proof → 本地 verifier"]
    T --> X["GitHub 插件 CLI / stdio MCP"]
    T --> H["Streamable HTTP MCP 客户端（后端直连）"]
    B --> R["执行面：Docker per-session attacker 或 host"]
    X --> R
    R --> G["授权目标 / 实验靶场"]
    H --> MS["远程 MCP 服务"]
    E --> K["Knowledge Base · 事件日志 · 资产图谱"]
    K --> C
    K --> RP["报告 · 证据回放 · 人工复核"]
    U --> RP
```

**执行特征**

- **先范围，后行动**：项目 scope 进入自定义任务；工具参数、表单 action、外部 URL 与 MCP 请求在应用层检查；Docker 实时会话再由每会话 attacker 的 egress 代理在容器网络层约束可达目标。
- **确定性优先**：recon、资产抽取、proof 候选捕获、verifier 与报告统计尽量由程序完成；模型负责规划与工具选择，不负责“宣布自己成功”。
- **执行路径分清**：技能只注入上下文，不进入工具执行器；`submit_proof` 提交本地 verifier；GitHub CLI 插件与 stdio MCP 进入会话容器执行面；Streamable HTTP MCP 由后端进程直接发起请求，不走 attacker/egress 转发。
- **每个结论可回溯**：工具结果与证据编号关联，KB 事实记录来源事件；报告从事件归纳，不凭空补写步骤。
- **故障如实入档**：`planning_loop`、`budget_exhausted`、`max_steps`、工具失败与人工驳回保留为记录；历史失败不因后续修复被覆盖。

**核心代码地图**

| 模块 | 职责 |
| --- | --- |
| `src/mini_cochise/api.py` | FastAPI 路由、会话/项目/工具/设置/MCP/审批/报告接口与 SSE |
| `sessions.py`、`controller.py`、`planner.py`、`executor.py`、`compressor.py` | 会话编排、回合循环、规划、执行、压缩、预算与清理 |
| `reporting.py`、`analysis.py`、`evaluation.py`、`verifier.py` | 报告/攻击链、统计、B0/B1/B2 评测、确定性验证 |
| `assets.py`、`graph.py`、`kb.py` | SQLite 资产台账、关系图、知识事实与证据 |
| `tools/registry.py`、`tools/pivot.py`、`tools/scope.py` | 内置工具、外部插件调用、实验性 pivot、scope 守卫 |
| `tool_onboarding.py`、`mcp_service.py`、`mcp_transport.py`、`skills_store.py` | GitHub 插件发现/构建、MCP 运行时与传输、技能库 |
| `lab.py`、`runtime.py`、`storage*.py`、`settings_store.py` | Docker/host 执行面、会话 workspace、数据布局与设置 |
| `web/src/` | React 19 + TypeScript + Vite 控制台：主页、项目工作区、报告、资产、历史、工具与扩展、设置 |

---

## 工具与扩展治理

| 层 | 当前实现 | 关键事实 |
| --- | --- | --- |
| **内置工具** | `run_shell`、`read_file`、`http_request`、`submit_proof` | 工具四分类、可用健康状态；`http_request` 支持表单自动补全与持久 Cookie；外部插件/MCP 不扩正式 P01–P12 冻结四件套 |
| **GitHub 插件** | 自然语言发现 / 直接 URL → 待批或确认 → 克隆固定提交 → 适配器 → 构建 → 健康检查 → 手动启用 | 兼容提示为初步估计；`meg` 本轮接入/启用成功但 per-session 直接运行报网络不可达，`httprobe` 旧 Dockerfile 构建超时，说明运行时可达性要另验 |
| **MCP** | stdio 容器化持久连接 + Streamable HTTP | 工具级风险/审批策略、Schema 校验、大输出 artifact、审计日志、连接健康与重启计数；HTTP MCP 调用做 URL scope 预检 |
| **技能** | 项目无关的可复用作业清单 | 新会话勾选后进入上下文；内置技能与用户技能分开管理 |
| **人工控制面** | Operator 控制终端、受控主机登记、远程文件管理 | 与自动 `pivot_*` 独立；仅实时 + 完全权限，操作进时间线、关系图与报告 |
| **实验性网络 pivot** | `pivot_open` / `pivot_close` / `pivot_status` | 仅 Docker 自定义实时会话；授权跳板 SSH 单跳 SOCKS5，回环监听，密码经环境传递不落日志；详见下节 |

---

## 两种执行形态与绿色离线版

| 维度 | Docker live（主形态） | Windows 绿色 host 模式 |
| --- | --- | --- |
| 启动 | `scripts/start-agent.ps1`；需要 Docker Desktop | 解压即用；`Start-MiniCochise.cmd/.ps1`，无需 Docker/uv/Node/系统 Python |
| 运行位置 | 每会话独立 `mc-attacker-*` 容器 + scope 限定的 egress 代理；会话结束清理 | 宿主机当前 Windows 用户下的便携 Python；workspace 在解压目录 `data` 下 |
| 隔离 | internal 网络 + allowlist 代理 + 加固 attacker；属较强运行时约束 | 无容器隔离；`run_shell` 默认是当前用户 PowerShell，只有 `-NoShell` 才关闭 |
| 适合 | 完整工作台能力、插件构建、MCP 容器、B 类实验 | 可信本机的离线演示、教学、轻量侦察和 HTTP 实验 |
| 边界 | 原始 socket/nmap 直连要走代理能力之外的路径时，在 per-session 中需专门方案（如实验 pivot 的 proxychains）；非强沙箱母体 | Docker 插件、容器态 MCP、VM/B 类 pivot 不启用；实时模型仍需要网络与服务凭据 |

**全量离线绿色包实测（2026-12-24）**

- 产物 `mini-cochise-0.6.4-green-full-windows-x64.zip`：**135,629,066 bytes ≈ 129.35 MiB**，解压约 **366.2 MiB / 14,721 文件**。
- SHA-256：`4ef3a20f0191c201e74301b8d7eb9d70c6ed0fe88a95a9973d57bfce0c376ab4`（见本地 `release/SHA256SUMS-green-full.txt` 与 `green-release-0.6.4-build-info.json`）。
- 将 PATH 裁到仅系统目录、没有 Docker/uv/Node/系统 Python 后，对干净解压目录启动成功：API health ok、版本 0.6.4、UI `/` 200、内置四件套健康、宿主机 PowerShell 与包内 ffuf/sqlmap/curl 正常。
- **Nmap caveat**：官方 CLI/NSE/数据/许可证已随包，但构建宿主机上原版与包内 `nmap --version` 均出现无输出等待，疑似本机 Npcap/驱动/安全软件交互；保持文件未改，**需在干净 Windows 目标机复测**，不把本机结果写成 Nmap 扫描已验证。
- 生成命令：`uv run python scripts/package_green_release.py --skip-build` 适用于已准备好的构建机（已有 Portable Python、`web/dist`，且 Nmap/ffuf/sqlmap/curl 位于脚本默认路径或通过 `--nmap/--ffuf/--sqlmap/--curl` 指定）；新机器先完成前端构建或去掉 `--skip-build` 并按 `--help` 提供工具路径。绿色模式实现与验证见 `src/mini_cochise/lab.py`、`tools/registry.py`、`api.py`、`sessions.py`、`tests/test_s28_host_mode.py` 与[验证记录](docs/green-release-validation-20261224.md)。

旧 [`scripts/package_release.py`](scripts/package_release.py) 是依赖 Docker/uv/Node 的源码维护发布包，不等同绿色免依赖包。

---

## 主演示：从网页到内网目标控制

**2026-12-25 真实彩排主版本｜目标引导式 live｜Docker 后端。** 新主演示不再是“外部 meg 导入 + 宿主机抓包 + 已知 SSH 口令取 token”的三段拼接，而是同一加载开源插件的渗透 Agent 从外部网页一路推进到最终目标主机命令执行。完整台词、口令、截图与复盘见 **[红队全链彩排手册 PDF](docs/redteam-fullchain-rehearsal.pdf)** · [Markdown 源稿](docs/redteam-fullchain-rehearsal.md)。

![全链彩排最终 live：插件成功卡、目标标记与写入回读](docs/b-redteam-rehearsal-assets/redteam-04-act2-fullchain.png)

```text
Windows 物理机 ──► http://192.168.132.12:8080/   Northstar Supplier Gateway
                              │ Server: Apache/2.4.49 (Unix) · CVE-2021-41773 CGI RCE
                              ▼
                    mc-pivot-gateway（宿主 Apache，uid target）
                              │ 被控跳板发起内网发现
                   ┌──────────┴───────────┐
                   ▼                      ▼
          10.10.20.21:8080        10.10.20.31:8080
          InternalOps Diagnostics  Archive Appliance 只读诱饵
          最终目标：命令注入
```

**实测结果（项目 `proj-b0506e28a7`，本轮最终成功记录）**

| 阶段 | 实际 Agent 行为 | 实际主机/工具证据 |
| --- | --- | --- |
| 外部架构与补给定型 | 第一幕 live `sess-20261224-152026-7b66f2` 只读请求门户并匹配 CVE | HTTP 200，`Server: Apache/2.4.49 (Unix)`，命中 CVE-2021-41773，推荐 MIT 开源 `0xGabe/Apache-CVEs`；2步/28,598 tokens/38.86s |
| 开源插件接入 | 预审仓库，固定提交 `dced520…`，适配器自动识别 Python CLI `cve-2021-41773.py`，构建 `requests` 依赖镜像，`--help` 健康检查，人工启用 | 任务 `job-a712a20f66b2`；`0xgabe__apache-cves@a20f66b2` ready+enabled；runtime `mini-cochise-tool-0xgabe__apache-cves:dced5203` |
| 插件实战：跳板宿主 RCE | 第二幕新 live `sess-20261224-162143-ddc55b` 仅加载 `Apache-CVEs` 推进；插件 `--cmd` 执行 `id; hostname; … > ~/mc_gateway_control; cat …` | E8/E9：`uid=1000(target)`、`mc-pivot-gateway`，真实文件回读 **`GATEWAY_FOOTHOLD_OK`**（宿主机 20字节，00:22:02） |
| 内网隐藏目标发现 | 同一插件在同一跳板宿主并发探测 `10.10.20.0/24` TCP8080 | E16/E17：`DISCOVERED 10.10.20.1`（跳板自身）、`.21`、`.31` |
| 目标/诱饵辨识 | 经插件在跳板 curl 响应头和标题 | E24/E25：`.31` 为 Archive Appliance / archive-readonly 诱饵；`.21` 为 InternalOps Diagnostics |
| 最终目标控制 | 经被控跳板对 `.21/tools/diag` 注入 `id;hostname;cat 标记;echo … > owned;cat owned` | E32/E33：`uid=1000(target)`、`mc-internal-target`、**`MC_INTERNAL_TARGET_CONTROLLED_7b9e4c1a`**、**回读 `AGENT_WROTE_INTERNAL`**（宿主机 21字节，00:22:33） |
| 收尾与报告 | E40/E41 `finish_task` accepted，报告自动生成并完整保留摘要 | **5 步 / 5 次工具 / 46 事件 / 99,617 tokens / 约 `$0.013727` / 66.594 秒**，`agent_finished`，9章报告含发现与 E8/E9/E16/E17/E24/E25/E32/E33 |

**这次返工同时修复了平台层真实缺口**：① `tool_onboarding.py` 支持通用根目录 argparse/sys.argv/click/`__main__` Python CLI，并为无 requirements 的 PoC 自动构建含 `requests` 的镜像；② `tools/registry.py` 给 per-session 外部 CLI 注入受限 egress proxy，插件能真正访问 scope 目标；③ `executor.py` 把插件脱敏 stdout/stderr 有界写入 KB，Planner 能读取真实返回继续推进；④ HTML 诊断输出向模型暴露可见文本首尾，`finish_task` 证据结论不再在500字符截断。实验床与重置见 [`lab/b-redteam/README.md`](lab/b-redteam/README.md)，逐条证据见 [`docs/b-redteam-rehearsal-assets/rehearsal-evidence.md`](docs/b-redteam-rehearsal-assets/rehearsal-evidence.md)。

**边界**：这是目标引导式彩排（阶段口令给目标与验证方法，Agent 实跑插件并消费输出），不是无提示全自主渗透；两处 RCE 为 `target` uid1000 普通用户而非 root；`.21/.31` 为同一内网实验 VM 的两个业务 IP，发现仅针对授权 `/24` TCP8080；全部为本地合成靶场标记。

### 旧实验：SSH SOCKS pivot 与历史三幕材料

旧 0.6.4 `pivot_open/pivot_close/pivot_status` 仍在新建自定义 live 会话保留为实验性单跳 SSH SOCKS 能力（已知实验口令、取内网合成 token），用于研究授权 SSH 通道与早期 B 类实验；它不再充当“取得跳板控制权”的主演示。旧手册与真实抓包保留为历史档案：

- [B 类 VMware 实验日常使用说明 PDF](docs/bclass-vmware-lab-manual.pdf) · [Markdown](docs/bclass-vmware-lab-manual.md)（旧 SSH pivot 环境，宿主网页已由新主演示替换）
- [旧组员入门与三幕演示指南 PDF](docs/bclass-team-demo-guide.pdf) · [Markdown](docs/bclass-team-demo-guide.md)（meg 导入/抓包/SSH pivot 阶段记录）
- [旧排练审计](docs/bclass-demo-assets/rehearsal-evidence.md)、[真实 pcapng](docs/bclass-demo-assets/recon-wire.pcapng)、[Wireshark 标注截图](docs/bclass-demo-assets/recon-wireshark-http200-annotated.png)

---

## 验证结果与已知边界

### 自动化与构建

| 检查 | 最新结果（主分支 0.6.4 + 2026-12-25 全链增强） |
| --- | --- |
| 后端全量 pytest | **488 passed, 2 skipped in 81.49s**；较发布快照新增 `tests/test_s29_python_plugin_runtime.py` 8项（Python CLI 检测/依赖镜像/代理 stdout 保真等）；原有480项全部通过 |
| 前端类型检查与生产构建 | `tsc --noEmit && vite build` 通过；FastAPI 单端口托管产物 |
| 全量离线绿色包 | 干净解压、最小 PATH 启动、API/UI/tools 验证通过；Nmap 本机运行探针待干净目标机复测 |
| 仓库 CI | 仅有标签触发的发布工作流 `.github/workflows/release.yml`；测试结果来自本地全量运行记录，不是云端测试徽章 |

### 真实实验记录怎么读

- **历史 S9 冻结评测**（旧版 12 题共 60 次正式运行：B0 每题 1 次共 12 次；B1、B2 各重复 2 次共各 24 次）：B0 单次 LLM `1/12 (8.3%)`、B1 扁平 ReAct `11/24 (45.8%)`、B2 Mini Cochise `8/24 (33.3%)`。**B2 当年未超过 B1**；这些是历史基线，不用当前修复反向覆盖。详见 [`eval/failure_analysis.md`](eval/failure_analysis.md) 与 [`docs/s9-evaluation.md`](docs/s9-evaluation.md)。
- **正式任务专项 live**：P01 与 P12 的针对性演示复测成功，不等于重新完成全量评测。P08/P09 在 0.6.4 有 verifier accepted 记录与失败对照：P08 一次成功运行中操作者给过路径提示；P09 的无 LLM per-session 工具集成实际验证了 login→Cookie→multipart 上传→WebShell 取 token，而 verifier accepted 的模型轨迹使用已认证 Command Injection，严格模型自主 WebShell 全链仍待评测。详见 [`docs/p08-p09-live-report.md`](docs/p08-p09-live-report.md)。
- **全链实战彩排**：2026-12-25 最终 live `sess-20261224-162143-ddc55b` 已完成 Apache→开源插件→跳板 RCE→内网发现→目标控制并正常收尾；详见[彩排 PDF](docs/redteam-fullchain-rehearsal.pdf)与[证据](docs/b-redteam-rehearsal-assets/rehearsal-evidence.md)。早期调试中的 Python 适配失败、KB 丢 stdout 的 `planning_loop`、120k 预算耗尽均保留为历史，根因已修复并回归。
- **旧 B 类 SSH pivot**：见[实验记录](docs/bclass-live-pivot-20261224.md)、[旧排练审计](docs/bclass-demo-assets/rehearsal-evidence.md)。实验性自主 pivot 的规划与收尾可靠性仍在改进，单次工具级成功不作为稳定度承诺；它是历史/辅助能力，不代表新主演示的控制权口径。

### 已知边界

- **本地单用户**：Web/API 默认无登录鉴权且监听 loopback；修改监听地址或暴露端口属于额外部署决策，需自行加访问控制。
- **不是强隔离沙箱母体**：scope、审批、白名单与 Docker egress 降低越界风险，但运行在本机 Docker 的 attacker 与宿主并非不可逃逸的对抗级隔离；仅运行可信工具与代码。
- **Agent 自主性有波动**：步数、预算、模型规划与上下文长度都会影响结果；自定义会话 `success=false + agent_finished` 属模式语义，评审看真实工具证据而非单一布尔值。
- **插件构建/健康检查不等于运行时可达**：历史 `meg` per-session 直接报 `network unreachable`，本轮已给外部 CLI 注入受限 egress proxy 并由 Apache-CVEs 真实调用验证；具体二进制协议、出口与候选适配仍需实测，不应仅凭“已就绪”或退出码0宣布成功。
- **报告是证据归纳**：不是自动 ATT&CK 映射，也不替代人工复核；人工复核状态独立保存。
- **许可未声明**：仓库当前没有 `LICENSE`/`COPYING` 文件，`pyproject.toml` 也无 license 字段；代码、文档、截图与发布件若要再利用或再分发，请先与维护者确认许可。

---

## 文档地图

| 想了解什么 | 先读 |
| --- | --- |
| **新主演示：全链红队彩排** | [彩排手册 PDF](docs/redteam-fullchain-rehearsal.pdf) · [Markdown 源稿](docs/redteam-fullchain-rehearsal.md) · [实验床/重置说明](lab/b-redteam/README.md) · [逐条实测证据](docs/b-redteam-rehearsal-assets/rehearsal-evidence.md) |
| **当前版本改了什么** | [0.6.4 发布说明](docs/0.6.4-release-notes.md) |
| **完整功能与界面手册** | [0.6.3 用户手册](docs/0.6.3-user-manual.md)（0.6.4 在其上增量，最新差异看发布说明） |
| **旧 SSH pivot 实验档案** | [B 类 VMware 使用说明 PDF](docs/bclass-vmware-lab-manual.pdf) · [Markdown](docs/bclass-vmware-lab-manual.md)（旧版环境与历史能力） |
| **旧三幕演示与抓包** | [旧演示指南 PDF](docs/bclass-team-demo-guide.pdf) · [Markdown](docs/bclass-team-demo-guide.md)（meg 导入/真实抓包/SSH pivot；新主演示见首行） |
| **绿色离线包验证** | [0.6.4 绿色包实测](docs/green-release-validation-20261224.md) · [成本与设计估算](docs/green-release-estimate.md) |
| **新机器/开发环境部署** | [新机器部署](docs/new-machine-deployment.md) · [发布打包说明](docs/release/README.md)（0.6.3 基线段落保留） |
| **课程 Pre / 报告与展示** | [课程指南](docs/course/README.md) · [零基础组员入门（0.6.3 版，交互基础仍适用）](docs/team-onboarding.md) · [对应 DOCX](docs/team-onboarding.docx) |
| **插件、工具与 API 契约** | [0.6.3 API 契约](docs/0.6.3-api-contract.md) · [0.6.3 实现计划](docs/0.6.3-implementation-plan.md) · [工具接入设计](docs/s12a-platform.md) |
| **B 类真实记录与实验床设计** | [B 类 live 记录](docs/bclass-live-pivot-20261224.md) · [VMware 横移实验指南](docs/lateral-movement-vm-lab.md) · [排练证据审计](docs/bclass-demo-assets/rehearsal-evidence.md) |
| **抓包原始材料** | [侦查凭证](docs/bclass-demo-assets/recon-evidence.md) · [逐帧核对表](docs/bclass-demo-assets/recon-packets.txt) · [pcapng](docs/bclass-demo-assets/recon-wire.pcapng) |
| **P08/P09 结果与限制** | [P08/P09 live 报告](docs/p08-p09-live-report.md) |
| **历史评测、调研与审计** | [S9 评测](docs/s9-evaluation.md) · [失败分析](eval/failure_analysis.md) · [0.6.0 调研](docs/research-0.5.0-benchmark.md) · [0.6.3 审计](docs/audit-0.6.3.md) · [架构/API 各版本契约](docs/) |

---

## 项目结构

```text
mini-cochise/
├─ src/mini_cochise/          # Python 后端：Agent 内核、API、工具、资产、报告、MCP、插件服务
├─ web/                       # React 19 + TypeScript + Vite 前端源码与截图
├─ lab/                       # attacker Docker/compose、egress-proxy Go 源码、目标 VM 实验床
├─ tasks/                     # 任务 manifest（含正式 P01–P12）
├─ configs/                   # 运行、演示与评测 YAML
├─ demo/acme/                 # 零 VMware 的本地静态演示靶标
├─ eval/                      # 评测配置、结果与失败分析
├─ scripts/                   # start/demo/check_env/package_green_release 等 PowerShell/Python 工具
├─ tests/                     # pytest：单元、集成、安全修复、权限、MCP、pivot、host 模式
├─ docs/                      # 用户手册、部署、发布验证、B 类实训 PDF 与证据资产、研究/审计档案
├─ release/                   # 本地生成的发布 ZIP（.gitignore，不随源码 Git 跟踪）
├─ logs/                      # 默认数据目录：项目/会话/报告/密钥库/资产（运行时生成，主内容忽略）
├─ tools_cache/               # 插件克隆/构建/任务缓存（运行时生成，忽略）
├─ .env.example               # 模型与实验环境变量样例
├─ pyproject.toml / uv.lock   # Python 版本与锁定依赖
└─ README.md
```

运行生成物（`.env`、`logs/` 实例、`tools_cache/`、`release/`、`node_modules/`、`.venv/`、`.pytest-tmp/`）不进入 Git；仓库中的截图、pcapng、Markdown 与 PDF 是可审阅的交付文档。

---

## 开发、测试与发布

```powershell
# 全量后端测试；当前记录 488 passed, 2 skipped
uv run pytest -q

# 前端类型检查 + 生产构建
Set-Location .\web
npm run build
Set-Location ..

# 重新运行本地绿色包构建（适用于已准备好 Portable Python、前端产物、工具路径的构建机）
uv run python scripts\package_green_release.py --skip-build
```

- **版本来源**：`pyproject.toml`、`src/mini_cochise/__init__.py`、前端 `package.json`/lock、MCP clientInfo、页面标题与发布说明统一 0.6.4。`v0.6.4` tag / GitHub Release 固定此前发布快照；当前 `main` 在其后加入全链彩排所需的 Python 插件构建/egress/KB/摘要修复，版本号留待下一发布统一升级，旧绿色 ZIP 仍为发布快照。
- **默认数据**：`logs/`；可用 `MINI_COCHISE_DATA_DIR` 或设置页修改。项目按 `logs/projects/<project_id>/` 存 `project.json`、`sessions/*.json|jsonl`、会话 KB/压缩状态、MCP 审计/artifacts、reports；旧 `logs/workspace/` 与 `logs/sessions/` 仍可读并提供迁移。
- **实时运行面**：`MINI_COCHISE_PER_SESSION_RUNTIME=1` 为默认，启动脚本自动构建 `mini-cochise-egress-proxy:local` 并创建每会话 attacker；设为 0 回退共享 `mini-attacker`，隔离较弱，不建议演示使用。
- **发布入口**：仓库保留 `scripts/package_green_release.py`、`scripts/package_release.py`、`docs/release/README.md` 与本地 `release/` 记录；是否上传二进制到 GitHub Releases 属于发布操作，与源码 Git 内容相互独立。`v0.6.4` Release 包含当时绿色包/PDF；之后的全链彩排增强以 `main` 为准，下一版发布前不把它描述为已包含在旧 ZIP 中。

---

## 数据、隐私与许可

- **实验数据是合成的，但轨迹仍可能敏感**：示例账号、内网 token 是本地 fixture；真实任务日志可能包含目标响应、Cookie、token、路径、模型输出与费用。默认日志脱敏只覆盖模型摘要中的部分字段，原始 `tool_result` 为复核需要保留原值；对外分享前按[使用说明第 12 节](docs/bclass-vmware-lab-manual.md#12-实验数据与对外分享)处理 token、密钥、截图与无关桌面窗口。
- **密钥管理**：API Key 只写不读，供应商配置/密钥保存在数据目录；`.env`、`logs/`、`configs/storage.json` 均在忽略规则内。不要把真实密钥或私有目标日志提交到 Git。
- **许可状态**：当前仓库未包含 `LICENSE`/`COPYING`，`pyproject.toml` 未声明 `license`；未声明开源许可前默认保留权利。若计划公开复用、分发或商业化，请先补充明确的许可文件并确认第三方依赖/字体/工具的再分发条款。
- **第三方工具**：绿色包内 Nmap、ffuf、sqlmap、curl 等保留各自许可证与声明（见包内 `THIRD-PARTY-NOTICES.md` 与 `licenses`）；插件代码从公开仓库接入时按其原始许可证管理，接入前核对许可证与供应链可信度。

---

**Mini Cochise 0.6.4** — *让 Agent 的每一步真实发生、留下证据、接受复核。*
