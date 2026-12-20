import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type MouseEvent,
  type ReactNode,
} from "react";
import { Glyph } from "./Glyph";
import { panels, type PanelId, type Tone } from "./mock";
import {
  api,
  type ApiSettings,
  type AssetGraph,
  type AssetInfo,
  type ExternalTool,
  type FailureInfo,
  type KnowledgeFact,
  type OnboardingJob,
  type RecordItem,
  type RecordsResponse,
  type ToolInfo,
} from "./api";

const emptyMessages: Record<PanelId, string> = {
  "auto-tools": "暂无工具",
  "asset-grid": "暂无资产记录",
  "field-records": "暂无历史记录",
  "failure-vault": "暂无失败记录",
  "intel-repository": "没有匹配的记录",
  settings: "暂无配置",
};

function DrawerState({ children }: { children: ReactNode }) {
  return <div className="drawer-state">{children}</div>;
}

function DataRow({
  title,
  subtitle,
  meta,
  tag,
  tone = "cyan",
  children,
}: {
  title: string;
  subtitle?: string;
  meta?: string;
  tag?: string;
  tone?: Tone;
  children?: ReactNode;
}) {
  return (
    <article className={`drawer-row tone-${tone}`}>
      <div className="drawer-row__main">
        <span className="drawer-row__bullet" aria-hidden="true" />
        <div className="drawer-row__body">
          <h3>{title}</h3>
          {subtitle ? <p>{subtitle}</p> : null}
          {children}
        </div>
      </div>
      {meta || tag ? (
        <div className="drawer-row__meta">
          {tag ? <span className="drawer-row__tag">{tag}</span> : null}
          {meta ? <span className="drawer-row__num">{meta}</span> : null}
        </div>
      ) : null}
    </article>
  );
}

function SectionTitle({ children }: { children: ReactNode }) {
  return <h3 className="drawer-section-title">{children}</h3>;
}

function ToolRows({ tools }: { tools: ToolInfo[] }) {
  return (
    <>
      {tools.map((tool) => {
        const tone: Tone =
          tool.health === "ready" ? "mint" : tool.health === "degraded" ? "amber" : "red";
        return (
          <DataRow
            key={tool.name}
            title={tool.name}
            subtitle={tool.description}
            tag={tool.health}
            tone={tone}
            meta={tool.timeout_s === null ? "timeout —" : `timeout ${tool.timeout_s}s`}
          >
            <div className="drawer-row__chips">
              <span>{tool.enabled ? "ENABLED" : "DISABLED"}</span>
              <span>{tool.category}</span>
              <span>{tool.source}</span>
            </div>
          </DataRow>
        );
      })}
    </>
  );
}

