# Mini Cochise 0.6.3 多 Agent 审计与优化总结

日期：2026-12-21  
范围：当前 0.6.3 工作区（含未提交改动）  
方式：5 个并行子 agent + lead 复核/集成；安全与课程审计只读，MCP/后端/前端 agent 在限定文件范围内实施修复。

## 1. 审计分工

| 角色 | 范围 | 结果 |
| --- | --- | --- |
| MCP/运行时 agent | `mcp_transport.py`、`mcp_service.py`、`runtime.py` | 56 条相关测试通过；连接池并发/配置一致性、HTTP/stdio 健壮性、容器清理与鉴权边界修复 |
| 后端核心 agent | `api.py`、`sessions.py`、`tools/registry.py`、`executor.py`、`controller.py`、`planner.py`、`compressor.py`、`llm_client.py` | 新增 20 条回归；会话删除竞态、审批泄漏、`read_file` 流式读取、记账/错误映射修复 |
| 前端 agent | `web/src/**` | `npm run build` 通过；入口 JS 537.93→323.85 kB（gzip 163.15→103.24 kB），路由拆分、刷新竞态、SSE 重连、大组件拆分 |
| 安全 agent（只读） | 全仓代码/脚本/依赖/文档 | 无 Critical（默认回环 + 无通配 CORS）；列出 High/Medium/Low 问题与 26 条回归建议 |
| 课程交付 agent（只读） | 课程要求、可演示性、材料 | 方向 b 实质符合；形成 13 分钟演示剧本、报告提纲、分工模板与整改建议 |

## 2. 本轮已落地的代码优化

### 2.1 安全加固

- URL scope 路径规范化：`tools/scope.py` 拒绝 `.`/`..` 点段、反斜杠、`%2f`/`%5c`、双重编码点段，避免 `/app/../admin` 绕过 path 前缀；`http_request`、shell scope、MCP HTTP 共用修复。
- Host stdio MCP 环境最小化：`mcp_transport.py` 只继承 PATH/临时目录/locale 等系统变量，不再把后端 `.env` 模型 Key、`GITHUB_TOKEN`、`MINI_COCHISE_*` 传给 MCP 子进程。
- MCP 一次性探测默认不挂载宿主工作区：管理端不再默认暴露 `lab/attacker/workspace`（包含历史会话）；需要本地 `/workspace/*.py` 探测时通过 `MINI_COCHISE_MCP_PROBE_WORKSPACE` 显式 opt-in。
- HTTP MCP 响应有界：`mcp_transport.py` 改为流式读取，总字节上限 8 MiB，超限报错，并带 `stop_event` 检查与总时限检查。
- 审批参数/知识库参数脱敏：`executor._mask_args` 递归遮盖 Authorization/Cookie/token/password/proof 等键与已知 MCP 密钥；`KnowledgeBase.add_attempt` 写入 `kb.json` 前脱敏。
- API 本地来源防护与浏览器响应头：新增 ASGI 中间件拒绝携带非本机 Origin 的状态变更请求；响应默认带 `X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`。
- `read_file` 改为 64K 窗口流式读取，避免超大文件整文件读入内存；拒绝 NaN/Inf 超时。
- 容器/探测边界：PIDFILE 清理脚本校验纯数字并排除 0/1；探测镜像/工作区/网络名/代理镜像/容器名增加正则校验；代理容器增加 `--cap-drop ALL --no-new-privileges`；重复/冲突会话 slug 并发启动防护。

### 2.2 正确性与并发

- MCP 连接池：容量淘汰原子化、启动中连接不被淘汰、`active` 租约原子计数、删除/关闭与建连竞态、旧配置指纹复查、过时探测结果丢弃、审计日志在对象层脱敏后再序列化。
- MCP 传输：协议版本 token 校验、JSON-RPC id 严格匹配整数、SSE 按 CRLF/CR/LF 正确分行并保留 JSON 内 U+2028/U+2029、stdout/stderr/通知上限、stdout EOF 快速失败、HTTP initialize 失败清理 session id、close 幂等。
- 会话/项目删除：runner 线程 join 后仍存活时返回 409，避免在运行线程写盘时删除/移动文件；detach 项目时合并迁移期间新旧日志，避免丢事件。
- 审批：`approval_waiters`/`approval_decisions` 在 allow/timeout 路径清理，避免内存泄漏；审批元数据继续保留。
- 事件与统计：`tool_calls` 增量计数；`run_start` 不覆盖 `stopping`；`run_end` 补全 token/cost/tool_calls；compressor 解析失败仍计 usage；planner error 保留 model；LLM usage 解析与日志写入容错。
- API：日志/知识库/资产缓存 stat 容错与过期条目清理；静态文件 NUL 路径 404；SSE subscribe 竞态干净结束；同步路由不再阻塞事件循环。
- 工具：`ToolCall.args` / `ToolResult.output` 关闭字符串首尾空白裁剪，保留 `read_file`/MCP/HTTP 原始内容；`ToolRegistry.call` 将意外异常转为失败 `ToolResult`；执行器工具调用防御性包装；缺失执行器模型映射为 `config_error`。
- 前端：页面级 lazy 路由与 Suspense；工作区刷新序号防止过期响应覆盖；SSE 只依赖会话键+终态，避免 pending→running 重开；去重 approvals 请求；`ToolsPage` 拆分为 6 个子模块；MCP schema 只在展开时序列化；聊天时间线工具匹配 O(n²)→FIFO；资产图布局签名缓存/搜索预计算；多个页面异步竞态序号守卫；保存中弹窗防误关闭；主题预览修正；未使用 API/工具函数清理；版本文案统一 0.6.3。

