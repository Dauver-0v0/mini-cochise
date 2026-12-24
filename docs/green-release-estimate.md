# 绿色 release 估算：免安装 Docker、uv、Node（0.6.3 基线）

> 估算日期：2026-12-24。范围：只读检查工作树、本机虚拟环境、构建产物和 Docker 镜像，并新增本文件；未修改源码，未打包，未安装依赖，未执行 git commit。
>
> 单位：`MiB = 1,048,576 bytes`；文中的压缩包大小均按 MiB 表示，括号内换算为十进制 MB。标注 **[实测]** 的数字来自本次检查或内存压缩统计；标注 **[估算]** 的是未实际构建的工程预算或体积区间，误差约 ±30%–50%，不应当作验收承诺。

> **2026-12-24 B 类 pivot 补充**：随后合入的 SSH SOCKS pivot 在 attacker 镜像新增 `openssh-client-default`、`sshpass`、`socat`、`proxychains-ng`；重建后的 `mini-cochise-attacker:local` 为 **305,943,682 bytes ≈ 291.8 MiB**（较上文实测旧镜像 +约 6.1 MiB）。这不会改变绿色包 115–150 MiB 等量级估算；若绿色宿主机模式需要保留 SSH pivot，还需另行选配 Windows OpenSSH/plink 客户端或明确降级 B 类能力。

> **实施结果（2026-12-24 下午）**：已按推荐的 **A 全量离线工具版** 落地 `scripts/package_green_release.py`（`MINI_COCHISE_EXECUTION_MODE=host`、随包便携 Python/前端/原生工具/启动器）。实际构建 ZIP **135,629,066 bytes ≈ 129.35 MiB**，解压约 **366.2 MiB / 14,721 文件**，落在预测 140–190 MiB 下方（本机 sqlmap/ffuf 版本较新且未附带 tests/docs）。详细验证与注意项见 [green-release-validation-20261224.md](green-release-validation-20261224.md)。本文以下数字保留为事前估算基线。

## 0. 结论速览

**当前 release 不是绿色包。** 现有 0.6.3 ZIP 只有 **1,029,341 bytes（约 0.98 MiB）**，不含 `.venv`、`node_modules` 和 Docker 镜像；启动仍依赖外部 Docker Desktop，首次还要 `uv sync`，并且环境脚本强制检查 `node`/`npm`（源码见 §2.4）。

真正“解压即用、宿主机不装 Docker / uv / Node”的主线是 **方案 A：随包便携 CPython + 预构建前端 + 宿主机工具适配**。最省风险的做法不是冻结成 onefile，而是交付一个普通文件夹 ZIP：

- **A1 基线版**：便携 CPython 3.12 x64 + 现有 Python 依赖 + `web/dist` + 本机内置 HTTP / 文件读取 / verifier；`run_shell` 作为显式开启的 Windows 本机 PowerShell 能力。
  - 估算 ZIP：**115–150 MiB（约 121–157 MB）**。
  - 首次解压后磁盘：**370–400 MiB（约 388–419 MB）**。
  - 估算工作量：**8–15.5 人日**；若只做“HTTP 可用、无本机 shell、无额外工具”的验证闭环，可先按 **6–9 人日** 做原型。
- **A 全量离线版**：在基线版上附带减配的原生 Windows 工具（Nmap CLI、sqlmap、ffuf、curl 等）。
  - 估算 ZIP：**140–190 MiB（约 147–199 MB）**。
  - 首次解压后磁盘：**415–475 MiB**；额外 **2–4 人日**。
- **方案 B（保留 Docker，随包镜像 tar）**：能保留原来的容器隔离和工具兼容性，但宿主机仍要预装并运行 Docker Desktop，因此只满足“不联网拉取/构建镜像、不装 uv/Node”，不满足“免安装 Docker”。估算 ZIP **190–230 MiB**，工作量 **6–13 人日**。
- **方案 C（完整自包含的 PyInstaller/Nuitka 冻结包）**：onedir 与 A2 接近，估 **11–22 人日**；onefile 每次启动要解压，估 **13–26 人日**，建议预留 **350–500 MiB/进程的临时空间**。只有“单文件交付”是硬需求时才值得做。

如果目标是“给没有开发环境的 Windows 机器直接演示/使用，且不想装 Docker”，推荐先做 **A1 文件夹版 MVP**；离线工具放第二阶段；B 只留给必须保留容器隔离的场景；C 放最后。

> 命名说明：下文 **A/B/C** 指三种架构；**基线版 / 离线全量版**是架构 A 内的两个交付档位，避免与方案 B 混淆。

## 1. “绿色 release”的定义与前提

这里的“绿色”限定为：

1. 用户解压到一个可写目录，**双击一个启动器或执行一条命令**即可打开 Web 工作台；无需管理员权限，无需系统预装 Docker Desktop、uv、Node.js、npm 或 Python。
2. 首次启动不访问包管理器或镜像仓库；无网可以加载 UI、设置、历史、本地文件和 mock/离线能力。**“离线”指安装与启动离线**，实时 Agent 仍要能访问所配置的模型服务（或本机模型端点），远程目标同样需要网络可达。
3. 运行前提固定为 **Windows 10/11 x64** 和一个可用的现代浏览器。Windows ARM64、Linux、macOS 不在本估算内。

两档交付内容：

| 档位 | 随包内容 | 用户侧工具能力 | 是否保留原隔离 |
|---|---|---|---|
| **A-基线版** | 便携 CPython 3.12、后端依赖、预构建前端、任务/配置/提示词、启动器、最小用户文档 | `read_file`、`http_request`（本机 httpx 实现）、`submit_proof` 可用；`run_shell` 为本机 PowerShell 的显式 opt-in；不含 Nmap/sqlmap 等二进制 | 否；仅保留应用层 scope 校验、审批和审计 |
| **A-离线全量版** | 基线版 + 一组挑选过的 Windows 原生 CLI 工具、wrappers、许可证文本、可选字典 | 在上述基础上，由本机原生工具执行 Nmap/sqlmap/ffuf/curl 等；具体命令语法按 Windows 版本验证 | 否；工具直接使用宿主 NIC，HTTP 代理只约束遵守代理设置的工具 |

“免安装 Node”不等于前端运行时依赖 Node：前端构建产物是纯静态文件，已验证由 FastAPI 直接托管；Node/npm 只存在于**维护者构建阶段**和当前攻击者镜像里的 `npx` 型 MCP。A 档不需要运行 Node。

## 2. 当前基线实测

### 2.1 Python 环境与依赖体积

当前 `.venv`：

