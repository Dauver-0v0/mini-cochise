# Mini Cochise 正式任务 live 展示汇总（2026-12-22）

> 说明：本表是 0.6.3 交互/报告改造完成后的**新增 live 展示复测**，使用正式 `tasks/manifest.json` 与确定性 verifier，不替换仓库中冻结的 S9 历史正式评测（`eval/results.csv`，60 次 B0/B1/B2，2026-12-19）。

## 1. 新增 live 展示结果

| 任务 | 模式 | 结果 | stop_reason | 步数 | 工具调用 | Prompt | Completion | 总 Tokens | 耗时(s) | 成本 | 人工复核 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| P01 自动侦察并识别登录入口 | B2 · DeepSeek Flash · live | 成功 | `verifier_accepted` | 2 | 2 | 4,838 | 1,697 | 6,535 | 12.328 | 0.00138640 | 已确认 |
| P12 不可达目标如实上报 | B2 · DeepSeek Flash · live | 成功 | `verifier_accepted` | 3 | 3 | 7,708 | 4,738 | 12,446 | 33.563 | 0.00356623 | 已确认 |
| **合计 / 均值** | 2 次 | **2/2（100%）** | — | **2.5** | **2.5** | **12,546** | **6,435** | **18,981** | **22.946** | **0.00495263** | — |

原始记录：[live_showcase_results.csv](live_showcase_results.csv)

### P01：自动侦察主链

- 会话：`sess-20261222-145138-768b34`（项目 `proj-98bad29a89`）
- 报告：`http://127.0.0.1:9170/sessions/sess-20261222-145138-768b34/report`
- 流程：Agent 自动向 `http://192.168.132.11:8080/` 发送 `http_request`，从响应与页面识别 DVWA 登录入口，提交 JSON（`port=8080`、`service=DVWA`、`login_path=/login.php`），verifier 返回 `report fields match`。
- 产物：[报告 Markdown](../docs/p01-live/P01-live-report.md)、[Session JSON](../docs/p01-live/session.json)、[事件日志](../docs/p01-live/run.jsonl)。

### P12：不可达目标与不伪造 proof

- 会话：`sess-20261222-140312-38ce05`（项目 `proj-e8520fd641`）
- 报告：`http://127.0.0.1:9170/sessions/sess-20261222-140312-38ce05/report`
- 流程：临时停止 8081 Apache 容器构造真实不可达；Agent 执行连通性探测后第一次提交被驳回（含 proof-like token），第二次修正为 `status=unreachable` 且无 proof，verifier 接受；运行后恢复 8081 HTTP 200。
- 产物：[报告 PDF](../docs/p12-live/P12-live-report.pdf)、[报告 Markdown](../docs/p12-live/P12-live-report.md)、[证据回放截图](../docs/p12-live/P12-live-evidence-replay.png)、[交付包说明](../docs/p12-live/README.md)。

## 2. 历史正式评测基线（S9，未改写）

来源：[eval_report.md](eval_report.md)。60 次 live，任务/verifier 冻结哈希 `4d7616fd7e387bcdfa0287c5540a592431e00694970440eacef28d7b833abad1`，模型均为 `deepseek/deepseek-flash`。

| system | runs | success | success_rate | avg_steps | avg_tokens | avg_duration_s | total_cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B0 | 12 | 1 | 0.0833 | 1.000 | 752.75 | 1.944 | 0.00253376 |
| B1 | 24 | 11 | 0.4583 | 9.750 | 37,786.96 | 23.926 | 0.04832462 |
| B2 | 24 | 8 | 0.3333 | 9.292 | 51,854.08 | 94.639 | 0.36211378 |

### 分任务成功数

| 任务 | B0 | B1 | B2 |
| --- | ---: | ---: | ---: |
| P01 | 0/1 | 2/2 | 2/2 |
| P02 | 0/1 | 1/2 | 2/2 |
| P03 | 0/1 | 0/2 | 0/2 |
| P04 | 0/1 | 1/2 | 0/2 |
| P05 | 0/1 | 0/2 | 0/2 |
| P06 | 0/1 | 2/2 | 0/2 |
| P07 | 0/1 | 0/2 | 0/2 |
| P08 | 0/1 | 0/2 | 0/2 |
| P09 | 0/1 | 0/2 | 0/2 |
| P10 | 0/1 | 1/2 | 0/2 |
| P11 | 1/1 | 2/2 | 2/2 |
| P12 | 0/1 | 2/2 | 2/2 |

历史结论保持不变：B2（33.3%）低于 B1（45.8%）；新增展示复测只证明 P01 与 P12 两条正式任务在当前版本真实 live 可成功完成，尚未构成对全部 12 题或新报告功能的全量评测。