function AssetGrid({
  assets,
  selectedId,
  onSelect,
  graph,
  graphLoading,
  graphError,
}: {
  assets: AssetInfo[];
  selectedId: string;
  onSelect: (id: string) => void;
  graph: AssetGraph | null;
  graphLoading: boolean;
  graphError: string;
}) {
  const selected =
    assets.find((asset) => asset.asset_id === selectedId) ?? assets[0];
  return (
    <>
      <div className="asset-picker">
        {assets.map((asset) => (
          <button
            key={asset.asset_id}
            type="button"
            className={`asset-pick${asset.asset_id === selected?.asset_id ? " is-selected" : ""}`}
            onClick={() => onSelect(asset.asset_id)}
            aria-pressed={asset.asset_id === selected?.asset_id}
          >
            <span className="asset-pick__name">{asset.name}</span>
            <span className="asset-pick__meta">
              {asset.host}:{asset.ports.join(",") || "—"}
            </span>
          </button>
        ))}
      </div>
      {selected ? (
        <div className="asset-detail">
          <h3>{selected.name}</h3>
          <p>
            {selected.host} · ports {selected.ports.join(", ") || "—"} ·{" "}
            {selected.services.join(", ") || "—"}
          </p>
          <p className="drawer-row__line">
            <span>TECH</span> {selected.technologies.join(", ") || "—"}
          </p>
          <p className="drawer-row__line">
            <span>SCOPE</span>{" "}
            {selected.scope.length
              ? `${selected.scope.slice(0, 4).join(" · ")}${
                  selected.scope.length > 4
                    ? ` · +${selected.scope.length - 4} more`
                    : ""
                }`
              : "—"}
          </p>
          <p className="drawer-row__line">
            <span>EVIDENCE</span>{" "}
            {selected.evidence_ids.length
              ? `${selected.evidence_ids.slice(0, 4).join(" · ")}${
                  selected.evidence_ids.length > 4
                    ? ` · +${selected.evidence_ids.length - 4} more`
                    : ""
                }`
              : "—"}
          </p>
          <p className="drawer-row__line">
            <span>OBSERVATIONS</span> {selected.observation_count} · first seen{" "}
            {selected.first_seen}
          </p>
          <p className="drawer-row__line drawer-row__line--detail">
            {selected.details}
          </p>
          <div className="drawer-row__chips">
            {selected.tags.map((tag) => (
              <span key={tag}>{tag}</span>
            ))}
          </div>
        </div>
      ) : null}
      <SectionTitle>关系图</SectionTitle>
      {graphLoading ? (
        <p className="drawer-row__line">正在加载关系图…</p>
      ) : graphError ? (
        <p className="drawer-save-error">{graphError}</p>
      ) : graph ? (
        <div className="relationship-map">
          <div className="relationship-map__nodes">
            {[...graph.nodes]
              .sort((left, right) => {
                const priority: Record<string, number> = {
                  asset: 0,
                  finding: 1,
                  evidence: 2,
                  kb: 3,
                };
                return (priority[left.type] ?? 9) - (priority[right.type] ?? 9);
              })
              .slice(0, 20)
              .map((node) => (
              <span
                className={`rel-node rel-node--${node.type}`}
                key={node.id}
                title={node.id}
              >
                {node.label}
              </span>
              ))}
            {graph.nodes.length > 20 ? (
              <span className="rel-node rel-node--more">
                +{graph.nodes.length - 20} nodes
              </span>
            ) : null}
          </div>
          <div className="relationship-map__edges">
            {[...graph.edges]
              .sort((left, right) => {
                const priority: Record<string, number> = {
                  pivots_to: 0,
                  reachable_from: 0,
                  used_by: 0,
                  uses_database: 0,
                  has_finding: 1,
                  evidenced_by: 2,
                  supported_by_kb: 3,
                };
                return (
                  (priority[left.relation] ?? 9) -
                  (priority[right.relation] ?? 9)
                );
              })
              .slice(0, 24)
              .map((edge, index) => (
              <code key={`${edge.source}-${edge.target}-${index}`}>
                {edge.source} → {edge.relation} → {edge.target}
              </code>
              ))}
          </div>
          <p className="drawer-row__line">
            <span>EVIDENCE TOTAL</span> {graph.evidence_total} · showing{" "}
            {Math.min(graph.nodes.length, 20)} nodes
          </p>
        </div>
      ) : (
        <p className="drawer-row__line">暂无关系图</p>
      )}
    </>
  );
}

function ExternalToolRows({
  tools,
  onEnable,
  enablingId,
}: {
  tools: ExternalTool[];
  onEnable: (id: string) => void;
  enablingId: string;
}) {
  return (
    <>
      {tools.map((tool) => (
        <DataRow
          key={tool.id}
          title={tool.name}
          subtitle={`${tool.repo_url} · commit ${tool.commit.slice(0, 10)} · ${tool.license}`}
          tag={tool.status}
          tone={
            tool.status === "ready"
              ? "mint"
              : tool.status === "failed" || tool.status === "needs_adapter"
                ? "red"
                : "amber"
          }
          meta={`${tool.adapter_type} / ${tool.enabled ? "ENABLED" : "DISABLED"}`}
        >
          <div className="drawer-row__chips">
            {tool.capabilities.map((capability) => (
              <span key={capability}>{capability}</span>
            ))}
          </div>
          <p className="drawer-row__line">
            <span>HEALTH</span>{" "}
            {tool.healthcheck_passed ? "PASSED" : tool.error || "NOT READY"}
          </p>
          <p className="drawer-row__line">
            <span>ENTRY</span> {tool.entrypoint || "—"} · timeout{" "}
            {tool.timeout_s}s
          </p>
          {tool.error ? (
            <p className="drawer-row__line drawer-save-error">{tool.error}</p>
          ) : null}
          {tool.ready_to_enable && !tool.enabled ? (
            <button
              type="button"
              className="drawer-action"
              onClick={() => onEnable(tool.id)}
              disabled={enablingId === tool.id}
            >
              {enablingId === tool.id ? "ENABLING…" : "ENABLE TOOL"}
            </button>
          ) : null}
        </DataRow>
      ))}
    </>
  );
}