| 项目 | 实测值 |
|---|---|
| `.venv` 总大小 | **321,622,725 bytes ≈ 306.73 MiB**，15,300 个文件 |
| `.venv\Lib\site-packages` | **320,495,753 bytes ≈ 305.65 MiB**，15,262 个文件 |
| 其中 `__pycache__/*.pyc` | **36,624,125 bytes ≈ 34.93 MiB**，3,375 个文件，占 site-packages 11.4% |
| 解释器 | CPython **3.12.14** x64，由 `uv 0.12.15` 管理 |
| uv 的独立基础 Python 目录 | **66,124,334 bytes ≈ 63.06 MiB**，3,463 个文件；路径在 `C:\Users\16504\AppData\Roaming\uv\python\cpython-3.12-windows-x86_64-none` |
| `.venv\pyvenv.cfg` | `home` 指向上述 uv 基础解释器的绝对路径；`.venv` 不宜原样拷到另一台机器当作便携运行时 |
| 项目直接依赖（`uv tree --offline --depth 1`） | fastapi、httpx、jsonschema、litellm、pydantic、pydantic-settings、pytest、python-dotenv、rich、uvicorn，共解析 76 个包 |

关键包的已安装文件大小（按 `importlib.metadata` 记录的文件求和的 MiB；与下面的顶层目录统计可能有少量交叉/缓存差异）：

| 包 | 版本 | 已安装文件 MiB |
|---|---:|---:|
| fastapi | 0.168.3 | 0.96 |
| starlette | 1.10.0 | 0.26 |
| uvicorn | 0.58.0 | 0.33 |
| httpx | 0.29.0 | 0.33 |
| pydantic | 2.14.4 | 1.90 |
| pydantic-core | 2.50.5 | 5.87 |
| cryptography | 51.0.1 | 10.34 |
| litellm | 1.114.1 | 168.34 |
| pytest | 9.2.0 | 1.47 |
| rich | 15.0.0 | 1.19 |
| openai | 3.73.0 | 10.24 |
| tokenizers | 0.23.3 | 7.86 |
| tiktoken | 0.14.0 | 2.39 |
| huggingface-hub | 2.8.0 | 3.33 |

site-packages 顶层目录实测（含缓存）进一步显示，**后端核心并不大，体积主要由 LiteLLM 及其可选的传输/provider 链带入**：

| 顶层目录/模块 | 磁盘占用 MiB（实测） | 备注 |
|---|---:|---|
| `litellm` | 184.44 | 单独占 4,923 个文件；其中 `rust_bridge/_rust.pyd` 单个 **86.9 MiB**（`rust_bridge` 共 87.44 MiB） |
| `botocore` | 21.07 | LiteLLM 的 AWS/Bedrock 相关传递依赖 |
| `openai` | 12.89 | SDK 体积不小 |
| `cryptography` | 10.53 | 含本机编译扩展 |
| `hf_xet` | 9.74 | Hugging Face 传输相关 |
| `tokenizers` | 7.70 | 原生扩展 |
| `pydantic_core` | 5.92 | 原生扩展 |
| `pygments`、`pydantic`、`jinja2`、`rich`、`aiohttp`、`anyio` | 4.67、3.35、1.05、1.81、2.22、1.57 | 其余主要中间层 |

**结论：** 便携运行时按当前完整依赖部署时，磁盘主项是 `305.65 MiB site-packages + 63.06 MiB 基础 Python = 368.71 MiB`，不应按“FastAPI 只有几 MB”来估。86.9 MiB 的 `_rust.pyd` 也解释了现有 `.venv` 为何不宜当作纯 Python 源码直接搬走，以及 PyInstaller 会碰到原生扩展与平台 ABI 绑定。

### 2.2 前端、源码与现有 release ZIP

| 对象 | 实测值 | 说明 |
|---|---:|---|
| `web/dist` | **811,959 bytes ≈ 0.77 MiB**，13 个文件 | 预构建静态资源；`index.html` + JS/CSS |
| `web/src` | 0.95 MiB，48 个文件 | 构建期输入，绿色运行包可省 |
| `web/node_modules` | 76,521,003 bytes ≈ 72.98 MiB，2,680 个文件 | 只用于 `tsc --noEmit && vite build`，不进入运行包 |
| `scripts/package_release.py` 当前复制清单中的源码/任务/配置/demo/scripts/dist | 合计约 **1.91 MiB** 原始文件（不含 docs，排除 `__pycache__`/`.pyc`） | 压缩贡献约 0.5–0.7 MiB |
| 当前 `docs/` 全目录 | **14.74 MiB**，77 个文件 | 其中 `team-onboarding-assets` 9.44 MiB、`team-onboarding.docx` 3.58 MiB；zlib-6 内存估算压缩后约 **13.51 MiB** |
| 现有 `release/mini-cochise-0.6.3-windows.zip` | **1,029,341 bytes（1,005.2 KiB，约 0.98 MiB）**；解压 3.32 MiB，151 个条目 | 2026-12-21 的历史快照，没有 `.venv`/镜像；当前工作树已在其后改动，ZIP 较旧 |
| 历史 ZIP 增长 | 0.4.0 464 KiB → 0.5.0 627 KiB → 0.6.0 672 KiB → 0.6.1 790 KiB → 0.6.2 867 KiB → 0.6.3 1005 KiB | 此前增长来自源码/前端/文档，未含运行时 |

两个直接影响绿色打包估算的事实：

1. 当前 ZIP 里 `web`（含源码和 dist）解压 1.36 MiB、docs 仅 0.43 MiB；现在 `docs/` 单目录已约 14.74 MiB。如果照当前 `package_release.py` 原样重跑，**文档会让 ZIP 额外增加约 13.5 MiB 压缩体积**。绿色包应仅带运行所需的最小文档与许可证，不照搬培训素材。
2. `web/dist` 只有约 0.77 MiB，运行包应保留“预构建 dist + 后端”组合，前端源码、`node_modules`、`package-lock.json`、`tsconfig` 在运行包内都可省；维护者工具链保留在源码仓库。

### 2.3 Docker 镜像与攻击者工具实测

本机 `docker images --format`（Docker server 29.8.2）相关镜像：

