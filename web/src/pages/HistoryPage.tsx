import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type FormEvent,
} from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  api,
  type FailureInfo,
  type KnowledgeResponse,
  type RecordsResponse,
  type SessionRecord,
} from "../api";
import {
  EmptyBlock,
  ErrorBlock,
  Icon,
  LoadingBlock,
  StatusPill,
  errorMessage,
  formatDateTime,
  formatDuration,
  shortId,
} from "../components/ui";
import { isQaSession, stopReasonLabel } from "../labels";

type TabId = "sessions" | "records" | "failures" | "knowledge";

const TABS: Array<{ id: TabId; label: string; icon: string }> = [
  { id: "sessions", label: "会话历史", icon: "activity" },
  { id: "records", label: "运行档案", icon: "layers" },
  { id: "failures", label: "失败记录", icon: "alert" },
  { id: "knowledge", label: "知识仓库", icon: "book" },
];

function sessionLink(session: SessionRecord): string {
  return session.project_id
    ? `/projects/${session.project_id}/sessions/${session.id}`
    : `/sessions/${session.id}`;
}

function recordTone(record: { success: boolean; stop_reason?: string }): string {
  if (record.success) return "ok";
  return record.stop_reason === "stopped" ? "warn" : "bad";
}

export function HistoryPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get("tab");
  const tab: TabId =
    tabParam === "records" || tabParam === "failures" || tabParam === "knowledge"
      ? tabParam
      : "sessions";

  const [sessions, setSessions] = useState<SessionRecord[]>([]);
  const [records, setRecords] = useState<RecordsResponse | null>(null);
  const [failures, setFailures] = useState<FailureInfo[]>([]);
  const [knowledge, setKnowledge] = useState<KnowledgeResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [sessionQuery, setSessionQuery] = useState("");
  const [factQuery, setFactQuery] = useState("");
  const [factInput, setFactInput] = useState("");

  const setTab = (next: TabId) => {
    const params = new URLSearchParams(searchParams);
    if (next === "sessions") params.delete("tab");
    else params.set("tab", next);
    setSearchParams(params);
  };

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      if (tab === "sessions") {
        const response = await api.listSessions();
        setSessions(response.sessions ?? []);
      } else if (tab === "records") {
        setRecords(await api.getRecords());
      } else if (tab === "failures") {
        const response = await api.getFailures();
        setFailures(response.failures ?? []);
      } else {
        setKnowledge(await api.getKnowledge(factQuery));
      }
    } catch (reason) {
      setError(errorMessage(reason, "加载历史记录失败"));
    } finally {
      setLoading(false);
    }
  }, [tab, factQuery]);

  useEffect(() => {
    void load();
  }, [load]);

  const filteredSessions = useMemo(() => {
    const q = sessionQuery.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter((session) =>
      [
        session.task_title,
        session.task_id,
        session.project_name ?? "",
        session.target ?? "",
        session.status,
        session.summary,
      ]
        .join(" ")
        .toLowerCase()
        .includes(q),
    );
  }, [sessions, sessionQuery]);

  const submitFacts = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setFactQuery(factInput.trim());
  };

  return (
    <div className="page history-page">
      <header className="page-head">
        <div>
          <p className="eyebrow">数据 · History</p>
          <h1>历史记录</h1>
          <p className="page-sub">
            会话历史、运行档案、失败记录与知识仓库。旧数据接口继续保留，统一在这里大字展示与检索。
          </p>
        </div>
        <div className="page-head__actions">
          <button
            type="button"
            className="btn"
            onClick={() => void load()}
            disabled={loading}
          >
            <Icon name="refresh" size={18} />
            刷新
          </button>
        </div>
      </header>

      <div className="tabs" role="tablist" aria-label="历史记录分区">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            id={`history-tab-${item.id}`}
            aria-selected={tab === item.id}
            aria-controls="history-panel"
            className={`tab${tab === item.id ? " is-active" : ""}`}
            onClick={() => setTab(item.id)}
          >
            <Icon name={item.icon} size={18} />
            {item.label}
          </button>
        ))}
      </div>

      <div
        id="history-panel"
        className="history-panel"
        role="tabpanel"
        aria-labelledby={`history-tab-${tab}`}
      >
        {loading ? (
          <LoadingBlock label="正在加载历史记录…" />
        ) : error ? (
          <ErrorBlock message={error} onRetry={() => void load()} />
        ) : tab === "sessions" ? (
          <>
            <div className="section-head">
              <h2>
                会话历史 <span className="count">{sessions.length}</span>
              </h2>
              <div className="search-box">
                <Icon name="search" size={18} />
                <input
                  type="search"
                  value={sessionQuery}
                  onChange={(event) => setSessionQuery(event.target.value)}
                  placeholder="搜索任务、项目、目标或状态"
                  aria-label="搜索会话历史"
                />
              </div>
            </div>
            {filteredSessions.length === 0 ? (
              <EmptyBlock
                icon="history"
                title={sessions.length === 0 ? "暂无历史会话" : "没有匹配的会话"}
                detail={
                  sessions.length === 0
                    ? "在主页创建项目并启动会话后，会话记录会出现在这里。"
                    : "换一个关键词，或清空搜索框查看全部会话。"
                }
              >
                {sessions.length > 0 ? (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => setSessionQuery("")}
                  >
                    清空搜索
                  </button>
                ) : null}
              </EmptyBlock>
            ) : (
              <ul className="history-list">
                {filteredSessions.map((session) => (
                  <li key={session.id} className="history-card">
                    <div className="history-card__main">
                      <div className="history-card__title">
                        <h3>
                          {session.project_name ? `${session.project_name} · ` : ""}
                          {session.task_title || session.task_id}
                        </h3>
                        {isQaSession(session) ? (
                          <span className="pill pill--ok">问答会话</span>
                        ) : (
                          <StatusPill status={session.status} />
                        )}
                        <span className="pill">
                          {session.mode === "live" ? "实时检测" : "模拟演示"}
                        </span>
                        {session.parent_session_id ? (
                          <span className="pill pill--accent">续跑</span>
                        ) : null}
                      </div>
                      <p className="history-card__summary">
                        {session.summary ||
                          stopReasonLabel(session.stop_reason) ||
                          "暂无摘要"}
                      </p>
                      <div className="history-card__meta">
                        <span>会话 {shortId(session.id, 12)}</span>
                        <span>目标 {session.target || "P01 演示"}</span>
                        <span>创建于 {formatDateTime(session.created_at)}</span>
                        <span>
                          {session.steps_used} 步 · {session.tool_calls} 次工具 ·{" "}
                          {session.total_tokens} Token · {session.event_count} 事件 ·{" "}
                          {formatDuration(session.duration_s)}
                        </span>
                      </div>
                    </div>
                    <div className="history-card__actions">
                      <Link className="btn btn--primary" to={sessionLink(session)}>
                        <Icon name="activity" size={18} />
                        打开工作区
                      </Link>
                      <Link className="btn" to={`/sessions/${session.id}/report`}>
                        <Icon name="report" size={18} />
                        查看报告
                      </Link>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : tab === "records" ? (
          <>
            <div className="section-head">
              <h2>
                运行档案
                {records ? (
                  <span className="count">
                    {(records.sessions?.length ?? 0) + (records.traces?.length ?? 0)}
                  </span>
                ) : null}
              </h2>
              <a
                className="btn btn--primary"
                href={api.recordsExportUrl}
                download
              >
                <Icon name="download" size={18} />
                导出记录 · JSON
              </a>
            </div>
            {!records ||
            ((records.sessions?.length ?? 0) === 0 &&
              (records.traces?.length ?? 0) === 0) ? (
              <EmptyBlock
                icon="layers"
                title="暂无运行档案"
                detail="完成一次会话后，运行记录与轨迹 JSONL 会出现在这里。"
              />
            ) : (
              <>
                <h3 className="subhead">
                  历史会话记录 <span className="count">{records.sessions?.length ?? 0}</span>
                </h3>
                <ul className="history-list">
                  {(records.sessions ?? []).map((record) => (
                    <li key={`session-${record.id}`} className="history-card">
                      <div className="history-card__main">
                        <div className="history-card__title">
                          <h3>
                            {record.task_id} / {record.status}
                          </h3>
                          <span
                            className={`pill pill--${recordTone(record)}`}
                          >
                            {record.success ? "成功" : "未通过"}
                          </span>
                          {record.mode ? <span className="pill">{record.mode}</span> : null}
                          <span className="pill pill--accent">SESSION</span>
                        </div>
                        <p className="history-card__summary">
                          {record.final_result || record.stop_reason || "暂无结果摘要"}
                        </p>
                        <div className="history-card__meta">
                          <span>{record.event_count} 事件</span>
                          <span>JSONL <code>{record.jsonl_path || "—"}</code></span>
                          {record.created_at ? (
                            <span>{formatDateTime(record.created_at)}</span>
                          ) : null}
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
                <h3 className="subhead">
                  运行轨迹 <span className="count">{records.traces?.length ?? 0}</span>
                </h3>
                <ul className="history-list">
                  {(records.traces ?? []).map((record) => (
                    <li key={`trace-${record.id}`} className="history-card">
                      <div className="history-card__main">
                        <div className="history-card__title">
                          <h3>
                            {record.task_id} / {record.system || "run"}
                          </h3>
                          <span className={`pill pill--${recordTone(record)}`}>
                            {stopReasonLabel(record.stop_reason) ||
                              (record.success ? "成功" : "失败")}
                          </span>
                          <span className="pill pill--accent">{record.kind}</span>
                        </div>
                        <p className="history-card__summary">
                          {record.final_result || "暂无结果摘要"}
                        </p>
                        <div className="history-card__meta">
                          <span>{record.event_count} 事件</span>
                          <span>JSONL <code>{record.jsonl_path || "—"}</code></span>
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
                {(records.files?.length ?? 0) > 0 ? (
                  <details className="edge-list">
                    <summary>附件文件（{records.files.length}）</summary>
                    <pre>{JSON.stringify(records.files, null, 2)}</pre>
                  </details>
                ) : null}
              </>
            )}
          </>
        ) : tab === "failures" ? (
          <>
            <div className="section-head">
              <h2>
                失败记录 <span className="count">{failures.length}</span>
              </h2>
            </div>
            {failures.length === 0 ? (
              <EmptyBlock
                icon="alert"
                title="暂无失败记录"
                detail="运行失败或异常中止的会话会汇总在这里，并可打开原始日志回放。"
              />
            ) : (
              <ul className="history-list">
                {failures.map((failure) => (
                  <li key={failure.id} className="history-card">
                    <div className="history-card__main">
                      <div className="history-card__title">
                        <h3>
                          {failure.task_id} / {failure.failure_type}
                        </h3>
                        <span className="pill pill--bad">
                          {stopReasonLabel(failure.stop_reason) || "失败"}
                        </span>
                        <span className="pill">{failure.system || "run"}</span>
                      </div>
                      <p className="history-card__summary">{failure.reason || "暂无原因说明"}</p>
                      <div className="history-card__lines">
                        <p>
                          <span>重试建议</span>
                          {failure.retry_suggestion || "—"}
                        </p>
                        <p>
                          <span>原始日志</span>
                          <code>{failure.log_file || "—"}</code>
                        </p>
                        <p>
                          <span>运行 ID</span>
                          <code>{failure.run_id || "—"}</code>
                        </p>
                      </div>
                    </div>
                    <div className="history-card__actions">
                      <a
                        className="btn"
                        href={failure.replay_url || api.replayUrl(failure.run_id)}
                        target="_blank"
                        rel="noreferrer"
                      >
                        <Icon name="external" size={18} />
                        查看回放 / 原始日志
                      </a>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </>
        ) : (
          <>
            <div className="section-head">
              <h2>
                知识仓库
                {knowledge ? <span className="count">{knowledge.total}</span> : null}
              </h2>
              <form className="search-form" onSubmit={submitFacts}>
                <label className="sr-only" htmlFor="knowledge-query">
                  搜索知识仓库
                </label>
                <input
                  id="knowledge-query"
                  type="search"
                  value={factInput}
                  onChange={(event) => setFactInput(event.target.value)}
                  placeholder="搜索事实、证据 ID 或标签"
                />
                <button type="submit" className="btn btn--primary">
                  <Icon name="search" size={18} />
                  搜索
                </button>
                {factQuery ? (
                  <button
                    type="button"
                    className="btn btn--ghost"
                    onClick={() => {
                      setFactInput("");
                      setFactQuery("");
                    }}
                  >
                    清除
                  </button>
                ) : null}
              </form>
            </div>
            {!knowledge || knowledge.notes.length === 0 ? (
              <EmptyBlock
                icon="book"
                title={factQuery ? "没有匹配的记录" : "知识仓库为空"}
                detail={
                  factQuery
                    ? `没有找到与「${factQuery}」匹配的事实，换一个关键词或清除搜索。`
                    : "会话运行过程中提取的事实、证据与标签会沉淀在这里。"
                }
              >
                {factQuery ? (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setFactInput("");
                      setFactQuery("");
                    }}
                  >
                    清除搜索
                  </button>
                ) : null}
              </EmptyBlock>
            ) : (
              <ul className="facts-list">
                {knowledge.notes.map((fact) => (
                  <li key={`${fact.run_id}-${fact.fact_id}-${fact.id}`} className="fact-card">
                    <div className="fact-card__head">
                      <span className="pill pill--accent">{fact.type || "fact"}</span>
                      <span className="pill">
                        confidence {Number(fact.confidence ?? 0).toFixed(2)}
                      </span>
                      <span className="muted">
                        {fact.source || "未知来源"} · evidence{" "}
                        <code>{fact.evidence_event || "—"}</code>
                      </span>
                    </div>
                    <p className="fact-card__value">{fact.value}</p>
                    <div className="fact-card__meta">
                      <span>task {fact.task_id || "—"}</span>
                      <span>run {fact.run_id || "—"}</span>
                      {(fact.tags ?? []).map((tag) => (
                        <span className="chip" key={tag}>
                          {tag}
                        </span>
                      ))}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>
    </div>
  );
}
