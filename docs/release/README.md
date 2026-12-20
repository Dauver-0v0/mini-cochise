# Mini Cochise Agent 0.4.0

Windows 上的单机红队 Agent 工作台。打包版包含 FastAPI、构建好的 React 前端、
Planner/Executor、工具运行环境（attacker 容器）、资产台账和模型配置；**不包含
VM 靶场、DVWA、Audit API、proof seed 或任何目标镜像**。目标在页面里指定，
请只对你的授权目标使用。

## 环境要求

- Windows 10/11
- Python 3.11+、`uv`
- Docker Desktop（Linux containers）
- 访问模型服务所需的网络/代理环境变量

目标由用户在执行时输入，例如 `http://192.168.1.50:8080/`。目标必须能从
`mini-attacker` 容器访问；Windows 宿主上的服务可用
`http://host.docker.internal:PORT/`，局域网目标需要 Docker Desktop 能路由到。

## 启动

```powershell
Set-Location .\mini-cochise-0.4.0
Copy-Item .env.example .env
# 编辑 .env，至少填写 PLANNER_MODEL / EXECUTOR_MODEL / COMPRESSOR_MODEL / LITELLM_API_KEY
powershell -ExecutionPolicy Bypass -File scripts\start-agent.ps1
```

`start-agent.ps1` 会检查 Docker、启动 `mini-attacker` 容器、构建前端（如需要）、
在 `127.0.0.1:8000` 启动 API 和页面并打开浏览器。只使用一个端口。

如需先检查环境：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\check_env.ps1 -AllowNoTarget
```

## 使用

1. 打开 `http://127.0.0.1:8000/`。
2. 在“目标地址”填入授权目标 URL；在“检测指令”写明检测目标和期望产出。
3. 选择“实时”，点击“启动检测”。
4. 在会话页查看 Planner、工具调用、HTTP 响应、观察、证据和最终结果。
5. 会话结束后可用左侧“资产台账”查看已抽取资产、关系边和 evidence ID。

当前开放式检测会话没有固定 proof verifier，结束后显示“检测结束”；它的
`success` 字段保持 false，只有正式 P01–P12 任务才会出现 `verifier_accepted`。
所有结果以 JSONL 事件为准。

## 包内容

```text
src/                 Python 后端
web/dist/            已构建前端
web/src/             前端源码
tasks/               正式任务 manifest
configs/             运行配置
scripts/             start-agent / check_env / 启动辅助
lab/attacker/        Docker 攻击运行环境
lab/attacker.compose.yml
docs/release/        本说明
```

不包含：VM 靶场、target.compose.yml、DVWA、proof_seed、真实日志、`.env`、
`tools_cache/`、`node_modules/`、`.venv/` 或密钥。

## 故障处理

- `Docker engine is not available`：启动 Docker Desktop 后重试。
- `Attacker container` 不运行：
  `docker compose -f lab/attacker.compose.yml up -d`。
- 页面提示“服务离线”：检查 `logs/server.err.log`，并确认 8000 端口没有被占用。
- 会话创建返回 400：目标 URL 必须是 `http://` 或 `https://`，且 scope 覆盖该目标。
- 目标连接超时：从 attacker 容器验证：
  `docker exec mini-attacker curl -I http://TARGET/`。
- 模型报错：检查 `.env` 的模型名、Key、代理；`LITELLM_API_KEY` 不会回显到页面。

## 版本

`0.4.0`：可配置目标、实时 Agent 会话、真实工具调用、FastAPI 单端口前端、
资产台账、工具管理和自定义目标执行。报告、人工复核、Tool Confirmation/RoE
和 RedAmon 风格项目工作区在 `docs/frontend-review-plan.md` 中列为后续步骤。