| 镜像 | ID | `docker images` 显示 | `docker image inspect` / 实际占用 | 角色 |
|---|---|---|---:|---|
| `mini-cochise-attacker:local` | `2cd433f42479` | 300 MB | **299,501,971 bytes ≈ 285.63 MiB**，`linux/amd64`，3 层 | 共享/每会话 attacker；来自 `alpine:3.20` |
| `mini-cochise-egress-proxy:local` | `8205659c109a` | 27.7 MB | **27,697,803 bytes ≈ 26.42 MiB**，`linux/amd64`，2 层 | 每会话 HTTP/HTTPS CONNECT 代理 |
| `alpine:3.20` / `alpine:latest` | `d9e853e87e55` / `294b683cb724` | 12.2 MB / 13 MB | 构建基础镜像 | attacker / proxy 运行时基础 |
| `golang:1.26-alpine` | `4d2cf55d4188` | 365 MB | 构建代理的构建期镜像 | 运行时可省 |
| `node:22-alpine` | `83d923b3c744` | 240 MB | 插件等场景的构建期/运行期镜像 | 核心运行时可省 |
| `mini-cochise-tool-example__api:abc12345` / `__nodecli:abc12345` | `df9d680bd874` / `25a72cdc797d` | 26 MB / 242 MB | 工具示例镜像（非内置工具必需） | 绿色基线可不带 |
| `temporalio/temporal:1.7.0` 等其余镜像 | — | 706 MB 等 | 非本 release 运行必需 | 不计入绿色包 |

`lab/attacker/Dockerfile` 声明的依赖与实际 `docker run --rm --network none --read-only ... mini-cochise-attacker:local` 查询结果一致：

- Alpine 3.20，`apk add`：`bash`、`bind-tools`、`ca-certificates`、`curl`、`ffuf`、`git`、`iproute2`、`jq`、`nmap`、`nodejs`、`npm`、`py3-pip`、`python3`，随后 `pip install sqlmap`。
- 镜像内实测版本：Nmap **7.95**、curl **8.14.1**、sqlmap **1.10.12#pip**、ffuf **2.1.0-dev**、Python **3.12.13**、Node **v20.15.1**、npm **10.9.1**、Git **2.45.4**、jq **1.7.1**、dig 9.18.49；`sqlmap`、`node`、`npm` 均可在镜像内找到。
- 镜像内实测文件占用：`sqlmap` 约 28.7 MiB（含 156 KiB dist-info），`/usr/bin/node` 约 41.5 MiB + `/usr/lib/node_modules` 约 14.0 MiB，`/usr/bin/nmap` 约 2.8 MiB + `/usr/share/nmap` 约 9.7 MiB，`ffuf` 约 8.8 MiB，其余 `/usr` 等共约 201 MiB。Node/npm 的唯一明确用途是 0.6.3 的 `npx` 型 MCP（README 也如此说明），核心工具和内置 HTTP 不需要它们。
- **这些是 Linux/musl 可执行文件，直接复制到 Windows 宿主机后不会运行。** 以离线工具替代 Docker，必须使用 Windows x64 独立构建并逐个回归测试。

本机已有可作体积参考的 Windows 工具（只读测量；未复制进项目）：

| Windows 工具 | 本机实测 | 备注 |
|---|---:|---|
| Nmap 完整安装目录 `C:\Program Files (x86)\Nmap` | 54.46 MiB，951 个文件 | 含 Zenmap、`python27.dll` 等；绿色包只挑 `nmap.exe` + 必要 DLL + `nmap-services` 等数据，估 **20–30 MiB** |
| portable sqlmap（`H:\Tool\Red_Security_Agent\security-tools\portable\sqlmap`） | **14.22 MiB**，861 个文件 | 主要是 Python 脚本和数据，可直接用随包 CPython 解释 |
| portable ffuf（同工具目录） | **10.47 MiB**（`ffuf.exe` 10.44 MiB） | 单文件 Windows 可执行 |
| 系统 `C:\Windows\System32\curl.exe` | **0.68 MiB**（711,736 bytes） | 系统已有；为彻底统一版本可自带，包体增量很小 |

egress proxy：`lab/egress_proxy/main.go` 只引用 Go 标准库；镜像内 `/proxy` 为 **9,490,000 bytes ≈ 9.05 MiB** 的 `CGO_ENABLED=0` 静态可执行文件。理论上可另编原生 Windows Go 二进制（**[估算]** 8–12 MiB，不依赖 Docker 或 Go 运行时）做本机 HTTP/HTTPS 代理。但它只按 `ALLOW_JSON` 校验 HTTP 请求和 CONNECT 目标；**宿主机上没有 Docker internal network 可兜底**，原始 socket、UDP、未读取代理环境变量的工具会直接连接目标，因此该代理只是“守规矩客户端的出站策略点”，不构成容器等价隔离。

离线镜像的 tar 体积：对当前两个镜像执行 `docker save <image>` 并流入内存 zlib 计数器（未落盘）得到：

| 镜像 | `docker save` 流原始大小 | zlib-6 流估算 | 说明 |
|---|---:|---:|---|
| attacker | 134.20 MiB | 60.90 MiB | 不等同于 `docker images` 的 300 MB；后者是镜像 inspect 的分配大小口径 |
| egress proxy | 15.95 MiB | 7.21 MiB | Alpine 基础层 + 9.49 MB 代理二进制 |
| 合计 | **150.15 MiB** | **约 68.1 MiB** | 实际 `.tar.gz`/`.zip` 会有少量头和校验开销，估 68–72 MiB |

### 2.4 当前启动链与代码依赖点（决定改哪里）

