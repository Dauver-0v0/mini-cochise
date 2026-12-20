import {
  useCallback,
  useEffect,
  useState,
  type FormEvent,
} from "react";
import {
  api,
  type ExternalTool,
  type OnboardingJob,
  type ToolInfo,
} from "../api";
import {
  EmptyBlock,
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  errorMessage,
  formatDuration,
  shortId,
} from "../components/ui";

const STAGES = ["fetching", "cloning", "detecting", "building", "healthcheck", "ready"];

function statusTone(status: ExternalTool["status"]): "ok" | "warn" | "bad" {
  if (status === "ready") return "ok";
  if (status === "failed" || status === "needs_adapter") return "bad";
  return "warn";
}

function plannerToolLabel(tool: Record<string, unknown>): string {
  const value = tool.name ?? tool.id ?? tool.tool ?? tool.key;
  if (typeof value === "string" && value) return value;
  try {
    return JSON.stringify(tool);
  } catch {
    return String(value);
  }
}

function OnboardingProgress({
  job,
  onEnable,
  onRetry,
  enablingId,
  retrying,
}: {
  job: OnboardingJob;
  onEnable: (toolId: string) => void;
  onRetry: (jobId: string) => void;
  enablingId: string;
  retrying: boolean;
}) {
  const finished = job.status === "completed" || job.stage === "ready";
  const current = finished || job.stage === "failed" ? STAGES.length : STAGES.indexOf(job.stage);
  const progress = Math.max(0, Math.min(100, job.progress ?? 0));
  return (
    <div className="onboarding" aria-label="接入进度">
      <div className="onboarding__head">
        <div className="onboarding__repo">
          <strong>{job.repo_url}</strong>
          <span className="muted">
            任务 {shortId(job.id, 8)}
            {job.owner || job.repo ? ` · ${job.owner}/${job.repo}` : ""}
          </span>
        </div>
        <div className="onboarding__state">
          <span
            className={`pill ${
              job.status === "failed"
                ? "pill--bad"
                : job.status === "completed"
                  ? "pill--ok"
                  : "pill--warn"
            }`}
          >
            {job.status}
          </span>
          <span>阶段 {job.stage}</span>
          <span>{progress}%</span>
          <span>已用时 {formatDuration(job.elapsed_s)}</span>
        </div>
      </div>
      <div className="onboarding__steps" aria-label="接入阶段">
        {STAGES.map((stage, index) => {
          const state =
            index < current
              ? "is-done"
              : index === current
                ? job.status === "failed"
                  ? "is-failed"
                  : "is-active"
                : "";
          return (
            <span key={stage} className={`onboarding-step ${state}`}>
              {index < current ? "✓ " : ""}
              {stage}
            </span>
          );
        })}
      </div>
      <div
        className="progress"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
        aria-label="接入进度"
      >
        <span style={{ width: `${progress}%` }} />
      </div>
      {job.error ? (
        <p className="form-error" role="alert">
          {job.error}
        </p>
      ) : null}
      <div className="onboarding__actions">
        {job.manifest?.ready_to_enable && !job.manifest.enabled ? (
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => onEnable(job.manifest!.id)}
            disabled={enablingId === job.manifest.id}
          >
            <Icon name="check" size={18} />
            {enablingId === job.manifest.id ? "正在启用…" : "启用该工具"}
          </button>
        ) : null}
        {job.status === "failed" ? (
          <button
            type="button"
            className="btn"
            onClick={() => onRetry(job.id)}
            disabled={retrying}
          >
            <Icon name="retry" size={18} />
            {retrying ? "正在重试…" : "重试接入"}
          </button>
        ) : null}
      </div>
      {job.logs?.length ? (
        <div className="onboarding__logs" aria-label="接入日志">
          {job.logs.slice(-8).map((line, index) => (
            <code key={`${index}-${line}`}>{line}</code>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function ToolsPage() {
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [externalTools, setExternalTools] = useState<ExternalTool[]>([]);
  const [plannerTools, setPlannerTools] = useState<Array<Record<string, unknown>>>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [toolError, setToolError] = useState("");
  const [job, setJob] = useState<OnboardingJob | null>(null);
  const [repoUrl, setRepoUrl] = useState("");
  const [starting, setStarting] = useState(false);
  const [enablingId, setEnablingId] = useState("");
  const [retrying, setRetrying] = useState(false);

  const refresh = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const response = await api.getToolsWithExternal();
      setTools(response.tools ?? []);
      setExternalTools(response.external_tools ?? []);
      setPlannerTools(response.planner_tools ?? []);
      setLoadError("");
    } catch (reason) {
      const message = errorMessage(reason, "加载工具列表失败");
      if (silent) setToolError(message);
      else setLoadError(message);
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const jobId = job?.id;
    const jobStatus = job?.status;
    if (!jobId || !jobStatus || jobStatus === "completed" || jobStatus === "failed") {
      return;
    }
    let cancelled = false;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.getOnboarding(jobId);
        if (cancelled) return;
        setJob(next);
        if (next.status === "completed" || next.status === "failed") {
          window.clearInterval(timer);
          await refresh(true);
        }
      } catch (reason) {
        if (!cancelled) {
          setToolError(errorMessage(reason, "读取接入进度失败"));
          window.clearInterval(timer);
        }
      }
    }, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [job?.id, job?.status, refresh]);

  const startOnboarding = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const value = repoUrl.trim();
    if (!value || starting) return;
    if (!/^https?:\/\/[^\s/]+\/[^\s/]+\/[^\s/]+/i.test(value)) {
      setToolError("请输入仓库地址，例如 https://github.com/owner/repo");
      return;
    }
    setStarting(true);
    setToolError("");
    try {
      const created = await api.onboardTool(value);
      setJob(await api.getOnboarding(created.job_id));
      setRepoUrl("");
    } catch (reason) {
      setToolError(errorMessage(reason, "启动 GitHub 接入失败"));
    } finally {
      setStarting(false);
    }
  };

  const enableTool = async (toolId: string) => {
    if (enablingId) return;
    setEnablingId(toolId);
    setToolError("");
    try {
      await api.enableTool(toolId);
      await refresh(true);
      if (job) {
        try {
          setJob(await api.getOnboarding(job.id));
        } catch {
          /* keep the last known job snapshot */
        }
      }
    } catch (reason) {
      setToolError(errorMessage(reason, "启用工具失败"));
    } finally {
      setEnablingId("");
    }
  };

  const retryOnboarding = async (jobId: string) => {
    if (retrying) return;
    setRetrying(true);
    setToolError("");
    try {
      const created = await api.retryToolOnboarding(jobId);
      setJob(await api.getOnboarding(created.job_id));
    } catch (reason) {
      setToolError(errorMessage(reason, "重试接入失败"));
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div className="page tools-page">
      <header className="page-head">
        <div>
          <p className="eyebrow">系统 · Tools</p>
          <h1>工具管理</h1>
          <p className="page-sub">
            管理内置工具、GitHub 外部工具接入与 Planner 当前可见工具。接入阶段、健康检查与启用状态实时更新。
          </p>
        </div>
        <div className="page-head__actions">
          <button
            type="button"
            className="btn"
            onClick={() => void refresh()}
            disabled={loading}
          >
            <Icon name="refresh" size={18} />
            刷新列表
          </button>
        </div>
      </header>

      {toolError ? <Feedback kind="error">{toolError}</Feedback> : null}

      <section className="card tools-section" aria-labelledby="github-title">
        <div className="section-head">
          <div>
            <h2 id="github-title">从 GitHub 接入外部工具</h2>
            <p className="card__sub">
              提交仓库地址后，后端会拉取代码、识别语言与入口、构建并执行健康检查；通过后即可启用并出现在 Planner 的工具列表中。
            </p>
          </div>
        </div>
        <form className="github-form" onSubmit={startOnboarding} noValidate>
          <label className="sr-only" htmlFor="repo-url">
            GitHub 仓库 URL
          </label>
          <input
            id="repo-url"
            type="url"
            value={repoUrl}
            onChange={(event) => setRepoUrl(event.target.value)}
            placeholder="https://github.com/owner/repo"
            disabled={starting}
          />
          <button
            type="submit"
            className="btn btn--primary"
            disabled={starting || !repoUrl.trim()}
            aria-busy={starting}
          >
            <Icon name={starting ? "refresh" : "plus"} size={18} />
            {starting ? "正在提交…" : "接入仓库"}
          </button>
        </form>
        {job ? (
          <OnboardingProgress
            job={job}
            onEnable={(toolId) => void enableTool(toolId)}
            onRetry={(jobId) => void retryOnboarding(jobId)}
            enablingId={enablingId}
            retrying={retrying}
          />
        ) : null}
      </section>

      {loading ? (
        <LoadingBlock label="正在加载工具列表…" />
      ) : loadError ? (
        <ErrorBlock message={loadError} onRetry={() => void refresh()} />
      ) : (
        <>
          <section className="card tools-section" aria-labelledby="builtin-title">
            <div className="section-head">
              <h2 id="builtin-title">
                内置工具 <span className="count">{tools.length}</span>
              </h2>
            </div>
            {tools.length === 0 ? (
              <EmptyBlock
                icon="tools"
                title="暂无内置工具"
                detail="后端 /api/tools 没有返回内置工具。"
              />
            ) : (
              <ul className="tool-grid">
                {tools.map((tool) => {
                  const tone =
                    tool.health === "ready"
                      ? "ok"
                      : tool.health === "degraded"
                        ? "warn"
                        : "bad";
                  return (
                    <li key={tool.name} className="tool-info-card">
                      <div className="tool-info-card__head">
                        <h3>{tool.name}</h3>
                        <span className={`pill pill--${tone}`}>{tool.health}</span>
                        <span className={`pill ${tool.enabled ? "pill--ok" : ""}`}>
                          {tool.enabled ? "已启用" : "未启用"}
                        </span>
                      </div>
                      <p className="tool-info-card__desc">
                        {tool.description || "暂无描述"}
                      </p>
                      {tool.health_detail ? (
                        <p className="tool-info-card__line">
                          <span>健康详情</span>
                          {tool.health_detail}
                        </p>
                      ) : null}
                      <div className="tool-info-card__meta">
                        <span>分类：{tool.category || "—"}</span>
                        <span>
                          超时：
                          {tool.timeout_s === null ? "—" : `${tool.timeout_s}s`}
                        </span>
                        <span>来源：{tool.source || "—"}</span>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <section className="card tools-section" aria-labelledby="external-title">
            <div className="section-head">
              <h2 id="external-title">
                外部工具 <span className="count">{externalTools.length}</span>
              </h2>
            </div>
            {externalTools.length === 0 ? (
              <EmptyBlock
                icon="plug"
                title="暂无外部工具"
                detail="在上方提交 GitHub 仓库地址，即可接入第一个外部工具。"
              />
            ) : (
              <ul className="external-list">
                {externalTools.map((tool) => (
                  <li key={tool.id} className="external-card">
                    <div className="external-card__main">
                      <div className="external-card__head">
                        <h3>{tool.name}</h3>
                        <span className={`pill pill--${statusTone(tool.status)}`}>
                          {tool.status}
                        </span>
                        <span className={`pill ${tool.enabled ? "pill--ok" : ""}`}>
                          {tool.enabled ? "已启用" : "未启用"}
                        </span>
                      </div>
                      <p className="external-card__repo">
                        <code>{tool.repo_url}</code>
                      </p>
                      <div className="external-card__meta">
                        <span>commit {tool.commit ? tool.commit.slice(0, 10) : "—"}</span>
                        <span>许可 {tool.license || "—"}</span>
                        <span>适配器 {tool.adapter_type || "—"}</span>
                        <span>语言 {tool.language || "—"}</span>
                        <span>超时 {tool.timeout_s}s</span>
                      </div>
                      <div className="chips chips--tight">
                        {(tool.capabilities ?? []).length ? (
                          tool.capabilities.map((capability) => (
                            <span className="chip" key={capability}>
                              {capability}
                            </span>
                          ))
                        ) : (
                          <span className="muted">暂无能力标签</span>
                        )}
                      </div>
                      <div className="external-card__lines">
                        <p>
                          <span>入口</span>
                          <code>{tool.entrypoint || "—"}</code>
                        </p>
                        <p>
                          <span>健康检查</span>
                          {tool.healthcheck_passed
                            ? "已通过"
                            : tool.error || "尚未通过"}
                        </p>
                        <p>
                          <span>网络</span>
                          {tool.network || "—"}
                        </p>
                        {tool.log_path ? (
                          <p>
                            <span>日志</span>
                            <code>{tool.log_path}</code>
                          </p>
                        ) : null}
                      </div>
                      {tool.error ? (
                        <p className="form-error" role="alert">
                          {tool.error}
                        </p>
                      ) : null}
                    </div>
                    <div className="external-card__actions">
                      {tool.ready_to_enable && !tool.enabled ? (
                        <button
                          type="button"
                          className="btn btn--primary"
                          onClick={() => void enableTool(tool.id)}
                          disabled={enablingId === tool.id}
                          aria-busy={enablingId === tool.id}
                        >
                          <Icon name="check" size={18} />
                          {enablingId === tool.id ? "正在启用…" : "启用工具"}
                        </button>
                      ) : (
                        <span className="muted">
                          {tool.enabled
                            ? "工具已启用，Planner 可按需调用。"
                            : "通过健康检查并满足启用条件后可在此启用。"}
                        </span>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="card tools-section" aria-labelledby="planner-title">
            <div className="section-head">
              <h2 id="planner-title">
                Planner 可见工具 <span className="count">{plannerTools.length}</span>
              </h2>
            </div>
            {plannerTools.length === 0 ? (
              <p className="muted">当前没有可供 Planner 调用的工具。</p>
            ) : (
              <div className="chips">
                {plannerTools.map((tool, index) => (
                  <span
                    className="chip chip--mono"
                    key={`${plannerToolLabel(tool)}-${index}`}
                    title={JSON.stringify(tool)}
                  >
                    {plannerToolLabel(tool)}
                  </span>
                ))}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
