import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { useSearchParams } from "react-router-dom";
import {
  api,
  type ExternalTool,
  type OnboardingJob,
  type ToolInfo,
  type UnsupportedToolCategory,
} from "../api";
import {
  adapterLabel,
  agentToolId,
  capabilityLabel,
  externalStatusLabel,
  externalStatusTone,
  jobStatusLabel,
  networkLabel,
  onboardingStageLabel,
  toolCategoryLabel,
  toolDisplayName,
  toolHealthLabel,
  toolHealthTone,
  toolSourceLabel,
} from "../labels";
import { Modal } from "../components/Modal";
import {
  EmptyBlock,
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  TermEn,
  errorMessage,
  formatDuration,
  shortId,
} from "../components/ui";

type ToolTab = "builtin" | "plugins" | "mcp" | "skills";

const TABS: Array<{ id: ToolTab; label: string; unsupported?: boolean }> = [
  { id: "builtin", label: "内置工具" },
  { id: "plugins", label: "插件" },
  { id: "mcp", label: "MCP 服务器", unsupported: true },
  { id: "skills", label: "技能", unsupported: true },
];

const STAGES = ["fetching", "cloning", "detecting", "building", "healthcheck", "ready"];

interface AgentToolEntry {
  id: string;
  label: string;
  kind: "builtin" | "plugin";
}

function normalizeTab(value: string | null): ToolTab {
  return value === "plugins" || value === "mcp" || value === "skills"
    ? value
    : "builtin";
}

