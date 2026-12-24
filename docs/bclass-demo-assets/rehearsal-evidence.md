# B 类三幕演示实测证据备忘

> 审计时间：2026-12-24 16:14–16:20（Asia/Shanghai）。本文是证据审计子任务的只读核对结果；事件时间戳按 API 返回的 UTC 原样引用。除本文件外未改动产品代码、配置、VM、Git 或其它文档。
>
> 结论先行：**外部工具导入成功、内置工具的外部 HTTP 指纹成功、独立 live 横移成功；但新排的“meg 嗅探”没有打通，接在同一线程的横移续跑也因规划循环失败。不能把本轮写成“同一条 live 会话三幕全部成功”。**

## 1. 一眼结论矩阵

| 项目 | 实测结论 | 可写进讲稿的表述 | 不能写成 |
| --- | --- | --- | --- |
| VMware 入库/收藏 | **成功**：三台运行；gateway、internal 已入库并收藏，原 target clone 仍在 | 库中可按名称区分两台 B 类 VM | 不要声称重命名或替换了原 clone |
| `meg` 导入 | **成功**：`job-d83db963fa4b` completed/ready，100%，10.141 s；当前 `ready + enabled` | 现场可演示 GitHub 仓库接入、编译、`--help` 健康检查、手动启用 | 不能写“meg 已能穿过会话沙箱探测靶机” |
| `ffuf` | **既有且就绪**：`ready + enabled + healthcheck_passed` | 可作为已接入工具状态的前置样例 | 本轮 new live 会话没有实际调用 `ffuf`，不要写成现场用它扫出了结果 |
| `httprobe` 导入 | **失败，仅作踩坑**：`job-98d9ea5953f5` failed；构建挂起，超时记录 300 s，任务总 elapsed 486.75 s | “旧式 Dockerfile 在这个环境里没有跑通，所以正式演示选经过实测的仓库” | 不能展示为成功；不能把猜测当成已证实根因 |
| live A 嗅探尝试 `sess-…080559-d18106` | **部分成功**：外部入口指纹、`curl` 状态由内置工具拿到；`meg` 调用报 `network is unreachable` | “侦察有结果，但结果归功于内置 `http_request` / `run_shell`” | 不能写“meg 探测成功”或“完整第一幕成功” |
| live A 的 follow-up `sess-…080934-12c6e6` | **失败**：三次 `pivot_open`、两次 `pivot_status`，从未请求内网，`planning_loop` | 可作为“为什么 live 演示要设检查点和兜底”的真实案例 | 不能写“同一线程完成横移”；该续跑没有 `pivot_close`，不能说它主动收尾成功 |
| 独立 live B `sess-…081141-04ae19` | **工具级四步成功**：open→经该 pivot 请求内网 HTTP 200→close→finish | 可作横移主证据：`pv-76a557fa`，1080，真实内网 token | `success=false` 是 custom 模式字段；不等于失败，也不能说拿到了确定性 verifier 的 `verifier_accepted` |

## 2. VMware 库与运行态

只读执行 `D:\SOF\VMware\vmrun.exe list`（2026-12-24 16:14 左右）：

```text
Total running VMs: 3
F:\VM\新建文件夹\ubuntu-24.04.4-desktop-amd64 的克隆.vmx
F:\VM\mc-b-lab\gateway\mc-pivot-gateway.vmx
F:\VM\mc-b-lab\internal\mc-internal-app.vmx
```

只读核对 `%APPDATA%\VMware\inventory.vmls`（本机写入时间 2026-12-24 15:38:47）：

- `vmlist10`：`F:\VM\mc-b-lab\gateway\mc-pivot-gateway.vmx`，DisplayName=`mc-pivot-gateway`，**IsFavorite=TRUE**。
- `vmlist11`：`F:\VM\mc-b-lab\internal\mc-internal-app.vmx`，DisplayName=`mc-internal-app`，**IsFavorite=TRUE**。
- `vmlist9` 仍是原 `F:\VM\新建文件夹\ubuntu-24.04.4-desktop-amd64 的克隆.vmx`，DisplayName 为原“ubuntu-24.04.4-desktop-amd64 的克隆”，**IsFavorite=FALSE**，仍保留且运行。
- `preferences.ini` 记录 `tab3.file=mc-pivot-gateway.vmx`、`tab4.file=mc-internal-app.vmx`；两 VM 同时仍在 `vmrun` 运行清单中，说明入库没有停掉它们。

