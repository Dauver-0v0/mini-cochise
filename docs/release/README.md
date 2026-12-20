# Mini Cochise Agent 0.6.1

Windows 上的单机红队 Agent 工作台。默认打开 **http://127.0.0.1:9167/**。

0.6.1 在 0.6.0 基础上完成一轮前后端审计修复：

- **权限模式（会话级，创建后不可修改）**：
  - 仅问答：只读问答，不启动 Planner/Executor/recon/团队，不调用任何工具；
  - 沙箱（默认）：在项目范围与工具白名单内执行，`run_shell` 与外部插件强制人工审批；
  - 完全权限：跳过人工审批，但仍受 scope、白名单、禁用工具与容器隔离约束。
- 工具策略统一到会话白名单：Planner 不能再把未授权插件并入允许工具；recon 走
  白名单/禁用/审批门；`run_shell` 增加 scope 静态校验（best-effort）。
- 工具与扩展页分为「内置工具 / 插件 / MCP 服务器 / 技能」；MCP 与技能目前明确标注
  “尚未支持”，不提供可执行入口；Agent 可用工具显示真实并集。
- 角色分配中文化：规划器 / 执行器 / 上下文压缩器（保留英文小标签）。
- 设置 → 数据目录：当前运行值 + 待重启值；保存前确认，明确不会自动迁移旧数据，
  供应商配置与密钥也在数据目录内；拒绝系统目录/盘符根/源码目录/UNC 等危险路径。
- 移除通配 CORS；事件日志写盘前脱敏敏感字段；审批预览/重启后遗留审批标记为过期；
  预算配置统一到 `configs/demo.yaml` + 设置覆盖。
- 前端修复：新建项目审批复选框读取设置默认值；无目标项目使用默认会话模式；
  `run_end` 后延迟刷新避免漏掉最终回复；移动端侧栏关闭后不可聚焦；版本 0.6.1。
- 审计报告见 `docs/audit-0.6.1-backend.md`、`docs/audit-0.6.1-frontend.md`、
  `docs/audit-0.6.1-security-product.md`。

0.6.0 在 0.5.0 的项目制工作区基础上补充：

- 新建会话每次填写独立指令与标题，不再复制上一个会话；
- 会话操作菜单：置顶、重命名、分叉、复制会话 ID / 链接、在其他应用打开、归档；
- 对话头部可选推理等级（自动 / 低 / 中 / 高），会话级持久化；
- 智能体团队协作：Scout / Pentester / Reviewer 三专家并行会诊，结果进入规划上下文；
- 设置页可查看并修改数据目录（重启后端生效，支持环境变量覆盖）；
- 工具管理：内置工具启停、外部工具停用与删除；
- 资产台账搜索区排版收紧；
- 默认工作台端口改为 **9167**。

发布包包含 FastAPI、构建好的 React 前端、Planner/Executor、团队协作、工具运行环境
（attacker 容器）、任务与配置；**不包含 VM 靶场、DVWA、Audit API、proof seed、
历史日志、模型密钥或任何目标镜像**。目标在页面里指定，请只对授权目标使用。

## 环境要求

- Windows 10/11
- Python 3.11+、`uv`
- Docker Desktop（Linux containers）
- 访问模型服务所需的网络/代理环境变量（可选；也可以完全在页面里配置供应商）

目标必须能从 `mini-attacker` 容器访问；Windows 宿主上的服务可用
`http://host.docker.internal:PORT/`，局域网目标需要 Docker Desktop 能路由到。

## 启动（无需预先写 API Key）

```powershell
Expand-Archive .\mini-cochise-0.6.1-windows.zip -DestinationPath .\mini-cochise-0.6.1
Set-Location .\mini-cochise-0.6.1
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

默认端口 `9167`，可用 `-Port 9177` 改端口。`start-agent.ps1` 检查 Docker、
启动 `mini-attacker`、启动 FastAPI 并托管前端，打开 `http://127.0.0.1:9167/`。
首次启动不要求 `.env` 里已有模型 Key。

### 首次配置模型

1. 打开页面左下角 **设置**。
2. 在 **模型供应商** 点击 **新增供应商**：名称、Base URL（OpenAI 兼容接口，
   例如 `https://api.deepseek.com/v1`）、API Key（只写不读）、模型列表、默认模型、
   API 风格（OpenAI 兼容 / LiteLLM）。
3. **测试连接** 确认可用，再在 **角色分配** 为 Planner / Executor / Compressor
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
   - 是否启用智能体团队协作
3. 中间气泡图展示项目检测到的资产、主机、端口、服务、端点、发现、证据与知识节点：
   - 点击气泡查看详情与证据；滚轮缩放、拖拽平移、复位、重新布局
   - 顶部可按类型过滤、搜索；大项目默认聚焦攻击面节点（“全部类型”可展开证据/知识）
   - 选中气泡后可在浮层中 **直接输入命令** 或点击快捷命令发给右侧 Agent