| 依赖 | 证据 | 对绿色包的含义 |
|---|---|---|
| Docker 必需 | `scripts/start.ps1:29-100` 先 `docker info`，再启动/重建 `mini-attacker`，按需构建 egress 镜像；`scripts/check_env.ps1:84-124` 校验 Docker 和 attacker 容器 | 新启动器须走独立路径，单加 `-SkipBuild` 并不够 |
| uv/Python 必需 | `scripts/start.ps1:102-128` 无 `.venv\Scripts\python.exe` 时执行 `uv sync --offline` 再回退 `uv sync`；`check_env.ps1:28-66` 要求 Python ≥3.11 与 uv | 便携 Python 路径由启动器直接调用；无需系统 uv |
| Node/npm 检查 | `check_env.ps1:68-82` 无论是否 `-SkipBuild` 都校验 `node`、`npm`；`start.ps1:147-178` 在不跳过时执行 `npm ci`/`npm run build` | 绿色启动器跳过这些检查；仅维护者构建前端时用 Node |
| 打包清单 | `scripts/package_release.py:52-128` 复制 `src`、`tasks`、`configs`、全部 `docs`、`demo`、`web/src`、`web/dist`、部分脚本和 Docker 源文件；不复制 `.venv`、缓存或镜像 | 绿色 profile 要新增 runtime/tools/启动器，并裁剪 docs、node 构建源码等非运行文件 |
| 服务入口 | `src/mini_cochise/cli.py:59-69` 通过 uvicorn 启动 `create_app()`；`api.py:2774-2800` 从 `FRONTEND_DIST = PROJECT_ROOT / "web" / "dist"` 提供前端 | 预构建 dist 已足够；新启动器只需直接调用 `python -m mini_cochise.cli serve` |
| 每会话 Docker 不是可关的开关 | `sessions.py:312-316` 仅 `MINI_COCHISE_PER_SESSION_RUNTIME=1` 时启用 `runtime_enabled`；`sessions.py:2541-2558` 关闭后仍把工具指向宿主机上的共享 `mini-attacker` 容器 | 现有环境变量只切换“每会话独立容器 / 共享容器”，两者都要 Docker |
| 每会话隔离实现 | `runtime.py:320-518` 对每个会话创建 `--internal` 网络、双网卡 egress 代理、只读根文件系统/`--cap-drop ALL` + `NET_RAW`/内存 1g/CPU 1/256 PIDs 的 attacker 容器，结束后清理 | 这是当前主要隔离边界；宿主直跑会失去这整层约束 |
| 内置工具绑定 Docker | `tools/registry.py:150-154` 文档说明；`registry.py:453-461` `run_shell` 执行 `docker exec ... sh -lc`；`624-635` `http_request` 走 `docker exec ... curl`；`591-706` 仍是应用层 URL/参数处理；`read_file` 实际读宿主 workspace（`501-589`）；`submit_proof` 调本地 verifier（`708+`） | HTTP 可较直接替换为已有的 httpx/本机 curl；shell 的 `sh -lc` 语义在 Windows 不存在，须明确重写为 PowerShell 并接受语义差异 |
| 插件与工具接入绑定 Docker | `tools/registry.py:1039-1147` 的 go/python/node/dockerfile/prebuilt 外部工具调用全部 `docker run --network container:<attacker>`；`tool_onboarding.py` 构建也依赖 Docker | A 档绿色基线应明确标记插件构建/运行不可用，或另做宿主机工具 manifest，不属于小改动 |
| MCP stdio 默认容器 | `mcp_service.py:1007` 默认 `runtime or "container"`；`1021-1026` 会话没有容器时直接报错而不回退宿主机；`1037-1046` 仅配置显式 `runtime=host` 才走宿主；`mcp_transport.py:450-511,853` 容器路径调用 `docker exec/run` | 绿色模式保留“容器默认且失败封闭”的信息最好；要支持 stdio MCP 必须让用户显式选 host，并接受任意本机子进程风险 |
| HTTP MCP | `mcp_service.py:986-1004` `transport=http` 走独立 `StreamableHttpTransport`，不依赖会话容器；README 说明其不经过 egress 代理，仅应用层 scope 预检 | 无 Docker 时仍可用，但无网络层隔离 |
| 冻结路径风险 | `lab.py:19`、`tasks.py:12`、`storage_paths.py:23`、`api.py:100` 等以 `Path(__file__).resolve().parents[2]` 求项目根；数据默认在 `<root>/logs`、`configs/storage.json` | PyInstaller onefile 下 `__file__` 位于临时 `_MEIPASS`，退出即清理；必须把资源根与可写数据根分开，不可沿用默认推导 |

## 3. 三种方案对比与可行性

### A. 便携 Python 文件夹 + 宿主机工具（真正免 Docker）

**A1 首选实现：uv 管理的 CPython standalone 直接随包。**