界面取证截图：[01-vmware-library.png](01-vmware-library.png)（同目录，VMware 主窗口 1484×915 截图）。实际停靠的是窗口**左侧**“库”栏：可见新增两个条目及黄色收藏星标，`mc-internal-app` 名称完整且处于选中态，`mc-pivot-gateway` 因栏宽尾部略被截断；完整 DisplayName 以 `inventory.vmls` 为准。原有条目仍在，前几行旧名称同样因栏宽截断。

## 3. 外部工具导入

### 3.1 `meg`：本轮成功样例

- 任务：`job-d83db963fa4b`，`POST /api/tools/from-github` 以 `https://github.com/tomnomnom/meg` 提交；无待批请求，手工 URL 接入直接创建任务。
- API `/api/tools/onboarding/job-d83db963fa4b`：`completed / ready / 100%`，`elapsed_s=10.141`；`started_at=2026-12-24T08:01:45.783457Z`，`finished_at=2026-12-24T08:01:55.925715Z`，`error=""`。
- 仓库：`https://github.com/tomnomnom/meg`，commit `5cc1d344ce2c29f8c88f183dd70072a17f3d759a`，license **MIT**，默认分支 `master`。
- 适配：`go_cli`，`entrypoint=meg`，`capabilities=["cli"]`，`runtime_image=alpine:latest`，`timeout_s=30`。
- 阶段日志（API 与 `tools_cache/jobs/job-d83db963fa4b.json` 一致）：读取 metadata license=MIT branch=master → git clone exit=0 → 固定 commit → detected adapter=go_cli capabilities=cli → `docker run … --network bridge … go build`，下载 `github.com/tomnomnom/rawhttp` → `docker run … --network none … meg --help` 健康检查输出用法 → ready。
- 产物：`tools_cache/builds/tomnomnom__meg-5cc1d344/meg`，本机观察 8,642,415 bytes；克隆在 `tools_cache/repos/tomnomnom__meg-5cc1d344`。
- 当前 `/api/tools` 与 `tools_cache/registry.json`：`status=ready`，`enabled=true`，`healthcheck_passed=true`，`ready_to_enable=true`。**健康检查只证明 `--help` 可运行，不证明它能联网访问靶场。**
- 备注：磁盘的 job JSON 是完成时快照，manifest 里仍可能显示 `metadata_only/enabled=false`；启用后的权威状态看内存 API 和 registry，当前为 `ready/enabled=true`，`agent_tools` 已含 `meg`。

### 3.2 `ffuf`：既有可用工具（不是本轮新导入）

- `GET /api/tools`：id `ffuf__ffuf`，`ready`、`enabled=true`、`healthcheck_passed=true`；仓库 `https://github.com/ffuf/ffuf`，commit `8d65e0373e5f223530174e5694285af849770078`，license MIT，`go_cli`，能力 `cli/web-fuzzing/scanning/http/proxy`。
- 历史任务 `job-9baf837aa002`：completed/ready/100%，elapsed 15.532 s，2026-12-19T13:34:17Z→13:34:33Z；磁盘 manifest 同样为完成时快照。当前 `planner_tools` 同时含 ffuf、meg。
- 本轮新 live A/B 的 tool_call 里均**没有** `ffuf`；只能写“既有状态就绪”，不要补写调用战果。

### 3.3 `httprobe`：失败踩坑，不是成功案例

- 尝试：自然语言搜索返回 `tomnomnom/httprobe` 候选并确认接入，生成请求 `req-fbf50c1b3214`，任务 `job-98d9ea5953f5`。
- 仓库 `https://github.com/tomnomnom/httprobe`，commit `0745f649beb01c3cf712e0c52f9760d8a92cfdc2`，MIT；仓库带 Dockerfile，因此检测为 `dockerfile`（不是本机缓存的 `go_cli` 路径），能力 `cli/http`，entrypoint `/httprobe/httprobe`。
- 实际日志仅到：metadata → clone exit=0 → pinned commit → detected `dockerfile` → `docker build --tag mini-cochise-tool-tomnomnom__httprobe:0745f649 …`，随后挂起。克隆的 Dockerfile 使用旧基底 `golang:1.11.4-alpine3.7` 与 `alpine:3.9`，包含 `apk add`、`go get …dep` 等步骤；这是可疑背景，**现有日志不足以断言卡在哪一步**。
- API 终态：`failed/failed/100%`，`error=Command '[...docker build...]' timed out after 300 seconds`；`started_at=07:47:35.263075Z`，`finished_at=07:55:42.028722Z`，`elapsed_s=486.75`。实际是：子进程超时记录 300 s 后 `docker-buildx.exe` 仍挂起，操作者终止该次构建进程后 API 才落下 failed；所以不要把 `elapsed_s=486.75` 写成“300 s 建完失败”。最终 `enabled=false`，无产物、未做健康检查。
- 清理现状（只读核对）：此前 `DELETE /api/tools/tomnomnom__httprobe` 返回 `{"deleted":true}`；当前 `/api/tools` 的 `external_tools` 和 `registry.json` 都只有 ffuf、meg，**无活动 httprobe 注册**。内存中仍能查到 failed job，`install-requests` 保留 failed 请求 `req-fbf50c1b3214`。磁盘上 `tools_cache/jobs/job-98d9ea5953f5.json` 已删，但 `tools_cache/repos/tomnomnom__httprobe-0745f649`（克隆源码）和空的 `tools_cache/builds/tomnomnom__httprobe-0745f649` 仍残留；不是完全无痕，也无需再调用删除。

