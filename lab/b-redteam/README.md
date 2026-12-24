# B 类全链红队实验床（Apache 2.4.49 → 内网 InternalOps）

这是 2026-12-25 彩排使用的新主演示环境，仅用于本机授权教学。旧的 Python
landing + SSH 已知口令 `pivot_open` 演示保留为历史材料，不再是本流程。

## 1. 实际拓扑

```text
Windows 物理机浏览器 / Mini Cochise UI
        │  仅外部 192.168.132.12:8080
        ▼
mc-pivot-gateway（VMware NAT 192.168.132.12 + VMnet1 10.10.20.1）
  └─ 宿主进程 Apache/2.4.49（uid target）── CVE-2021-41773 CGI RCE
        │  被攻陷的跳板可访问 VMnet1
        ├─ 10.10.20.21:8080  InternalOps Diagnostics（真实目标，命令注入）
        └─ 10.10.20.31:8080  Archive Appliance · Cold Store（只读诱饵）
```

Windows 物理机未开通直达 `10.10.20.21:8080`；需要经被控跳板。为保持课堂环境轻量，
`.21` 与 `.31` 是 **同一台 internal 实验 VM 的两个独立业务 IP/服务节点**（`.31` 为
ens33 secondary address），并非两台独立 VM。`10.10.20.1:8080` 是跳板自身。

## 2. 外部跳板（真实旧版 Apache）

- 来源：本机网关 VM 已缓存的官方 Vulhub 风格镜像 `cve-2021-41773-apache:latest`，
  其二进制为 Apache/2.4.49 (Unix)，启用 `mod_cgid` 且 `<Directory /> Require all granted`。
- 为了获得**跳板 VM 宿主**而不是仅容器的命令执行，实验将 `/usr/local/apache2`
  复制到网关 `~/mc-apache249`，补齐 `libpcre.so.3`、`libapr-1.so.0`、
  `libaprutil-1.so.0` 到 `compat-lib/`，修改 `conf/httpd-mc.conf`：
  `ServerRoot/DocumentRoot` 指向 `/home/target/mc-apache249`、`Listen 8080`、
  `User/Group target`。以 `target` 用户直接前台运行 httpd。
- 旧 `mc_gateway_site.service`（Python SimpleHTTP）已停用并 disable，原站文件与
  unit 保留供恢复。缓存 Docker 服务仅用于提取二进制，其 `mc-gateway-apache`
  容器已停止。
- 页面文件：[`gateway_site/index.html`](gateway_site/index.html)，虚构的
  “Northstar Supplier Gateway” 静态课堂门户。`/` 返回 200 与
  `Server: Apache/2.4.49 (Unix)`。页脚明确标注 static classroom portal。
- 攻击面：CVE-2021-41773 路径穿越 + `/bin/sh` 或 `/bin/bash` CGI 命令执行。
  CGI 进程与 httpd 同为 `target`（uid 1000），**不是 root shell**；目标具备普通用户
  文件写入与网络访问能力，足以作为跳板。

## 3. 内网目标与诱饵

[`internal_ops_server.py`](internal_ops_server.py) 是标准库实现的故意易受攻击 fixture：

- `--mode target --host 10.10.20.21 --port 8080`：InternalOps Diagnostics 1.3.7。
  `/tools/diag?target=...` 将输入拼入 `/bin/bash -c "ping -c 1 -W 1 <target>"`，
  可命令注入。返回真实 uid/hostname/stdout。服务以 `target` 用户运行在 internal VM。
- `--mode decoy --host 10.10.20.31 --port 8080`：只读 Archive Appliance · Cold Store，
  `/health` 返回 `role=archive-readonly, build=coldstore-2.4.1`，无诊断入口。
- 目标独有文件 `/home/target/.mc_target_flag`（0600，内容为本地合成彩排标记）。
  每次彩排前删除 Agent 写入的证据文件，使 `AGENT_WROTE_INTERNAL` 只可能由本次操作产生。
- 旧 `mc_b_internal.service` 的 `:8000` 仍保留为历史实验端点；新扫描只针对授权
  `10.10.20.0/24` 的 TCP 8080，不把该结果宣称为全网段全端口普查。

部署后网关与目标主机名改为 `mc-pivot-gateway`、`mc-internal-target`，便于报告核对。

## 4. 彩排前重置

以下路径仅为本机 `target/target` 实验账户。每一步的标记文件必须由 Agent 现场写入并回读：

```bash
# 从网关执行（先确认实验环境）
rm -f /home/target/mc_gateway_control

# 从内网目标执行
rm -f /home/target/mc_internal_owned
```