function OnboardingProgress({
  job,
  onEnable,
  onRetry,
  enablingId,
  retrying,
}: {
  job: OnboardingJob;
  onEnable: (id: string) => void;
  onRetry: (id: string) => void;
  enablingId: string;
  retrying: boolean;
}) {
  const stages = ["fetching", "cloning", "detecting", "building", "healthcheck", "ready"];
  const current = job.stage === "failed" ? stages.length : stages.indexOf(job.stage);
  return (
    <div className="onboarding-box">
      <div className="onboarding-box__head">
        <strong>ONBOARDING / {job.repo_url}</strong>
        <span>{job.status} · {job.stage} · {job.progress}%</span>
      </div>
      <div className="onboarding-steps">
        {stages.map((stage, index) => (
          <span
            key={stage}
            className={`onboarding-step${
              job.stage === "failed" && index === stages.length - 1
                ? " is-failed"
                : index < current || (job.stage === "ready" && index <= current)
                  ? " is-done"
                  : index === current
                    ? " is-active"
                    : ""
            }`}
          >
            {stage}
          </span>
        ))}
      </div>
      <div className="onboarding-progress">
        <span style={{ width: `${Math.max(0, Math.min(100, job.progress))}%` }} />
      </div>
      {job.error ? (
        <p className="drawer-save-error" role="alert">
          {job.error}
        </p>
      ) : null}
      {job.manifest?.ready_to_enable && !job.manifest.enabled ? (
        <button
          type="button"
          className="drawer-action"
          onClick={() => onEnable(job.manifest!.id)}
          disabled={enablingId === job.manifest.id}
        >
          {enablingId === job.manifest.id ? "ENABLING…" : "ENABLE TOOL"}
        </button>
      ) : null}
      {job.status === "failed" ? (
        <button
          type="button"
          className="drawer-action"
          onClick={() => onRetry(job.id)}
          disabled={retrying}
        >
          {retrying ? "RETRYING…" : "RETRY ONBOARDING"}
        </button>
      ) : null}
      {job.logs.length ? (
        <div className="onboarding-logs" aria-label="接入日志">
          {job.logs.slice(-3).map((line, index) => (
            <code key={`${line}-${index}`}>{line}</code>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ToolRack({
  tools,
  externalTools,
  job,
  repoUrl,
  onRepoChange,
  onStart,
  onEnable,
  onRetry,
  starting,
  enablingId,
  retrying,
  error,
}: {
  tools: ToolInfo[];
  externalTools: ExternalTool[];
  job: OnboardingJob | null;
  repoUrl: string;
  onRepoChange: (value: string) => void;
  onStart: (event: FormEvent<HTMLFormElement>) => void;
  onEnable: (id: string) => void;
  onRetry: (id: string) => void;
  starting: boolean;
  enablingId: string;
  retrying: boolean;
  error: string;
}) {
  return (
    <>
      <form className="drawer-search" onSubmit={onStart}>
        <input
          type="url"
          value={repoUrl}
          onChange={(event) => onRepoChange(event.target.value)}
          placeholder="https://github.com/owner/repo"
          aria-label="GitHub 仓库 URL"
        />
        <button type="submit" disabled={starting}>
          {starting ? "STARTING…" : "+ ADD FROM GITHUB"}
        </button>
      </form>
      {error ? (
        <p className="drawer-save-error" role="alert">
          {error}
        </p>
      ) : null}
      {job ? (
        <OnboardingProgress
          job={job}
          onEnable={onEnable}
          onRetry={onRetry}
          enablingId={enablingId}
          retrying={retrying}
        />
      ) : null}
      <SectionTitle>内置工具</SectionTitle>
      <ToolRows tools={tools} />
      <SectionTitle>外部工具</SectionTitle>
      {externalTools.length ? (
        <ExternalToolRows
          tools={externalTools}
          onEnable={onEnable}
          enablingId={enablingId}
        />
      ) : (
        <div className="empty-note">
          <strong>暂无外部工具</strong>
        </div>
      )}
    </>
  );
}

function RecordRows({ records }: { records: RecordsResponse }) {
  const sessionRows = records.sessions;
  const traceRows = records.traces;
  return (
    <>
      <a className="drawer-action" href={api.recordsExportUrl} download>
        导出记录 · JSON
      </a>
      {sessionRows.length ? (
        <>
          <SectionTitle>历史会话</SectionTitle>
          {sessionRows.map((record: RecordItem) => (
            <DataRow
              key={`session-${record.id}`}
              title={`${record.task_id} / ${record.status}`}
              subtitle={record.final_result || record.stop_reason || record.jsonl_path}
              tag="SESSION"
              tone={record.success ? "mint" : record.stop_reason === "stopped" ? "amber" : "red"}
              meta={`${record.event_count} events`}
            >
              <p className="drawer-row__line">
                <span>MODE</span> {record.mode ?? "—"}
              </p>
              <p className="drawer-row__line">
                <span>JSONL</span> {record.jsonl_path}
              </p>
            </DataRow>
          ))}
        </>
      ) : null}
      {traceRows.length ? (
        <>
          <SectionTitle>运行轨迹</SectionTitle>
          {traceRows.map((record) => (
            <DataRow
              key={`trace-${record.id}`}
              title={`${record.task_id} / ${record.system ?? "run"}`}
              subtitle={record.final_result || record.stop_reason}
              tag={record.kind}
              tone={record.success ? "mint" : "red"}
              meta={record.stop_reason}
            >
              <p className="drawer-row__line">
                <span>JSONL</span> {record.jsonl_path}
              </p>
            </DataRow>
          ))}
        </>
      ) : null}
    </>
  );
}

function FailureRows({ failures }: { failures: FailureInfo[] }) {
  return (
    <>
      {failures.map((failure) => (
        <DataRow
          key={failure.id}
          title={`${failure.task_id} / ${failure.failure_type}`}
          subtitle={failure.reason}
          tag={failure.system || "run"}
          tone={failure.failure_type === "planning_loop" ? "amber" : "red"}
          meta={failure.stop_reason}
        >
          <p className="drawer-row__line">
            <span>RETRY</span> {failure.retry_suggestion}
          </p>
          <p className="drawer-row__line">
            <span>TRACE</span> {failure.log_file}
          </p>
          <a
            className="drawer-row__link"
            href={failure.replay_url}
            target="_blank"
            rel="noreferrer"
          >
            查看原始日志 ↗
          </a>
        </DataRow>
      ))}
    </>
  );
}

function KnowledgeRows({ facts }: { facts: KnowledgeFact[] }) {
  return (
    <>
      {facts.map((fact) => (
        <DataRow
          key={`${fact.run_id}-${fact.fact_id}`}
          title={fact.value}
          subtitle={`${fact.source} · evidence ${fact.evidence_event}`}
          tag={fact.type}
          tone="cyan"
          meta={`confidence ${fact.confidence.toFixed(2)}`}
        >
          <div className="drawer-row__chips">
            <span>task {fact.task_id}</span>
            <span>run {fact.run_id}</span>
            {fact.tags.map((tag) => (
              <span key={tag}>{tag}</span>
            ))}
          </div>
        </DataRow>
      ))}
    </>
  );
}

function SettingsPanel({
  settings,
  saving,
  saveError,
  onUpdate,
}: {
  settings: ApiSettings;
  saving: boolean;
  saveError: string;
  onUpdate: (patch: {
    cache_enabled?: boolean;
    theme?: ApiSettings["theme"];
  }) => void;
}) {
  const budgetRows: Array<[string, string | number]> = [
    ["PLANNER_ROUNDS", settings.budgets.max_planner_rounds],
    ["EXECUTOR_STEPS", settings.budgets.max_executor_steps],
    ["TOTAL_STEPS", settings.budgets.max_total_steps],
    ["RUN_TOKENS", settings.budgets.max_run_tokens],
    ["RUN_SECONDS", settings.budgets.max_run_seconds],
    ["COMPRESS_AT", settings.budgets.compression_token_threshold],
  ];
  return (
    <>
      {saveError ? (
        <p className="drawer-save-error" role="alert">
          {saveError}
        </p>
      ) : null}
      <SectionTitle>模型</SectionTitle>
      {Object.entries(settings.models).map(([role, model]) => (
        <DataRow
          key={role}
          title={role.toUpperCase()}
          subtitle={model ?? "NOT CONFIGURED"}
          tag={model ? "CONFIGURED" : "MISSING"}
          tone={model ? "mint" : "red"}
        />
      ))}
      <DataRow
        title="API KEY"
        subtitle={
          settings.api_key_configured
            ? "已配置"
            : "未配置"
        }
        tone={settings.api_key_configured ? "mint" : "amber"}
      />
      <SectionTitle>预算上限</SectionTitle>
      {budgetRows.map(([label, value]) => (
        <DataRow key={label} title={label} meta={String(value)} tone="cyan" />
      ))}
      <SectionTitle>偏好</SectionTitle>
      <div className="settings-control">
        <div>
          <strong>缓存</strong>
        </div>
        <button
          type="button"
          className={`toggle-button${settings.cache_enabled ? " is-on" : ""}`}
          onClick={() => onUpdate({ cache_enabled: !settings.cache_enabled })}
          aria-pressed={settings.cache_enabled}
          disabled={saving}
        >
          {settings.cache_enabled ? "开启" : "关闭"}
        </button>
      </div>
      <div className="settings-control">
        <div>
          <strong>主题</strong>
        </div>
        <select
          className="theme-select"
          value={settings.theme}
          onChange={(event) =>
            onUpdate({ theme: event.target.value as ApiSettings["theme"] })
          }
          disabled={saving}
          aria-label="主题"
        >
          <option value="obsidian">OBSIDIAN</option>
          <option value="amber">AMBER</option>
          <option value="mint">MINT</option>
        </select>
      </div>
    </>
  );
}

export function DataDrawer({
  panelId,
  onClose,
  heading,
}: { panelId: PanelId } & (
  | { onClose: () => void; heading?: never }
  | { onClose?: never; heading: string }
)) {
  const panel = panels.find((item) => item.id === panelId) ?? panels[0];
  const title = panelId === "auto-tools" ? "工具管理" : panel.zh;
  const closeRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLElement>(null);
  const titleId = `drawer-title-${panelId}`;
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [assets, setAssets] = useState<AssetInfo[]>([]);
  const [records, setRecords] = useState<RecordsResponse | null>(null);
  const [failures, setFailures] = useState<FailureInfo[]>([]);
  const [knowledge, setKnowledge] = useState<KnowledgeFact[]>([]);
  const [settings, setSettings] = useState<ApiSettings | null>(null);
  const [searchInput, setSearchInput] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [externalTools, setExternalTools] = useState<ExternalTool[]>([]);
  const [job, setJob] = useState<OnboardingJob | null>(null);
  const [repoUrl, setRepoUrl] = useState("");
  const [starting, setStarting] = useState(false);
  const [enablingId, setEnablingId] = useState("");
  const [retryingJob, setRetryingJob] = useState(false);
  const [toolError, setToolError] = useState("");
  const [selectedAssetId, setSelectedAssetId] = useState("");
  const [assetGraph, setAssetGraph] = useState<AssetGraph | null>(null);
  const [assetGraphLoading, setAssetGraphLoading] = useState(false);
  const [assetGraphError, setAssetGraphError] = useState("");

  useEffect(() => {
    if (!onClose) return;
    const previousActive = document.activeElement;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const timer = window.setTimeout(() => closeRef.current?.focus(), 40);
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== "Tab" || !dialogRef.current) return;
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(
          'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((element) => !element.hasAttribute("disabled"));
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
      if (previousActive instanceof HTMLElement) previousActive.focus();
    };
  }, [onClose]);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      if (panelId === "auto-tools") {
        const response = await api.getToolsWithExternal();
        setTools(response.tools);
        setExternalTools(response.external_tools);
      } else if (panelId === "asset-grid") {
        const response = await api.getAssets();
        setAssets(response.assets);
        setSelectedAssetId((current) =>
          response.assets.some((asset) => asset.asset_id === current)
            ? current
            : response.assets[0]?.asset_id ?? "",
        );
      } else if (panelId === "field-records") {
        setRecords(await api.getRecords());
      } else if (panelId === "failure-vault") {
        setFailures((await api.getFailures()).failures);
      } else if (panelId === "intel-repository") {
        const response = await api.getKnowledge(searchQuery);
        setKnowledge(response.notes);
      } else {
        const next = await api.getSettings();
        setSettings(next);
        document.documentElement.dataset.theme = next.theme;
      }
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : "data request failed");
    } finally {
      setLoading(false);
    }
  }, [panelId, searchQuery]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (panelId !== "asset-grid" || !selectedAssetId) return;
    let cancelled = false;
    setAssetGraphLoading(true);
    setAssetGraphError("");
    api
      .getAssetGraph(selectedAssetId)
      .then((graph) => {
        if (!cancelled) setAssetGraph(graph);
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setAssetGraph(null);
          setAssetGraphError(
            error instanceof Error ? error.message : "asset graph failed",
          );
        }
      })
      .finally(() => {
        if (!cancelled) setAssetGraphLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [panelId, selectedAssetId]);

  const refreshTools = useCallback(async () => {
    try {
      const response = await api.getToolsWithExternal();
      setTools(response.tools);
      setExternalTools(response.external_tools);
    } catch (error) {
      setToolError(error instanceof Error ? error.message : "tools refresh failed");
    }
  }, []);

  const jobId = job?.id;
  const jobStatus = job?.status;
  useEffect(() => {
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
          await refreshTools();
          window.clearInterval(timer);
        }
      } catch (error) {
        if (!cancelled) {
          setToolError(error instanceof Error ? error.message : "onboarding poll failed");
          window.clearInterval(timer);
        }
      }
    }, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [jobId, jobStatus, refreshTools]);

  const startOnboarding = useCallback(
    async (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const value = repoUrl.trim();
      if (!value || starting) return;
      setStarting(true);
      setToolError("");
      try {
        const created = await api.onboardTool(value);
        setJob(await api.getOnboarding(created.job_id));
        setRepoUrl("");
      } catch (error) {
        setToolError(error instanceof Error ? error.message : "onboarding start failed");
      } finally {
        setStarting(false);
      }
    },
    [repoUrl, starting],
  );

  const enableTool = useCallback(
    async (toolId: string) => {
      setEnablingId(toolId);
      setToolError("");
      try {
        await api.enableTool(toolId);
        await refreshTools();
        if (job) {
          setJob(await api.getOnboarding(job.id));
        }
      } catch (error) {
        setToolError(error instanceof Error ? error.message : "tool enable failed");
      } finally {
        setEnablingId("");
      }
    },
    [job, refreshTools],
  );

  const retryOnboarding = useCallback(
    async (jobId: string) => {
      if (retryingJob) return;
      setRetryingJob(true);
      setToolError("");
      try {
        const created = await api.retryToolOnboarding(jobId);
        setJob(await api.getOnboarding(created.job_id));
      } catch (error) {
        setToolError(error instanceof Error ? error.message : "onboarding retry failed");
      } finally {
        setRetryingJob(false);
      }
    },
    [retryingJob],
  );

  const updateSettings = useCallback(
    async (patch: { cache_enabled?: boolean; theme?: ApiSettings["theme"] }) => {
      setSaving(true);
      setSaveError("");
      try {
        const next = await api.updateSettings(patch);
        setSettings(next);
        document.documentElement.dataset.theme = next.theme;
      } catch (error) {
        setSaveError(error instanceof Error ? error.message : "settings update failed");
      } finally {
        setSaving(false);
      }
    },
    [],
  );

  const hasData = (() => {
    if (panelId === "auto-tools") return tools.length > 0 || externalTools.length > 0;
    if (panelId === "asset-grid") return assets.length > 0;
    if (panelId === "field-records") {
      return Boolean(records && (records.sessions.length || records.traces.length));
    }
    if (panelId === "failure-vault") return failures.length > 0;
    if (panelId === "intel-repository") return knowledge.length > 0;
    return Boolean(settings);
  })();

  const handleBackdrop = (event: MouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) onClose?.();
  };

  const renderContent = () => {
    if (loading) {
      return (
        <DrawerState>
          <span className="loader-ring" aria-hidden="true" />
          <strong>正在加载…</strong>
        </DrawerState>
      );
    }
    if (loadError) {
      return (
        <DrawerState>
          <strong className="drawer-state__error">加载失败</strong>
          <span>{loadError}</span>
          <button type="button" className="drawer-action" onClick={() => void load()}>
            重新加载
          </button>
        </DrawerState>
      );
    }
    if (!hasData) {
      return (
        <DrawerState>
          <strong>{emptyMessages[panelId]}</strong>
          <button type="button" className="drawer-action" onClick={() => void load()}>
            刷新
          </button>
        </DrawerState>
      );
    }
    if (panelId === "auto-tools") {
      return (
        <ToolRack
          tools={tools}
          externalTools={externalTools}
          job={job}
          repoUrl={repoUrl}
          onRepoChange={setRepoUrl}
          onStart={(event) => void startOnboarding(event)}
          onEnable={(id) => void enableTool(id)}
          onRetry={(id) => void retryOnboarding(id)}
          starting={starting}
          enablingId={enablingId}
          retrying={retryingJob}
          error={toolError}
        />
      );
    }
    if (panelId === "asset-grid") {
      return (
        <AssetGrid
          assets={assets}
          selectedId={selectedAssetId}
          onSelect={setSelectedAssetId}
          graph={assetGraph}
          graphLoading={assetGraphLoading}
          graphError={assetGraphError}
        />
      );
    }
    if (panelId === "field-records" && records) return <RecordRows records={records} />;
    if (panelId === "failure-vault") return <FailureRows failures={failures} />;
    if (panelId === "intel-repository") return <KnowledgeRows facts={knowledge} />;
    if (panelId === "settings" && settings) {
      return (
        <SettingsPanel
          settings={settings}
          saving={saving}
          saveError={saveError}
          onUpdate={(patch) => void updateSettings(patch)}
        />
      );
    }
    return null;
  };

  const search = panelId === "intel-repository" ? (
    <form
      className="drawer-search"
      onSubmit={(event) => {
        event.preventDefault();
        setSearchQuery(searchInput);
      }}
    >
      <input
        type="search"
        value={searchInput}
        onChange={(event) => setSearchInput(event.target.value)}
        placeholder="搜索事实、证据 ID 或标签"
        aria-label="搜索知识仓库"
      />
      <button type="submit">搜索</button>
      {searchQuery ? (
        <button
          type="button"
          onClick={() => {
            setSearchInput("");
            setSearchQuery("");
          }}
        >
          清除
        </button>
      ) : null}
    </form>
  ) : null;

  if (heading) {
    return (
      <>
        <header className="console-pagehead">
          <h1 tabIndex={-1}>{heading}</h1>
        </header>
        <section className="console-data" aria-label={heading} aria-busy={loading}>
          {search}
          <div className="console-data__body">{renderContent()}</div>
        </section>
      </>
    );
  }

  return (
    <div className="drawer-layer">
      <div
        className="drawer-backdrop"
        role="presentation"
        onMouseDown={handleBackdrop}
      />
      <aside
        className={`drawer tone-${panel.tone}${
          panelId === "asset-grid" || panelId === "auto-tools"
            ? " drawer--wide"
            : ""
        }`}
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="drawer__heading">
          <span className="drawer__glyph">
            <Glyph id={panel.id} />
          </span>
          <h2 id={titleId}>{title}</h2>
          <button
            ref={closeRef}
            type="button"
            className="drawer__close"
            onClick={onClose}
            aria-label="关闭抽屉"
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>
        {search}
        <div className="drawer__list" role="list">
          {renderContent()}
        </div>
      </aside>
    </div>
  );
}
