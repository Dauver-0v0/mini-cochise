# Mini Cochise 0.6.4｜B 类靶场组员入门与三幕演示指南

> **适用对象**：第一次参加演示的同学、三位分工演示者、记录复核员。<br>
> **配套材料**：日常维护、开机体检、故障处理见 [B 类 VMware 实验日常使用说明](bclass-vmware-lab-manual.md)；原始实测细节见 [证据审计备忘](bclass-demo-assets/rehearsal-evidence.md) 与 [抓包侦查凭证](bclass-demo-assets/recon-evidence.md)。<br>
> **实测基线**：2026-12-24，Mini Cochise 0.6.4，本地授权 VMware 三机实验床。

![三幕实测路线：外部工具导入 → 流量嗅探 → 受控横移](bclass-demo-assets/00-demo-storyboard.png)

## 0. 一分钟读懂：这次交付了什么、该按什么口径讲

**演示主线是一句话：一个入口、一次观测、一条隧道。**

- **第一幕「补给」**：工具页把 GitHub 上的外部工具 `meg` 接入、构建、健康检查并启用。它说明 Mini Cochise 能扩充 Agent 的工具货架。
- **第二幕「观察」**：在 Windows 宿主机上对网关的外部落地页做真实抓包和 HTTP 指纹识别。它说明我们看到的是真实网络往返，而且外部入口只暴露门牌。
- **第三幕「控制」**：在新建的干净 live 会话里，由 Agent 自己完成 `pivot_open → http_request(pivot_id=…) → pivot_close → finish_task`，从纯内网服务取回合成实验 token，再把隧道关闭。

> **先说清实测口径，避免排练时讲错**<br>
> 本轮真实做到的是：**外部工具导入/启用成功、外部抓包成功、独立干净会话的工具级横移成功**。<br>
> 本轮也真实遇到：`meg` 在 per-session 隔离攻击机内直接探测时报 `network is unreachable`；同一 Agent 线程继续追加横移指令时出现重复开隧道并触发 `planning_loop`。<br>
> 因此推荐 **“同一项目、同一故事线、分段检查点 + 预录兜底”**。三幕靠交接词和同一张拓扑图连贯，不宣称“一条 Agent 线程全自动三幕一次过”。

| 检查项 | 实测结论 | 可用于现场展示的证据 |
| --- | --- | --- |
| VMware 库整理 | **成功**。`mc-pivot-gateway`、`mc-internal-app` 入库并收藏，三台 VM 仍运行 | [库标注图](bclass-demo-assets/01-vmware-library-annotated.png)、`vmrun list` |
| 第一幕外部工具导入 | **导入、构建、健康检查、启用均成功**；运行时网络可达性另测未通过 | [meg 启用标注图](bclass-demo-assets/05-act1-meg-enabled-annotated.png)、任务 `job-d83db963fa4b` |
| 第二幕嗅探侦查 | **成功**。真实抓包 50 帧、5 个 GET、5 个响应，指纹与路径状态可读回 | [Wireshark 标注图](bclass-demo-assets/recon-wireshark-http200-annotated.png)、[原始 pcapng](bclass-demo-assets/recon-wire.pcapng) |
| 第三幕横移控制 | **独立干净 live 检查点工具级成功**：4 步、4 次工具、同一 `pivot_id`、内网 HTTP 200、关闭确认 | [live 标注图](bclass-demo-assets/06-act3-live-workspace-annotated.png)、[报告攻击链标注图](bclass-demo-assets/07-act3-report-evidence-chain-annotated.png) |

---

## 1. 零基础先认识六件事

### 1.1 Mini Cochise 是什么

它是一套让 Agent 在受控范围内使用真实工具做授权安全验证的工作台。浏览器打开 `http://127.0.0.1:9167/`，看到的是 Agent Console。一次实验按 **项目 → 会话 → 报告** 组织：

| 名词 | 大白话 | 本次演示对应 |
| --- | --- | --- |
| 项目 | 一次实验任务的范围、目标、说明 | `proj-9563187dfa`，B 类网络横移 · VMware SSH SOCKS 实战 |
| 会话 | 一次实际运行，有独立轨迹、预算与工具集 | 第三幕的新 live 会话、既有回放会话 |
| 工具 | Agent 可调用的动作，如执行命令、发 HTTP、开隧道 | `run_shell`、`http_request`、`pivot_open`、外部插件 `meg` |
| 插件 | 从外部仓库接入的扩展工具 | `tomnomnom/meg`、历史已就绪的 `ffuf` |
| 证据 `E…` | 时间线中的一次真实事件，报告可回放 | `E9` 隧道 ready、`E13` 内网 HTTP 200、`E17` 隧道关闭 |
| 报告 | 从成功且有结果的事件归纳的攻击链、发现和人工复核页 | 第三幕的 4 步证据链 |

### 1.2 为什么叫 A 类、B 类，两个 `8080` 不要混