4. 右侧 **Agent 对话** 是聊天式时间线：用户消息、Agent 最终回复、可折叠工具卡、
   Recon 事件、团队卡片、审批卡；底部输入框 Enter 发送、Shift+Enter 换行。
   运行中发送会排队，终态发送会自动创建续跑会话并切换到新会话。
5. 侧栏每个会话条目和顶栏当前会话都有 **⋯ 会话操作菜单**：
   置顶 / 取消置顶、重命名、分叉（输入分叉后的首条指令）、复制会话 ID、
   复制会话链接、在其他应用打开（系统分享或新窗口）、归档 / 取消归档。
   归档会话默认隐藏，侧栏有“显示归档”开关。
6. 对话头部可选择 **推理等级** 与 **团队协作** 开关并保存到当前会话。
   团队协作开启时，custom live 会话在 Recon 后、第一轮 Planner 前并行运行
   Scout / Pentester / Reviewer 三个专家，综合建议写入 KB 与 Planner 上下文，
   并在对话中显示团队卡片。
7. 项目开启工具审批时，Agent 执行 `run_shell` 等确认工具前会在对话里显示
   **允许执行 / Deny** 卡片；确认前不会执行该工具。
8. 会话结束后点击顶部 **报告**：查看摘要/统计/发现/Markdown 正文，下载
   `report.md`，填写人工复核，以及向报告只读提问。
9. **工具管理** 页面可对内置工具执行停用/启用，对外部工具停用或删除
   （删除为二次确认，会清理注册与缓存）。

## 数据目录与自行设置

默认数据根目录是 `logs/`（相对项目目录）：

```text
logs/workspace/projects/{project-id}.json    项目配置、RoE、跨会话记忆
logs/workspace/sessions/{session-id}.json    会话元数据、聊天、审批、复核、标题/置顶/归档
logs/workspace/reports/                      生成的报告
logs/workspace/settings.json                 非密钥设置、禁用内置工具列表
logs/workspace/secrets.json                  供应商 API Key（只写不读）
logs/sessions/{session-id}.jsonl             原始事件日志
logs/sessions/{session-id}/kb.json           Knowledge Base 与压缩状态
logs/assets.sqlite3                          资产台账 SQLite
logs/ui_settings.json                        主题/缓存偏好
```

数据根目录的解析顺序：

1. 环境变量 `MINI_COCHISE_DATA_DIR`（优先级最高）
2. 配置文件 `configs/storage.json` 的 `data_dir`
3. 默认 `<项目目录>/logs`

可在 **设置 → 数据目录** 修改并保存（留空恢复默认），保存后需重启后端生效。
`MINI_COCHISE_DATA_DIR` 存在时设置页输入框锁定为只读。旧目录中的已有数据不会自动迁移。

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
docs/                调研、接口契约、计划与发布说明
```

不包含：VM 靶场、target.compose.yml、DVWA、proof_seed、真实日志、`.env`、
`tools_cache/`、`node_modules/`、`.venv/`、模型密钥或开发缓存。

## 故障处理

- `Docker engine is not available`：启动 Docker Desktop 后重试。
- `Attacker container` 不运行：`docker compose -f lab/attacker.compose.yml up -d`。
- 页面提示“服务离线”：检查 `logs/server.err.log`，并确认 9167 端口没有被占用。
- 端口冲突：`scripts/start-agent.ps1 -Port 9177`。
- 新建会话提交失败：首条检测指令必填；目标 URL 必须是 `http://` 或 `https://`，
  且 scope 覆盖该目标。
- 目标连接超时：从 attacker 容器验证：
  `docker exec mini-attacker curl -I http://TARGET/`。
- 模型报错：进入 **设置 → 模型供应商** 测试连接，检查 Base URL、Key、模型名与代理。
- 工具审批卡住：点击允许或不允许；停止会话也会解除等待。
- 修改数据目录后数据没变：重启后端；确认没有设置 `MINI_COCHISE_DATA_DIR`。

## 版本

`0.6.1`：权限模式三档、工具白名单与 recon 审批门、工具四分类、数据目录校验与
待重启展示、角色中文化、审批默认修复、通配 CORS 移除、日志脱敏等审计修复。

`0.6.0`：独立新建会话弹窗、会话操作菜单（置顶/重命名/分叉/复制 ID/复制链接/
其他应用打开/归档）、推理等级、三专家智能体团队协作、数据目录配置、工具启停/删除、
资产页搜索区修复、默认端口 9167。

`0.5.0`：项目/历史项目工作区、持久侧栏、聊天式 Agent 对话、资产气泡图与气泡命令、
设置内多厂商模型/API 管理、确定性 recon、工具审批/RoE、报告与人工复核、只读报告
问答、跨会话项目记忆、会话续跑与历史持久化。

`0.4.0`：可配置目标、实时 Agent 会话、真实工具调用、FastAPI 单端口前端、资产台账、
工具管理和自定义目标执行。