截图说明：本证据备忘写盘时同目录只有 [01-vmware-library.png](01-vmware-library.png) 一张审计可引用图；演示其它截图及说明由主文档另行整理并实际核验，不在本文件里声称已存在。

## 4. live A：嗅探尝试 `sess-20261224-080559-d18106`

### 4.1 会话字段

- 标题：三幕连贯演示｜外部工具 meg → 嗅探侦查 → SSH SOCKS 横移；task `C-4eb3e353`，project `proj-9563187dfa`；mode `live`，permission `full`。
- 终态：`completed`，`stop_reason=agent_finished`，custom 模式 `success=false`（字段不等于没有跑完）；`steps_used=9`，`tool_calls=9`（另有系统自动 recon，不计入 9 次）。
- 开始 `2026-12-24T08:05:59.410033Z`，结束 `08:08:32.120284Z`；`duration_s=152.0`，events 56。
- Tokens：prompt 82,863 + completion 18,915 = **101,778**；应用记账 **$0.03536413**。

### 4.2 工具顺序与真实结果

| 次序 | 证据 | 动作 | 实际结果 |
| --- | --- | --- | --- |
| 0 | E2→E3 | 系统自动 recon `http_request` | HEAD→GET gateway landing，200，预览含 `SimpleHTTP/0.6 Python/3.12.3`、`B-class Gateway Lab` |
| 1 | E8→E9 | `run_shell` 写清单 | exit 0；`hosts.txt` 27 B，`paths.txt` 43 B，共 5 路径 `/`、`/robots.txt`、`/admin`、`/internal`、`/index.html` |
| 2 | E12→E13 | 外部插件 **`meg`**，args `["-v","-d","0","-t","5000","/workspace/paths.txt","/workspace/hosts.txt","/tmp/meg-out"]` | `exit_code=0` 但 `stdout=""`，stderr 全是 request failed，见下 |
| 3 | E17→E18 | `run_shell` 用 `$p` 拼 URL 想自行 curl | 被 scope guard 拒绝：`command URL is not within the allowed scope: http://192.168.132.12:8080$p`（不是网络结果） |
| 4 | E25→E26、E29→E30、E34→E35 | 多轮只读 `run_shell` 检查 meg 产物 | `/tmp/meg-out` 不存在，无任何生成文件；其间暴露 Agent 重复查空目录的低效 |
| 5 | E42→E43 | `run_shell` 用写死的完整 URL `curl` 取状态码 | exit 0；真实路径结果见 4.3；同次仍确认 meg 输出目录不存在 |
| 6 | E46→E47 | 内置 `http_request` GET 外部入口 | HTTP 200，完整正文/headers 见 4.4 |
| 7 | E50→E51 | `finish_task` | accepted/finished；最终 summary 明说“meg 无有效命中，扫描结果以 curl 明确 URL 为准” |

### 4.3 `meg` 失败原文与重要假阳性

E13 的 `result_summary` 是已截断的存储文本；可见部分（stdout 为空）：

```text
request failed: Get "http://192.168.132.12:8080/": dial tcp 192.168.132.12:8080: connect: network is unreachable
request failed: Get "http://192.168.132.12:8080/index.html": dial tcp 192.168.132.12:8080: connect: network is unreachable
request failed: Get "http://192.168.132.12:8080/admin": dial tcp 192.168.132.12:8080: connect: network is unreachable
request failed: Get "http://192.168.132.12:8080/robots.txt": dial tcp 192.168.132.12:8080: connect: network is unreachable
…（第五路径 /internal 的尾部在持久化字段中被截掉，不补造原文）
```