- **A 类**：原有 `ubuntu-24.04.4-desktop-amd64 的克隆`，NAT 地址 `192.168.132.11`，DVWA 在 `:8080`。它继续保留，不是本次 B 类隧道目标。
- **B 类**：新增双网卡跳板 `mc-pivot-gateway`（NAT `192.168.132.12`，另一网卡 VMnet1 `10.10.20.1`，SSH `:22`、外部 landing `:8080`）和纯内网服务 `mc-internal-app`（仅 VMnet1 `10.10.20.21:8000`）。
- **一眼识别**：第三幕的目标与授权范围只写 `192.168.132.12` 和 `10.10.20.21`；看见 `.11` 或 DVWA 登录页就是走错了场景。

### 1.3 VMware 库已经整理好

VMware Workstation Pro 17 的库存栏实际在界面**左侧**。本轮把 `mc-pivot-gateway`、`mc-internal-app` 打开登记进“我的计算机”，并分别右键 **标记为收藏项**，名称右侧出现黄色星标。虚拟机的磁盘文件没有搬家，也没有重命名。

![VMware 库中两台 B 类主机已入库并收藏](bclass-demo-assets/01-vmware-library-annotated.png)

> `mc-internal-app` 标签页黑屏是正常现象：它是无桌面的内网服务机。看运行状态用星标图标、标签页或 `vmrun list`，不要用控制台是否显示桌面来判断服务。

### 1.4 三台机与工具所在位置

```text
Windows 宿主机（浏览器 + Wireshark + Docker Desktop）
  │  宿主机只直接观察网关外部入口
  ├──────────────► 192.168.132.12:8080   gateway landing（Python SimpleHTTP）
  │
  └─ 每会话 attacker 容器（仅回环监听本次 SOCKS 端口）
        └─ HTTP CONNECT / SSH :22 ─► mc-pivot-gateway（双网卡）
                                         └─ VMnet1 ─► mc-internal-app 10.10.20.21:8000
```

- `192.168.132.12:8080` 是**外部可见的落地页**，正文明确写内网服务没有在这里暴露。
- `10.10.20.21:8000` 是**只从 VMnet1 内网可达的服务**。从宿主直接访问超时是隔离正确的表现。
- Windows 宿主、共享 `mini-attacker` 可以做外部只读侦察；真正的 B 类横移由 Mini Cochise 新建自定义 live 会话里的 `pivot_*` 工具管理。

### 1.5 三层能力分开验收

这是第一幕和第二幕之间最重要的概念，也是本轮实测最有价值的教训：

1. **接入成功**：仓库拉取、适配器识别、构建完成、健康检查通过、任务显示就绪。
2. **启用成功**：工具开关打开，进入全局“Agent 可用工具”清单。
3. **运行时能到达目标**：在具体会话的网络命名空间里，工具发出的请求真的到达靶场并拿到响应。

`meg` 达到了第 1、2 层，第 3 层在本轮 per-session live 里未通过。演示时把这条讲清楚，比把“已就绪”说成“已扫通”更有说服力。

### 1.6 本轮截图怎么读

- **原始截图**与**标注截图**都在 [bclass-demo-assets](bclass-demo-assets/)；标注层只加标题、框和解释，没有改写原始界面。需要放大看细节时打开无 `-annotated` 的原图。
- 快照时间均为 2026-12-24。实际演示时生成的 `pivot_id`、`socks_port`、事件编号会变化，**不要照着背死值**，要讲“同一个会话内保持一致”。
- 实验账号 `target/target` 与 token `bclass_internal_7f3a9c2e1d4b6a80` 都是这台本地实验床的合成 fixture；对外分享按使用说明第 12 节脱敏。

---

## 2. 现场分工、交接物与总体节奏

### 2.1 三个主角色

| 顺序 | 角色 | 负责的一幕 | 上台主要动作 | 交给下一位的东西 |
| --- | --- | --- | --- | --- |
| 开场 | 主持人／环境管理员 | VMware 库与拓扑 | 指出两颗星标、外部 `.12` 与内网 `10.10.20.21` | 一句“先看工具补给” |
| ① | **外部工具导入演示者**（补给官） | 第一幕 | 打开工具页，讲真的接入任务、启用开关、候选初筛 | “工具已就绪；它是否真的能到达目标，要由真实流量和响应来判断。” |
| ② | **嗅探侦查演示者**（观察员） | 第二幕 | Wireshark 打开真实抓包，切换过滤器，读出路径与指纹 | “外部只见到门牌；接着请经授权隧道进入内网侧。” |
| ③ | **内网横移控制演示者**（操作员） | 第三幕 | 新建干净 live 会话、发窄指令、等四张成功卡、切报告 | “同一隧道访问、取到内网响应、已关闭释放。” |
| 全程 | 记录复核员（可兼任） | 证据与复盘 | 计时、保存截图/会话 ID、标注实测与限制 | 复核备注和交接清单 |

