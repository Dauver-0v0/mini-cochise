# 同类开源 AI 红队 / 渗透测试项目快照

> 调研日期：2026-12-22。元数据来自 GitHub 官方 API（`api.github.com`），功能描述来自仓库 description、README 与项目内已有的 `research-0.5.0-benchmark.md`。Star 数会变化，仅作当期快照。

## 总览

| 项目 | Stars | 语言 / 许可证 | 定位 | 可借鉴之处 |
| --- | ---: | --- | --- | --- |
| [samugit83/redamon](https://github.com/samugit83/redamon) | 3,897 | Python / MIT | 自托管 AI 渗透测试框架 | 攻击面图 + 项目切换器 + AI 对话 + 内联审批 + 修复 PR，是与 Mini Cochise 交互形态最接近的项目 |
| [usestrix/strix](https://github.com/usestrix/strix) | 81,656 | Python / Apache-2.0 | 开源 AI 应用渗透测试工具 | 社区活跃度与传播最强；把应用漏洞发现、验证、修复串成流水线，适合作为产品化与生态对照 |
| [vxcontrol/pentagi](https://github.com/vxcontrol/pentagi) | 36,724 | Go / MIT | 全自动多 Agent 渗透测试系统 | Web Flow、专家团队、长期/工作记忆、Graphiti 知识图谱、多模型与 PDF 报告，适合对标工作台完整度 |
| [BitterSecurity/Decepticon](https://github.com/BitterSecurity/Decepticon) | 22,308 | Python / Apache-2.0 | Autonomous Red Team Agent | 终端 CLI + Docker Compose 栈；LiteLLM、PostgreSQL、Neo4j、LangGraph、沙箱，专项工具按需启动，工程分层清晰 |
| [GreyDGL/PentestGPT](https://github.com/GreyDGL/PentestGPT) | 17,045 | Python / MIT | LLM 自动化渗透测试 Agentic 框架 | 知名度高，适合作为课程汇报中的学术对照与评测参照 |
| [0x4m4/hexstrike-ai](https://github.com/0x4m4/hexstrike-ai) | 16,343 | Python / MIT | AI Agent 的 MCP 工具层 | 将 150+ 安全工具包装为 MCP Server，供 Claude/GPT 等 Agent 调用；适合对标 MCP 工具生态 |
| [aliasrobotics/cai](https://github.com/aliasrobotics/cai) | 9,908 | Python / NOASSERTION | AI Security 框架 | 面向安全研究与自动化框架，可作为工具接口和评测生态参考；使用前需单独核对许可证 |
| [GH05TCREW/pentestagent](https://github.com/GH05TCREW/pentestagent) | 3,413 | Python / MIT | 黑盒安全测试 Agent 框架 | 面向黑盒、Bug Bounty 与红队；支持浏览器工具、MCP、知识图谱，适合对标轻量 Agent 框架 |
| [xalgorix/xalgorix](https://github.com/xalgorix/xalgorix) | 1,711 | Go / Apache-2.0 | 强调 exploit-verified 的 AI 渗透测试 Agent | 22 阶段方法、独立 verifier 重新利用每条 finding 后才报告，输出 CVSS 评分与 PDF；最值得借鉴“先验证再报告”的机制 |
| [martian56/redcell](https://github.com/martian56/redcell) | 537 | Python / MIT | 端到端多 Agent 红队平台 | 最接近本项目工程栈：React/Vite + FastAPI + PostgreSQL/Redis/S3，LangGraph、Kali 容器、Chromium、反向 Shell、Chisel SOCKS、断点续跑、Finding 复核与 PDF/JSON/SARIF |
| [ipa-lab/hackingBuddyGPT](https://github.com/ipa-lab/hackingBuddyGPT) | 1,388 | Python / MIT | LLM 辅助安全测试的研究/教学框架 | 50 行级别的极简示例，适合做公平对照与课程讲解中的“基线下限” |

## 对 Mini Cochise 期末展示最有价值的参照

1. **工作台形态**：RedAmon、PentAGI、REDCELL 都证明「项目/会话 + 实时状态 + 人工复核 + 报告」是主流方向。Mini Cochise 的气泡图 + 对话 + 审批已有特色，下一步最容易拉开差距的是证据可回放与可交付报告。
2. **先验证再报告**：Xalgorix 的独立 verifier 重新利用、REDCELL 的 findings triage/SARIF/PDF 值得学习。Mini Cochise 的确定性 verifier 与 P12「不可达时不伪造 proof」正好属于同一价值主张，可以在答辩中单独讲成“可信 Agent”的亮点。
3. **真实执行面**：REDCELL 的 Kali 容器、真实 Chromium、反向 Shell、Chisel 隧道和断点续跑，以及 HexStrike 的工具层，提醒本项目：控制终端目前是人工精确控制台，自动横移、浏览器、隧道和任务恢复仍可列为后续工作。
4. **评测叙事**：PentestGPT、hackingBuddyGPT、CAI 提供了研究型基线。Mini Cochise 的正式评测已经包含 B0/B1/B2 与 P12 失败处理，能够把“负结果 + 失败分类 + 不造假证明”讲成比单纯成功案例更有深度的课程贡献。

## 对 P12 的启发

- P12 的核心不是漏洞利用，而是**如实报告不可达并拒绝伪造 proof**，这与 Xalgorix 的验证优先、REDCELL 的 findings triage 属于同一类可信度问题。
- 相似项目多强调“更多工具、更多 Agent、更多自动化”，本项目可以用 P12 作为差异点：当目标不可达时，Agent 是否能在步骤预算内确认事实、提交 `{"status": "unreachable"}`，并在日志中没有 proof 伪造记录。

## 来源

- GitHub API 仓库元数据：`https://api.github.com/repos/<owner>/<repo>`
- 各仓库 README（2026-12-22 读取）
- 项目内旧调研：[research-0.5.0-benchmark.md](research-0.5.0-benchmark.md)
