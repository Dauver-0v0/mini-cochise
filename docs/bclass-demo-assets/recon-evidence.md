# B 类演示 · 嗅探侦查现场凭证（真实抓包）

> 执行时间：2026-12-24 16:14:51–16:15:05（Asia/Shanghai）。<br>
> 范围：只从 Windows 宿主向授权外部网关 `192.168.132.12:8080` 发出 5 次只读 HTTP GET；没有向内网 `10.10.20.21` 发请求，没有建立 pivot，没有改代码、配置或虚拟机。

## 1. 本次实际做了什么

1. 用本机 Wireshark 自带的 TShark，在 `VMware Network Adapter VMnet8` 上做了一次有界被动抓包（14 秒后自动停止）。
   - Npcap 设备：`\Device\NPF_{9A51DCCF-FF64-4120-8E7C-EC0DDE75DD31}`
   - BPF 捕获过滤器：`host 192.168.132.12 and tcp port 8080`
   - 输出：[recon-wire.pcapng](recon-wire.pcapng)，**7,968 字节**，SHA-256 `42544cbf343e40f1b8200c98ae1deed6b8e36c756f42543aa96673d6aa17c81f`。
   - TShark 返回码 `0`，报告 `50 packets captured`；抓包进程正常退出，没有遗留 `tshark` / `dumpcap`。
2. 抓包启动约 2.5 秒后，用宿主 `curl.exe`（`--noproxy *`）顺序请求 5 个只读路径：`/`、`/robots.txt`、`/admin`、`/internal`、`/index.html`。请求的 `User-Agent` 为 `curl/8.13.0`。
3. 用 TShark 读回该 pcapng，重组的 HTTP 事务、原始数据包清单分别见下表与 [recon-packets.txt](recon-packets.txt)。

## 2. 实际抓到的 HTTP 事务

五条 TCP 连接均从宿主 VMnet8 地址 `192.168.132.1` 的临时端口发往 `192.168.132.12:8080`。Wireshark 识别出 5 次请求、5 次响应；服务端统一为 `SimpleHTTP/0.6 Python/3.12.3`。

| TCP 流 | 宿主源端口 | 请求包（GET，HTTP/1.1） | 响应数据包（头部段 + 正文段） | 响应状态 | Content-Length | 正文/说明 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | 26254 | 帧 4：`GET /` | 帧 6、7 | `HTTP/1.0 200 OK` | 263 | 网关落地页，标题 `B-class Gateway Lab` |
| 1 | 26255 | 帧 14：`GET /robots.txt` | 帧 16、17 | `HTTP/1.0 404 File not found` | 335 | 未命中，服务端 404 页 |
| 2 | 26256 | 帧 24：`GET /admin` | 帧 26、27 | `HTTP/1.0 404 File not found` | 335 | 未命中，服务端 404 页 |
| 3 | 26258 | 帧 34：`GET /internal` | 帧 36、37 | `HTTP/1.0 404 File not found` | 335 | 未命中，服务端 404 页 |
| 4 | 26260 | 帧 44：`GET /index.html` | 帧 46、47 | `HTTP/1.0 200 OK` | 263 | 与 `/` 相同的网关落地页 |

- 请求目的地址始终为 `192.168.132.12:8080`，`Host: 192.168.132.12:8080`。
- TShark 的 `http.response.code`、`http.server` 字段落在每条流的响应末段（帧 7、17、27、37、47）；响应头段先由帧 6、16、26、36、46 承载。例如流 0：帧 6 的 TCP 负载为 186 字节响应头，帧 7 的 TCP 负载为 263 字节正文。
- 状态码/头字段核对命令输出：`http.request_in` 分别为请求帧 4、14、24、34、44；响应帧 7、17、27、37、47 的 code 分别为 `200,404,404,404,200`，server 字段均为 `SimpleHTTP/0.6 Python/3.12.3`。

### 2.1 帧 4 之后实际读到的 HTTP/1.0 响应

```http
HTTP/1.0 200 OK
Server: SimpleHTTP/0.6 Python/3.12.3
Date: Thu, 24 Dec 2026 08:14:51 GMT
Content-type: text/html
Content-Length: 263
Last-Modified: Wed, 23 Dec 2026 16:35:44 GMT
```

帧 7 的 263 字节正文（Follow TCP Stream, ASCII）：

