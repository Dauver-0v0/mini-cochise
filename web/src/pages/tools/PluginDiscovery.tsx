import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  api,
  type GitHubToolCandidate,
  type GitHubToolSearchResult,
  type PluginInstallRequest,
} from "../../api";
import { Modal } from "../../components/Modal";
import {
  Feedback,
  Icon,
  Spinner,
  errorMessage,
  formatDateTime,
} from "../../components/ui";
import {
  CatalogIcon,
  MetaChip,
  type CatalogChipTone,
} from "./CatalogUI";

const POLL_INTERVAL_MS = 3000;

function formatCount(value?: number | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "0";
  try {
    return new Intl.NumberFormat("zh-CN", {
      notation: "compact",
      maximumFractionDigits: 1,
    }).format(value);
  } catch {
    return value.toLocaleString("zh-CN");
  }
}

function formatDay(ts?: string | null): string {
  if (!ts) return "—";
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return String(ts);
  return date.toLocaleDateString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

function compatibilityTone(candidate: GitHubToolCandidate): CatalogChipTone {
  const raw = String(candidate.compatibility ?? "").trim().toLowerCase();
  if (raw === "likely" || raw === "compatible" || raw === "supported") {
    return "accent";
  }
  if (raw === "needs_adapter" || raw === "partial") return "warn";
  if (raw === "unknown") return "neutral";
  if (raw === "incompatible" || raw === "unsupported") return "bad";
  const key =
    `${candidate.compatibility ?? ""} ${candidate.compatibility_label ?? ""}`.toLowerCase();
  if (
    /unsupported|incompatible|not[_ -]?supported|不支持|不兼容|无法接入|不可用/.test(
      key,
    )
  ) {
    return "bad";
  }
  if (
    /needs|adapter|partial|unknown|uncertain|未知|待确认|需要适配|可能/.test(key)
  ) {
    return "warn";
  }
  if (/compatible|supported|ready|good|支持|兼容|可直接|推荐/.test(key)) {
    return "ok";
  }
  return "neutral";
}

function sourceLabel(source?: string | null): string {
  const raw = (source ?? "").trim();
  if (!raw) return "未知来源";
  const lower = raw.toLowerCase();
  if (lower === "user") return "用户";
  if (lower === "agent") return "Agent";
  return raw;
}

function sourceTone(source?: string | null): CatalogChipTone {
  const lower = (source ?? "").trim().toLowerCase();
  if (lower === "agent") return "violet";
  if (lower === "user") return "accent";
  return "neutral";
}

function candidateKey(candidate: GitHubToolCandidate): string {
  return candidate.repo_url || candidate.full_name || String(candidate.id ?? "");
}

function candidateLabel(candidate: GitHubToolCandidate): string {
  return (
    candidate.full_name ||
    candidate.repo_url ||
    candidate.name ||
    "未知仓库"
  );
}

function requestLabel(request: PluginInstallRequest): string {
  return request.full_name || request.repo_url || "未知仓库";
}

export interface PluginDiscoveryProps {
  /** Called after a request is approved so ToolsPage can show/select the job. */
  onJobStarted: (jobId: string) => Promise<void> | void;
  /** Surfaces a short success notice in the page header. */
  onNotice: (message: string) => void;
}

export function PluginDiscovery({
  onJobStarted,
  onNotice,
}: PluginDiscoveryProps) {
  /* ---------------- natural-language discovery ---------------- */
  const [queryInput, setQueryInput] = useState("");
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [searchedQuery, setSearchedQuery] = useState("");
  const [result, setResult] = useState<GitHubToolSearchResult | null>(null);
  const [submittedRepos, setSubmittedRepos] = useState<Record<string, boolean>>(
    {},
  );
  const searchSeqRef = useRef(0);
  const searchInputRef = useRef<HTMLInputElement>(null);

  /* ---------------- install confirmation ---------------- */
  const [installTarget, setInstallTarget] =
    useState<GitHubToolCandidate | null>(null);
  const [installBusy, setInstallBusy] = useState(false);
  const [installError, setInstallError] = useState("");
  const installRequestRef = useRef<PluginInstallRequest | null>(null);

  /* ---------------- pending install requests ---------------- */
  const [requests, setRequests] = useState<PluginInstallRequest[]>([]);
  const [requestsLoaded, setRequestsLoaded] = useState(false);
  const [requestsLoading, setRequestsLoading] = useState(false);
  const [requestsError, setRequestsError] = useState("");
  const [requestBusy, setRequestBusy] = useState<
    Record<string, "approve" | "reject">
  >({});
  const [approveTarget, setApproveTarget] =
    useState<PluginInstallRequest | null>(null);
  const [approveError, setApproveError] = useState("");
  const requestLoadSeqRef = useRef(0);
  const requestEpochRef = useRef(0);
  const decidedIdsRef = useRef<Set<string>>(new Set());
  const requestsInFlightRef = useRef(0);

  const loadRequests = useCallback(async (showLoading = false) => {
    const loadId = requestLoadSeqRef.current + 1;
    requestLoadSeqRef.current = loadId;
    const epoch = requestEpochRef.current;
    requestsInFlightRef.current += 1;
    if (showLoading) setRequestsLoading(true);
    try {
      const response = await api.listPluginInstallRequests();
      if (
        requestLoadSeqRef.current !== loadId ||
        requestEpochRef.current !== epoch
      ) {
        return;
      }
      const pending = (response.requests ?? []).filter(
        (item) =>
          item.status === "pending" && !decidedIdsRef.current.has(item.id),
      );
      setRequests(pending);
      setRequestsLoaded(true);
      setRequestsError("");
    } catch (reason) {
      if (
        requestLoadSeqRef.current !== loadId ||
        requestEpochRef.current !== epoch
      ) {
        return;
      }
      setRequestsError(errorMessage(reason, "读取待批准接入请求失败"));
    } finally {
      requestsInFlightRef.current = Math.max(
        0,
        requestsInFlightRef.current - 1,
      );
      if (requestLoadSeqRef.current === loadId && showLoading) {
        setRequestsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadRequests(true);
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      if (requestsInFlightRef.current > 0) return;
      void loadRequests(false);
    }, POLL_INTERVAL_MS);
    const handleFocus = () => {
      if (requestsInFlightRef.current === 0) void loadRequests(false);
    };
    window.addEventListener("focus", handleFocus);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", handleFocus);
    };
  }, [loadRequests]);

  const markDecided = useCallback((requestId: string) => {
    decidedIdsRef.current.add(requestId);
    requestEpochRef.current += 1;
    setRequests((previous) =>
      previous.filter((item) => item.id !== requestId),
    );
  }, []);

  /* ---------------- discovery handlers ---------------- */

  const handleSearch = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const value = queryInput.trim();
    if (!value) {
      setSearchError("请先描述你想要的插件能力或使用场景。");
      searchInputRef.current?.focus();
      return;
    }
    if (searching) return;
    const seq = searchSeqRef.current + 1;
    searchSeqRef.current = seq;
    setSearching(true);
    setSearchError("");
    setResult(null);
    setSubmittedRepos({});
    try {
      const response = await api.discoverGitHubTools({ query: value });
      if (searchSeqRef.current !== seq) return;
      const normalized: GitHubToolSearchResult = {
        query: response.query || value,
        search_query: response.search_query || "",
        keywords: Array.isArray(response.keywords) ? response.keywords : [],
        total_count:
          typeof response.total_count === "number"
            ? response.total_count
            : Array.isArray(response.candidates)
              ? response.candidates.length
              : 0,
        candidates: Array.isArray(response.candidates)
          ? response.candidates
          : [],
      };
      setResult(normalized);
      setSearchedQuery(normalized.query);
    } catch (reason) {
      if (searchSeqRef.current !== seq) return;
      setSearchError(errorMessage(reason, "搜索 GitHub 插件失败"));
    } finally {
      if (searchSeqRef.current === seq) setSearching(false);
    }
  };

  const openInstall = (candidate: GitHubToolCandidate) => {
    installRequestRef.current = null;
    setInstallError("");
    setInstallTarget(candidate);
  };

  const closeInstallModal = () => {
    if (installBusy) return;
    installRequestRef.current = null;
    setInstallError("");
    setInstallTarget(null);
  };

  const confirmInstall = async () => {
    if (!installTarget || installBusy) return;
    const target = installTarget;
    setInstallBusy(true);
    setInstallError("");
    let request = installRequestRef.current;
    try {
      if (!request) {
        request = await api.createPluginInstallRequest({
          repo_url: target.repo_url,
          query: searchedQuery || queryInput.trim() || undefined,
          source: "user",
        });
        installRequestRef.current = request;
        if (!request.status || request.status === "pending") {
          requestEpochRef.current += 1;
          setRequests((previous) =>
            previous.some((item) => item.id === request!.id)
              ? previous
              : [request!, ...previous],
          );
          setRequestsLoaded(true);
        }
      }
      const approved = await api.approvePluginInstallRequest(request.id);
      markDecided(request.id);
      setInstallTarget(null);
      installRequestRef.current = null;
      setSubmittedRepos((previous) => ({
        ...previous,
        [candidateKey(target)]: true,
      }));
      const name = target.full_name || approved.full_name || target.repo_url;
      onNotice(
        `已提交「${name}」接入任务；完成后请在“最近接入任务”中点击“启用该插件”。`,
      );
      if (approved.job_id) {
        try {
          await onJobStarted(approved.job_id);
        } catch {
          /* ToolsPage's job loader reports its own error; the notice still stands. */
        }
      }
      void loadRequests(false);
    } catch (reason) {
      const message = errorMessage(reason, "提交接入请求失败");
      setInstallError(
        installRequestRef.current
          ? `接入请求已创建，但启动任务失败：${message}。请求已保留在“待批准的接入请求”中，可关闭弹窗后在那里重试。`
          : message,
      );
    } finally {
      setInstallBusy(false);
    }
  };

  /* ---------------- pending request handlers ---------------- */

  const handleReject = async (request: PluginInstallRequest) => {
    if (requestBusy[request.id]) return;
    setRequestsError("");
    setRequestBusy((previous) => ({
      ...previous,
      [request.id]: "reject",
    }));
    try {
      const updated = await api.rejectPluginInstallRequest(request.id);
      markDecided(request.id);
      const name =
        updated.full_name ||
        request.full_name ||
        updated.repo_url ||
        request.repo_url ||
        "未知仓库";
      onNotice(`已拒绝接入请求「${name}」。`);
      void loadRequests(false);
    } catch (reason) {
      setRequestsError(errorMessage(reason, "拒绝接入请求失败"));
    } finally {
      setRequestBusy((previous) => {
        const next = { ...previous };
        delete next[request.id];
        return next;
      });
    }
  };

  const approveBusy = approveTarget
    ? requestBusy[approveTarget.id] === "approve"
    : false;

  const confirmApprove = async () => {
    if (!approveTarget || approveBusy) return;
    const target = approveTarget;
    setApproveError("");
    setRequestBusy((previous) => ({
      ...previous,
      [target.id]: "approve",
    }));
    try {
      const updated = await api.approvePluginInstallRequest(target.id);
      markDecided(target.id);
      setApproveTarget(null);
      const name =
        updated.full_name || target.full_name || target.repo_url || "未知仓库";
      onNotice(
        `已批准接入「${name}」，任务已加入“最近接入任务”；完成后请在任务详情中点击“启用该插件”。`,
      );
      if (updated.job_id) {
        try {
          await onJobStarted(updated.job_id);
        } catch {
          /* ToolsPage's job loader reports its own error; the notice still stands. */
        }
      }
      void loadRequests(false);
    } catch (reason) {
      setApproveError(errorMessage(reason, "批准接入请求失败"));
    } finally {
      setRequestBusy((previous) => {
        const next = { ...previous };
        delete next[target.id];
        return next;
      });
    }
  };

  const closeApproveModal = () => {
    if (approveBusy) return;
    setApproveError("");
    setApproveTarget(null);
  };

  const candidates = result?.candidates ?? [];
  const totalCount = result?.total_count ?? candidates.length;
  const countText =
    totalCount > candidates.length
      ? `共 ${formatCount(totalCount)} 个匹配仓库，展示前 ${candidates.length} 个`
      : `共 ${candidates.length} 个匹配仓库`;
  const requestOperationPending = Object.keys(requestBusy).length > 0;

  return (
    <>
      <section
        className="tools-surface jobs-panel discover-panel"
        aria-labelledby="plugin-discovery-title"
      >
        <div className="jobs-panel__head discover-panel__head">
          <div className="discover-panel__intro">
            <CatalogIcon name="sparkles" tone="sky" size={22} />
            <div className="discover-panel__copy">
              <h2 id="plugin-discovery-title">按需求找插件</h2>
              <p>
                用自然语言描述需要的插件能力，自动转换为 GitHub
                检索词并给出候选仓库。
              </p>
            </div>
          </div>
        </div>

        <form
          className="discover-form"
          role="search"
          aria-label="按需求搜索 GitHub 插件"
          onSubmit={(event) => void handleSearch(event)}
          noValidate
        >
          <div className="discover-form__field">
            <Icon name="search" size={18} />
            <label className="sr-only" htmlFor="plugin-discovery-query">
              描述你想要的插件能力或使用场景
            </label>
            <input
              ref={searchInputRef}
              id="plugin-discovery-query"
              type="search"
              value={queryInput}
              onChange={(event) => {
                setQueryInput(event.target.value);
                if (searchError) setSearchError("");
              }}
              placeholder="例如：找一个 SMB 枚举工具，或端口转发插件"
              autoComplete="off"
              spellCheck={false}
              disabled={searching}
              aria-describedby="plugin-discovery-hint"
            />
          </div>
          <button
            type="submit"
            className="btn btn--primary"
            disabled={searching || !queryInput.trim()}
            aria-busy={searching}
          >
            <Icon name={searching ? "refresh" : "search"} size={18} />
            {searching ? "正在检索…" : "搜索插件"}
          </button>
        </form>
        <p id="plugin-discovery-hint" className="discover-form__hint">
          只检索公开 GitHub
          仓库；选中候选后仍需确认，才会创建接入任务，且不会立即启用。
        </p>

        {searchError ? <Feedback kind="error">{searchError}</Feedback> : null}
        {searching ? (
          <div className="discover-status" role="status" aria-live="polite">
            <Spinner label="正在检索 GitHub 公开仓库…" />
          </div>
        ) : null}

        {result && !searching ? (
          <div className="discover-results">
            <div
              className="discover-summary"
              role="status"
              aria-live="polite"
            >
              <span className="discover-summary__label">已转换检索词</span>
              <code>
                {result.search_query || result.query || searchedQuery || "—"}
              </code>
              {result.keywords.length > 0 ? (
                <span className="discover-keywords" aria-label="检索关键词">
                  {result.keywords.map((keyword, index) => (
                    <span
                      className="meta-chip"
                      key={`${keyword}-${index}`}
                    >
                      {keyword}
                    </span>
                  ))}
                </span>
              ) : null}
              <span className="discover-summary__count">{countText}</span>
            </div>

            {candidates.length === 0 ? (
              <div className="discover-status" role="status">
                <Icon name="info" size={18} />
                <span>没有找到匹配的公开仓库，试着换一种更具体的描述。</span>
              </div>
            ) : (
              <ul className="discover-list" aria-label="插件候选列表">
                {candidates.map((candidate, index) => {
                  const key = candidateKey(candidate) || `candidate-${index}`;
                  const label = candidateLabel(candidate);
                  const submitted = Boolean(submittedRepos[key]);
                  const busy =
                    installBusy &&
                    installTarget !== null &&
                    candidateKey(installTarget) === key;
                  const unavailable = candidate.already_installed || submitted;
                  const updatedAt = candidate.updated_at || candidate.pushed_at;
                  return (
                    <li key={key} className="catalog-card discover-card">
                      <div className="discover-card__head">
                        <CatalogIcon
                          name="plug"
                          tone={candidate.archived ? "amber" : "violet"}
                          size={22}
                        />
                        <div className="discover-card__heading">
                          <div className="discover-card__titleline">
                            <h3 title={candidate.full_name || label}>
                              {label}
                            </h3>
                            {candidate.archived ? (
                              <MetaChip tone="warn" title="GitHub 仓库已归档">
                                已归档
                              </MetaChip>
                            ) : null}
                            {candidate.already_installed ? (
                              <MetaChip
                                tone="ok"
                                dot
                                title={
                                  candidate.existing_tool_id
                                    ? `已接入为 ${candidate.existing_tool_id}`
                                    : "已接入"
                                }
                              >
                                已接入
                              </MetaChip>
                            ) : submitted ? (
                              <MetaChip tone="accent" dot>
                                已提交
                              </MetaChip>
                            ) : null}
                          </div>
                          {candidate.repo_url ? (
                            <a
                              className="discover-card__repo"
                              href={candidate.repo_url}
                              target="_blank"
                              rel="noreferrer noopener"
                              title={`在新标签页打开 ${candidate.repo_url}`}
                            >
                              <Icon name="link" size={14} />
                              <span>{candidate.repo_url}</span>
                              <Icon name="external" size={14} />
                              <span className="sr-only">
                                （在新标签页打开）
                              </span>
                            </a>
                          ) : null}
                        </div>
                      </div>

                      <p
                        className={`discover-card__desc${
                          candidate.description ? "" : " is-placeholder"
                        }`}
                      >
                        {candidate.description || "该仓库暂无描述。"}
                      </p>

                      <div className="catalog-card__chips discover-card__chips">
                        <MetaChip
                          title={`GitHub Stars: ${candidate.stars ?? 0}`}
                        >
                          Stars {formatCount(candidate.stars)}
                        </MetaChip>
                        <MetaChip
                          title={`GitHub Forks: ${candidate.forks ?? 0}`}
                        >
                          Forks {formatCount(candidate.forks)}
                        </MetaChip>
                        <MetaChip
                          title={
                            candidate.language
                              ? `主要语言：${candidate.language}`
                              : "未识别主要语言"
                          }
                        >
                          {candidate.language || "语言未知"}
                        </MetaChip>
                        <MetaChip
                          title={
                            candidate.license
                              ? `许可证：${candidate.license}`
                              : "未声明许可证"
                          }
                        >
                          {candidate.license || "未声明许可证"}
                        </MetaChip>
                        <MetaChip
                          title={
                            updatedAt
                              ? `更新时间：${formatDateTime(updatedAt)}`
                              : "更新时间未知"
                          }
                        >
                          更新于 {formatDay(updatedAt)}
                        </MetaChip>
                        <MetaChip
                          tone={compatibilityTone(candidate)}
                          title={`兼容性：${candidate.compatibility || "unknown"}`}
                        >
                          {candidate.compatibility_label || "兼容性未知"}
                        </MetaChip>
                      </div>

                      {candidate.match_reason ? (
                        <p className="discover-card__reason">
                          <Icon name="target" size={15} />
                          <span>
                            <strong>匹配理由：</strong>
                            {candidate.match_reason}
                          </span>
                        </p>
                      ) : null}

                      <div className="discover-card__foot">
                        <button
                          type="button"
                          className="btn btn--primary"
                          disabled={unavailable || busy || searching}
                          aria-busy={busy || undefined}
                          aria-label={
                            candidate.already_installed
                              ? `「${label}」已接入`
                              : submitted
                                ? `「${label}」已提交接入`
                              : `选择并接入「${label}」`
                          }
                          title={
                            candidate.already_installed
                              ? candidate.existing_tool_id
                                ? `已接入为 ${candidate.existing_tool_id}`
                                : "该插件已接入"
                              : submitted
                                ? "接入任务已提交"
                                : candidate.archived
                                  ? "仓库已归档，仍可尝试接入"
                                  : `确认接入 ${label}`
                          }
                          onClick={() => openInstall(candidate)}
                        >
                          <Icon
                            name={
                              busy
                                ? "refresh"
                                : candidate.already_installed
                                  ? "check"
                                  : "download"
                            }
                            size={16}
                          />
                          {candidate.already_installed
                            ? "已接入"
                            : submitted
                              ? "已提交接入"
                              : busy
                                ? "正在提交…"
                                : "选择并接入"}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        ) : null}
      </section>

      <section
        className="tools-surface jobs-panel install-requests"
        aria-labelledby="install-requests-title"
      >
        <div className="jobs-panel__head install-requests__head">
          <div className="discover-panel__intro">
            <CatalogIcon name="shield" tone="amber" size={22} />
            <div className="discover-panel__copy">
              <h2 id="install-requests-title">
                待批准的接入请求{" "}
                <span className="count">{requests.length}</span>
              </h2>
              <p>
                用户或 Agent
                提交的 GitHub 接入请求；批准后才会拉取代码并在隔离容器中构建。
              </p>
            </div>
          </div>
          <button
            type="button"
            className="btn btn--ghost btn--sm install-requests__refresh"
            onClick={() => void loadRequests(true)}
            disabled={requestsLoading}
            aria-busy={requestsLoading}
            aria-label="刷新待批准的接入请求"
          >
            <Icon
              name={requestsLoading ? "refresh" : "retry"}
              size={16}
            />
            {requestsLoading ? "正在刷新…" : "刷新"}
          </button>
        </div>

        {requestsError ? (
          <Feedback kind="error">{requestsError}</Feedback>
        ) : null}
        {!requestsLoaded && requestsLoading && !requestsError ? (
          <p className="jobs-panel__empty" role="status">
            正在读取待批准的接入请求…
          </p>
        ) : null}
        {requestsLoaded && requests.length === 0 && !requestsError ? (
          <p className="jobs-panel__empty">
            暂无待批准的接入请求。Agent
            提交接入请求后会显示在这里，等待你确认。
          </p>
        ) : null}

        {requests.length > 0 ? (
          <ul
            className="install-request-list"
            aria-label="待批准的接入请求列表"
          >
            {requests.map((request) => {
              const label = requestLabel(request);
              const rejecting = requestBusy[request.id] === "reject";
              return (
                <li key={request.id} className="install-request">
                  <div className="install-request__main">
                    <div className="install-request__titleline">
                      <h3 title={label}>{label}</h3>
                      <MetaChip
                        tone={sourceTone(request.source)}
                        dot
                        title={`source: ${request.source || "unknown"}`}
                      >
                        {sourceLabel(request.source)}提交
                      </MetaChip>
                      <MetaChip tone="warn">待批准</MetaChip>
                    </div>
                    {request.repo_url ? (
                      <a
                        className="install-request__repo"
                        href={request.repo_url}
                        target="_blank"
                        rel="noreferrer noopener"
                        title={`在新标签页打开 ${request.repo_url}`}
                      >
                        <Icon name="link" size={14} />
                        <span>{request.repo_url}</span>
                        <Icon name="external" size={14} />
                        <span className="sr-only">（在新标签页打开）</span>
                      </a>
                    ) : null}
                    {request.query ? (
                      <p className="install-request__meta">
                        <span className="install-request__key">需求</span>
                        {request.query}
                      </p>
                    ) : null}
                    {request.reason ? (
                      <p className="install-request__meta">
                        <span className="install-request__key">理由</span>
                        {request.reason}
                      </p>
                    ) : null}
                    <div className="install-request__facts">
                      {request.session_id ? (
                        <span className="install-request__fact">
                          <span className="install-request__key">会话</span>
                          <code title={request.session_id}>
                            {request.session_id}
                          </code>
                        </span>
                      ) : null}
                      <span className="install-request__fact">
                        <span className="install-request__key">提交时间</span>
                        <time dateTime={request.created_at || undefined}>
                          {formatDateTime(request.created_at)}
                        </time>
                      </span>
                    </div>
                    {request.error ? (
                      <p className="form-error" role="alert">
                        {request.error}
                      </p>
                    ) : null}
                  </div>
                  <div className="install-request__actions">
                    <button
                      type="button"
                      className="btn btn--primary"
                      disabled={requestOperationPending}
                      aria-label={`批准接入 ${label}`}
                      onClick={() => {
                        setApproveError("");
                        setApproveTarget(request);
                      }}
                    >
                      <Icon name="check" size={16} />
                      批准接入
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--danger"
                      disabled={requestOperationPending}
                      aria-busy={rejecting || undefined}
                      aria-label={`拒绝接入请求 ${label}`}
                      onClick={() => void handleReject(request)}
                    >
                      <Icon
                        name={rejecting ? "refresh" : "close"}
                        size={16}
                      />
                      {rejecting ? "正在拒绝…" : "拒绝"}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : null}
      </section>

      <Modal
        open={Boolean(installTarget)}
        title="确认接入插件"
        subtitle={installTarget ? candidateLabel(installTarget) : undefined}
        size="md"
        onClose={closeInstallModal}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={closeInstallModal}
              disabled={installBusy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void confirmInstall()}
              disabled={installBusy}
              aria-busy={installBusy}
              data-autofocus
            >
              <Icon name={installBusy ? "refresh" : "download"} size={18} />
              {installBusy ? "正在提交…" : "确认接入"}
            </button>
          </>
        }
      >
        {installTarget ? (
          <>
            <p>
              确认接入 <strong>{candidateLabel(installTarget)}</strong> 吗？
            </p>
            {installTarget.repo_url ? (
              <p className="install-confirm__repo">
                <a
                  href={installTarget.repo_url}
                  target="_blank"
                  rel="noreferrer noopener"
                  title={`在新标签页打开 ${installTarget.repo_url}`}
                >
                  <Icon name="link" size={14} />
                  <span>{installTarget.repo_url}</span>
                  <Icon name="external" size={14} />
                </a>
              </p>
            ) : null}
            <div className="install-confirm__notice">
              <p>
                <Icon name="info" size={16} />
                <span>
                  Mini Cochise
                  会拉取该仓库代码，并在隔离容器中构建并执行健康检查。
                </span>
              </p>
              <p>
                <Icon name="alert" size={16} />
                <span>
                  接入不等于立即启用：任务完成后，还需在“最近接入任务”中点击“启用该插件”。
                </span>
              </p>
            </div>
            {installTarget.compatibility_label ? (
              <p className="muted">
                兼容性：{installTarget.compatibility_label}
              </p>
            ) : null}
            {installTarget.match_reason ? (
              <p className="muted">匹配理由：{installTarget.match_reason}</p>
            ) : null}
            {installError ? (
              <p className="form-error" role="alert">
                {installError}
              </p>
            ) : null}
          </>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(approveTarget)}
        title="批准接入请求"
        subtitle={
          approveTarget
            ? requestLabel(approveTarget)
            : undefined
        }
        size="md"
        onClose={closeApproveModal}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={closeApproveModal}
              disabled={approveBusy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void confirmApprove()}
              disabled={approveBusy}
              aria-busy={approveBusy}
              data-autofocus
            >
              <Icon name={approveBusy ? "refresh" : "check"} size={18} />
              {approveBusy ? "正在批准…" : "确认批准"}
            </button>
          </>
        }
      >
        {approveTarget ? (
          <>
            <p>
              确认批准接入{" "}
              <strong>{requestLabel(approveTarget)}</strong> 吗？
            </p>
            {approveTarget.repo_url ? (
              <p className="install-confirm__repo">
                <a
                  href={approveTarget.repo_url}
                  target="_blank"
                  rel="noreferrer noopener"
                  title={`在新标签页打开 ${approveTarget.repo_url}`}
                >
                  <Icon name="link" size={14} />
                  <span>{approveTarget.repo_url}</span>
                  <Icon name="external" size={14} />
                </a>
              </p>
            ) : null}
            {approveTarget.query ? (
              <p className="muted">需求：{approveTarget.query}</p>
            ) : null}
            {approveTarget.reason ? (
              <p className="muted">理由：{approveTarget.reason}</p>
            ) : null}
            <div className="install-confirm__notice">
              <p>
                <Icon name="info" size={16} />
                <span>
                  批准后会立即拉取该仓库代码，并在隔离容器中构建并执行健康检查。
                </span>
              </p>
              <p>
                <Icon name="alert" size={16} />
                <span>
                  接入不等于立即启用：任务完成后，请在“最近接入任务”中点击“启用该插件”。
                </span>
              </p>
            </div>
            {approveError ? (
              <p className="form-error" role="alert">
                {approveError}
              </p>
            ) : null}
          </>
        ) : null}
      </Modal>
    </>
  );
}