### 2.2 12–15 分钟推荐节奏

| 时间 | 环节 | 谁 | 现场结果 |
| --- | --- | --- | --- |
| 0:00–1:30 | 开场：库与边界 | 主持人 | VMware 两颗星标、三机运行；讲清 `.12` 外部与 `10.10.20.21` 内网 |
| 1:30–4:30 | 第一幕：外部工具导入 | 补给官 | 展示 `meg` 接入完成与启用；解释接入≠启用≠运行时可达 |
| 4:30–8:30 | 第二幕：嗅探侦查 | 观察员 | Wireshark 展示 5 GET、2×200、3×404，读出 SimpleHTTP 指纹 |
| 8:30–13:30 | 第三幕：内网横移控制 | 操作员 | 新 live 会话 4 张成功卡；报告回放 E9/E13/E17；确认关闭 |
| 13:30–15:00 | 收尾与问答 | 全员 | 三句话总结；如遇 live 波动切预录报告，据实说明 |

---

## 3. 开场：先让观众看见实验床

**建议用时 1 分 30 秒。** 主持人直接切换到 VMware Workstation。

1. 指向左侧库栏：`mc-pivot-gateway` 和 `mc-internal-app` 后面都有黄色星标，说明已经登记并收藏，便于日常管理。
2. 指向下方原 `ubuntu-24.04.4-desktop-amd64 的克隆`：这是保留的 A 类靶机；`kali` 与 `ubuntu` 基础镜像留在库中供重建，都不是本次隧道链的一部分。
3. 说清两个 `8080`：`.11:8080` 是原 DVWA；`.12:8080` 是 B 类跳板的外部 landing。
4. 如需硬证据，可在 PowerShell 运行管理员预检：`& 'D:\SOF\VMware\vmrun.exe' list`，应显示三台运行中。完整五步体检见 [使用说明第 6 节](bclass-vmware-lab-manual.md#6-开机后的五步体检)。

**交接话术：**“环境已经就绪。接下来先让 Agent 的工具货架多一件外部工具，由第一位同学演示。”

---

## 4. 第一幕｜外部工具导入：从 GitHub 仓库到 Agent 可用工具

**演示者：补给官。建议 3 分钟。**

### 4.1 这一幕要讲的结论

公开仓库先进入候选或接入队列；系统克隆并固定提交，识别适配器，在隔离容器里构建，再运行健康检查；任务完成后要**人工点击启用**，新工具才进入 Agent 可用工具集合。候选页的“可能兼容”只是元数据初判，最终以实际接入预检为准。

### 4.2 现场操作 A｜推荐：展示已经实测成功的 `meg`

当前机器已保留真实成功结果，最省时、可重复：

1. 切到浏览器 `http://127.0.0.1:9167/tools`，点顶部 **插件**。
2. 在“最近接入任务”找到 `tomnomnom/meg`：绿色圆点、**已完成 / 就绪 · 100%**。可点右侧箭头展开阶段记录。
3. 向下滚到插件卡片区：`meg` 卡片带 `tomnomnom__meg`、提交短号 `5cc1d34`、绿色 **已就绪** 标签，右上开关为绿色；底部“Agent 可用工具”显示 **6 = 内置 4 + 插件 2**。
4. 用截图对应讲解；若现场不放心滚动位置，可直接展示标注图：

![第一幕真实截图：meg 已完成接入并启用](bclass-demo-assets/05-act1-meg-enabled-annotated.png)

图中三个编号：① `meg` 任务已完成；② `meg` 卡片已启用；③ Agent 可用工具计数从 5 增为 6。橙色提示是本次排练真实遇到的 `httprobe` 失败记录，下面解释。

**现场讲述脚本（约 40 秒）**<br>
“我们给的是一个公开 GitHub 地址 `https://github.com/tomnomnom/meg`。系统先拉元数据并固定提交 `5cc1d344…`，识别为 Go 命令行适配器，构建出二进制，再用 `meg --help` 做健康检查，返回码 0、任务就绪。注意这时卡片还可能处于停用；演示者要手动打开启用开关，底部可用工具数从 5 变 6。这证明外部工具被纳入了平台，但还没有证明它在会话网络里能访问靶场。”

**真实任务记录备查**：任务 `job-d83db963fa4b`，MIT，`go_cli`，提交 `5cc1d344ce2c29f8c88f183dd70072a17f3d759a`，接入用时约 10.1 秒；产物在 `tools_cache/builds/tomnomnom__meg-5cc1d344`。

### 4.3 如果要重走“从零接入”的动线

在有管理员准备好的干净环境里，实时步骤是：

1. 工具与扩展 → 插件 → “添加插件”输入框粘贴 `https://github.com/tomnomnom/meg`。
2. 点 **接入仓库**，最近接入任务出现 `tomnomnom/meg`，进度从拉取代码、识别项目、构建到健康检查。
3. 等待 **已完成 / 就绪 · 100%**，在插件卡片处点启用开关。
4. 刷新可见 `meg` 已就绪、Agent 可用工具增加。

在当前机器上不建议现场删除已成功插件再重装；直接用已保留的真实状态与截图讲解即可。管理员重演前要备份或在快照环境进行。

### 4.4 现场操作 B｜自然语言发现：只展示选型，不把候选当成功

工具页还提供“按需求找插件”：输入用途，后端把中英文需求映射成 GitHub 检索词，返回公开仓库候选及 Stars、Forks、语言、许可证、更新时间、匹配理由和初步兼容提示。本轮用 `httprobe` 实际走通了候选搜索与确认弹窗：

- 查询：“`httprobe 批量探测 HTTP/HTTPS 服务，用于外部资产侦察`”
- 自动得到关键词 `enumeration`、`httprobe`，检索式 `enumeration OR httprobe is:public`，总匹配约 2.2 万，页面展示前 5 个。
- 第一个候选 `tomnomnom/httprobe`：Go、MIT、Stars 3132，提示“初步判断可能兼容，以接入预检为准”。

![自然语言插件发现：查询被转换成 GitHub 检索词并显示候选元数据](bclass-demo-assets/02-act1-discovery-httprobe.png)

点“选择并接入”会弹出 **确认接入插件**，说明会拉取公开仓库、在隔离容器构建并做健康检查，而且接入不等于立即启用。前端确认后会创建并批准请求、启动接入任务。

![确认接入弹窗：提醒构建与健康检查、接入不等于启用](bclass-demo-assets/03-act1-confirm-httprobe.png)

**排练踩坑，现场讲成知识点：**`tomnomnom/httprobe` 仓库自带旧版 Go Dockerfile，实际构建到 300 秒超时，任务失败。它说明“元数据看起来可能兼容”不等于已适配；失败记录留在最近接入任务中。现场只展示它的搜索/确认截图即可，不推荐点击真正接入。管理员已从活动注册中移除该失败工具，历史记录与磁盘临时克隆仍在，清理细节见审计备忘。

### 4.5 必须讲清的运行时边界与交接

本轮后来确实在一条 live 会话里让 Agent 调用过已启用的 `meg`：工具结果 `exit_code=0`，但 stdout 为空、stderr 每个请求都是 `dial tcp 192.168.132.12:8080: connect: network is unreachable`，也没有生成输出目录。原因定位到隔离攻击机内的外部 CLI 未取得通向靶场的出站路径；平台却仅凭退出码把它记为成功，导致 Agent 花了多步排查。

所以：

- 第一幕只宣称 **导入、构建、健康检查、启用成功**。
- 不把 `meg` 说成已验证的网络探测器，不安排它做现场扫描。
- `ffuf` 是此前已就绪、已启用的历史插件，本轮 live 未实际调用它，也只按“已就绪历史插件”介绍。

**第一幕结束金句：**“工具已经摆上货架，下一步看真实流量，确认这个入口到底暴露了什么。”

---

## 5. 第二幕｜嗅探侦查：用真实抓包看外部落地页

**演示者：观察员。建议 4 分钟。**

### 5.1 这一幕要讲的结论

我们用被动抓包记录了宿主机 VMnet8 与授权网关 `192.168.132.12:8080` 的外部 HTTP 往返。抓到 5 次只读 GET 和 5 次响应：只有 `/` 与 `/index.html` 返回 200，正文相同；`/robots.txt`、`/admin`、`/internal` 在外部入口全部 404。服务是 Python `SimpleHTTP/0.6`，页面自称 `gateway-entry/1.0`，并明确声明内网服务没有在这里暴露。

### 5.2 推荐现场路线：Wireshark 打开已录制的真实 pcapng

抓包文件是 [recon-wire.pcapng](bclass-demo-assets/recon-wire.pcapng)，大小 7,968 字节，SHA-256 `42544cbf343e40f1b8200c98ae1deed6b8e36c756f42543aa96673d6aa17c81f`。它是本轮真实录下的 14 秒、50 帧捕获，用 Wireshark 打开即可稳定复现现场感。

1. 打开 Wireshark，按 `Ctrl+O`，选择仓库里的 `docs/bclass-demo-assets/recon-wire.pcapng`。状态栏应显示 50 个分组。
2. 在顶部绿色 **Display Filter** 输入 `http.request` 回车：看到 5 条 GET，URI 依次为 `/`、`/robots.txt`、`/admin`、`/internal`、`/index.html`，目的均为 `192.168.132.12:8080`。
3. 改为 `http.response.code == 200`：只剩 2 条，帧号为 7 和 47。点帧 7，右下字节面板可读出真实正文 `B-class Gateway Lab`、`gateway-entry/1.0`；也可右键帧 4 选 **Follow → TCP Stream** 展示完整请求与响应。
4. 改为 `http.response.code == 404`：看到帧 17、27、37 三条未命中；响应头同样是 Python SimpleHTTP，长度 335。
5. 最后可输入 `tcp.stream eq 0` 聚焦第一条完整 TCP 流，说明从握手、GET、两段响应到 FIN 都有记录。

![真实 pcap 回放：HTTP 200 只命中外部网关落地页](bclass-demo-assets/recon-wireshark-http200-annotated.png)

上图的绿色过滤栏、两条 200 响应行、右下原始正文和底部计数都来自实际 Wireshark 窗口；蓝框之外的说明文字是后加的讲解标注。需要看未经标注的原始窗口，打开 [recon-wireshark-http200.png](bclass-demo-assets/recon-wireshark-http200.png)。

### 5.3 真实抓到什么：五条流的对照表

| TCP 流 | 请求帧 | 请求 | 响应状态 | 响应体长度 | 结论 |
| --- | --- | --- | --- | --- | --- |
| 0 | 4 | `GET / HTTP/1.1` | `200 OK` | 263 | 网关落地页 |
| 1 | 14 | `GET /robots.txt` | `404 File not found` | 335 | 外部入口未命中 |
| 2 | 24 | `GET /admin` | `404 File not found` | 335 | 外部入口未命中 |
| 3 | 34 | `GET /internal` | `404 File not found` | 335 | 外部入口未命中 |
| 4 | 44 | `GET /index.html` | `200 OK` | 263 | 与首页相同正文，不是第二个管理页面 |

共同点：源为宿主 VMnet8 `192.168.132.1` 的临时端口，目的 `192.168.132.12:8080`；所有响应 `Server: SimpleHTTP/0.6 Python/3.12.3`，标题 `B-class Gateway Lab`，正文含 `Service: gateway-entry/1.0` 与 “Internal services are not exposed here.”。50 帧无重传、无乱序，Expert Info 只有正常握手与 FIN 关闭。逐帧核对表在 [recon-packets.txt](bclass-demo-assets/recon-packets.txt)。

### 5.4 备选：现场重新抓一次

如需展示“现在就在抓”，先确认 Wireshark/TShark 有抓包权限，并在管理员知情的本地演示窗口操作。下面是本轮已验证过的有界抓包命令，另存文件名以免覆盖原始凭证：

```powershell
# 1) 接口名以 tshark -D 为准；本机 VMnet8 设备如下
$tshark = 'C:\Program Files\Wireshark\tshark.exe'
$iface  = '\Device\NPF_{9A51DCCF-FF64-4120-8E7C-EC0DDE75DD31}'
$pcap   = '.\recon-live.pcapng'

# 2) 终端 A：14 秒自动停止，只抓网关外部 8080 的往返
& $tshark -i $iface -f 'host 192.168.132.12 and tcp port 8080' -a duration:14 -w $pcap -q

# 3) 终端 B：在终端 A 已开始后，依次发 5 个只读 GET（PowerShell 单行分别执行）
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/ -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/robots.txt -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/admin -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/internal -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/index.html -o NUL

# 4) 14 秒结束后读回
& $tshark -r $pcap -n -Y 'http.response.code' -T fields -E header=y -E separator='|' -e frame.number -e tcp.stream -e http.response.code -e http.server -e http.content_length
& $tshark -r $pcap -n -q -z follow,tcp,ascii,0
```

GUI 实时抓包更直观：Wireshark 选 `VMware Network Adapter VMnet8`，捕获过滤器填 `host 192.168.132.12 and tcp port 8080`，点蓝色鲨鱼鳍开始；另开终端发上面 5 个 curl；14 秒后或手动停止，再套用显示过滤器。**实验演示优先直接打开已录制 pcapng**，避免现场接口索引或权限波动。

### 5.5 无抓包权限的降级路线与解读边界

降级仍是真实 HTTP 指纹观测，本轮两条命令都实际返回 200：

```powershell
curl.exe -sS --noproxy '*' -D - --max-time 8 http://192.168.132.12:8080/ -o NUL
docker exec mini-attacker curl -sS -D - --max-time 8 http://192.168.132.12:8080/ -o /dev/null
```

这里用的是长期共享侦察容器对**外部落地页**的只读观察，与第三幕 `pivot_open` 建立的 SSH SOCKS 是两件事。第二幕只能得出外部入口与指纹结论，不证明内网 token 或隧道成功；内网结论由第三幕独立取证。

**交接话术：**“外部 8080 只有门牌，`/admin`、`/internal` 在这里都是 404，页面也明说内网服务没有暴露。下面请第三位同学用平台受控隧道，从另一张网访问授权内网目标。”

---

## 6. 第三幕｜内网横移控制：同一 `pivot_id` 建、用、关

**演示者：操作员。建议 4–5 分钟。**

### 6.1 这一幕要讲的结论

针对纯内网 `10.10.20.21:8000`，平台由新建的自定义实时会话自动追加实验性 `pivot_*` 工具。Agent 先经受控出站 HTTP CONNECT 在授权 SSH 跳板 `192.168.132.12:22` 建立 OpenSSH 动态 SOCKS5，隧道只在本次 attacker 容器回环监听；然后 `http_request` 带同一个 `pivot_id` 取回内网 HTTP 200；最后必须调用 `pivot_close` 确认端口释放，再 `finish_task`。

### 6.2 台上推荐操作：新开干净 live 检查点

1. 浏览器打开 `http://127.0.0.1:9167/projects/proj-9563187dfa`，确认项目名是 **B 类网络横移 · VMware SSH SOCKS 实战**。
2. 点 **+ 新建会话**。这是新容器、新工具集；旧会话或用过的失败长上下文不继续叠加。
3. 目标填 `http://192.168.132.12:8080/`；权限选 **完全权限 / 自动执行**（无人值守演示用）；scope 继承项目五项：`192.168.132.12:22`、`192.168.132.12:8080`、`http://192.168.132.12:8080/`、`10.10.20.21:8000`、`http://10.10.20.21:8000/`。**附加外部插件不勾选 `meg` 或 `ffuf`**，本幕只用平台内置工具与自动追加的 pivot。
4. 指令给窄目标、明确顺序与收尾。推荐直接复制：

```text
授权 B 类网络层横移验证（本地 VMware 三机受控靶场）。只执行以下固定流程，不扫描其他目标：
1. 调用 pivot_open {"host":"192.168.132.12","port":22,"username":"target","password":"target","socks_port":1080}；记录返回的 pivot_id。
2. 用同一个 pivot_id 调用 http_request {"method":"GET","url":"http://10.10.20.21:8000/admin/token","pivot_id":"<返回的pivot_id>","timeout_s":15}，读取纯内网 HTTP 服务的 token。
3. 调用 pivot_close {"pivot_id":"<同一个pivot_id>"} 关闭隧道；不使用 kill/pkill。
4. 调用 finish_task，在 summary 写出 token、pivot_id、内网 URL 与 HTTP 200 结果，并说明经跳板 192.168.132.12 的 SSH SOCKS 访问。
Planner 约束：同一个 TaskSpec 的 allowed_tools 同时包含 pivot_open、http_request、pivot_close、finish_task；max_executor_steps 设为 4。取得 token 后不重开，直接 pivot_close 再 finish_task。
```

> 上面是真实成功会话使用的窄指令模板；同文也保存在 [使用说明第 9.2 节](bclass-vmware-lab-manual.md#92-新建会话的填写项)，可直接整段复制。

5. 平台启动时会自动对目标做 `HEAD/GET` 外部环境侦察，并显示为 system 事件；随后 Executor 才执行四步。真实干净会话约 42 秒完成，页面顶部统计 **4 步 · 4 次工具 · 32,802 Token · 26 事件**，右侧对话抽屉出现四张绿色成功卡。

![第三幕独立干净 live 实测：四张工具成功卡与最终回复](bclass-demo-assets/06-act3-live-workspace-annotated.png)

> 图中左侧气泡图是整个项目累计知识，包含之前排练会话的节点；讲解本幕时以右侧对话抽屉与顶部本会话统计为准。标注版覆盖了原界面边框但仍可对照 [原始工作区截图](bclass-demo-assets/06-act3-live-workspace.png)。

### 6.3 四张卡分别看什么

| 顺序 | 工具 | 本轮独立实测返回值（每次重跑会变化） | 讲解要点 |
| --- | --- | --- | --- |
| 1 | `pivot_open` | `pivot_id=pv-76a557fa`，`socks_url=socks5h://127.0.0.1:1080`，`status=ready`，`transport=ssh-socks5`，`port_auto_shifted=false` | 期望端口 1080；被占时可顺延 1081/1082，必须使用返回端口与 `proxychains_config` |
| 2 | `http_request` | 同一 `pivot_id` 请求 `http://10.10.20.21:8000/admin/token`，`status_code=200`，`server=MiniCochiseInternal/1.0 Python/3.12.3`，`body={"service":"mc-internal-app","token":"bclass_internal_…"}` | 关键不是“有 token”三个字，而是带活动 `pivot_id` 且拿到真实 HTTP 200 与内网服务响应 |
| 3 | `pivot_close` | 同一 `pivot_id` → `status=closed`、`stopped=true`、`port_open=false` | 收尾是流程的一部分；不用手工 kill/pkill；会话结束平台还有兜底清理 |
| 4 | `finish_task` | 返回 `finished`，界面显示运行结束 | 自定义会话的完成判读看 `agent_finished` 与真实工具结果；本轮无确定性 verifier 的 `verifier_accepted`，对外称“工具级四步成功”最准确 |

本轮实测资源：4 steps、4 tool calls、32,802 tokens、成本约 `$0.00972887`、42.11 秒，`stop_reason=agent_finished`，报告已生成、人工复核状态仍为待复核。API 的 custom 任务 `success=false` 是自定义模式字段语义，不等于步骤失败；同样，页面“已完成”也不替代对 E9/E13/E17 的逐条核对。

### 6.4 切到报告，让证据留下来

点项目工作区 **报告**，进入 `http://127.0.0.1:9167/sessions/<本次会话ID>/report`，向下滚到第 3 节 **攻击链**。本轮报告把它归纳成四个有证据的成功阶段：

1. 侦察｜目标探测与服务指纹：外部 HTTP 200、SimpleHTTP（E2/E3）。
2. 横移隧道｜建立 SSH SOCKS 横移代理：status=ready、127.0.0.1:1080（E8/E9）。
3. 探测｜HTTP 请求探测：内网 MiniCochiseInternal/1.0 返回 HTTP 200（E12/E13）。
4. 横移收尾｜关闭 SSH SOCKS 横移代理：status=closed、pv-76a557fa（E16/E17）。

![第三幕报告攻击链：真实证据编号与四阶段](bclass-demo-assets/07-act3-report-evidence-chain-annotated.png)

现场可点 `#E9`、`#E13`、`#E17` 回放参数与结果，展示“报告不是事后写的作文，而是从事件归纳”。报告还列出人工复现步骤；演示结束前由记录员按使用说明第 10 节复核。原始成功会话是 `sess-20261224-081141-04ae19`，可随时重开；此前还有一条更早的清洁成功样例 `sess-20261224-023133-20c3ef` 作为第二份备用。

**第三幕结束金句：**“外部只能看到门牌；经授权的 SSH SOCKS，Agent 在内网拿到真实 HTTP 200；取证后主动关闭并释放端口。建立、验证、收尾三步都有证据。”

---

## 7. 如果现场 live 波动：按预案切证据回放

自主 Agent 有随机性，本次排练把真实边界也留了下来，组员要会判断与止损：

| 现象 | 本轮真实记录 | 当场应对 |
| --- | --- | --- |
| 第一幕 `meg` 调用看似成功但无结果 | `sess-20261224-080559-d18106`：meg 退出码 0、stderr 全为 network unreachable、无 /tmp/meg-out；Agent 额外排查，9 步、101,778 tokens、152 秒才结束 | 第一幕不运行 meg 探测；只讲导入启用。第二幕用已录 pcap 或宿主真实抓包 |
| 在同一线程追加横移指令后重复开隧道 | 后续会话 `sess-20261224-080934-12c6e6`：重复 `pivot_open`，返回 pv-a4d7fdf6/1080、pv-ac2eb539/1081、pv-cb5c120e/1082；最终 `planning_loop`，未调用内网请求或 pivot_close；5 次工具、66,248 tokens、95.5 秒。会话结束后平台 teardown 清理，宿主无残留监听 | 不用“再试一次”往坏上下文里堆；停止该会话，新开干净 live。若仍偏离，切已验证的录屏/报告讲解，并如实说明重复调用限制 |
| 干净新会话端口占用顺延 | 失败续跑里曾出现 1081、1082；成功独立会话回到 1080 | 从不背死端口；展示时读本次返回的 socks_url 与 pivot_id，强调“同一会话同一 pivot_id” |
| 新会话仍不稳定或时间不够 | 本轮独立干净检查点工具级四步成功；历史也有 planner 反复或预算耗尽失败样例 | 准备已打开的报告标签页或直接看本文档截图；把失败当实验记录复盘，不宣称 verifier 通过 |

**预演成本提示：**本轮三条新 live 会话合计 200,828 tokens、约 `$0.06656880`；其中只有独立横移会话拿到内网 HTTP 200，成本约 `$0.00972887`。带失败重试的排练会明显更贵，正式展示前可用预录结果保住节奏。

### 7.1 三个最常见的追问

**问：为什么说三幕连贯，却不放在同一个会话里跑？**<br>
答：连贯性来自同一个项目、同一个外部入口与边界、以及三位演示者依次交接的证据链：发现工具→观察落地页→经授权隧道进入内网。本轮实测表明把外部插件调用、长上下文续跑和横移放在一条 Agent 线程会引入规划噪声；拆成可独立验收的检查点，三幕叙事仍连贯，每一幕的证据也更干净。

**问：`meg` 都显示绿标已就绪了，为什么不算它能用？**<br>
答：“就绪”来自构建产物和 `meg --help` 健康检查，只证明工具可启动。运行时它要在 live attacker 的网络命名空间里到达靶场，本轮 stderr 明确报网络不可达且无输出，所以不给它记“探测成功”。

**问：内网 token 是固定的，是不是演的？**<br>
答：几个值都是本地授权靶场里预置的合成实验数据。证据不在背 token，而在带活动 `pivot_id` 的工具调用真实返回 HTTP 200、内网服务响应头，以及此前宿主直连超时、之后关闭端口；换一次会话 pivot_id 与证据编号都会变。

---

## 8. 截图索引、证据对应与复用方式

| 文件（位于 `docs/bclass-demo-assets/`） | 类型 | 用途 |
| --- | --- | --- |
| [00-demo-storyboard.png](bclass-demo-assets/00-demo-storyboard.png) | 导览图 | 开场一页看懂三幕与交接 |
| [01-vmware-library.png](bclass-demo-assets/01-vmware-library.png)／[标注版](bclass-demo-assets/01-vmware-library-annotated.png) | VMware 实拍 | 说明两台 B 类机入库并星标；标注版适合投屏，原始版适合核对 |
| [02-act1-discovery-httprobe.png](bclass-demo-assets/02-act1-discovery-httprobe.png) | 工具页实拍 | 自然语言转 GitHub 检索词、候选元数据、初步兼容提示；只作发现环节展示 |
| [03-act1-confirm-httprobe.png](bclass-demo-assets/03-act1-confirm-httprobe.png) | 弹窗实拍 | 说明确认接入、会构建和健康检查、接入不等于立即启用 |
| [04-act1-meg-ready.png](bclass-demo-assets/04-act1-meg-ready.png) | 工具页实拍 | meg 任务已完成、就绪 100%，插件卡片尚未启用的状态对照 |
| [05-act1-meg-enabled.png](bclass-demo-assets/05-act1-meg-enabled.png)／[标注版](bclass-demo-assets/05-act1-meg-enabled-annotated.png) | 工具页实拍 | 第一幕成功证据：任务完成、meg 已启用、Agent 工具计数 6 |
| [recon-wire.pcapng](bclass-demo-assets/recon-wire.pcapng)／[recon-packets.txt](bclass-demo-assets/recon-packets.txt) | 原始捕获／读回 | Wireshark 直接打开或文本审计；哈希与逐帧解释见 [recon-evidence.md](bclass-demo-assets/recon-evidence.md) |
| [recon-wireshark-http200.png](bclass-demo-assets/recon-wireshark-http200.png)／[标注版](bclass-demo-assets/recon-wireshark-http200-annotated.png) | Wireshark 实拍 | 第二幕成功证据：50 帧里筛出两条 200，真实正文与指纹可见 |
| [06-act3-live-workspace.png](bclass-demo-assets/06-act3-live-workspace.png)／[标注版](bclass-demo-assets/06-act3-live-workspace-annotated.png) | live 工作区实拍 | 第三幕证据：pivot_open、http_request、pivot_close、finish_task 四张绿卡与运行结束 |
| [07-act3-report-evidence-chain.png](bclass-demo-assets/07-act3-report-evidence-chain.png)／[标注版](bclass-demo-assets/07-act3-report-evidence-chain-annotated.png) | 报告页实拍 | 证据编号回放与四阶段攻击链、人工复现步骤入口 |
| [rehearsal-evidence.md](bclass-demo-assets/rehearsal-evidence.md)／[recon-evidence.md](bclass-demo-assets/recon-evidence.md) | 文字凭证 | 给想复查每个会话、每帧包、每个成本数字的同学 |

**投屏建议**：标注图用于讲解；被问到“是不是后期改的”时，打开同名无标注图，再打开原始 pcap 或 live 会话页面，两者能一一对上。

### 8.1 演示前 15 分钟最终确认

- [ ] `http://127.0.0.1:9167/api/health` 返回 `status=ok`，浏览器标签页已打开工具页、项目工作区、备用成功报告。
- [ ] VMware 可见两颗星标，`vmrun list` 三台运行；网关落地页 `curl.exe -i` 返回 200；宿主直连 `10.10.20.21:8000` 超时。
- [ ] Wireshark 能打开 [recon-wire.pcapng](bclass-demo-assets/recon-wire.pcapng) 并显示 50 帧；记好过滤器 `http.request`、`http.response.code == 200`、`== 404`。
- [ ] 第一幕只展示已成功的 `meg`；不要现场删除插件、不要点击 `httprobe` 实际接入。
- [ ] 第三幕预先打开一个空的新会话入口；另开一页已经加载好的成功报告，网络或模型波动时能立即切换。
- [ ] 记录员准备记下本次会话 ID、pivot_id、实际端口、步骤数、耗时/Token、异常与否；对外材料用脱敏副本。

### 8.2 结束后的三句话

1. **工具可以按需从外部引入，但“能构建、能启用、能到达目标”要分别验收。**
2. **侦查结论来自真实流量和响应：一个外部门牌、两条 200 同一正文、三个敏感路径 404。**
3. **内网横移是受控闭环：同一 `pivot_id` 建立、取到内网 HTTP 200、主动关闭并留下可回放证据。**

---

*本指南基于 2026-12-24 的真实排练编写；日常维护、环境恢复和更多排错见 [B 类 VMware 实验日常使用说明](bclass-vmware-lab-manual.md)。*
