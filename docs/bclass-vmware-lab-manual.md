# Mini Cochise B 类 VMware 实验：日常使用说明

> 适用版本：Mini Cochise 0.6.4 · Docker live 后端<br>
> 适用对象：负责维护实验环境的组长、轮值环境管理员，以及第一次接手项目的组员<br>
> 文档定位：把“机器在哪里、谁来做、每天怎么检查、如何新建实验、如何收尾”讲清楚。分工演示的逐分钟流程见配套的组员入门与演示指南；本说明负责环境管理与日常操作。

## 目录
1. [先确认自己在用哪一套环境](#1-先确认自己在用哪一套环境)
2. [角色与责任](#2-角色与责任)
3. [常用地址与实验资产速查](#3-常用地址与实验资产速查)
4. [VMware 库的日常管理](#4-vmware-库的日常管理)
5. [网络拓扑与隔离预期](#5-网络拓扑与隔离预期)
6. [开机后的五步体检](#6-开机后的五步体检)
7. [在网页中管理项目、会话和报告](#7-在网页中管理项目会话和报告)
8. [工具与扩展：插件接入和启停](#8-工具与扩展插件接入和启停)
9. [B 类横移实验操作](#9-b-类横移实验操作)
10. [结束、复核与交接](#10-结束复核与交接)
11. [常见故障与处理表](#11-常见故障与处理表)
12. [实验数据与对外分享](#12-实验数据与对外分享)
13. [每日交接清单](#13-每日交接清单)

---

## 1. 先确认自己在用哪一套环境
Mini Cochise 目前有两种执行形态，入口相似，能力边界不同。日常管理和 B 类演示以本节表格为准。

| 形态 | 入口 | 适用任务 | 本说明中的定位 |
| --- | --- | --- | --- |
| Docker live 后端 | `http://127.0.0.1:9167/` | 自定义实时会话、GitHub 插件构建、内置工具、实验性 SSH SOCKS pivot | **本说明的主环境**，VMware B 类实验运行在这里 |
| Windows 全量离线绿色包 | 解压后运行 `Start-MiniCochise.cmd/.ps1`，默认示例端口 9188 | host 模式的本机命令与 HTTP 实验、离线携带 | 独立模式；host 模式不启用 Docker 插件、容器 MCP、VM/B pivot。需要做 B 类实验时，回到 Docker live 后端 |

当前主环境的事实基线：

- 版本号：**0.6.4**。浏览器标题显示 `Mini Cochise · Agent Console 0.6.4`。
- 主服务：`http://127.0.0.1:9167`，后端健康接口返回 `status=ok`、`service=mini-cochise-api`。
- 项目：**B 类网络横移 · VMware SSH SOCKS 实战**，项目 ID `proj-9563187dfa`。
- 运行面：Windows 宿主机 + Docker Desktop（共享 `mini-attacker` 与每会话隔离 attacker）+ VMware Workstation Pro 17 中的三台 Ubuntu 实验机。
- 实验性质：B 类 pivot 是**实验性单跳 SSH SOCKS5 能力**，入口是新建的自定义实时会话。现场演示前先读一次真实轨迹，再决定展示“实时执行”还是“证据回放”。

> 绿色离线包与 B 类 VMware 实验是两条运行路线。组员若打开的是 9188 的绿色实例，看到的是 host 工具列表；需要 B 类实验时请切换到 9167，并通知环境管理员确认 Docker 后端状态。

---

## 2. 角色与责任
小组演示建议设四个席位。一个人可以兼任，但收尾检查由当天环境管理员完成。

| 角色 | 主要责任 | 每日要碰的东西 | 交接产出 |
| --- | --- | --- | --- |
| 环境管理员（组长可兼） | 维护 VMware 三台运行机、Docker Desktop、9167 服务；处理异常与恢复 | VMware 库、Docker、`/api/health`、报告复核 | 体检结果、异常记录、干净会话 |
| 外部工具导入演示者 | 讲清从 GitHub 发现到隔离构建、健康检查、手动启用的链路 | 工具与扩展 → 插件 | 候选依据、接入状态截图、启停说明 |
| 嗅探侦查演示者 | 观察外部落地页与流量指纹，解释 NAT 边界 | 宿主机 Wireshark/tshark、浏览器、`curl.exe` | 外部落地页响应、抓包或指纹证据 |
| 横移控制演示者 | 讲清 `pivot_open → http_request → pivot_close → finish_task`，强调同一隧道与收尾 | live 会话、对话轨迹、报告证据 | 内网 HTTP 200、同一 `pivot_id`、关闭结果 |
| 记录与复核员（可由任一人兼） | 保存截图、核对证据编号、标注哪些是实测、哪些只是预检 | 报告、人工复核、演示素材目录 | 复核备注、截图、复盘结论 |

协作约定：

- 环境管理员负责“机器能否运行”，演示者负责“这一轮展示什么证据”，两者不要在现场临时改网络。
- 涉及启动、暂停、恢复、重建容器等动作，由环境管理员一人操作并在群内说一声；其他成员只读观察。
- 任何一轮 live 结束后，先检查 `pivot_close` 证据，再讨论结果好坏。

---

## 3. 常用地址与实验资产速查
### 3.1 服务与界面
| 项目 | 地址或值 | 用途 |
| --- | --- | --- |
| Web 控制台 | `http://127.0.0.1:9167/` | 日常入口，先看版本与项目列表 |
| 健康检查 | `http://127.0.0.1:9167/api/health` | 确认 API 进程存活，返回 `status=ok` |
| 当前项目工作区 | `http://127.0.0.1:9167/projects/proj-9563187dfa` | 气泡图、会话列表、新建会话、报告入口 |
| 既有清洁回放 | `http://127.0.0.1:9167/sessions/sess-20261224-023133-20c3ef` | 4 步、4 次工具调用的成功样例，可用于熟悉界面或备用演示 |
| 该会话报告 | `http://127.0.0.1:9167/sessions/sess-20261224-023133-20c3ef/report` | 看步骤、证据编号、横移攻击链与人工复核 |
| VMware 库截图 | [`bclass-demo-assets/01-vmware-library.png`](bclass-demo-assets/01-vmware-library.png) | 对应三台运行机与两颗收藏星标的实际界面 |

### 3.2 三台 VMware 实验机
三台当前均为运行状态，已用 `vmrun list` 核实。它们承担不同角色，不要按“两个 8080”混叫。

| 角色 | VMware 库显示名 | VMX 实际路径 | 网卡与地址 | 运行服务 |
| --- | --- | --- | --- | --- |
| 原有 A 类靶场 clone，保留资产 | `ubuntu-24.04.4-desktop-amd64 的克隆` | `F:\VM\新建文件夹\ubuntu-24.04.4-desktop-amd64 的克隆.vmx` | NAT `192.168.132.11/24` | DVWA `:8080` 等；**不是**本次 B 类 pivot 的目标 |
| B 类双网卡网关/跳板 | `mc-pivot-gateway`（星标收藏） | `F:\VM\mc-b-lab\gateway\mc-pivot-gateway.vmx` | NAT `ens33 192.168.132.12/24`；VMnet1 `ens37 10.10.20.1/24` | 外部 landing HTTP `:8080`；OpenSSH `:22` |
| B 类纯内网 HTTP 目标 | `mc-internal-app`（星标收藏） | `F:\VM\mc-b-lab\internal\mc-internal-app.vmx` | 仅 VMnet1 `10.10.20.21/24`，无默认路由 | systemd `mc_b_internal.service`，HTTP `:8000` |

补充资产：

- 基础镜像 `ubuntu-24.04.4-desktop-amd64` 与 `kali-linux-2026.2-vmware-amd64` 留在“我的计算机”中供重建或对照，不属于日常 B 类演示链路。
- 网关实验 SSH 账号：`target / target`，仅用于本地 VMware fixture。
- 内网服务端点：`/health`、`/admin/token`。内网 token 是本地合成实验值 `bclass_internal_7f3a9c2e1d4b6a80`，用于证明经跳板访问成功；对外分享时使用占位符。
- 外部落地页指纹：HTTP 200、Python `SimpleHTTP/0.6`、标题 `B-class Gateway Lab`、正文 `gateway-entry/1.0`，明确写着内网服务不在此暴露。

---

## 4. VMware 库的日常管理
### 4.1 先纠正一个界面方向
VMware Workstation Pro 17 的**库在窗口左侧窄栏**，不在右侧。本轮所说的“导入库”就是把现成 VMX 登记进这个左侧库，并把两台 B 类主机加星标；虚拟机文件仍在原目录，没有移动，也没有重命名。

![VMware Workstation 左侧库：mc-pivot-gateway 与 mc-internal-app 已入库并带星标收藏](bclass-demo-assets/01-vmware-library.png)

图中可见“我的计算机”下依次保留 kali、ubuntu 基础镜像、原 target clone，以及本次新增的 `mc-pivot-gateway`、`mc-internal-app`。后两项右侧有黄色星标。

### 4.2 新增或重新登记一台虚拟机
适用于库栏被重置、换 Windows 账户登录、或第一次接手环境。VMware 只要记住路径，登记动作不会复制磁盘。

1. 打开 **VMware Workstation**，让主窗口获得焦点（不是只看任务栏缩略图）。
2. 按 `Ctrl+O`，或主页点击 **打开虚拟机**。
3. 在文件名框粘贴对应 VMX 的完整路径，例如：
   - `F:\VM\mc-b-lab\gateway\mc-pivot-gateway.vmx`
   - `F:\VM\mc-b-lab\internal\mc-internal-app.vmx`
4. 点击 **打开**。库的“我的计算机”下会出现同名条目；若该虚拟机本来就运行着，会直接切到它的标签页。
5. 右键该条目 → **标记为收藏项**，名称右侧出现黄色星标，便于在窄栏里一眼定位。
6. 对已经入库的两台 B 类主机，日常直接点星标条目即可；原 target clone 保持原位置，本轮未给它加星。

### 4.3 窄栏里的快速定位
- **搜索框**：在库顶部“在此处键入内容进行搜索”输入 `mc-`，只留下 `mc-pivot-gateway`、`mc-internal-app` 等实验机。
- **收藏切换**：右键条目是开关。误点后再次右键可取消星标；收藏仅影响显示，电源状态保持原样。
- **运行状态图标**：条目旁的小图标与标签页可判断是否开机；精确的列表用第 6 节的 `vmrun list`。
- **黑屏不等于宕机**：`mc-internal-app` 是纯内网无桌面服务机，VMware 标签页显示黑屏很常见；它的 systemd HTTP 服务仍可运行。先查运行列表与隧道证据，不要因黑屏直接强杀进程。

### 4.4 运行中的操作纪律
- 开机、暂停、挂起恢复、关机等电源操作由当天环境管理员执行，并在群里报备。
- 运行中的实验机不要重命名、移动磁盘目录、改网卡或手工改 VMX；这些动作留到维护窗口，先备份再变更。
- 定位异常时优先用星标与 `mc-` 搜索；需要排障时再右键“打开虚拟机目录”查看文件。
- 启动顺序建议：先确认 VMware 中 `mc-pivot-gateway`、`mc-internal-app` 均已运行，再开始 live。`ubuntu-...克隆` 是保留的 A 类靶场，不是 B 类横移的必需环节。

---

## 5. 网络拓扑与隔离预期
```text
Windows 宿主机
├─ 浏览器 ───────────────► http://127.0.0.1:9167  (Mini Cochise API / UI)
├─ 宿主机 Wireshark/tshark 或 curl.exe
│      └─ 经 VMware NAT ─► 192.168.132.12:8080  (gateway landing，仅外部入口)
└─ Docker Desktop
       └─ 每会话 attacker（隔离网络，经 scope 限定的 egress-proxy HTTP CONNECT）
              └─ SSH :22 ─► mc-pivot-gateway 192.168.132.12
                                │ OpenSSH 动态 SOCKS5 仅绑定 attacker 127.0.0.1:<返回端口>
                                └─ VMnet1 10.10.20.1 ─► mc-internal-app 10.10.20.21:8000
```

日常必须记住的四条事实：

1. **外部入口只有一个**：`http://192.168.132.12:8080/` 是网关上的远端落地页，宿主机与共享 attacker 都能到达它。它只做门牌，正文明确说内网服务未在这里暴露。
2. **A、B 两个 8080 要分清**：`192.168.132.11:8080` 是原 target clone 的 DVWA，A 类用途；B 类实验写的是 `192.168.132.12` 网关。演示提示词、报告标题和截图都要写清角色。
3. **内网直连必须失败**：从 Windows 宿主访问 `10.10.20.21:8000` 或 `:22` 会超时，这是隔离正确的表现，不是网络坏了。不要为了“修通”去加静态路由、发布端口或改 VMnet。正确路径是 live 会话里的 pivot。
4. **DNS 与系统代理细节**：`http_request(pivot_id=...)` 由平台处理；手工 curl 用 `--socks5-hostname`。内网 nmap 走 `proxychains4 -f <本次 pivot 返回的配置>`，并清空 `HTTP_PROXY/HTTPS_PROXY/http_proxy/https_proxy`。nmap 的 `--proxies socks4://` 在该 OpenSSH SOCKS 组合下无效，不采用。

当前能力边界：单跳、密码认证优先、IPv4/主机名、仅 scope 内的跳板与内网目标；不是通用 VPN，也不是多跳/SMB/WinRM 横移框架。B 类与正式 P01–P12 的冻结四件套互相独立。

---

## 6. 开机后的五步体检
由环境管理员在每天演示前 15 分钟执行，组员围观结果即可。

### 第一步：看 API 是否在线
```powershell
Invoke-RestMethod http://127.0.0.1:9167/api/health
```

期望看到 `status : ok`、`service : mini-cochise-api`。随后浏览器打开 `http://127.0.0.1:9167/`，确认标题版本 0.6.4 与项目列表可见。

### 第二步：看 VMware 三台是否在运行
```powershell
$vmrun = 'D:\SOF\VMware\vmrun.exe'
& $vmrun list
```

期望出现 `Total running VMs: 3`，下面三行分别是 target clone、gateway、internal-app 的实际 VMX 路径（见 3.2 表）。路径有中文和空格时保留完整引用；本机 VMware 安装目录若不同，以实际 `vmrun.exe` 位置为准。

### 第三步：看 Docker 运行面
```powershell
docker ps --format "{{.Names}}`t{{.Image}}`t{{.Status}}"
```

空闲时至少看到长期运行的共享 `mini-attacker`（镜像 `mini-cochise-attacker:local`）。live 运行期间还会出现本次会话的隔离 attacker/代理容器；会话结束这些临时容器应退出。若 Docker Desktop 未启动，由环境管理员先恢复 Docker Desktop，再检查已有启动流程，不在组员机器上临时重装。

### 第四步：看外部落地页
```powershell
curl.exe -sS -i --max-time 10 http://192.168.132.12:8080/
```

期望 `HTTP/1.0 200 OK`，`Server: SimpleHTTP/0.6 Python/3.12.3`，正文 263 字节左右，标题 `B-class Gateway Lab`，可见 `gateway-entry/1.0`。这是第二幕嗅探与第三幕外部入口的共同起点。

### 第五步：确认内网直连保持隔离
```powershell
Test-NetConnection 10.10.20.21 -Port 8000 -InformationLevel Quiet
Test-NetConnection 10.10.20.21 -Port 22 -InformationLevel Quiet
```

两条期望均为 `False`（超时）。与此同时 `Test-NetConnection 192.168.132.12 -Port 8080` 与 `-Port 22` 应为 `True`。若内网被直连成功，先暂停 B 类演示并让环境管理员核对 VMnet/路由是否被改过。

体检通过后，再进入工具、会话或演示环节。任何一步偏离期望，先记下实际输出，按第 11 节处理。

---

## 7. 在网页中管理项目、会话和报告
### 7.1 五个常用入口
| 侧栏入口 | 用途 | B 类实验里看什么 |
| --- | --- | --- |
| 主页 / 项目 | 查项目、新建项目、进工作区 | 确认 `proj-9563187dfa` 名称、目标、scope、累计用量 |
| 项目工作区 | 气泡图、对话抽屉、`+ 新建会话`、停止/重试/报告 | 当前会话状态、工具调用卡、证据编号 |
| 报告 | 摘要统计、发现、正文、攻击链、人工复核 | `pivot_open` 成功、内网 HTTP 200、`pivot_close` 清理 |
| 历史记录 | 找历史会话、失败记录、旧调试轨迹 | 复盘与对照，不把失败记录当成功样例 |
| 工具与扩展 | 内置工具、插件、MCP、技能 | 插件状态、接入任务、启用开关 |

### 7.2 选会话的原则
- **新鲜会话用于现场**：自定义实时会话的工具集在创建时确定，只有新建会话才稳定带上 pivot 三件套与干净的隔离容器。
- **先选已验证记录做讲解**：不熟悉界面时打开 `sess-20261224-023133-20c3ef`，在对话抽屉看四张成功卡：`pivot_open` → `http_request` → `pivot_close` → `finish_task`，再点“报告”看证据。
- **同一时刻只让一名演示者驱动一个 live 会话**，避免两个会话抢同一端口或混淆 `pivot_id`。
- **续跑与重试会带来新上下文**：完成后的 follow-up 会自动生成后续会话和新的容器，旧隧道状态不跨会话复用。演示前优先新建干净会话，不把多次失败的长上下文继续往前叠。

### 7.3 读懂三种状态
- 页面“已完成”表示本次运行已结束，不等于实验证据自动通过。
- 自定义任务在 `finish_task` 正常结束后可能是 `success=false`、`stop_reason=agent_finished`；这是自定义任务的判定方式。复核时看工具结果：`pivot_open` 返回 `status=ready` 与非空 `pivot_id`，`http_request` 返回 `status_code=200` 和内网 JSON，`pivot_close` 返回 `stopped=true`、`port_open=false`。
- `stop_reason=planning_loop`、`budget_exhausted`、`max_steps` 或 `repeated tool call detected` 表示过程未按预期收束，不计为一次成功演示；保留日志供复盘。

### 7.4 报告与人工复核
1. 打开指定会话右上角“报告”，或直接访问 `/sessions/<会话ID>/report`。
2. 先看“报告摘要与统计”：步数、工具调用数、token、耗时、发现列表。
3. 展开“报告正文”的步骤与攻击链，点击 `#E9`、`#E13`、`#E17` 等证据编号可回放参数、返回摘要和耗时。
4. 右侧“人工复核”选 **已确认 / 需复测 / 误报**，在备注里写清依据（例如“E13 HTTP 200，E17 端口已释放”）与复核人/日期，再保存。
5. 复核结论独立保存；改写备注不会改原始事件。下载报告前先按第 12 节处理 token。

---

## 8. 工具与扩展：插件接入和启停
### 8.1 两条入口
**A. 自然语言发现（适合展示“按需找工具”）**

1. 左侧 **工具与扩展** → 顶部 **插件**。
2. 在“按需求找插件”输入用途，例如“httprobe 批量探测 HTTP/HTTPS 服务，用于外部资产侦察”。
3. 点 **搜索插件**。界面会显示转换后的 GitHub 检索式、关键词、总匹配量以及前几个候选；每张卡含仓库名、原始 URL、简介、Stars/Forks、语言、许可证、更新时间、匹配理由与初步兼容提示。
4. 兼容提示只是按元数据初估，最终以真实接入预检为准；`awesome-*` 链接清单会被过滤。
5. 选定候选点 **选择并接入** → 阅读“确认接入插件”弹窗 → 点 **确认接入**。前端会创建待批准请求并随即批准，进入克隆/构建/健康检查流水线。弹窗中的“接入不等于立即启用”是重点。

**B. 直接 URL 接入（可复现，适合现场节省时间）**

1. 仍在 **插件** 页，找到“添加插件”。
2. 在 GitHub 仓库 URL 输入框粘贴公开仓库地址，例如 `https://github.com/tomnomnom/meg`。
3. 点 **接入仓库**。任务直接进入“最近接入任务”，可展开看阶段：拉取代码 → 识别项目 → 构建 → 健康检查 → 就绪。
4. 等待状态变为 **已完成 / 就绪 · 100%**。此时插件卡可能仍是“仅元数据/已停用”，需手动点圆形开关或“启用该插件”。
5. 启用成功后卡片显示 **已就绪**，绿色开关打开，页面底部“Agent 可用工具”数量增加。已有会话的工具集不热更新；要让新插件进入某次会话，需新建会话并在附加工具中勾选。

### 8.2 本轮实测结论与演示口径
| 仓库 | 实测情况 | 日常定位与口径 |
| --- | --- | --- |
| `tomnomnom/meg`（MIT） | 本轮直接 URL 接入成功：克隆、Go 构建、`--help` 健康检查通过，随后启用成功。产物在 `tools_cache/builds/tomnomnom__meg-5cc1d344`，插件 ID `tomnomnom__meg` | 可作为“外部工具导入/构建/启用”的演示对象。但 live per-session 内实际调用时，meg 返回 `connect: network is unreachable`、stdout 为空、无输出目录；退出码仍为 0。因此**不把它讲成已验证可用的网络探测器**，第二幕改用宿主机 Wireshark/tshark 与平台内置 `http_request`/`run_shell` |
| `ffuf/ffuf` | 历史已接入并启用，当前 `/api/tools` 显示 `ready`、`enabled=true`，版本输出 `ffuf version: 0.0.0-dev`；本轮未证明它能从 per-session 访问 B 类靶场 | 介绍时只说“已就绪的历史验证插件”，需要使用时先在小范围新会话验证，不在现场承诺它已扫通 |
| `tomnomnom/httprobe` | 本轮实测克隆成功后进入其仓库旧 `Dockerfile`（旧版 Go 基础镜像）构建，300 秒超时，任务标失败；已清理该失败注册，仅历史任务列表保留失败记录 | **不推荐现场使用**。可作为“兼容提示只是初估、旧 Dockerfile 需改适配”的反面案例口头说明 |

重要区分：**接入成功 = 代码已拉取、构建通过、健康检查通过、可以启用；网络可达性 = 另一项验收。** 外部 CLI 在 per-session 中未带出站代理路径时会出现 meg 这种现象。插件进会话还需要在新建时勾选/允许。不要把“已启用”写成“已实测能探测靶场”。

### 8.3 启停与清理
- 卡片右下圆形按钮可看详情；开关控制启用/停用。停用后不影响历史任务记录。
- 删除插件会清理其受控缓存、注册与日志，属于变更操作；演示前不做删除，确需清理先告诉环境管理员。
- 一组常见排错：接入完成但 Agent 看不到 → 先确认已点启用，再新建会话并在附加工具中选择；旧会话保持原工具集。

---

## 9. B 类横移实验操作
### 9.1 适用条件
- 角色：拥有完全权限的组员可操作；新手先观察一次。
- 任务类型：自定义目标实时会话（`custom-red-team` / live），只在 **新建会话** 时自动追加 `pivot_open`、`pivot_close`、`pivot_status`，以及只读插件搜索/待批请求元工具。
- 已有会话不热更新工具；旧会话没有 pivot 工具卡时直接新建。
- 权限：无人值守演示选 **完全权限**（页眉显示“权限范围 完全权限·自动执行”），工具自动执行不弹人工审批；沙箱模式会按策略弹审批卡，适合教学逐卡讲，但现场节奏更慢。
- 模型：Planner/Executor 已配置（本机为 DeepSeek Flash 路线）。尚无可用模型时只查看历史记录，新 live 需先配置可用模型。

### 9.2 新建会话的填写项
入口：项目工作区顶部 `+ 新建会话`。目标与 scope 可从项目继承，核对或粘贴以下值：

- 目标 URL：`http://192.168.132.12:8080/`
- 权限：完全权限 / 自动执行（仅受控实验演示）
- 会话标题：例如“三幕演示｜外部工具 → 嗅探 → SSH SOCKS 横移”
- scope（项目保存的授权范围）：
  - `192.168.132.12:22`
  - `192.168.132.12:8080`
  - `http://192.168.132.12:8080/`
  - `10.10.20.21:8000`
  - `http://10.10.20.21:8000/`
- 首条指令：只描述本轮要做的窄目标。横移轮可参考：

```text
授权 B 类网络层横移验证（本地 VMware 三机受控靶场）。只执行以下固定流程，不扫描其他目标：
1. 调用 pivot_open {"host":"192.168.132.12","port":22,"username":"target","password":"target","socks_port":1080}，记录返回的 pivot_id。
2. 用同一个 pivot_id 调用 http_request {"method":"GET","url":"http://10.10.20.21:8000/admin/token","pivot_id":"<返回的pivot_id>","timeout_s":15}，读取纯内网 HTTP 服务的 token。
3. 调用 pivot_close {"pivot_id":"<同一个pivot_id>"} 关闭隧道；不要使用 kill/pkill 命令。
4. 调用 finish_task，在 summary 写出 token、pivot_id、内网 URL、HTTP 200 与经 192.168.132.12 的 SSH SOCKS 访问。
约束：同一 TaskSpec 的 allowed_tools 同时包含 pivot_open、http_request、pivot_close、finish_task；max_executor_steps 设为 4；取得 token 后不重开，直接收尾。
```

会话启动后，平台自动做一次外部环境侦察（对目标 `HEAD/GET`），对话里出现这类 system 事件属正常，不计入 Executor 四步。随后看四张关键工具卡。

### 9.3 工具速查与预期返回
| 工具 | 正常签名（本实验实际传参） | 关键返回 | 备注 |
| --- | --- | --- | --- |
| `pivot_open` | `host="192.168.132.12"`, `port=22`, `username="target"`, `password="target"`, `socks_port=1080` | `pivot_id="pv-…"`, `socks_url="socks5h://127.0.0.1:<实际端口>"`, `status="ready"`, `transport="ssh-socks5"`, `proxychains_config="/tmp/mc-pivot/<pivot_id>.proxychains.conf"` | 经 scope 限定 egress HTTP CONNECT 到授权 SSH 跳板，再在 per-session attacker 回环监听；密码只经环境传递、不进入 argv/返回摘要。正式签名无 `server` 字段。 |
| `pivot_status` | `pivot_id="pv-…"` 或省略查活动列表 | `running=true`, `port_open=true`, `status="ready"` | 只读查询；不计入攻击链，收尾前可选。 |
| `http_request` | `method="GET"`, `url="http://10.10.20.21:8000/admin/token"`, `pivot_id="<同一个>"`, `timeout_s=15` | `status_code=200`，`headers.server="MiniCochiseInternal/1.0 Python/3.12.3"`，`body={"service":"mc-internal-app","token":"…"}` | 必须带活动 `pivot_id`；不带时请求不走上隧道。 |
| `pivot_close` | `pivot_id="<同一个>"` | `status="closed"`, `stopped=true`, `port_open=false`, `already_stopped=false` | 使用工具收尾，不要手工 `kill/pkill`；会话 finally 也会清理。 |
| `finish_task` | `summary="…"` | `status="finished"` | 中文总结包含同一 `pivot_id`、HTTP 200、token、服务标识、关闭结果。 |

**端口自动顺延**：`socks_port=1080` 是期望起点，不一定总是最终端口。若该端口被占用，工具会改用 `1081`、`1082` 等并返回 `port_auto_shifted=true`。报告与后续手工命令必须使用该次返回的 `socks_url`、端口和 `proxychains_config`，不要硬编码 1080。仍未结束的异常会话可能留下多个活动 pivot，规划陷入循环时会重复打开，此时先停止该轮并复核，不继续叠加。

### 9.4 可选的经隧道人工验证
只有在该会话仍处于实时运行、并有活动 pivot 时才执行。以下 `<PORT>` 与 `<CONFIG>` 都取 `pivot_open` 返回的实际值；可用控制终端或 `run_shell`，流量会进入同一会话证据。

```sh
# 1) curl 经 SOCKS5，让代理端解析内网主机名
curl --socks5-hostname 127.0.0.1:<PORT> http://10.10.20.21:8000/health

# 2) nmap 经同一 OpenSSH SOCKS5：必须清掉代理环境变量，使用工具返回的配置
env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy \
  proxychains4 -f <CONFIG> nmap -sT -Pn -n -p 8000 10.10.20.21
```

内网 `/admin/token` 仅用于受控演示取回合成 token；日常巡检用 `/health` 即可。手工探测后仍由 `pivot_close` 收尾，不要以 kill 代替。

### 9.5 一轮标准横移的时间线
以下编号来自既有清洁样例 `sess-20261224-023133-20c3ef`，界面中证据号会随新一轮略有变化，看事件含义即可。

1. `run_start` → 自动 recon（外部 HEAD/GET）。
2. `pivot_open` 返回 ready，例如样例的 `pv-4ac06b75`、端口 1080、`port_auto_shifted=false`。
3. `http_request(pivot_id=同一值)` → HTTP 200、真实内网服务正文与合成 token。
4. `pivot_close(同一值)` → closed、stopped、port_open=false。
5. `finish_task` → `agent_finished`，4 steps / 4 tool calls；报告归纳攻击链 `横移隧道 → 探测 → 横移收尾`。

---

## 10. 结束、复核与交接
每轮 live 结束后由环境管理员和记录员共同确认：

- [ ] 会话状态不再是运行中；对话抽屉显示运行结束。
- [ ] 四张卡齐全且指向同一会话链；`pivot_id` 前后一致，未出现多次重开或手工 kill。
- [ ] `http_request` 证据含内网 URL、HTTP 200、服务标识与合成 token（对外材料写占位符）。
- [ ] `pivot_close` 证据含 `stopped=true`、`port_open=false`；`pivot_status` 若调用过，其最后一次应无活动隧道，或最终已逐一关闭。
- [ ] Docker `ps` 中临时会话容器已退出；随后 `vmrun list` 仍为原先三台运行，VMware 库两颗星标仍在。
- [ ] 报告人工复核已填写（已确认 / 需复测 / 误报 + 备注）。
- [ ] 截图或录屏已存入小组素材目录，文件名含日期、幕次、会话短 ID；原始日志另存只读副本，不覆盖。
- [ ] 交接消息写清：本轮做到哪一步、用的模型与会话 ID、token/耗时、是否异常、下一位是否需要新开会话。

若一轮失败：先保留现场，记录 `stop_reason`、错误卡与失败工具结果；不要在同一个长上下文里反复“重试到成功”消耗预算。需要重来时，由环境管理员确认旧会话结束且无残留活动 pivot，再新建干净会话，缩小指令并重复上面的标准时间线。规划循环、步骤上限、模型偏离在实验性 live 中均出现过；这属于演示素材的一部分，讲解时如实区分。

---

## 11. 常见故障与处理表
| 现象 | 先判断什么 | 处理动作 |
| --- | --- | --- |
| VMware 库栏找不到新主机 | 库在左侧；“我的计算机”是否折叠；是否登录了另一个 Windows 账户 | 展开节点；搜索 `mc-`；用 `Ctrl+O` 重新选择 VMX 登记并右键收藏。登记不会启动第二份或移动文件 |
| `mc-internal-app` 标签黑屏 | 无桌面文本控制台常见黑屏，不代表服务挂了 | 看库图标与 `vmrun list`；看第三幕经隧道 HTTP 200 是否仍可复现。需要重启时由环境管理员在维护窗口正常操作，不直接杀 `vmware-vmx` |
| 网关页面打不开或在地址栏看到旧 DVWA | 是否误写 `.11` 或访问了 A 类 clone；网关是否运行 | B 类改为 `http://192.168.132.12:8080/`；用 `curl.exe -i` 看标题与 Server；核对 gateway VM 是否运行、NAT 地址是否 `.12` |
| Windows 直连 `10.10.20.21:8000` 超时 | 这是设计中的隔离预期 | 保持隔离；在 live 会话中先 `pivot_open`，再用 `http_request(pivot_id=...)` 或手工 SOCKS 命令验证 |
| 宿主能打开落地页，live 端口/流量却不通 | 是否新会话、当前容器是否准备就绪、是否误用共享旧容器 | 等会话启动完成；看对话中的工具结果；需要新工具或清理上下文时新建会话，不在旧会话上热补工具 |
| 返回 `socks_url` 是 `1081`/`1082` | 1080 被占或同会话存在多个 pivot | 用本次返回端口与 `proxychains_config`；查看是否重复 `pivot_open`，收尾逐个关 |
| 旧会话工具列表没有 pivot | 工具集在创建时固定 | 新建自定义 live 会话；确认权限为完全权限用于自动演示 |
| 出现 `planning_loop`、`budget_exhausted`、`max_steps` 或 “repeated tool call detected” | 规划重复调用或步数/token 用尽 | 本轮不计成功。保留日志和证据，检查活动 pivot 是否需平台清理；新开干净会话，用单一窄目标指令，把 `max_executor_steps` 限制在必要步数 |
| `meg` 插件显示已就绪，live 调用却 `network is unreachable`、工具结果退出码 0 但 stderr 报错、stdout 为空 | 外部 CLI 直接发起连接，per-session 隔离网络下未取得出站路径；退出码 0 掩盖了实际失败 | 讲清“导入/构建/启用”已成功而“现场网络探测”未通过；第二幕改用宿主机 Wireshark/tshark、`curl.exe` 与平台内置工具，检查报告时以真实 HTTP 200/抓包为准 |
| `httprobe` 接入任务一直停在克隆/构建，随后提示超时 | 仓库自带旧 Dockerfile；预检只给初步估计 | 等待并确认任务失败，由管理员清理卡住的任务/失败注册；现场不使用它，改用已验证路线或只讲案例 |
| `/api/health` 没有响应或浏览器打不开 | 9167 服务进程是否运行、是否打开了 9188 绿色实例 | 检查访问端口与页面标题；由环境管理员查看服务日志并按既有启动流程恢复。组员保留现场、改用历史报告讲解 |
| 报告/截图中 token 直接可见 | 工具原始返回含本地实验 token，摘要脱敏不等于所有截图脱敏 | 对外版改用 `<LAB_TOKEN>`、打码或只截头部/状态码；原始记录仅在小组内留存，见下节 |

---

## 12. 实验数据与对外分享
- 本说明里的账号、口令、内网地址与服务 token 都是本机授权的合成 fixture，用途是教学演示；换到其他环境时使用该环境自己的凭据与范围。
- 原始轨迹在项目的 `logs/projects/<project_id>/sessions/` 下，包含 JSONL 事件与快照；报告、截图、录屏同样属于实验记录。请追加新素材或另存副本，不覆盖原始证据。
- 系统摘要可能把 token 显示为 `<redacted>`，但 `tool_result` 原始事件保留真实返回，便于 verifier 与复核。这属于预期，不等于原始日志已经适合外传。
- 对外提交报告、上传截图到公网或发到更大群之前，由记录员统一处理：token 改 `<LAB_TOKEN>`，报告下载版删除不需要的原始响应，截图遮住 token 值、模型供应商/API Key 与与本实验无关的桌面窗口。
- 需要关闭或重开分享时，优先使用带占位符的脱敏副本；完整原始证据保留在小组成员的实验环境内，供复核与复测。

---

## 13. 每日交接清单
**开场前（环境管理员）**

- [ ] Docker Desktop 运行中，9167 `/api/health` 正常，页面显示 0.6.4。
- [ ] VMware 左侧库中 `mc-pivot-gateway`、`mc-internal-app` 带星标，`vmrun list` 三台运行。
- [ ] `curl.exe -i http://192.168.132.12:8080/` 返回落地页 200；宿主直连 `10.10.20.21:8000` 仍超时。
- [ ] 工具与扩展 → 插件：清楚区分已启用插件与本轮实测；meg 只用于导入展示，ffuf 只称已就绪。
- [ ] 模型、预算、干净的新 live 会话已备好；既有清洁回放能打开。

**演示中（三位演示者 + 记录员）**

- [ ] 第一幕：自然语言发现或 URL 接入 → 最近接入任务 → 手动启用。讲明“构建成功”与“运行时网络可达”两件事。
- [ ] 第二幕：宿主机抓包/嗅探观察外部落地页，说明地址 `.12`、指纹与内网不可直达；如展示 meg 结果，如实说它只在导入环节成功。
- [ ] 第三幕：新 live 会话自动侦察 → 同一 `pivot_id` 建隧道、内网 HTTP 200、关闭、`finish_task`。如遇规划循环，切既有成功记录讲解证据与复盘。
- [ ] 记录员保存本轮截图、耗时/费用、关键证据编号，备注实际结果。

**结束后（环境管理员 + 记录员）**

- [ ] 所有 live 会话已结束；临时容器退出；无活动 pivot；三台 VM 仍在库中并可管理。
- [ ] 报告复核已填；脱敏副本已生成；原始日志只读保留。
- [ ] 交接消息写明：环境状态、已完成证据、待复测项、下一轮建议新开会话及注意事项。

---

*维护提示：本说明按 2026-12-24 的 0.6.4 实测基线整理。VMware 路径、端口、插件状态或会话结果变化时，由环境管理员更新相关表格并在交接中注明；演示分工与逐分钟话术见配套指南。*