- `exit_code=0`、KB fact F3 仅记成 `{"tool":"meg","argument_count":8,"exit_code":0}`，执行器 E14 记为 `ok=True`；但真实 stderr 明确不可达且无输出。这是**“退出码 0 被当成功”的可靠性坑**，演示时不能只看绿勾/exit code，要看 stderr 和输出。
- `run_shell` 的 `curl` 是会话攻击容器里的另一条路径，不是 meg 的成果；不能用它反推 meg 成功。
- 网络不可达的直接事实成立；根因未由日志证明。最终摘要猜测“meg 适配器 network=none”只能作待验证假设，不宜写成定论。

### 4.4 内置工具拿到的外部指纹与路径状态

来自 E43 `run_shell curl`（Agent 最终摘要逐项列出，E26/E35/E43 工具结果还证明 meg 输出目录不存在）：

| URL（均在 `http://192.168.132.12:8080`） | 状态 | 响应长度 |
| --- | --- | --- |
| `/` | 200 | 263 |
| `/robots.txt` | 404 | 335 |
| `/admin` | 404 | 335 |
| `/internal` | 404 | 335 |
| `/index.html` | 200 | 263（与目录索引 `/` 同页） |

E46/E47 `http_request GET http://192.168.132.12:8080/`：

- `status_code=200`；headers：`server=SimpleHTTP/0.6 Python/3.12.3`，`content-type=text/html`，`content-length=263`，`last-modified=Wed, 23 Dec 2026 16:35:44 GMT`（另有 date）。
- `<title>B-class Gateway Lab</title>`。
- `<h1>Mini Cochise B-class Lab - Gateway</h1>`；正文明确写 `Authorized external foothold. Internal services are not exposed here.`，`Service: gateway-entry/1.0`。
- 结论：**外部入口指纹与有限路径状态可演示；meg 的实际探测失败，所以 live A 整体只能标“部分成功/嗅探尝试”，不能标完整三幕成功。**

磁盘证据：`logs/projects/proj-9563187dfa/sessions/sess-20261224-080559-d18106.jsonl`、同名 `.json`，以及目录下 `kb.json`、`compression.json`。KB F8/E47=200；F3 只保留 meg 的 exit_code=0，未保留 stderr 摘要，是上述假阳性的直接线索。

## 5. live A 的 follow-up：`sess-20261224-080934-12c6e6`

这是用 `POST /api/sessions/sess-…080559-d18106/message` 发“接着同一场进入横移”得到的**新续跑会话**，`parent_session_id` 指向前一条；task `C-1cc4c48c`，title 为 null（沿用父线程展示）。

| 项 | 值 |
| --- | --- |
| 起止（UTC） | 2026-12-24T08:09:34.205343Z → 08:11:10.376833Z |
| 终态 | status `completed`，`stop_reason=planning_loop`，`success=false`；summary/最终消息=`repeated tool call detected` |
| 用量 | steps 5，tool_calls 5，events 40；prompt 56,106 + completion 10,142 = **66,248 tokens**；**$0.0214758**；`duration_s=95.5` |

调用顺序（全都是建立/查看隧道，没有一次内网 HTTP）：

1. E2→E3/E4 系统自动 recon 外部入口 HTTP 200；另有 E9→E10 **第一次** `pivot_open(192.168.132.12:22, target, socks_port=1080)` → `pivot_id=pv-a4d7fdf6`，`socks_port=1080`，`socks_url=socks5h://127.0.0.1:1080`，status ready，pid 25，`port_auto_shifted=false`。
2. E17→E18 **第二次** `pivot_open`（仍要求 1080）→ `pivot_id=pv-ac2eb539`，自动顺延 **1081**，ready，pid 34，`port_auto_shifted=true`。E22→E23 `pivot_status(pv-ac2eb539)` → running=true、port_open=true、status ready、count=1。
3. E30→E31 **第三次** `pivot_open` → `pivot_id=pv-cb5c120e`，自动顺延 **1082**，ready，pid 49，`port_auto_shifted=true`。E34→E35 `pivot_status(pv-cb5c120e)` → running=true、port_open=true、status ready。
4. E39 系统 `assistant_message = repeated tool call detected`；E40 `run_end` 记 `planning_loop`。**没有 `http_request(pivot_id=…)` 内网调用，没有读回 token，没有 `pivot_close`，没有 `finish_task`。**

限制读法：