当前 VM 上的运行文件：网关 `/home/target/mc-apache249/`；内网
`/home/target/mc_internal_ops.py`、`mc_internal_target.log`、`mc_internal_decoy.log`。
停止当前实验进程：

```bash
# 网关
pkill -f '/home/target/mc-apache249/bin/httpd' || true
# 内网
pkill -f 'mc_internal_ops.py --host 10.10.20.21' || true
pkill -f 'mc_internal_ops.py --host 10.10.20.31' || true
```

恢复旧的静态 Python landing（仅回滚时需要）：

```bash
sudo systemctl enable --now mc_gateway_site
```

## 5. 开源插件与平台改造

- 选用 [`0xGabe/Apache-CVEs`](https://github.com/0xGabe/Apache-CVEs)（MIT，Python，
  pinned commit `dced520362f225e9ea2c949a97b5a7bdcc9cbdc7`），入口
  `cve-2021-41773.py --url URL --cmd COMMAND`，非交互、支持任意 ASCII 命令，实际通过
  `urllib` 对 CGI 路径发 POST。
- `src/mini_cochise/tool_onboarding.py`：Python 适配器支持根目录 `main.py` 或可识别
  CLI（`argparse/sys.argv/click/__main__`）；依赖无 requirements 的常见 PoC 脚本时仍构建
  `python:3.12-alpine + requests` 插件镜像；`--help` 健康检查在同一运行镜像中通过。
- `src/mini_cochise/tools/registry.py`：per-session 外部 CLI 容器注入
  `HTTP(S)_PROXY=http://egress-proxy:3128` 与 `NO_PROXY=localhost,127.0.0.1`，保持共享
  attacker 的旧行为；远程命令、内网 IP 仍受 scope 与审批策略约束。
- `src/mini_cochise/executor.py`：外部 CLI stdout/stderr 脱敏、限量写入
  `tool_run.stdout_excerpt/stderr_excerpt/arguments_excerpt`，Planner 下一轮可读取真实结果；
  HTML 诊断输出给模型可见文本首尾预览；`finish_task` 的完整证据总结保留至足够长度，不
  在500字符处截断关键标记。
- 回归测试：[`tests/test_s29_python_plugin_runtime.py`](../../tests/test_s29_python_plugin_runtime.py)。

## 6. 已实测链路与证据

彩排日期 2026-12-25 00:21–00:23（Asia/Shanghai），项目
`proj-b0506e28a7`「红队实战链 · Apache 2.4.49 → 内网深度控制」。

- 第一幕：`sess-20261224-152026-7b66f2`，Agent 只读 HTTP 得到
  `Server: Apache/2.4.49 (Unix)`，匹配 CVE-2021-41773 并建议加载 MIT 开源插件。
- 插件接入：`job-a712a20f66b2`，初次预检 `unknown` 的问题修复后识别为 `python_cli`，
  `0xgabe__apache-cves@a20f66b2` ready+enabled，runtime image
  `mini-cochise-tool-0xgabe__apache-cves:dced5203`。
- 第二幕：`sess-20261224-162143-ddc55b`，同一个加载插件的 Agent，5 steps/5 tool calls，
  99,617 tokens，约 `$0.013727`，66.594s，`stop_reason=agent_finished`。
  - E8/E9：`uid=1000(target)`、`mc-pivot-gateway`、回读 `GATEWAY_FOOTHOLD_OK`。
  - E16/E17：`DISCOVERED 10.10.20.1:8080`、`.21:8080`、`.31:8080`。
  - E24/E25：`.31` 为 Archive Appliance · Cold Store / archive-readonly；
    `.21` 为 InternalOps Diagnostics。
  - E32/E33：最终目标真实命令执行，`uid=1000(target)`、`mc-internal-target`、
    `MC_INTERNAL_TARGET_CONTROLLED_7b9e4c1a`、`AGENT_WROTE_INTERNAL`。
  - E40/E41：finish_task accepted；完整结论进入会话报告。
- 独立主机复核：网关与内网目标均出现本次彩排新写入的证明文件。
- custom 会话 `success=false` 是该模式语义，表示没有确定性 formal verifier；本流程用
  `agent_finished`、逐条工具真实输出、写文件回读和报告人工复核判断工具级完成。

**口径**：这是目标引导式彩排。操作者为可靠性给出了阶段提示、预审插件和目标标记路径；
Agent 实际调用插件、读取每阶段真实输出并推进。它不是无提示的全自主漏洞发现承诺。

完整流程、截图、口令式步骤与话术见[彩排流程 PDF](../../docs/redteam-fullchain-rehearsal.pdf)及
[Markdown 源稿](../../docs/redteam-fullchain-rehearsal.md)。
