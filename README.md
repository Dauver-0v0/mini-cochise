# Mini Cochise

轻量、可观察的规划—执行 Agent 课程项目（方向 B）。

## 环境要求

- Python >= 3.11
- `uv`
- Docker（后续容器化任务步骤使用）

## 快速开始

```powershell
Set-Location "F:\homework\大语言模型\mini-cochise"
uv sync
uv run python -m mini_cochise.cli --help
uv run pytest -q
```

## 当前状态

S2：已实现 pydantic 任务/运行模型、`tasks/manifest.json` 加载与路径校验、确定性 SHA-256 verifier，以及 3 个合成 smoke 任务（T00–T02）。`list-tasks` 可列出任务；其余 6 个 CLI 子命令仍为占位。

```powershell
uv run python -m mini_cochise.cli list-tasks
```

## 目录结构

```text
mini-cochise/
├─ .env.example
├─ pyproject.toml
├─ configs/
├─ docs/
├─ eval/
├─ logs/
├─ scripts/
├─ src/mini_cochise/
├─ tasks/
└─ tests/
```

## 配置

复制 `.env.example` 为 `.env` 后填入自己的模型与 API Key；不要提交 `.env`。