- 工具三次都真实返回 ready，端口顺延也正常；但规划器在 E14/E28 却称先前调用无有效参数/隧道未建立，继续重开，最终被重复调用检测终止。直接证据是磁盘 `…/sess-…080934-12c6e6/kb.json`：F3–F7 把 `pivot_open`/`pivot_status` 记成通用 `tool_run`，`argument_count=0, exit_code=null`，未把返回的 pivot_id/ready 状态作为可用抓手。可表述为 **Agent 状态回写/规划链不稳定**，不要擅自诊断到某一行代码。
- 这次续跑是失败案例，不是横移成功，也不是主动清理成功。结束后只读 `docker ps -a` 仅见常驻共享 `mini-attacker`（Up 15 hours），无 per-session attacker/egress 容器；宿主 `Get-NetTCPConnection -State Listen` 无 1080–1083 监听。这些端口原本只绑在会话容器回环，容器销毁即消失；属于会话 teardown 兜底，不能归功于 Agent 调用 `pivot_close`。
- 磁盘证据：`logs/projects/proj-9563187dfa/sessions/sess-20261224-080934-12c6e6.jsonl/.json`、`kb.json`。

## 6. 独立 live B：干净横移成功证据 `sess-20261224-081141-04ae19`

这是与失败续跑分开的新建 live custom 会话（parent=null），不是在同一上下文“纠偏成功”。标题：三幕连贯演示｜第三幕 live 横移：SSH SOCKS → 内网 token → 收尾；task `C-6dd842ca`。

| 项 | 值 |
| --- | --- |
| 起止（UTC） | 2026-12-24T08:11:41.132552Z → 08:12:23.945279Z |
| 终态 | status `completed`，`stop_reason=agent_finished`，custom `success=false`；report_available=true |
| 用量 | steps 4，tool_calls 4，events 26；prompt 28,703 + completion 4,099 = **32,802 tokens**；**$0.00972887**；**42.11 s** |
| 调用模型概括 | 仅按固定流程：open → 同一 pivot GET token → close → finish；没有用 meg/run_shell，也没有重复开隧道 |

四步原始工具证据（API `/api/sessions/sess-20261224-081141-04ae19`）：

1. **E8→E9 `pivot_open`**：`host=192.168.132.12, port=22, username=target, socks_port=1080`（password 脱敏）；返回 `pivot_id=pv-76a557fa`, `socks_port=1080`, `socks_url=socks5h://127.0.0.1:1080`, `status=ready`, `pid=25`, `transport=ssh-socks5`, `port_auto_shifted=false`，proxychains 配置 `/tmp/mc-pivot/pv-76a557fa.proxychains.conf`。
2. **E12→E13 `http_request`**：`GET http://10.10.20.21:8000/admin/token`，**同一** `pivot_id=pv-76a557fa`，timeout_s=15 → `status_code=200`；headers `server=MiniCochiseInternal/1.0 Python/3.12.3`, `content-type=application/json; charset=utf-8`, `content-length=75`；body 原样为 `{"service": "mc-internal-app", "token": "bclass_internal_7f3a9c2e1d4b6a80"}`。该本地实验 token 与 `docs/bclass-live-pivot-20261224.md` 记录一致。
3. **E16→E17 `pivot_close`**：`pivot_id=pv-76a557fa` → `status=closed`, `stopped=true`, `already_stopped=false`, `socks_port=1080`, `port_open=false`, `socks_url=socks5h://127.0.0.1:1080`。同一 pivot 被关闭，未出现重开/kill。
4. **E20→E21 `finish_task`**：accepted、`status=finished`；E25 最终回复中文总结，关键值含真实服务/token/pivot id；显示层摘要把 token 脱敏为 `<redacted>` 属正常日志脱敏，E13 原始工具结果有明文。E26 `run_end` 记录上述统计。

报告与成功层级：

- `GET /api/sessions/…/report` 可用；`stats={steps:4,tool_calls:4,events:26,assets:2,findings:2,tokens:32802,duration_s:42.11}`。发现包括 E3 外部 `SimpleHTTP…`、E13 内网 `MiniCochiseInternal/1.0… HTTP 200`。攻击链四阶段：侦察（E2/E3）→横移隧道建立（E8/E9）→HTTP 探测（E12/E13）→横移收尾（E16/E17）。人工复核 `review.status=pending`（尚待人工确认）。
- custom 会话不是冻结 P 任务；接口未返回 `verifier_accepted`/verifier 判定字段，`success=false` 不能当作任务失败，也不能升级成“确定性 verifier 通过”。准确表述是 **live 工具链四步实测成功、报告已生成、待人工复核**。
- 磁盘证据：`logs/projects/proj-9563187dfa/sessions/sess-20261224-081141-04ae19.jsonl/.json`、`kb.json`、`compression.json`。此前 `sess-20261224-023133-20c3ef` 是更早的独立 clean live，不计入本次三段新用量。