- 维护者构建期用 `uv` 与现有 `uv.lock` 解析/安装依赖；把当前本机 uv 管理的 **CPython 3.12.14 Windows x64 standalone（63.06 MiB）** 作为 `runtime\python\`，将依赖装进其 `Lib\site-packages`（或用干净 staging 目录重新安装后做一致性校验）。用户端只调用 `runtime\python\python.exe -m mini_cochise.cli serve ...`，不调用 uv、pip、npm、docker。
- 不要直接复制现有 `.venv`：其中 `pyvenv.cfg` 指向上机绝对路径，入口 `.exe` 也可能带构建机路径。应重建便携布局，或用相对定位的启动脚本/`.pth` 注入 `app\src`，并把数据目录设成解压目录下的 `data\` 或 `%LOCALAPPDATA%\MiniCochise`；在路径含中文、空格、长路径以及只读安装位置的机器上做验收。
- 同架构保留 `read_file`、`submit_proof`；把 `http_request` 的传输从“docker exec curl”改成已有 **httpx**（或明确的本机 curl 适配器）。保留审批、审计、最大输出截断和 scope 预检；HTTP 重定向要逐跳校验或关闭自动跟随，避免跳转越过应用层 scope。
- `run_shell` 改为**显式 opt-in 的 Windows PowerShell 适配器**：在会话工作区启动 `powershell.exe -NoProfile -NonInteractive`，保留超时/输出截断/审批/审计，但命令从 Linux `sh -lc` 变成 PowerShell 语法；Nmap 等参数的引号与管道规则不同。未启用时状态显示不可用，不给出误导性的“Docker 缺失”错误。scope 校验只是 best-effort 文本检查（`tools/scope.py:296-302` 的注释也说明容器 egress 才是独立边界），宿主机模式下必须向用户明确：shell 以当前 Windows 用户权限运行，可读写该用户可访问的文件并直连网络。
- `runtime.py`/`sessions.py` 增加明确的 `host` 模式，而不是复用 `PER_SESSION_RUNTIME=0`（它仍会调用 Docker）；`api.py:_attacker_health()` 及工具元数据在 host 模式下返回真实的本机能力状态；容器型 MCP/插件/lab 端点给出清晰“此绿色包不含 Docker”的降级说明。UI/设置/历史/报告/本地文件/HTTP 内置工具与离线 mock 应可用；默认容器 stdio MCP、Docker 插件、VM 靶场任务不承诺。
- 宿主机执行工具仍能**部分替代 attacker 镜像**：sqlmap 是 Python 脚本，可用随包 Python 运行；ffuf/curl/Nmap 换 Windows 构建。密码工具、Linux shell 脚本、依赖 `/workspace` 路径或 Alpine 包管理器的现有插件不可原样复现；`npx` stdio MCP 需要另带 Node（单 `node.exe` 本机实测约 89.24 MiB，尚未计 npm/全局模块），不放入基线。

**A2 备选：PyInstaller / Nuitka 冻结 onedir。**

- PyInstaller onedir 会收集 `.pyd`/DLL、Python 运行时和隐式导入到 `dist/<app>/`，启动时无需整包解压；但本机当前**未安装 PyInstaller、Nuitka、gcc**，本次也未构建，所以体积只能从 site-packages 实测外推，估 ZIP **125–175 MiB**，解压后 **330–450 MiB**（hook 与排除项不同会变化）。
- 主要风险在于：`litellm` 是动态导入型大包（`llm_client.py:219,316-332` 运行时 `import litellm`），还有 86.9 MiB 的原生 `_rust.pyd`、provider 数据/分词器文件、pydantic_core/cryptography/tiktoken 等扩展。通常要 `--collect-all litellm` 或手写 hooks 并逐项回归，体积可能不降反升；漏带数据文件常只在具体 provider 或成本计算时暴露。还要处理 `_MEIPASS` 资源路径、数据目录、证书和任务/提示词/模板资源，见 §2.4。
- 官方 Windows embeddable Python 3.12 是另一条轻量路线：它没有常规 venv/site 行为，`python312._pth` 会改变 `sys.path`，需要显式启用 site、安排依赖目录与 DLL，且仍需为每个二进制 wheel 做 cp312-win_amd64 兼容性验证。本次机器没有其 zip，未做验证；对首版不如已有实测的 uv standalone 稳。若做后续瘦身，可把它作为 A1 的减重用备，而不是首版前提。
- Nuitka 需要 C 编译器/较大构建时间，onefile/standalone 对动态导入也要配置包插件；**[估算]** 构建与适配通常再增加 1–3 人日，收益主要是启动/代码保护，不是无痛缩包。当前不推荐作为 MVP。

### B. 保留 Docker，随包离线镜像 tar

- 将 `mini-cochise-attacker:local` 与 `mini-cochise-egress-proxy:local` 用 `docker save` 导出并压缩，启动器首次发现镜像缺失时离线 `docker load`；同时为去掉 uv/Node，叠加 A1 的便携 Python 与跳过 Node 检查的启动器。按实测镜像流，离线包体约 **68–72 MiB 压缩**；A1 基线运行包（115–150 MiB）叠加后估 **190–230 MiB**。
- 兼容性最好：原每会话 internal 网络、egress allowlist、只读/限权 attacker、MCP stdio 容器默认和 npx、Dockerfile/镜像插件都可保留。用户仍需预装并启动 Docker Desktop（本身是大体量外部软件，且需 WSL2/虚拟化），所以**不满足“免安装 Docker”**；仅当用户接受 Docker 作为前提，它才是“高保真、少改代码、首次不联网”的交付方式。
- 若只把镜像 tar 加到现有 0.98 MiB ZIP（不内嵌 Python/不跳过检查），体积约 69 MiB 但仍依赖 Docker、uv、Node；这不算绿色版。镜像加载后 Docker 数据目录占用按 inspect 口径约 286 + 26 ≈ **312 MiB**，另加运行包解压约 370 MiB。

### C. 完全自包含：PyInstaller/Nuitka onedir 或 onefile

- **onedir**：资源与 A2 相同，只是产品定义上不再暴露可单独替换的 Python runtime 目录；优点是无逐次解压，缺点是文件夹仍约 330–450 MiB、内部文件多、升级仍整包替换。工具仍走宿主机适配，因此隔离与功能局限和 A 相同，不会因为冻结成 EXE 就恢复 Docker 隔离。
- **onefile**：启动器把 Python 运行时、依赖、数据等解压到 `%TEMP%\_MEIxxxxx`（PyInstaller）或类似临时目录，进程退出后清理。按本环境完整依赖（raw ≈368.7 MiB）加 hook 收集偏差，**[估算]** 每进程首次启动需要 **350–500 MiB 空闲临时空间**，保守预留 **1 GiB** 可用空间；同时有明显解压启动延迟，杀毒/SmartScreen 对自解压单 EXE 的扫描也可能增加等待。一次只跑一个进程时按一份占用算；并发实例再乘实例数。
- onefile 压缩成品估 **130–180 MiB**（与 onedir ZIP 同阶，因为两者都要压缩类似 payload），但没有实测构建。建议只有在“必须交付单个 EXE 文件”是硬需求，且 A1 已验证后再投入；数字签名/企业白名单策略应单列，不计入本文人日。

### 对比总表

| 维度 | A：便携 Python + 宿主工具（A1/A2） | B：Docker 离线镜像 | C：完全冻结（onedir/onefile） |
|---|---|---|---|
| 免装 Docker | **是** | 否，只是免拉取/构建 | **是**（仍走宿主工具） |
| 免装 uv / 系统 Python / Node | **是** | 是（叠加 A1 runtime 后） | **是** |
| 交付物 | 文件夹 ZIP，启动脚本；A2 为冻结程序目录/可选 ZIP | runtime ZIP + 两个镜像 tar.gz，首次 load | onedir 文件夹或单 EXE |
| 体积量级 | 基线 ZIP 115–150 MiB；全量 140–190 MiB | 约 190–230 MiB ZIP；Docker 数据目录另增约 312 MiB | onedir 约 125–175 MiB ZIP；onefile EXE 约 130–180 MiB |
| 每会话隔离 / egress 硬阻断 | 失去；只剩应用层 scope/审批/审计，shell 可直接用宿主网络 | 完整保留 | 失去；与 A 相同 |
| 内置 read/HTTP/proof | read/proof 保持；HTTP 改本机 httpx 后可保持接口 | 原样 | 同 A |
| 内置 shell | Windows PowerShell，命令语义与 Linux shell 有差异；显式 opt-in | 原 Alpine `sh -lc` 和现有工具 | 同 A |
| 容器 stdio MCP 默认 / npx | 默认不可用；可显式 host 但不隔离 | 完整保留 | 同 A |
| HTTP MCP | 可用（应用层 scope，无 egress 代理） | 可用（同当前实现） | 同 A |
| Docker 插件 / 工具接入、VM lab | 不支持或降级；需另做宿主插件体系 | 完整保留 | 同 A |
| 主要工程风险 | HTTP/shell 适配、scope 预期、清理 Docker 检查、宿主能力误导 | Docker Desktop 仍是重前提；镜像加载耗时/空间 | 动态导入 hooks、临时解压、路径、AV/签名、排查成本 |
| 适用 | 推荐：轻量演示、本机工作台、愿意接受隔离降级 | 必须保留原容器安全边界，且用户有 Docker | 必须单文件/无外部 runtime 目录的特殊分发 |

## 4. 工作量与体积估算

### 4.1 人日估算（1 人日 ≈ 6–8 小时有效工程时间）

假设：一名熟悉本仓库的工程师；不含学习项目、采购代码签名、CI/发布平台改造、法务审阅或额外安全研究；测试机器为干净 Windows 10/11 x64；范围只覆盖绿色包，不破坏现有开发/Docker 启动路径。区间为 **[估算]**，实际可能因验收强度上下浮动 30%–50%。

| 工作项 | A1 便携 CPython 基线 | B Docker 离线镜像 | C onedir 冻结 | C onefile 冻结 |
|---|---:|---:|---:|---:|
| 设计、范围与兼容矩阵（哪些功能降级、环境约定） | 0.5–1 | 0.5–1 | 1–1.5 | 1–1.5 |
| 打包：可复现依赖固化、staging、ZIP/校验 | 1–2 | 1.5–3.5（含镜像导出/压缩/加载校验） | 2.5–5（PyInstaller/Nuitka 构建、hooks、资源收集） | 3–6（另含 onefile 归档与启动器 bootloader 集成） |
| 启动器：一键启动/停止、日志、端口、浏览器、可写数据目录、首次运行 | 1–2 | 1–2 | 1–2 | 2–4（解压进度、超时、残留目录清理） |
| 工具替代与宿主适配：HTTP→httpx、PowerShell opt-in、能力探测/错误展示 | 2–4 | 0–0.5（保留原 Docker 执行） | 2–4 | 2–4 |
| runtime / 冻结适配：显式 host 模式、MCP/插件 fail-closed、资源路径与 `_MEIPASS` 分离 | 1–2 | 0.5–1.5（镜像加载逻辑、跳过 uv/npm 路径） | 2–4 | 2–5 |
| 测试：单测更新、离线干净机、中文/空格路径、无 Docker/uv/Node、端到端 | 2–3.5 | 1.5–3 | 2–4 | 2.5–4.5 |
| 文档与发布说明：验收清单、限制、许可证/第三方声明 | 0.5–1 | 0.5–1 | 0.5–1 | 0.5–1 |
| **合计** | **8–15.5 人日** | **5.5–12.5 人日** | **11–21.5 人日** | **13–26 人日** |

- **A-离线全量版**在 A1/A2 基础上加 **2–4 人日**：选择并固定 Windows 工具版本、下载/校验/放置工具（构建期）、写横跨 PowerShell/cmd 的包装与版本探测、适配工具输出/scope 检查、许可证与干净机回归。合计约 **10–19.5 人日**（A1 基础）。本机不存在可直接复制的 jq/全量原生工具集，Nmap/sqlmap/ffuf 的 Windows 分发体积与命令行兼容性需要逐项验证。
- 仅做最小验证闭环（A1 便携运行时上线、只开 HTTP/read/proof、关闭 shell 和额外工具、不做完整优雅停止/更新体验）可按 **6–9 人日** 排期；上表是更完整可交付基线的预算，推荐用其做正式承诺。
- 表单“打包”中的压缩/解压只计算脚本开发与验证；实际维护者每次构建约为数分钟级别的本机 I/O 与复制（依赖已缓存时），不是用户每日成本。

### 4.2 体积构成：从实测到绿色包估算

**A1 基线（推荐首版）体积推导 [实测 + 估算]：**

| 组成 | 解压/磁盘 MiB | 内存 zlib-6 估算压缩 MiB | 证据与说明 |
|---|---:|---:|---|
| CPython 3.12.14 standalone 基础目录 | 63.06 | 22.65 | 实测 66,124,334 bytes / 3,463 files |
| site-packages（当前完整依赖，含 34.93 MiB `.pyc`） | 305.65 | 104.64 | 实测 320,495,753 bytes；逐文件 zlib-6 |
| 应用与预构建前端（裁剪 docs、不含源码构建依赖） | 约 2–4 | 约 0.6–1.5 | `src+tasks+configs+demo+scripts+web/dist` 实测约 1.9 MiB；启动器/最小文档/许可证另计 |
| **小计（运行时文件）** | **约 371–373** | **约 128–129** | 基础 + site + 应用 |
| **成品 ZIP 估算（含 ZIP 头、目录、启动器、文档缓冲）** | — | **115–150**（约 121–157 MB） | 下界考虑不含 pyc/裁剪；上界考虑干净 staging 与压缩工具差异 |

更直接的总账：`63.06 + 305.65 = 368.71 MiB`（实测两部分之和；约 386.6 MB 十进制），加上应用负载后，**首次解压占用按 370–400 MiB 预留**；ZIP 体积按 **115–150 MiB** 预留。这个范围不是精确到 1 MB 的承诺。

- 如果从归档里去掉 `__pycache__`/`.pyc`：ZIP 最多可能省约 **15 MiB**（当前 pyc 的 zlib-6 估算 15.48 MiB），解压后首次运行前少约 35 MiB；首次 import 会把字节码缓存写回可写运行目录，随后恢复到约 35 MiB，且冷启动略慢。若运行时目录只读，则可能不生成缓存，需接受冷启动或预先编译。
- 当前 `web/dist` 实测仅 0.77 MiB；前端源码、`node_modules` 72.98 MiB、uv 39.58 MiB 的 CLI、Docker CLI 42.75 MiB 都不应进入 A 档运行包。
- 如果绿色包仍把当前全部 `docs/` 塞进去，会额外增加约 **14.74 MiB 原始 / 13.51 MiB 压缩**，基线 ZIP 将变成约 **145–165 MiB**；建议裁剪到 README、用户手册、第三方许可证与快速排障。

**A-离线全量版体积增量 [实测参考 + 估算]：**

| 可选工具 | Windows 原始体积参考 | 进入 ZIP 的增量估算 | 说明 |
|---|---:|---:|---|
| Nmap CLI 最小集 | 完整安装 54.46 MiB → 精简估 20–30 MiB | 约 9–14 MiB | 仅 `nmap.exe`、必要 DLL、默认脚本/数据；排除 Zenmap/python27 等 |
| sqlmap portable | 14.22 MiB（实测本机目录） | 约 4–6 MiB | 主要是文本/脚本，可与随包 CPython 共用 |
| ffuf Windows | 10.47 MiB（实测） | 约 4–5 MiB | 单 EXE，压缩后较明显 |
| curl（可选） | 0.68 MiB（实测系统版） | 约 0.3 MiB | 若 HTTP 已用 httpx，可只为工具兼容附带 |
| jq/其它小工具、许可证、字典样本 | 约 1–10 MiB+ | 约 0.5–4 MiB | 字典大小无上限，基线不带大字典 |
| **合计增量** | 约 **45–75 MiB** | 约 **20–35 MiB** | 工具选择变化会显著影响体积 |

因此 A-全量版 ZIP 估算 **140–190 MiB**，解压后 **415–475 MiB**；若附带数 GB 的字典/工具链（如单独打包 Node/Go/密码破解器），不在此范围，应按工具清单另算。宿主上已有的大体积安全工具目录（本机 portable 工具约 1.6 GiB）不应整包复制。

**B 体积：** A1 基线 ZIP 115–150 MiB + 离线镜像压缩约 68–72 MiB ≈ **190–230 MiB**（估算，已考虑整数区间）；运行后 Docker 引擎的数据占用按镜像 inspect 口径另需约 **312 MiB**，另有运行包解压约 370–400 MiB。若只加镜像而不内嵌 Python，则约 **69 MiB**，但不满足免 uv/Node/Docker。

**C 体积：** onefile EXE 估 **130–180 MiB**；同时启动时需 **350–500 MiB** 临时空间（按未压缩 payload ≈368.7 MiB 加 hook 误差），进程退出才释放。onedir 目录估 **330–450 MiB**，成品 ZIP 约 **125–175 MiB**；两套数字均未经实际冻结构建验证。若 onefile 还要带 Windows 工具，按上表另加原始/压缩体积，临时解压会包含工具，峰值相应上升。

### 4.3 不确定性清单

- **没有实际构建 PyInstaller/Nuitka/onefile**：本机没有这些工具，故 C 与 A2 的 ZIP/磁盘数字来自依赖实测和压缩率外推；实际 hook 收集清单、是否整包带入 litellm provider 数据、UPX/签名/杀毒膨胀都可能让结果偏离 ±30%–50%。
- **A1 的 ZIP 估算可靠性最高**：它直接来自已安装的 CPython standalone 和 site-packages 逐文件 zlib-6 统计；但干净 staging 的包版本、是否保留 pyc、`.pyc` 生成策略、压缩工具与文件头仍会让数值变化。
- **LiteLLM 体积随版本变动大**：当前 1.114.1 的 `rust_bridge/_rust.pyd` 单文件 86.9 MiB。后续若采用纯 OpenAI-compatible 轻量客户端替代 LiteLLM，或删去未用 provider/rust bridge，可能显著缩小包体；这属于新代码与兼容性工作，未计入本估算，也不建议混入绿色打包首版。不应把未经证实的“删几个目录”当作瘦身结果。
- **Windows 工具的版本/命令语义**：本机只有部分 Windows 工具样本，sqlmap/ffuf 版本与攻击者镜像不同，Nmap 参数/输出格式、URL 代理、TLS、编码都需回归；`jq` 等尚未在本机找到可复制的便携文件。
- **Docker 保存流**：镜像压缩数字来自 `docker save` 流式内存统计，不是实际写入的 `.tar.gz`；Docker Desktop 版本、容器存储驱动和镜像重建会改变数字。
- **人日估算**取决于是否要求自动更新、代码签名、企业证书信任、安装程序、国际化、多实例并发、长路径兼容以及是否要支持真实 provider 矩阵；这些均未包含。建议以 MVP 验收后再重估。

## 5. 推荐的分阶段 MVP

### 阶段 1：A1 Windows 文件夹绿色基线（先证明可用与可验收）

**范围（承诺必需）：**

- 交付 `mini-cochise-<ver>-windows-green-x64.zip`：便携 CPython + 锁定依赖 + `web/dist` + `src/tasks/configs/demo` + 新版启动器/停止器 + 最小文档/许可证；解压到可写目录即可运行。
- 启动器不调用 `uv`、`npm`、`node`、`docker`，设置显式 `host` 运行模式和可写数据根，直接启动后端；等待 `/api/health` 与 `/` 就绪、打开浏览器、写 PID/stderr 日志、提供停止入口。
- `http_request` 用 httpx 在宿主机执行并保持原工具接口（method/params/headers/body/timeout/截断/审计）；`read_file` 仍限制在会话 workspace；`submit_proof` 保持本地 verifier。
- `run_shell` 以显式开关/首次确认提供 PowerShell 本机模式；不开时报告为不可用。UI/文档在显眼位置标明“无容器隔离，命令以当前 Windows 用户权限执行；scope 只是应用层规则”。
- 无 Docker 时：工作台 UI、设置、历史、报告、mock、内置 HTTP/read/proof 可用；默认容器型 stdio MCP、Docker 插件、VM lab 任务显示明确不可用/降级，不尝试自动启动 Docker 或静默改用宿主执行。

**验收测试（建议作为绿色 profile 的发布门禁）：**

1. **干净机启动**：Windows 10/11 x64，PATH 中移除/未安装 Python、uv、Node/npm、Docker；普通用户解压到含空格和中文的路径，双击或一条命令启动；无管理员权限；断网首次启动成功；根页面返回 200 且静态资源加载，`/api/health` 为 `ok`。重复启动/端口占用给出清晰提示并能停止旧实例。
2. **离线核心功能**：无网络状态下可加载设置/本地项目/历史、保存供应商配置（用本地假端点或 mock）；读取 workspace 文件、提交本地任务 proof；HTML 前端不请求外网 CDN/字体（如当前有外链则记录并处理）。
3. **HTTP 工具**：对本地 Acme 夹具执行 GET/POST、自定义 header/body、超时；scope 外 URL 在发出前阻挡；重定向离开 scope 被阻挡或逐跳复核；响应超限截断且日志/审计正常；确认未出现任何 `docker` 子进程调用。
4. **Host shell（启用时）**：PowerShell 在会话 workspace 内运行、超时终止、stdout/stderr 截断、审计落盘；审批模式与权限档行为正确；scope 外显式目标被 best-effort 阻挡；错误信息明确“Windows 本机 shell”，不把 Linux-only 命令的失败误报成环境安装缺失；未启用时调用被明确阻止。
5. **降级一致性**：无 Docker 下工具列表/状态准确（`http_request` ready、`run_shell` 仅 opt-in、容器 stdio MCP 和插件不可用且带原因）；创建默认容器 MCP 不会触发 `docker` 或静默改 host；HTTP MCP 若配置且 scope 内可工作；显式 `runtime=host` 的 stdio MCP 仅在用户知情时可用。
6. **回归测试**：保留并运行不依赖 Docker 的现有测试（重点 `tests/test_s18_runtime.py`、`test_s17_tool_policy.py`、`test_s12a_tool_runtime.py`、`test_s3_lab_tools.py`、`test_s19_mcp.py`、`test_s20_mcp_core.py`、`test_s20_mcp_transport.py`、`test_s20_mcp_integration.py`、`test_s20_security_fixes.py`、`test_s16_storage_tools.py`），为 host HTTP、PowerShell、host 模式健康检查/降级新增单测；原有 Docker 测试作为可选测试组保留。实际执行前应先确定 pytest 的缓存/临时目录不污染发布目录。
7. **交付物审计**：ZIP 内不含 `.env`、`logs`、`secrets.json`、`.venv`、`node_modules`、`tools_cache`、测试缓存、Docker 镜像、构建机绝对路径；生成 SHA-256；记录 Python 与第三方许可证；在至少一台未参与构建的干净机复测，不只看本机结果。

**需要修改/新增的代码与配置（本次仅列清单，未实施）：**

- `pyproject.toml` / `uv.lock`：把当前放在主依赖里的 `pytest` 移到开发/测试可选组；为绿色发布提供明确的运行依赖导出/锁定流程，禁止构建时临时漂移；若做 PyInstaller/Nuitka，再单独加构建依赖组。`requires-python` 已足够（`>=3.11`），首版运行时固定 3.12 x64 并记录。无需把 uv、Node 作为运行依赖。
- `src/mini_cochise/runtime.py`、`sessions.py`、`tools/registry.py`、`tools/scope.py`、`api.py`：增加显式 host runtime 模式与 health/工具状态；实现 httpx HTTP 传输和 PowerShell shell 适配器；Docker 路径保持原样用于开发/Docker 版；scope/审批/审计继续执行，但不宣称宿主 shell 具容器边界。
- `mcp_service.py` / `mcp_transport.py`、`tool_onboarding.py`、`lab.py`、`api.py` 的 Docker/VM 入口：绿色模式返回结构化 `unsupported_in_green_mode`/降级信息；stdio MCP 默认继续要求容器、保底不静默回退；HTTP MCP 继续只做应用层 scope。
- `scripts/`：新增绿色启动器（如 `scripts/start-green.ps1` 或独立原生启动器）和停止/诊断脚本；它绕过现有 `start.ps1`/`check_env.ps1` 的 Docker/uv/Node 强制检查，不把这些检查改成“放行后仍走旧命令”。保留现有开发脚本不变。
- `scripts/package_release.py` 或新 `scripts/package_green.py`：新增绿色 profile：构建期要求预构建 `web/dist`；把便携 runtime、锁定依赖、应用文件、工具、许可证编排成稳定目录结构并做 ZIP/SHA-256；裁剪 `web/src`、`node_modules`、培训 docs 与开发缓存；绝不把 `.env`/日志/密钥打入包。
- 路径与数据：便携版可直接把资源放解压目录；为 C/A2 准备资源根与数据根分离（例如数据默认 `%LOCALAPPDATA%\MiniCochise` 或便携 `data\`），重定向 `configs/storage.json`、`logs`、workspace、skills、MCP 记录等全部可写状态，避免临时 `_MEIPASS` 或只读目录导致写入失败。
- 前端只需配合状态展示与少量文案/禁用 Docker 专属入口（若现有健康接口已驱动则成本很低）；不要求重新引入 Node 运行时。

### 阶段 2：A-离线全量工具与网络策略增强

- 固定并随包附带 Windows x64 版 `nmap.exe` + 最小数据、sqlmap、ffuf、curl（按真实任务需求确认），用 `tools\bin` 下包装层或 manifest 暴露；对每个工具做版本、输出解析、超时、编码与参数引号回归；在 UI/工具页列出“本机工具”，与容器工具清晰区分。
- 可选附带原生 Windows Go egress proxy（约 8–12 MiB）给 httpx/curl 等遵守代理的工具；文档明确 raw socket 工具绕过代理且宿主 shell 不受其约束。真正的强网络隔离仍需独立 VM/受限用户/容器/OS 沙箱，不属于本绿色包的承诺。
- 只有出现明确需求时才评估 C onefile（单文件硬需求）或对 LiteLLM/provider 依赖做白名单瘦身；先做 A1 实测数据与回滚，不把高风险冻结打包压进首版。

## 6. 实测命令与证据索引

本次用于得到关键数字的命令（可在 Windows PowerShell 复现；测量脚本只在内存中统计，不落盘）：

```powershell
$P = 'F:\homework\大语言模型\mini-cochise'
# 目录/文件原始大小
Get-ChildItem -LiteralPath "$P\.venv\Lib\site-packages" -Recurse -File -Force |
  Measure-Object Length -Sum