function OnboardingProgress({
  job,
  onEnable,
  onRetry,
  enablingId,
  retrying,
  busy,
}: {
  job: OnboardingJob;
  onEnable: (toolId: string) => void;
  onRetry: (jobId: string) => void;
  enablingId: string;
  retrying: boolean;
  busy: boolean;
}) {
  const finished = job.status === "completed" || job.stage === "ready";
  const stageIndex = STAGES.indexOf(job.stage);
  const current =
    finished || job.stage === "failed"
      ? STAGES.length
      : stageIndex >= 0
        ? stageIndex
        : 0;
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
            title={`status: ${job.status}`}
          >
            {jobStatusLabel(job.status)}
          </span>
          <span title={`stage: ${job.stage}`}>阶段 {onboardingStageLabel(job.stage)}</span>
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
            <span
              key={stage}
              className={`onboarding-step ${state}`}
              title={stage}
            >
              {index < current ? "✓ " : ""}
              {onboardingStageLabel(stage)}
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
            disabled={busy}
            aria-busy={enablingId === job.manifest.id}
          >
            <Icon name="check" size={18} />
            {enablingId === job.manifest.id ? "正在启用…" : "启用该插件"}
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

function UnsupportedPanel({
  tabId,
  title,
  reason,
  description,
  planned,
}: {
  tabId: "mcp" | "skills";
  title: string;
  reason: string;
  description: string;
  planned: string;
}) {
  return (
    <section
      className="card tools-section unsupported-panel"
      role="tabpanel"
      id={`tools-panel-${tabId}`}
      aria-labelledby={`tools-tab-${tabId}`}
    >
      <div className="section-head">
        <div>
          <h2>
            {title} <span className="pill pill--warn" aria-label="尚未支持">尚未支持</span>
          </h2>
          <p className="card__sub">
            {reason}：{description}
          </p>
        </div>
      </div>
      <details className="edge-list">
        <summary>未来计划字段（仅规划，不可用）</summary>
        <p className="muted">{planned}</p>
      </details>
    </section>
  );
}

export function ToolsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = normalizeTab(searchParams.get("tab"));
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [externalTools, setExternalTools] = useState<ExternalTool[]>([]);
  const [unsupported, setUnsupported] = useState<UnsupportedToolCategory[]>([]);
  const [agentToolIds, setAgentToolIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [toolError, setToolError] = useState("");
  const [job, setJob] = useState<OnboardingJob | null>(null);
  const [repoUrl, setRepoUrl] = useState("");
  const [starting, setStarting] = useState(false);
  const [enablingId, setEnablingId] = useState("");
  const [retrying, setRetrying] = useState(false);
  const [togglingId, setTogglingId] = useState("");
  const [actionNotice, setActionNotice] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<ExternalTool | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  const refresh = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const response = await api.getToolsWithExternal();
      const builtin = response.groups?.builtin ?? response.tools ?? [];
      const plugins = response.groups?.plugins ?? response.external_tools ?? [];
      setTools(builtin);
      setExternalTools(plugins);
      setUnsupported(response.unsupported ?? []);
      const serverIds: string[] = Array.isArray(response.agent_tools)
        ? response.agent_tools
            .map((entry) => agentToolId(entry))
            .filter((id): id is string => Boolean(id))
        : [];
      if (serverIds.length || (Array.isArray(response.agent_tools) && response.agent_tools.length === 0)) {
        const ids: string[] = [];
        for (const id of serverIds) if (!ids.includes(id)) ids.push(id);
        setAgentToolIds(ids);
      } else {
        // Compatibility with 0.6.0 responses: enabled built-ins + enabled plugins.
        const ids: string[] = [];
        for (const tool of builtin) {
          if (tool.enabled && !ids.includes(tool.name)) ids.push(tool.name);
        }
        for (const tool of plugins) {
          if (tool.enabled) {
            const id = tool.name || tool.id;
            if (id && !ids.includes(id)) ids.push(id);
          }
        }
        setAgentToolIds(ids);
      }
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
    if (!actionNotice) return;
    const timer = window.setTimeout(() => setActionNotice(""), 4500);
    return () => window.clearTimeout(timer);
  }, [actionNotice]);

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

  const agentTools = useMemo<AgentToolEntry[]>(
    () =>
      agentToolIds.map((id) => {
        const builtinTool = tools.find((tool) => tool.name === id);
        if (builtinTool) {
          return { id, label: toolDisplayName(id), kind: "builtin" as const };
        }
        const plugin = externalTools.find(
          (tool) => tool.id === id || tool.name === id,
        );
        if (plugin) {
          return { id: plugin.id, label: plugin.name, kind: "plugin" as const };
        }
        return { id, label: toolDisplayName(id), kind: "plugin" as const };
      }),
    [agentToolIds, tools, externalTools],
  );

  const setTab = (next: ToolTab) => {
    const params = new URLSearchParams(searchParams);
    if (next === "builtin") params.delete("tab");
    else params.set("tab", next);
    setSearchParams(params, { replace: true });
  };

  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % TABS.length;
    else if (event.key === "ArrowLeft") nextIndex = (index - 1 + TABS.length) % TABS.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = TABS.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const next = TABS[nextIndex];
    setTab(next.id);
    document.getElementById(`tools-tab-${next.id}`)?.focus();
  };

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
    if (enablingId || togglingId) return;
    setEnablingId(toolId);
    setToolError("");
    setActionNotice("");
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
      setActionNotice("工具已启用，Agent 可用工具已刷新。");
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

  const toggleTool = async (toolId: string, enabled: boolean, label: string) => {
    if (togglingId || enablingId) return;
    setTogglingId(toolId);
    setToolError("");
    setActionNotice("");
    try {
      await api.toggleTool(toolId, enabled);
      await refresh(true);
      if (job) {
        try {
          setJob(await api.getOnboarding(job.id));
        } catch {
          /* keep the last known job snapshot */
        }
      }
      setActionNotice(
        `已${enabled ? "启用" : "停用"}「${label}」，工具列表与 Agent 可用工具已刷新。`,
      );
    } catch (reason) {
      setToolError(errorMessage(reason, `${enabled ? "启用" : "停用"}工具失败`));
    } finally {
      setTogglingId("");
    }
  };

  const confirmDeleteTool = async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    setDeleteError("");
    try {
      const removed = deleteTarget;
      await api.deleteTool(removed.id);
      setDeleteTarget(null);
      setToolError("");
      await refresh(true);
      if (job) {
        try {
          setJob(await api.getOnboarding(job.id));
        } catch {
          /* keep the last known job snapshot */
        }
      }
      setActionNotice(`已删除插件「${removed.name}」，工具列表与 Agent 可用工具已刷新。`);
    } catch (reason) {
      setDeleteError(errorMessage(reason, "删除插件失败"));
    } finally {
      setDeleting(false);
    }
  };

  const actionBusy = Boolean(togglingId) || Boolean(enablingId) || deleting;
  const mcpInfo = unsupported.find((item) => item.id === "mcp");
  const skillInfo = unsupported.find((item) => item.id === "skill");
  const mcpReason = mcpInfo?.reason || "0.6.1 尚未接入";
  const skillReason = skillInfo?.reason || "0.6.1 尚未接入";

  return (
    <div className="page tools-page">
      <header className="page-head">
        <div>
          <p className="eyebrow">系统 · 工具与扩展</p>
          <h1>工具与扩展</h1>
          <p className="page-sub">
            0.6.1 可用：内置工具、插件（外部 GitHub 工具）。MCP 服务器与技能尚未支持，不会出现在 Agent
            可用工具中。接入阶段、健康检查与启用状态实时更新。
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
      {actionNotice ? <Feedback kind="ok">{actionNotice}</Feedback> : null}

      <div className="tabs tools-tabs" role="tablist" aria-label="工具与扩展分类">
        {TABS.map((item, index) => {
          const selected = tab === item.id;
          const count =
            item.id === "builtin"
              ? tools.length
              : item.id === "plugins"
                ? externalTools.length
                : null;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              id={`tools-tab-${item.id}`}
              aria-selected={selected}
              aria-controls={`tools-panel-${item.id}`}
              tabIndex={selected ? 0 : -1}
              className={`tab${selected ? " is-active" : ""}`}
              onClick={() => setTab(item.id)}
              onKeyDown={(event) => handleTabKeyDown(event, index)}
            >
              {item.label}
              {count !== null ? <span className="count">{count}</span> : null}
              {item.unsupported ? (
                <span className="pill pill--warn" aria-label="尚未支持">
                  尚未支持
                </span>
              ) : null}
            </button>
          );
        })}
      </div>

      {loading ? (
        <LoadingBlock label="正在加载工具列表…" />
      ) : loadError ? (
        <ErrorBlock message={loadError} onRetry={() => void refresh()} />
      ) : tab === "builtin" ? (
        <section
          className="card tools-section"
          role="tabpanel"
          id="tools-panel-builtin"
          aria-labelledby="tools-tab-builtin"
        >
          <div className="section-head">
            <h2>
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
                const displayName = toolDisplayName(tool.name);
                return (
                  <li key={tool.name} className="tool-info-card">
                    <div className="tool-info-card__head">
                      <h3 title={tool.name}>
                        {displayName} <TermEn>{tool.name}</TermEn>
                      </h3>
                      <span
                        className={`pill pill--${toolHealthTone(tool.health)}`}
                        title={`health: ${tool.health}`}
                      >
                        {toolHealthLabel(tool.health)}
                      </span>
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
                      <span title={tool.category}>
                        分类：{toolCategoryLabel(tool.category)}
                      </span>
                      <span>
                        超时：
                        {tool.timeout_s === null ? "—" : `${tool.timeout_s} 秒`}
                      </span>
                      <span title={tool.source}>
                        来源：{toolSourceLabel(tool.source)}
                      </span>
                    </div>
                    <div className="tool-info-card__actions">
                      <button
                        type="button"
                        className={`btn btn--sm ${
                          tool.enabled ? "btn--warn" : "btn--primary"
                        }`}
                        onClick={() =>
                          void toggleTool(tool.name, !tool.enabled, displayName)
                        }
                        disabled={actionBusy || Boolean(togglingId)}
                        aria-busy={togglingId === tool.name}
                      >
                        <Icon
                          name={
                            togglingId === tool.name
                              ? "refresh"
                              : tool.enabled
                                ? "close"
                                : "check"
                          }
                          size={16}
                        />
                        {togglingId === tool.name
                          ? "正在保存…"
                          : tool.enabled
                            ? "停用"
                            : "启用"}
                      </button>
                      <span className="muted">
                        {tool.enabled
                          ? "已启用，会进入 Agent 可用工具集合。"
                          : "已停用，不会进入新会话的可用工具集合，也不会被 Agent 调用。"}
                      </span>
                    </div>
                    <p className="tool-info-card__hint muted">
                      是否需审批取决于会话权限模式与项目 RoE（沙箱模式下 run_shell
                      等高风险工具默认需审批）。
                    </p>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      ) : tab === "plugins" ? (
        <div
          className="tools-panel-stack"
          role="tabpanel"
          id="tools-panel-plugins"
          aria-labelledby="tools-tab-plugins"
        >
          <section className="card tools-section" aria-labelledby="github-title">
            <div className="section-head">
              <div>
                <h2 id="github-title">接入 GitHub 插件</h2>
                <p className="card__sub">
                  提交仓库地址后，后端会拉取代码、识别语言与入口、构建并执行健康检查；通过后即可启用并出现在
                  Agent 可用工具中。仅支持公开仓库；需能识别入口并实现适配器，否则会停在「需要适配器」。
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
                busy={actionBusy}
              />
            ) : null}
          </section>

          <section className="card tools-section" aria-labelledby="external-title">
            <div className="section-head">
              <h2 id="external-title">
                插件（外部 GitHub 工具）{" "}
                <span className="count">{externalTools.length}</span>
              </h2>
            </div>
            {externalTools.length === 0 ? (
              <EmptyBlock
                icon="plug"
                title="还没有接入插件"
                detail="在上方提交 GitHub 仓库地址，即可接入第一个插件。"
              />
            ) : (
              <ul className="external-list">
                {externalTools.map((tool) => (
                  <li key={tool.id} className="external-card">
                    <div className="external-card__main">
                      <div className="external-card__head">
                        <h3>{tool.name}</h3>
                        <span
                          className={`pill pill--${externalStatusTone(tool.status)}`}
                          title={`status: ${tool.status}`}
                        >
                          {externalStatusLabel(tool.status)}
                        </span>
                        <span className={`pill ${tool.enabled ? "pill--ok" : ""}`}>
                          {tool.enabled ? "已启用" : "未启用"}
                        </span>
                      </div>
                      <p className="external-card__repo">
                        <code>{tool.repo_url}</code>
                      </p>
                      <div className="external-card__meta">
                        <span title={tool.commit || ""}>
                          版本（commit） {tool.commit ? tool.commit.slice(0, 10) : "—"}
                        </span>
                        <span>许可 {tool.license || "—"}</span>
                        <span title={tool.adapter_type || ""}>
                          适配器 {adapterLabel(tool.adapter_type)}
                        </span>
                        <span>语言 {tool.language || "—"}</span>
                        <span>超时 {tool.timeout_s} 秒</span>
                      </div>
                      <div className="chips chips--tight">
                        {(tool.capabilities ?? []).length ? (
                          tool.capabilities.map((capability) => (
                            <span
                              className="chip"
                              key={capability}
                              title={capability}
                            >
                              {capabilityLabel(capability)}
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
                        <p title={tool.network || ""}>
                          <span>网络</span>
                          {networkLabel(tool.network)}
                        </p>
                        {tool.log_path ? (
                          <p>
                            <span>日志</span>
                            <code>{tool.log_path}</code>
                          </p>
                        ) : null}
                      </div>
                      {tool.healthcheck_output ? (
                        <details className="edge-list">
                          <summary>健康检查输出</summary>
                          <pre>{tool.healthcheck_output}</pre>
                        </details>
                      ) : null}
                      {tool.error ? (
                        <p className="form-error" role="alert">
                          {tool.error}
                        </p>
                      ) : null}
                    </div>
                    <div className="external-card__actions external-card__actions--stack">
                      {tool.ready_to_enable && !tool.enabled ? (
                        <button
                          type="button"
                          className="btn btn--primary"
                          onClick={() => void enableTool(tool.id)}
                          disabled={actionBusy}
                          aria-busy={enablingId === tool.id}
                        >
                          <Icon name="check" size={18} />
                          {enablingId === tool.id ? "正在启用…" : "启用插件"}
                        </button>
                      ) : tool.enabled ? (
                        <button
                          type="button"
                          className="btn btn--warn"
                          onClick={() => void toggleTool(tool.id, false, tool.name)}
                          disabled={actionBusy}
                          aria-busy={togglingId === tool.id}
                        >
                          <Icon
                            name={togglingId === tool.id ? "refresh" : "close"}
                            size={18}
                          />
                          {togglingId === tool.id ? "正在停用…" : "停用"}
                        </button>
                      ) : (
                        <span className="muted">
                          通过健康检查并满足启用条件后可在此启用。
                        </span>
                      )}
                      <button
                        type="button"
                        className="btn btn--ghost btn--danger"
                        onClick={() => {
                          setDeleteError("");
                          setDeleteTarget(tool);
                        }}
                        disabled={actionBusy}
                      >
                        <Icon name="trash" size={18} />
                        删除
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      ) : tab === "mcp" ? (
        <UnsupportedPanel
          tabId="mcp"
          title={mcpInfo?.label || "MCP 服务器"}
          reason={mcpReason}
          description="本版本不提供 MCP 服务器接入，不会连接或启用任何 MCP 服务器，也不会出现在 Agent 可用工具中。"
          planned="服务器名称、传输方式（stdio / HTTP）、启动命令或 URL、提供的工具清单、健康状态、启用开关。以上字段 0.6.1 不提供录入与启停。"
        />
      ) : (
        <UnsupportedPanel
          tabId="skills"
          title={skillInfo?.label || "技能"}
          reason={skillReason}
          description="本版本不提供技能包管理，不会加载或启用任何技能，也不会出现在 Agent 可用工具中。"
          planned="技能名称、说明、适用场景、版本、启用状态。以上字段 0.6.1 不提供录入与启停。"
        />
      )}

      {!loading && !loadError ? (
        <section className="card tools-section" aria-labelledby="agent-tools-title">
          <div className="section-head">
            <div>
              <h2 id="agent-tools-title">
                Agent 可用工具 <span className="count">{agentTools.length}</span>
              </h2>
              <p className="card__sub">
                内置已启用工具与已启用插件的并集（真实可调用集合）；停用或删除后会即时移除。
              </p>
            </div>
          </div>
          {agentTools.length === 0 ? (
            <p className="muted">当前没有可供 Agent 调用的工具。</p>
          ) : (
            <div className="chips">
              {agentTools.map((tool) => (
                <span
                  className="chip"
                  key={tool.id}
                  title={`${tool.id} · ${tool.kind === "builtin" ? "内置工具" : "插件"}`}
                >
                  {tool.label}
                  <span className="chip__sub">
                    {tool.kind === "builtin" ? "内置" : "插件"}
                  </span>
                  {tool.label !== tool.id ? (
                    <span className="term-en">{tool.id}</span>
                  ) : null}
                </span>
              ))}
            </div>
          )}
        </section>
      ) : null}

      <Modal
        open={Boolean(deleteTarget)}
        title="删除插件"
        subtitle={deleteTarget?.name}
        size="sm"
        onClose={() => {
          if (!deleting) setDeleteTarget(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setDeleteTarget(null)}
              disabled={deleting}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void confirmDeleteTool()}
              disabled={deleting}
              aria-busy={deleting}
            >
              {deleting ? "正在删除…" : "确认删除"}
            </button>
          </>
        }
      >
        <p>
          确认删除插件 <strong>「{deleteTarget?.name}」</strong> 吗？
        </p>
        <p className="muted">
          将删除该插件的注册记录与本地缓存文件（{deleteTarget?.clone_path || "缓存目录"}
          ），并从 Agent 可用工具中移除，删除后不可恢复。
        </p>
        {deleteError ? (
          <p className="form-error" role="alert">
            {deleteError}
          </p>
        ) : null}
      </Modal>
    </div>
  );
}