## 7. 隔离事实复测（只读，2026-12-24 约 16:16）

| 来源 | 目标 | 结果 |
| --- | --- | --- |
| Windows 宿主 Python socket | `192.168.132.12:8080` | connect OK ~0.001 s |
| Windows 宿主 Python socket | `192.168.132.12:22` | connect OK ~0.000 s |
| Windows 宿主 Python socket | `10.10.20.21:8000`、`:22` | 各 3 s 超时（TimeoutError） |
| Windows 宿主 `curl.exe --max-time 4 http://192.168.132.12:8080/` | gateway | HTTP 200，exit 0 |
| Windows 宿主 `curl.exe --max-time 4 http://10.10.20.21:8000/health` | internal | HTTP 000，exit 28，4.008 s timeout |
| 共享攻击容器 `docker exec mini-attacker curl --max-time 4 …/health` | internal | HTTP 000，exit 28，4.002 s timeout |
| 对照 | `192.168.132.11:8080` 原 DVWA | 宿主 TCP connect OK |

这佐证外部入口可达、内网目标对宿主/共享攻击容器不直接可达；live B 的 E13 能返回真实内网 token，且请求显式携带刚由 scope 内跳板建立的 `pivot_id`，报告链也按 pivot_tunnel→http_probe→cleanup 归纳。不要把该证据扩展成“枚举了整个内网”或“验证了 token 权限/有效期”；本次只请求了 `/admin/token`。

## 8. 文档必须避开的过度声明

1. **“一条 live 会话连贯完成三幕”不成立。** live A 是外部侦察尝试；follow-up 是失败；live B 是另起的干净会话。可以写“同一项目、同一叙事顺序分幕演示，每幕有独立检查点”，不能写同一线程一路全绿。
2. **“meg 嗅探成功/发现了 5 个路径”不成立。** meg 真实 stderr 是 `network is unreachable`，无产物；状态码来自内置 `curl`/`http_request`。也不能写“meg 插件已证明能在会话里调用网络”。
3. **“导入完成即启用/即能打靶”不成立。** meg 健康检查仅是 `--help`；仍需手动启用。其二进制/清单 `ready` 与实际网络可达性是两个维度。
4. **“httprobe 可用”或“已清得很干净”不成立。** 它是失败任务，只清掉了活动注册和 job 记录，缓存源码、空构建目录、failed request/job 内存态还在。正式现场不要重试这个旧 Dockerfile 仓库。
5. **“exit_code=0 就是探测成功”不成立。** meg 本轮回 0 但 stderr 全失败；KB F3 还误记为成功的 tool_run。
6. **“follow-up 拿到了内网 token/自动清理了隧道”不成立。** 它从未发内网 HTTP，也没有 `pivot_close`；无残留是容器生命周期清理。
7. **“custom live 成功=verifier pass”不成立。** live B 的 `success=false + stop_reason=agent_finished` 是 custom 记账；正确结论限于真实四步工具结果、报告可读、待人工复核，不能写成 P 任务通过或确定性 verifier 通过。
8. **“自动 Agent 很稳定，现场可无脚本直接跑”不成立。** 同一晚干净固定流程一次成功，也有失败续跑/重复开隧道与 101,778 token 的长侦察；正式演示应预录/用历史干净检查点兜底，并预留等待 GitHub/Docker 的时间。

## 9. 本次新实测用量汇总（仅三条新会话）

- 总 tokens：101,778 + 66,248 + 32,802 = **200,828 tokens**；总应用记账：0.03536413 + 0.02147580 + 0.00972887 = **$0.06656880**。
- 其中真实得到内网 HTTP 200 的只有 live B 的 32,802 tokens / $0.00972887；live A 的外部指纹有内置工具证据但 meg 未成功；follow-up 的 66,248 tokens 没换来内网请求或收尾，只换来重复开三个回环 SOCKS 端口后被 `planning_loop` 终止。
- Meg 导入本身 API 10.141 s，另有健康检查记录；httprobe 挂起约 8 分钟，预算安排演示时应写“网络依赖失败则改用已有截图/录屏/已接入 ffuf 状态页”，不要赌现场实时编译或自主规划一次过。