```html
<!doctype html><html><head><meta charset="utf-8"><title>B-class Gateway Lab</title></head><body><h1>Mini Cochise B-class Lab - Gateway</h1><p>Authorized external foothold. Internal services are not exposed here.</p><p>Service: gateway-entry/1.0</p></body></html>
```

流 4 的 `/index.html` 回复也是 HTTP/1.0 200、263 字节，包含相同的 `<title>B-class Gateway Lab</title>` 与 `gateway-entry/1.0`。

## 3. 关键包号与异常核对

以第一条流（流 0，帧 1–10）为例：

| 帧 | 方向 | 作用 |
| --- | --- | --- |
| 1 | .132.1:26254 → .132.12:8080 | TCP SYN，开始建连 |
| 2 | .132.12:8080 → .132.1:26254 | SYN, ACK |
| 3 | 宿主 → 网关 | ACK，三次握手完成 |
| 4 | 宿主 → 网关 | **HTTP GET / HTTP/1.1**，TCP 负载 83 字节 |
| 5 | 网关 → 宿主 | ACK |
| 6 | 网关 → 宿主 | 响应头，TCP 负载 186 字节，PSH/ACK |
| 7 | 网关 → 宿主 | 263 字节正文，PSH/ACK/FIN |
| 8 | 宿主 → 网关 | ACK |
| 9 | 宿主 → 网关 | FIN, ACK |
| 10 | 网关 → 宿主 | ACK |

其余流同样各 10 帧：流 1 为帧 11–20（GET 帧 14，响应 16–17），流 2 为帧 21–30（GET 帧 24，响应 26–27），流 3 为帧 31–40（GET 帧 34，响应 36–37），流 4 为帧 41–50（GET 帧 44，响应 46–47）。

- 共 **50 帧、5 条完整 TCP 流、正好 5 个 GET 请求、5 个响应**；相对时间从 0.000000 到 1.468652 秒，之后到 14 秒计时结束没有额外请求，也没有背景噪声进入该窄过滤器。
- 逐帧没有重传（RST/重传帧）、重复 ACK 或乱序迹象；Wireshark `expert` 仅给出建连与 deliberately graceful close 的 Notes/Chats（5 次 SYN、5 次 SYN+ACK、10 次 FIN），没有 warnings/errors。
- 因过滤器只有 `host 192.168.132.12 and tcp port 8080`，pcapng 不包含 `10.10.20.21:8000`、SSH `:22` 或任何内网其他端口的流量。此段只能证明外部落地观测；横移段须另由 pivot 会话取证。

## 4. 可复现命令（TShark）

```powershell
$tshark = 'C:\Program Files\Wireshark\tshark.exe'
$iface  = '\Device\NPF_{9A51DCCF-FF64-4120-8E7C-EC0DDE75DD31}'
$pcap   = '.\recon-wire.pcapng'

# 终端 A：14 秒后自动停止。实际演示建议另存新文件名，避免覆盖本凭证。
& $tshark -i $iface -f 'host 192.168.132.12 and tcp port 8080' -a duration:14 -w $pcap -q

# 终端 B（抓到后生成只读流量；仅 GET 网关落地页路径）
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/ -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/robots.txt -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/admin -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/internal -o NUL
curl.exe -sS --noproxy '*' -D - http://192.168.132.12:8080/index.html -o NUL

# 读回：请求、响应与五条流
& $tshark -r $pcap -n -Y 'http.request' -T fields -E header=y -E separator='|' -e frame.number -e frame.time_relative -e tcp.stream -e ip.src -e ip.dst -e http.request.method -e http.request.uri
& $tshark -r $pcap -n -Y 'http.response.code' -T fields -E header=y -E separator='|' -e frame.number -e tcp.stream -e http.request_in -e http.response.code -e http.server -e http.content_length
& $tshark -r $pcap -n -q -z conv,tcp
& $tshark -r $pcap -n -q -z follow,tcp,ascii,0
```

本环境接口 GUID 可能随机器不同；团队演示前先用 `& $tshark -D` 找名字含 `VMware Network Adapter VMnet8` 的项。不要用庞大过滤器抓无关接口或内网。

## 5. Wireshark 图形界面演示步骤（不依赖命令行路径）