### 2.3 课程交付增强

- 新增本地 Acme 静态靶标：`demo/acme/{index,login,about}.html`、`robots.txt`，以及 `scripts/demo-target.py`、`scripts/demo-target.ps1`（启动/停止/状态，默认 0.0.0.0:9999，`/admin` 403，POST `/login.html` 返回演示提示）。
- 新增课程交付指南：`docs/course/README.md`（要求对照、13 分钟 Pre 剧本、10 分钟压缩版、preflight、降级方案、报告提纲、1–5 人分工模板、独立完成/AI 使用声明、Q&A、提交清单）。
- 发布打包增加 `demo/`、`scripts/demo-target.*`，发布包内含课程指南与用户手册。

## 3. 验证记录

- 后端全量：`.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp-lead` → **372 passed, 2 skipped**（2026-12-21）。
- 前端：`cd web; npm run build` 通过；入口 `index-CZvJeY0h.js` 323.85 kB / gzip 103.24 kB（原 537.93 kB / 163.15 kB）；无 >500 kB 警告。
- 本地靶标实测：宿主 `/`、`/login.html`、`POST /login.html`、`/robots.txt` 返回 200，`/admin` 返回 403；`docker exec mini-attacker curl http://host.docker.internal:9999/` 返回 200；容器内 node v20.15.1 / npm 10.9.1。
- UI/服务实测：本地启动 `api_version=0.6.3`，`GET /` 返回 200；当前 0.6.3 服务与 Acme 靶标可独立启动。
- 发布包：`release/mini-cochise-0.6.3-windows.zip`（含 0.6.3 前后端、demo/acme、demo-target 脚本、课程指南/用户手册），SHA256 以 `release/SHA256SUMS.txt` 为准。

## 4. 仍建议继续提升的事项

### P0（课程上台前/对外暴露前）

1. **课程材料正文**：期末报告初稿、Pre PPT（11–14 页）、分工表（Pre 首页/结尾与报告封面后一致）、AI 使用声明；新录 0.6.3 演示视频（3–5 分钟）与新截图；不要使用旧版 SESSION HUB/ASSET GRID 截图当作 0.6.3 界面。模板与剧本见 `docs/course/README.md`。
2. **MCP 密钥与 agent 同容器边界**：container 模式 MCP 进程与 agent 共享 attacker 容器（root shell 可读 MCP env / 改写 workspace 脚本）；长期应改为独立 MCP 容器或独立 UID/只读凭据注入。课程演示保持本地可信 MCP 配置即可，文档需说明边界。
3. **本地 API 信任边界**：API 无登录鉴权，`runtime=host` MCP 创建可触发宿主机探针执行；本轮增加跨源 Origin 拦截与基础响应头，但仍应仅监听 127.0.0.1，不暴露公网/不可信局域网。若需要远程访问，应增加 token + Host 白名单 + 显式 host MCP 开关。

### P1（工程/评测）

4. **SSE 背压**：订阅队列/订阅者数量仍无上限（慢消费者可能增长内存）；建议有界队列 + 断线重连/重同步。
5. **HTTP MCP 剩余边界**：已加响应字节上限/总时限检查，但进行中的单个阻塞读取仍依赖 httpx 超时；无 DNS pinning；OAuth/旧 HTTP+SSE 未实现。
6. **会话并发语义**：`retry`/`fork` 尚未校验源会话活跃状态，可能对运行中会话重复起跑；`qa`/`ask` 的模型调用用量未计入预算；`_persist_session` 每事件写完整 meta 可节流并记录失败。
7. **0.6.3 复测**：S9 的 60 次 live 评测对应 0.4 核心，0.6.3 治理/前端/MCP 未重跑 formal；报告中必须注明版本边界，最好补 3 题小规模复测记录（时长/tokens/步数）。
8. **性能**：`/api/records` 轨迹双读、`_attacker_health` 每次 `/api/tools` 调 docker exec、`list_projects` 全量扫会话、每步重建上下文等仍可优化；本轮优先修复了 UI、连接池、会话并发和主要正确性问题。

### P2（可选）

9. MCP 独立容器/密钥隔离、HTTP 响应流式取消改进、SSE 负载保护、依赖扫描/CI 版本固定。
10. 课程报告补充系统对比表（B0/B1/B2）、失败案例分析和后续消融实验计划；把“证据链闭环、工具治理与隔离、可复现评测与诚实负结果”提炼为 3 个创新点。

## 5. 课程符合度结论

- **方向 b 实质要求：符合**。项目是真实可运行的 Agent 系统（LLM Planner/Executor/Compressor/Verifier + 容器工具执行 + 持久化状态/证据链/报告复核 + 可运行现场 demo），不是聊天壳。
- **课程交付就绪度：基本符合，需完成 P0 材料与彩排**。新增本地 Acme 靶标、`scripts/demo-target.ps1`、13 分钟剧本、preflight 清单、报告提纲与分工模板后，演示不再依赖 VMware/DVWA；仍需撰写报告、PPT、分工页、录制 0.6.3 新视频/截图并按清单彩排。
- **10–15 分钟容量**：功能面明显超出课时，必须只演示一条主线（项目→沙箱会话→工具审批→资产证据→报告/复核→总结），MCP/团队/历史/迁移作为可选或一页带过。
- **诚实边界**：S9 评测属于 0.4 核心；0.6.3 新增治理/MCP 未重跑正式评测。课程报告应如实披露，不要把旧指标写成 0.6.3 新测结果。
