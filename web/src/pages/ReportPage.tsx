import {
  useCallback,
  useEffect,
  useState,
  type KeyboardEvent,
} from "react";
import { Link, useParams } from "react-router-dom";
import {
  api,
  type Report,
  type ReviewState,
  type SessionRecord,
} from "../api";
import { useApp } from "../state";
import { isQaSession } from "../labels";
import { Markdown } from "../components/Markdown";
import {
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  StatusPill,
  errorMessage,
  formatClock,
  formatDateTime,
  formatDuration,
  shortId,
  splitTags,
} from "../components/ui";

const REVIEW_OPTIONS: Array<{
  value: ReviewState["status"];
  label: string;
  desc: string;
}> = [
  { value: "pending", label: "待复核", desc: "尚未人工确认" },
  { value: "confirmed", label: "已确认", desc: "确认是有效发现" },
  { value: "false_positive", label: "误报", desc: "标记为误报" },
  { value: "needs_retest", label: "需复测", desc: "修复或变更后复测" },
];

interface AskItem {
  id: string;
  question: string;
  pending?: boolean;
  answer?: string;
  model?: string;
  used_model?: boolean;
  error?: string;
}

export function ReportPage() {
  const { id = "" } = useParams();
  const { rememberContext } = useApp();

  const [report, setReport] = useState<Report | null>(null);
  const [session, setSession] = useState<SessionRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [reportError, setReportError] = useState("");
  const [sessionError, setSessionError] = useState("");

  const [review, setReview] = useState<ReviewState>({
    status: "pending",
    notes: "",
    tags: [],
  });
  const [tagsInput, setTagsInput] = useState("");
  const [savingReview, setSavingReview] = useState(false);
  const [reviewError, setReviewError] = useState("");
  const [reviewSaved, setReviewSaved] = useState("");

  const [asks, setAsks] = useState<AskItem[]>([]);
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setReportError("");
    setSessionError("");
    const [reportResult, sessionResult] = await Promise.allSettled([
      api.getSessionReport(id),
      api.getSession(id),
    ]);
    if (reportResult.status === "fulfilled") {
      setReport(reportResult.value);
    } else {
      setReport(null);
      setReportError(errorMessage(reportResult.reason, "加载报告失败"));
    }
    if (sessionResult.status === "fulfilled") {
      const value = sessionResult.value;
      setSession(value);
      const saved = value.review ?? {
        status: "pending" as const,
        notes: "",
        tags: [],
      };
      setReview({
        status: saved.status ?? "pending",
        notes: saved.notes ?? "",
        tags: saved.tags ?? [],
        updated_at: saved.updated_at,
      });
      setTagsInput((saved.tags ?? []).join(", "));
      rememberContext(value.project_id ?? null, value.id);
    } else {
      setSession(null);
      setSessionError(errorMessage(sessionResult.reason, "加载会话信息失败"));
    }
    setLoading(false);
  }, [id, rememberContext]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    setAsks([]);
    setQuestion("");
    setReviewError("");
    setReviewSaved("");
  }, [id]);

  const saveReview = async () => {
    if (savingReview || !session) return;
    setSavingReview(true);
    setReviewError("");
    setReviewSaved("");
    try {
      const tags = splitTags(tagsInput);
      const response = await api.updateReview(id, {
        status: review.status,
        notes: review.notes,
        tags,
      });
      const next: ReviewState = response.review ?? {
        ...review,
        tags,
      };
      setReview({
        status: next.status ?? review.status,
        notes: next.notes ?? "",
        tags: next.tags ?? [],
        updated_at: next.updated_at,
      });
      setTagsInput((next.tags ?? []).join(", "));
      setReviewSaved(`已保存 ${formatClock(new Date())}`);
    } catch (reason) {
      setReviewError(errorMessage(reason, "保存复核失败"));
    } finally {
      setSavingReview(false);
    }
  };

  const ask = async (raw?: string) => {
    const text = (raw ?? question).trim();
    if (!text || asking) return;
    const localId = `ask-${Date.now()}-${asks.length}`;
    setAsks((previous) => [
      ...previous,
      { id: localId, question: text, pending: true },
    ]);
    setQuestion("");
    setAsking(true);
    try {
      const response = await api.askReport(id, text);
      setAsks((previous) =>
        previous.map((item) =>
          item.id === localId
            ? {
                ...item,
                pending: false,
                answer: response.answer,
                model: response.model,
                used_model: response.used_model,
              }
            : item,
        ),
      );
    } catch (reason) {
      setAsks((previous) =>
        previous.map((item) =>
          item.id === localId
            ? {
                ...item,
                pending: false,
                error: errorMessage(reason, "提问失败"),
              }
            : item,
        ),
      );
    } finally {
      setAsking(false);
    }
  };

  const handleQuestionKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      if (event.nativeEvent.isComposing) return;
      event.preventDefault();
      void ask();
    }
  };

  if (loading) {
    return (
      <div className="page report-page">
        <LoadingBlock label="正在加载报告…" />
      </div>
    );
  }

  const workspaceLink = session?.project_id
    ? `/projects/${session.project_id}/sessions/${id}`
    : `/sessions/${id}`;
  const projectLink = session?.project_id
    ? `/projects/${session.project_id}`
    : null;

  if (!report && !session) {
    return (
      <div className="page report-page">
        <ErrorBlock
          message={reportError || sessionError || "报告不存在"}
          onRetry={() => void load()}
        />
        <div className="page-actions">
          <Link className="btn" to="/">
            <Icon name="home" size={18} />
            返回主页
          </Link>
        </div>
      </div>
    );
  }

  const stats = report?.stats;
  const statItems = [
    { label: "执行步数", value: String(stats?.steps ?? 0) },
    { label: "工具调用", value: String(stats?.tool_calls ?? 0) },
    { label: "事件", value: String(stats?.events ?? 0) },
    { label: "资产", value: String(stats?.assets ?? 0) },
    { label: "发现", value: String(stats?.findings ?? 0) },
    { label: "Token", value: String(stats?.tokens ?? 0) },
    { label: "耗时", value: formatDuration(stats?.duration_s ?? 0) },
  ];
  const findings = report?.findings ?? [];

  return (
    <div className="page report-page">
      <nav className="breadcrumbs" aria-label="面包屑">
        <Link to="/">
          <Icon name="home" size={16} />
          主页
        </Link>
        <span aria-hidden="true">/</span>
        {projectLink ? (
          <>
            <Link to={projectLink}>{session?.project_name || "项目"}</Link>
            <span aria-hidden="true">/</span>
          </>
        ) : null}
        <Link to={workspaceLink}>会话 {shortId(id, 10)}</Link>
        <span aria-hidden="true">/</span>
        <span className="breadcrumbs__current">报告</span>
      </nav>

      <header className="page-head report-head">
        <div>
          <p className="eyebrow">报告与人工复核</p>
          <h1>{report?.title || session?.task_title || "会话报告"}</h1>
          <div className="report-head__meta">
            {session ? (
              isQaSession(session) ? (
                <span className="pill pill--ok">问答会话</span>
              ) : (
                <StatusPill status={session.status} />
              )
            ) : null}
            {session ? (
              <span className="pill">
                {session.mode === "live" ? "实时检测" : "模拟演示"}
              </span>
            ) : null}
            {report?.generated_at ? (
              <span className="meta-item">
                <Icon name="history" size={16} />
                生成于 {formatDateTime(report.generated_at)}
              </span>
            ) : null}
            {report?.project_id || session?.project_id ? (
              <span className="meta-item">
                <Icon name="folder" size={16} />
                项目 {report?.project_id || session?.project_id}
              </span>
            ) : null}
            <span className="meta-item">
              <Icon name="activity" size={16} />
              会话 {shortId(id, 12)}
            </span>
          </div>
        </div>
        <div className="report-head__actions">
          <Link className="btn" to={workspaceLink}>
            <Icon name="arrowLeft" size={18} />
            返回会话
          </Link>
          {report ? (
            <a
              className="btn btn--primary"
              href={api.reportMdUrl(id)}
              download={`report-${id}.md`}
            >
              <Icon name="download" size={18} />
              下载 .md
            </a>
          ) : null}
        </div>
      </header>

      {sessionError ? (
        <Feedback kind="info">
          会话信息读取失败（{sessionError}）；报告内容与其他功能仍可使用。
        </Feedback>
      ) : null}

      <div className="report-layout">
        <div className="report-main">
          <section className="card report-summary" aria-labelledby="report-summary-title">
            <div className="section-head">
              <h2 id="report-summary-title">报告摘要与统计</h2>
              {report ? (
                <a
                  className="btn btn--ghost btn--sm"
                  href={api.reportMdUrl(id)}
                  download={`report-${id}.md`}
                >
                  <Icon name="download" size={16} />
                  report.md
                </a>
              ) : null}
            </div>
            <div className="stat-grid">
              {statItems.map((item) => (
                <div className="stat-card" key={item.label}>
                  <strong>{item.value}</strong>
                  <span>{item.label}</span>
                </div>
              ))}
            </div>
            <div className="finding-block">
              <h3>发现（{findings.length}）</h3>
              {findings.length ? (
                <ol className="finding-list">
                  {findings.map((finding, index) => (
                    <li key={`${index}-${finding.slice(0, 24)}`}>
                      <span className="finding-list__index">{index + 1}</span>
                      <p>{finding}</p>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="muted">
                  报告未列出发现。可在下方正文查看执行摘要、时间线与限制说明。
                </p>
              )}
            </div>
          </section>

          <section className="card report-body" aria-labelledby="report-body-title">
            <div className="section-head">
              <h2 id="report-body-title">报告正文</h2>
              <span className="muted">Markdown 安全渲染 · 所有摘要已脱敏</span>
            </div>
            {reportError ? (
              <ErrorBlock message={reportError} onRetry={() => void load()} />
            ) : report ? (
              <Markdown source={report.markdown ?? ""} />
            ) : null}
          </section>
        </div>

        <aside className="report-side">
          <section className="card review-card" aria-labelledby="review-title">
            <h2 id="review-title">人工复核</h2>
            <p className="card__sub">
              复核结论（状态、备注、标签）保存在会话元数据中；与报告正文分离，可随时更新。
            </p>
            <fieldset className="field field--fieldset review-status-group">
              <legend className="field__label">复核状态</legend>
              <div className="review-status-options">
                {REVIEW_OPTIONS.map((option) => (
                  <label
                    key={option.value}
                    className={`review-option review-option--${option.value}${
                      review.status === option.value ? " is-active" : ""
                    }`}
                  >
                    <input
                      type="radio"
                      name="review-status"
                      value={option.value}
                      checked={review.status === option.value}
                      onChange={() => {
                        setReview((previous) => ({
                          ...previous,
                          status: option.value,
                        }));
                        setReviewSaved("");
                      }}
                      disabled={!session || savingReview}
                    />
                    <span>
                      <strong>{option.label}</strong>
                      <small>{option.desc}</small>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="field">
              <label className="field__label" htmlFor="review-notes">
                复核备注
              </label>
              <textarea
                id="review-notes"
                rows={5}
                value={review.notes}
                onChange={(event) => {
                  setReview((previous) => ({
                    ...previous,
                    notes: event.target.value,
                  }));
                  setReviewSaved("");
                }}
                placeholder="记录复核依据、差异、修复建议或复测条件…"
                disabled={!session || savingReview}
              />
            </div>
            <div className="field">
              <label className="field__label" htmlFor="review-tags">
                标签（逗号分隔）
              </label>
              <input
                id="review-tags"
                type="text"
                value={tagsInput}
                onChange={(event) => {
                  setTagsInput(event.target.value);
                  setReviewSaved("");
                }}
                placeholder="confirmed, auth, high-priority"
                disabled={!session || savingReview}
              />
              <p className="field__hint">保存时解析为标签数组。</p>
            </div>
            {review.tags?.length ? (
              <div className="chips chips--tight">
                {review.tags.map((tag) => (
                  <span className="chip" key={tag}>
                    {tag}
                  </span>
                ))}
              </div>
            ) : null}
            {review.updated_at ? (
              <p className="muted">上次保存：{formatDateTime(review.updated_at)}</p>
            ) : null}
            {reviewError ? <Feedback kind="error">{reviewError}</Feedback> : null}
            {reviewSaved ? <Feedback kind="ok">{reviewSaved}</Feedback> : null}
            <button
              type="button"
              className="btn btn--primary btn--block"
              onClick={() => void saveReview()}
              disabled={savingReview || !session}
              aria-busy={savingReview}
            >
              <Icon name={savingReview ? "refresh" : "check"} size={18} />
              {savingReview ? "正在保存…" : "保存复核结果"}
            </button>
          </section>

          <section className="card ask-card" aria-labelledby="ask-title">
            <h2 id="ask-title">向报告提问</h2>
            <p className="card__sub">
              只读问答：基于本会话的报告与记录回答，不会调用工具或向目标发起请求。
            </p>
            <div className="ask-list" aria-live="polite">
              {asks.length === 0 ? (
                <p className="muted">
                  例如：「总结最高优先级的发现」「这些发现有哪些证据支持？」
                </p>
              ) : null}
              {asks.map((item) => (
                <div className="ask-item" key={item.id}>
                  <div className="ask-item__q">
                    <span>问</span>
                    <p>{item.question}</p>
                  </div>
                  {item.pending ? (
                    <div className="ask-item__a ask-item__a--pending" role="status">
                      <span className="spinner spinner--xs" aria-hidden="true" />
                      正在基于报告生成回答…
                    </div>
                  ) : item.error ? (
                    <div className="ask-item__a ask-item__a--error" role="alert">
                      <span>答</span>
                      <p>{item.error}</p>
                    </div>
                  ) : (
                    <div className="ask-item__a">
                      <span>答</span>
                      <div>
                        <p>{item.answer}</p>
                        <small>
                          {item.used_model
                            ? `模型：${item.model || "—"}`
                            : "规则摘要回答（未调用模型）"}
                        </small>
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
            <form
              className="ask-form"
              onSubmit={(event) => {
                event.preventDefault();
                void ask();
              }}
            >
              <div className="field">
                <label className="field__label" htmlFor="ask-question">
                  你的问题
                </label>
                <textarea
                  id="ask-question"
                  rows={3}
                  value={question}
                  onChange={(event) => setQuestion(event.target.value)}
                  onKeyDown={handleQuestionKeyDown}
                  placeholder="向报告提问（Enter 发送，Shift+Enter 换行）"
                  disabled={asking}
                />
              </div>
              <div className="ask-form__quick">
                {[
                  "总结最高优先级的发现",
                  "这些发现有哪些证据支持？",
                  "还有哪些未验证项？",
                ].map((text) => (
                  <button
                    key={text}
                    type="button"
                    className="chip-btn"
                    onClick={() => void ask(text)}
                    disabled={asking}
                  >
                    {text}
                  </button>
                ))}
              </div>
              <button
                type="submit"
                className="btn btn--primary btn--block"
                disabled={asking || !question.trim()}
                aria-busy={asking}
              >
                <Icon name={asking ? "refresh" : "send"} size={18} />
                {asking ? "正在生成回答…" : "提问"}
              </button>
            </form>
          </section>
        </aside>
      </div>
    </div>
  );
}