1. 打开 **Wireshark**。如果未自动开始抓包，在主界面选择 `VMware Network Adapter VMnet8`，在捕获过滤器栏填 `host 192.168.132.12 and tcp port 8080`，点击蓝色鲨鱼鳍 **Start capturing**。讲稿可说明：我们抓的是宿主 NAT 网卡上的网关外部落地往返；本仓库的 `recon-wire.pcapng` 已经录制，现场优先打开它保证可复现。
2. 打开已有证据：菜单 **File → Open…**，选 [recon-wire.pcapng](recon-wire.pcapng)；或按 `Ctrl+O` 选文件。顶部会显示 50 条帧。
3. 在结束抓包后停止：红色方块 **Stop capturing packets**；再把捕获文件另存，不覆盖录制件。
4. 在顶部 **Display Filter**（绿色/蓝色书签形输入栏）依次输入并回车：
   - `ip.addr == 192.168.132.12 && tcp.port == 8080`：只看网关外部落地相关包。
   - `http.request`：5 条 GET，点帧 4，展开 `Hypertext Transfer Protocol` 可读 `GET / HTTP/1.1`、`Host: 192.168.132.12:8080`、`User-Agent: curl/8.13.0`。
   - `http.response.code == 200`：两条 200，帧 7 与帧 47；`http.response.code == 404`：帧 17、27、37 三条未命中。
   - `tcp.stream eq 0`：只看第一条连接（帧 1–10）。
   - `frame.number in {4, 6, 7, 44, 46, 47}`：只看两个 200 响应的请求/响应关键包（若不支持集合语法，直接清空过滤器后在 Packet List 点击帧号）。
5. 看完整响应：清空过滤器后右键帧 4（或帧44）→ **Follow → TCP Stream**；弹出窗口的 ASCII 内容依次显示 `GET /` 请求、`HTTP/1.0 200 OK`、`Server: SimpleHTTP/0.6 Python/3.12.3`、`Content-Length: 263` 和 `<title>B-class Gateway Lab</title>`。右下关闭 Follow 窗口不修改 pcap。
6. 讲总结：菜单 **Statistics → Conversations → TCP** 看到 5 条流，每条 A→B 5 帧/B→A 5 帧；菜单 **Analyze → Expert Information** 无 warning/error，只有握手与 FIN 的正常关闭 Notes。随后切回 Mini Cochise，带出观察结果“HTTP 200、gateway-entry/1.0、/admin 与 /internal 在外部入口均404”，指向下一步经跳板进入不同网络区域。

本次抓包保留了真实 pcapng，未采集 Wireshark 图形窗口截图；上述 GUI 路径用真实文件可直接复核。

## 6. 无抓包权限时的备选（本次已实测）

只读响应头（宿主）：

```powershell
curl.exe -sS --noproxy '*' -D - --max-time 8 http://192.168.132.12:8080/ -o NUL
```

本次实际看到：`HTTP/1.0 200 OK`、`Server: SimpleHTTP/0.6 Python/3.12.3`、`Content-type: text/html`、`Content-Length: 263`。要看正文，去掉 `-o NUL` 即可。

利用已经运行的共享侦察容器（本次实际看到相同状态与响应头）：

```powershell
docker exec mini-attacker curl -sS -D - --max-time 8 http://192.168.132.12:8080/ -o /dev/null
```

五个路径的只读结果（本次宿主 curl 实测，同时被 pcap 独立印证）：`/ → 200`、`/robots.txt → 404`、`/admin → 404`、`/internal → 404`、`/index.html → 200`。不要把这个共享容器侦察命令误讲成 B 类 `pivot_open` 的 SSH SOCKS 隧道；它是外部落地页的备选观测手段。

## 7. 展示时的边界与结论

- **可以确认**：外部入口 `http://192.168.132.12:8080/` 真实返回 `B-class Gateway Lab`，Server 为 SimpleHTTP/0.6 Python/3.12.3，页面自称 `gateway-entry/1.0` 且明说内网服务未在此暴露；常见敏感路径 `/robots.txt`、`/admin`、`/internal` 在外部入口都 404，`/index.html` 与首页相同。
- **不能从这段抓包推出**：内网 `10.10.20.21:8000` 的 token、内网服务指纹或隧道成功；这些只在下一幕的 `pivot_open`/`http_request(pivot_id=...)`/`pivot_close` 事件中取证。
- TShark/BPF 捕获的是宿主 VMnet8 上的外部 HTTP 往返；它不是网关内部回环抓包，也没有修改网关、虚拟机或任何服务。
