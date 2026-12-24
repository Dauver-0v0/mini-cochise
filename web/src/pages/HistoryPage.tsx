import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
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
  /* Files JSON is only serialized after the disclosure is opened. */
  const [filesOpen, setFilesOpen] = useState(false);

  const setTab = (next: TabId) => {
    const params = new URLSearchParams(searchParams);
    if (next === "sessions") params.delete("tab");
    else params.set("tab", next);
    setSearchParams(params);
  };

  /* Tab switches and knowledge searches can overlap; only the newest request
     is allowed to update the shared loading/error state and its own tab data. */
  const loadSeqRef = useRef(0);
  const load = useCallback(async () => {
    const seq = loadSeqRef.current + 1;
    loadSeqRef.current = seq;
    const isCurrent = () => loadSeqRef.current === seq;
    setLoading(true);
    setError("");
    try {
      if (tab === "sessions") {
        const response = await api.listSessions();
        if (!isCurrent()) return;
        setSessions(response.sessions ?? []);
      } else if (tab === "records") {
        const response = await api.getRecords();
        if (!isCurrent()) return;
        setRecords(response);
      } else if (tab === "failures") {
        const response = await api.getFailures();
        if (!isCurrent()) return;
        setFailures(response.failures ?? []);
      } else {
        const response = await api.getKnowledge(factQuery);
        if (!isCurrent()) return;
        setKnowledge(response);
      }
    } catch (reason) {
      if (!isCurrent()) return;
      setError(errorMessage(reason, "加载历史记录失败"));
    } finally {
      if (isCurrent()) setLoading(false);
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

  /* Same ←/→/Home/End tab keyboard contract as the Tools tabs. */
  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % TABS.length;
    else if (event.key === "ArrowLeft") {
      nextIndex = (index - 1 + TABS.length) % TABS.length;
    } else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = TABS.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const next = TABS[nextIndex];
    setTab(next.id);
    document.getElementById(`history-tab-${next.id}`)?.focus();
  };

  return (
    <div className="page history-page">
      <header className="page-head">
        <div>
          <h1>历史记录</h1>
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
        {TABS.map((item, index) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            id={`history-tab-${item.id}`}
            aria-selected={tab === item.id}
            aria-controls="history-panel"
            tabIndex={tab === item.id ? 0 : -1}
            className={`tab${tab === item.id ? " is-active" : ""}`}
            onClick={() => setTab(item.id)}
            onKeyDown={(event) => handleTabKeyDown(event, index)}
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
              <p className="result-count">
                {sessionQuery.trim()
                  ? `匹配 ${filteredSessions.length} / ${sessions.length} 条会话`
                  : `共 ${sessions.length} 条会话`}
              </p>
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
              <p className="result-count">
                共{" "}
                {(records?.sessions?.length ?? 0) + (records?.traces?.length ?? 0)}{" "}
                条运行记录
              </p>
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
                {(records.sessions?.length ?? 0) > 0 ? (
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
                              {record.mode ? (
                                <span className="pill">
                                  {record.mode === "live"
                                    ? "实时检测"
                                    : record.mode === "mock"
                                      ? "模拟演示"
                                      : record.mode}
                                </span>
                              ) : null}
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
                  </>
                ) : null}
                {(records.traces?.length ?? 0) > 0 ? (
                  <>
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
                  </>
                ) : null}
                {(records.files?.length ?? 0) > 0 ? (
                  <details
                    className="edge-list"
                    onToggle={(event) => setFilesOpen(event.currentTarget.open)}
                  >
                    <summary>附件文件（{records.files.length}）</summary>
                    {filesOpen ? (
                      <pre>{JSON.stringify(records.files, null, 2)}</pre>
                    ) : null}
                  </details>
                ) : null}
              </>
            )}
          </>
        ) : tab === "failures" ? (
          <>
            <div className="section-head">
              <p className="result-count">共 {failures.length} 条失败记录</p>
            </div>
            {failures.length === 0 ? (
              <EmptyBlock
                icon="alert"
                title="暂无失败记录"
                detail="运行失败或异常中止的会话会汇总在这里。"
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
              <p className="result-count">
                {knowledge
                  ? `${factQuery ? "找到" : "共"} ${knowledge.total} 条知识`
                  : ""}
              </p>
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
                        置信度 {Number(fact.confidence ?? 0).toFixed(2)}
                      </span>
                      <span className="muted">
                        {fact.source || "未知来源"} · 证据{" "}
                        <code>{fact.evidence_event || "—"}</code>
                      </span>
                    </div>
                    <p className="fact-card__value">{fact.value}</p>
                    <div className="fact-card__meta">
                      <span>任务 {fact.task_id || "—"}</span>
                      <span>运行 {fact.run_id || "—"}</span>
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