Get-ChildItem -LiteralPath "$P\web\dist" -Recurse -File | Measure-Object Length -Sum
# 现有 release
(Get-Item -LiteralPath "$P\release\mini-cochise-0.6.3-windows.zip").Length
# 依赖解析与已安装包
uv tree --offline --project $P --depth 1
& "$P\.venv\Scripts\python.exe" -c "import importlib.metadata as m; print(len(list(m.distributions())))"
# Docker 镜像与内部版本/大小（只读、无网络的一次性检查）
docker images --format 'table {{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Size}}'
docker image inspect mini-cochise-attacker:local --format '{{.Os}}/{{.Architecture}} {{.Size}}'
# 逐文件 deflate 压缩估算；本次结果：
# site-packages 305.65 MiB -> 104.64 MiB；基础 Python 63.06 MiB -> 22.65 MiB
# Docker save 两个镜像 -> 原始 134.20 + 15.95 MiB；zlib-6 60.90 + 7.21 MiB
```

主要事实来源（相对项目根）：

- `pyproject.toml`、`uv.lock`、`web/package.json`：版本 0.6.3、依赖列表、前端 build 脚本。
- `.venv/pyvenv.cfg`、本机 uv standalone 目录、`importlib.metadata` 查询：Python 3.12.14、包版本/文件体积、绝对路径依赖。
- `release/mini-cochise-0.6.3-windows.zip` 与 `release/SHA256SUMS.txt`：1,029,341 bytes 历史 ZIP 实测；`docs/new-machine-deployment.md` 已指出该 ZIP 是旧快照并记录现有拓扑限制。
- `scripts/start.ps1`、`scripts/start-agent.ps1`、`scripts/check_env.ps1`、`scripts/package_release.py`：现有启动/检查/打包链。
- `src/mini_cochise/runtime.py`、`sessions.py`、`tools/registry.py`、`tools/scope.py`、`mcp_service.py`、`mcp_transport.py`、`api.py`、`lab.py`、`tasks.py`、`storage_paths.py`、`cli.py`：模式开关、Docker 调用点、MCP 默认、路径推导和服务入口。
- `lab/attacker/Dockerfile`、`lab/attacker.compose.yml`、`lab/egress_proxy/{Dockerfile,main.go,README.md}`：镜像实际安装包、Go 仅标准库、代理策略范围。
- `docs/release/README.md`：当前发布说明所列环境要求（Python 3.11+、uv、Docker Desktop）与容器 MCP 行为。

**一句话回答：** 当前 0.98 MiB 的 release 只是应用文件；真正免 Docker/uv/Node 的可用绿色包，首版应预留约 **115–150 MiB ZIP、370–400 MiB 解压磁盘、8–15.5 人日**（A1 基线，隔离降级到应用层）；需要离线附带 Windows 工具时约 **140–190 MiB ZIP、10–19.5 人日**。保留 Docker 的版本约 **190–230 MiB** 但仍依赖 Docker Desktop；单文件冻结包约 **130–180 MiB**、每次运行需 **350–500 MiB 临时解压空间**、约 **13–26 人日**，三者都应先按 MVP 验证后再对外承诺。
