# Mini Cochise Agent 0.5.0

Windows 上的单机红队 Agent 工作台。0.5.0 把 0.4 的“目标表单 + 事件流”升级为
**项目制工作区**：

- 进入页面先选择 **新建项目 / 历史项目**，每个项目绑定目标、scope、指令与 RoE。
- 全局左侧侧栏常驻，项目内可切换会话、报告、资产台账、历史记录、工具与设置。
- 项目/会话工作区三栏：**资产气泡图（中间） + 聊天式 Agent 对话（右侧）**。
- 气泡上可直接下命令（快捷动作或自定义指令），结果回到对话与图谱。
- 设置页内管理 **多厂商模型供应商 / API Key / 角色模型分配 / 连接测试 / 预算 / 字号 / 主题**。
- 确定性 recon、工具审批（Allow / Deny）、报告与人工复核、只读报告问答、跨会话项目记忆。

发布包包含 FastAPI、构建好的 React 前端、Planner/Executor、工具运行环境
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
Expand-Archive .\mini-cochise-0.5.0-windows.zip -DestinationPath .\mini-cochise-0.5.0
Set-Location .\mini-cochise-0.5.0
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1 -SkipBuild
```

`start-agent.ps1` 检查 Docker、启动 `mini-attacker`、启动 FastAPI 并托管前端，
打开 `http://127.0.0.1:8000/`。首次启动不要求 `.env` 里已有模型 Key。

### 首次配置模型

1. 打开页面左下角 **设置**。
2. 在 **模型供应商** 点击 **新增供应商**：
   - 名称（如 DeepSeek / OpenRouter / 本地 Ollama）
   - Base URL（OpenAI 兼容接口，例如 `https://api.deepseek.com/v1`）
   - API Key（只写不读；保存后只显示末 4 位）
   - 模型列表（每行一个）与默认模型
   - API 风格：OpenAI 兼容或 LiteLLM
3. 点击 **测试连接** 确认可用，再在 **角色分配** 为 Planner / Executor /
   Compressor 选择供应商与模型（可以来自不同厂商）。
4. 点击底部 **保存设置**。之后启动/续跑会话立即使用所选配置。

`.env` 仍可作为回退配置（`PLANNER_MODEL` / `EXECUTOR_MODEL` /
`COMPRESSOR_MODEL` / `LITELLM_API_KEY` 等），但不是启动前提。

## 使用

1. 打开 `http://127.0.0.1:8000/`，在 **工作区 · Projects** 选择历史项目，或在
   右侧 **新建项目** 填写：项目名称、目标 URL、scope（每行一个）、检测指令、
   是否开启工具审批。
2. 创建后进入项目工作区；点击 **新建会话 / 开始第一次检测** 启动实时（live）会话。
3. 中间气泡图展示项目检测到的资产、主机、端口、服务、端点、发现、证据与知识节点：
   - 点击气泡查看详情与证据；滚轮缩放、拖拽平移、复位、重新布局
   - 顶部可按类型过滤、搜索；大项目默认聚焦攻击面节点（证据/知识可通过“全部类型”打开）
   - 选中气泡后可在浮层中 **直接输入命令** 或点击快捷命令，发送给右侧 Agent
4. 右侧 **Agent 对话** 是聊天式时间线：用户消息、Agent 最终回复、可折叠工具卡、
   recon 事件、审批卡；底部输入框 Enter 发送、Shift+Enter 换行。运行中发送会排队，
   终态发送会自动创建续跑会话并切换到新会话。
5. 项目开启工具审批时，Agent 执行 `run_shell` 等确认工具前会在对话里显示
   **允许执行 / 拒绝** 卡片；确认前不会执行该工具。
6. 会话结束后点击顶部 **报告**：查看摘要/统计/发现/Markdown 正文，下载
   `report.md`，填写人工复核（待复核/已确认/误报/需复测 + 备注 + 标签），以及
   向报告只读提问。
7. 项目设置（工作区顶部 **项目设置**）可修改名称、目标、scope、指令、RoE
   （确认工具列表与备注）以及跨会话记忆；会话结束时自动写入项目记忆。

开放式检测没有固定 proof verifier：Agent 自然收尾（`agent_finished`）或预算
结束后显示“检测完成/检测结束”，`success` 字段保持 false；正式 P01–P12 任务
才可能出现 `verifier_accepted`。所有结果以 JSONL 事件为准。

## 数据与持久化

运行数据位于 `logs/workspace/`（不随发布包分发，不进入 Git）：

```text
logs/workspace/projects/    项目、RoE、跨会话记忆
logs/workspace/sessions/    会话元数据、聊天、审批、复核
logs/workspace/settings.json / secrets.json
logs/sessions/              JSONL 事件日志
logs/workspace/reports/     生成的报告
```

服务重启后历史项目与会话仍可查看；运行中的会话在重启时会被标记为中断。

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
- 页面提示“服务离线”：检查 `logs/server.err.log`，并确认 8000 端口没有被占用。
- 新建项目后直接跳转或会话创建 400：目标 URL 必须是 `http://` 或 `https://`，
  且 scope 覆盖该目标；带目标的项目固定使用实时（live）模式。
- 目标连接超时：从 attacker 容器验证：
  `docker exec mini-attacker curl -I http://TARGET/`。
- 模型报错：进入 **设置 → 模型供应商** 测试连接，检查 Base URL、Key、模型名与代理。
  密钥不会回显。编辑供应商时 API Key 留空表示保持原密钥不变。
- 工具审批卡住：点击允许或拒绝；停止会话也会解除等待。

## 版本

`0.5.0`：项目/历史项目工作区、持久侧栏、聊天式 Agent 对话、资产气泡图与气泡命令、
设置内多厂商模型/API 管理、确定性 recon、工具审批/RoE、报告与人工复核、只读报告
问答、跨会话项目记忆、会话续跑与历史持久化。架构与调研见 `docs/research-0.5.0-benchmark.md`
和 `docs/0.5.0-api-contract.md`。

`0.4.0`：可配置目标、实时 Agent 会话、真实工具调用、FastAPI 单端口前端、资产台账、
工具管理和自定义目标执行。
