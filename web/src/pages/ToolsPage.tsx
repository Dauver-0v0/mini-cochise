import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { useSearchParams } from "react-router-dom";
import {
  api,
  type ExternalTool,
  type McpServer,
  type McpServerInput,
  type OnboardingJob,
  type Skill,
  type SkillInput,
  type ToolInfo,
} from "../api";
import {
  adapterLabel,
  agentToolId,
  agentToolKind,
  agentToolKindLabel,
  capabilityLabel,
  externalStatusLabel,
  externalStatusTone,
  jobStatusLabel,
  mcpStatusLabel,
  mcpStatusTone,
  mcpToolFullName,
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
  Field,
  Icon,
  LoadingBlock,
  TermEn,
  errorMessage,
  formatDateTime,
  formatDuration,
  shortId,
  splitLines,
  splitTags,
} from "../components/ui";

type ToolTab = "builtin" | "plugins" | "mcp" | "skills";

const TABS: Array<{ id: ToolTab; label: string }> = [
  { id: "builtin", label: "内置工具" },
  { id: "plugins", label: "插件" },
  { id: "mcp", label: "MCP 服务器" },
  { id: "skills", label: "技能" },
];

const STAGES = ["fetching", "cloning", "detecting", "building", "healthcheck", "ready"];

interface AgentToolEntry {
  id: string;
  label: string;
  kind: "builtin" | "plugin" | "mcp";
}

type BusyMap = Record<string, string>;

function normalizeTab(value: string | null): ToolTab {
  return value === "plugins" || value === "mcp" || value === "skills"
    ? value
    : "builtin";
}

/** Immutable set/clear for per-item busy maps. */
function setBusyKey(map: BusyMap, key: string, value: string | null): BusyMap {
  const next = { ...map };
  if (value === null) delete next[key];
  else next[key] = value;
  return next;
}

/** Parse `KEY=VALUE` lines for MCP env; values keep everything after the first `=`. */
function parseEnvLines(text: string): { env: Record<string, string>; error?: string } {
  const env: Record<string, string> = {};
  for (const line of splitLines(text)) {
    const index = line.indexOf("=");
    if (index <= 0) {
      return { env, error: `环境变量需为 KEY=VALUE（每行一个）：${line}` };
    }
    const key = line.slice(0, index).trim();
    const value = line.slice(index + 1);
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      return { env, error: `环境变量名不合法：${key}` };
    }
    env[key] = value;
  }
  return { env };
}

function jobTone(status: string): string {
  if (status === "failed") return "pill--bad";
  if (status === "completed") return "pill--ok";
  return "pill--warn";
}

function OnboardingProgress({
  job,
  onEnable,
  onRetry,
  busy,
  retrying,
}: {
  job: OnboardingJob;
  onEnable: (toolId: string) => void;
  onRetry: (jobId: string) => void;
  busy: boolean;
  retrying: boolean;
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
            className={`pill ${jobTone(job.status)}`}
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
            aria-busy={busy}
          >
            <Icon name="check" size={18} />
            {busy ? "正在启用…" : "启用该插件"}
          </button>
        ) : null}
        {job.status === "failed" ? (
          <button
            type="button"
            className="btn"
            onClick={() => onRetry(job.id)}
            disabled={retrying}
            aria-busy={retrying}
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

/* ------------------------------------------------------------------ */
/* 0.6.2: MCP server create / edit form                                */
/* ------------------------------------------------------------------ */

function McpServerModal({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean;
  editing: McpServer | null;
  onClose: () => void;
  onSaved: (server: McpServer) => void | Promise<void>;
}) {
  const formId = useId();
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [argsText, setArgsText] = useState("");
  const [envText, setEnvText] = useState("");
  const [clearEnv, setClearEnv] = useState(false);
  const [timeoutS, setTimeoutS] = useState("30");
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setCommand(editing?.command ?? "");
    setArgsText((editing?.args ?? []).join("\n"));
    setEnvText("");
    setClearEnv(false);
    setTimeoutS(String(editing?.timeout_s ?? 30));
    setEnabled(editing ? Boolean(editing.enabled) : true);
    setSaving(false);
    setError("");
  }, [open, editing]);

  if (!open) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const trimmedName = name.trim();
    const trimmedCommand = command.trim();
    if (!trimmedName) {
      setError("请填写服务器名称");
      return;
    }
    if (!trimmedCommand) {
      setError("请填写启动命令");
      return;
    }
    const timeout = Number(timeoutS.trim() || "30");
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 300) {
      setError("超时需为 1–300 的整数秒");
      return;
    }
    const parsedEnv = parseEnvLines(envText);
    if (parsedEnv.error) {
      setError(parsedEnv.error);
      return;
    }
    setSaving(true);
    setError("");
    try {
      const payload: McpServerInput = {
        name: trimmedName,
        command: trimmedCommand,
        args: splitLines(argsText),
        timeout_s: timeout,
        enabled,
      };
      // Contract env semantics: omit -> keep stored values; {} -> clear.
      if (clearEnv) payload.env = {};
      else if (Object.keys(parsedEnv.env).length > 0) payload.env = parsedEnv.env;
      const saved = editing
        ? await api.updateMcpServer(editing.id, payload)
        : await api.createMcpServer(payload);
      await onSaved(saved);
    } catch (reason) {
      setError(errorMessage(reason, editing ? "保存 MCP 服务器失败" : "新增 MCP 服务器失败"));
    } finally {
      setSaving(false);
    }
  };

  const existingKeys = editing?.env_keys ?? [];

  return (
    <Modal
      open={open}
      title={editing ? "编辑 MCP 服务器" : "新增 MCP 服务器"}
      subtitle={editing ? `${editing.name} · ${editing.id}` : "stdio · 保存后自动探测工具"}
      size="md"
      onClose={() => {
        if (!saving) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={saving}
          >
            取消
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn--primary"
            disabled={saving}
            aria-busy={saving}
          >
            <Icon name={saving ? "refresh" : "check"} size={18} />
            {saving ? "正在保存并探测…" : editing ? "保存并重新探测" : "保存并探测"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field label="名称" htmlFor={`${formId}-name`} required>
          <input
            id={`${formId}-name`}
            type="text"
            data-autofocus
            value={name}
            maxLength={120}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：本地文件系统 MCP"
            autoComplete="off"
            disabled={saving}
            required
          />
        </Field>
        <Field
          label="启动命令"
          htmlFor={`${formId}-command`}
          required
          hint="后端以 stdio 启动该命令并通过换行分隔的 JSON-RPC 2.0 通信（initialize → tools/list / tools/call）。"
        >
          <input
            id={`${formId}-command`}
            type="text"
            value={command}
            onChange={(event) => setCommand(event.target.value)}
            placeholder="例如：npx 或 python"
            autoComplete="off"
            disabled={saving}
            required
          />
        </Field>
        <Field
          label="参数（每行一个）"
          htmlFor={`${formId}-args`}
          hint="每个非空行作为一个命令行参数原样传递。"
        >
          <textarea
            id={`${formId}-args`}
            rows={3}
            value={argsText}
            onChange={(event) => setArgsText(event.target.value)}
            placeholder={"-y\n@modelcontextprotocol/server-filesystem\nF:\\workspace"}
            disabled={saving}
          />
        </Field>
        <Field
          label="环境变量（每行 KEY=VALUE）"
          htmlFor={`${formId}-env`}
          hint={
            editing
              ? `编辑时留空表示保持原 env 不变（当前键：${
                  existingKeys.length ? existingKeys.join("、") : "无"
                }）；填写后将以这些键值提交。值只保存到密钥存储，界面只显示键名。`
              : "可选。值保存到密钥存储（secrets），界面与响应只返回键名。"
          }
        >
          <textarea
            id={`${formId}-env`}
            rows={3}
            value={envText}
            onChange={(event) => setEnvText(event.target.value)}
            placeholder={"API_KEY=...\nLOG_LEVEL=info"}
            disabled={saving || clearEnv}
          />
        </Field>
        {editing ? (
          <label className="checkbox-field" htmlFor={`${formId}-clear-env`}>
            <input
              id={`${formId}-clear-env`}
              type="checkbox"
              checked={clearEnv}
              onChange={(event) => {
                setClearEnv(event.target.checked);
                if (event.target.checked) setEnvText("");
              }}
              disabled={saving}
            />
            <span>
              <strong>清空已有环境变量</strong>
              <small>
                显式提交空映射 <code>env: {"{}"}</code>，删除该服务器已保存的全部环境变量密钥；不勾选且留空则保持原 env。
              </small>
            </span>
          </label>
        ) : null}
        <Field
          label="超时（秒）"
          htmlFor={`${formId}-timeout`}
          hint="1–300 秒，默认 30 秒；超时后后端会终止探测/调用的子进程。"
        >
          <input
            id={`${formId}-timeout`}
            type="number"
            min={1}
            max={300}
            step={1}
            value={timeoutS}
            onChange={(event) => setTimeoutS(event.target.value)}
            disabled={saving}
          />
        </Field>
        <label className="checkbox-field" htmlFor={`${formId}-enabled`}>
          <input
            id={`${formId}-enabled`}
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
            disabled={saving}
          />
          <span>
            <strong>启用该 MCP 服务器</strong>
            <small>启用后其工具会进入 Agent 可用工具，并可在新建会话时勾选为附加工具。</small>
          </span>
        </label>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}

/* ------------------------------------------------------------------ */
/* 0.6.2: skill create / edit form                                     */
/* ------------------------------------------------------------------ */

function SkillModal({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean;
  editing: Skill | null;
  onClose: () => void;
  onSaved: (skill: Skill) => void | Promise<void>;
}) {
  const formId = useId();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [tagsText, setTagsText] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setDescription(editing?.description ?? "");
    setInstructions(editing?.instructions ?? "");
    setTagsText((editing?.tags ?? []).join(", "));
    setSaving(false);
    setError("");
  }, [open, editing]);

  if (!open) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const trimmedName = name.trim();
    const trimmedInstructions = instructions.trim();
    if (!trimmedName) {
      setError("请填写技能名称");
      return;
    }
    if (!trimmedInstructions) {
      setError("请填写技能说明 / instructions");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const payload: SkillInput = {
        name: trimmedName,
        description: description.trim(),
        instructions: trimmedInstructions,
        tags: splitTags(tagsText),
      };
      const saved = editing
        ? await api.updateSkill(editing.id, payload)
        : await api.createSkill(payload);
      await onSaved(saved);
    } catch (reason) {
      setError(errorMessage(reason, editing ? "保存技能失败" : "新增技能失败"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={editing ? "编辑技能" : "新增技能"}
      subtitle={editing ? `${editing.name}${editing.builtin ? " · 内置技能" : ""}` : "可复用的说明 / 清单"}
      size="md"
      onClose={() => {
        if (!saving) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={saving}
          >
            取消
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn--primary"
            disabled={saving}
            aria-busy={saving}
          >
            <Icon name={saving ? "refresh" : "check"} size={18} />
            {saving ? "正在保存…" : "保存技能"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field label="名称" htmlFor={`${formId}-name`} required>
          <input
            id={`${formId}-name`}
            type="text"
            data-autofocus
            value={name}
            maxLength={120}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：API 越权核查清单"
            autoComplete="off"
            disabled={saving}
            required
          />
        </Field>
        <Field label="描述" htmlFor={`${formId}-desc`}>
          <input
            id={`${formId}-desc`}
            type="text"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="一句话说明这个技能适合什么场景"
            disabled={saving}
          />
        </Field>
        <Field
          label="说明 / instructions"
          htmlFor={`${formId}-instructions`}
          required
          hint="勾选该技能的会话会把这段说明注入规划 / 执行 / 问答上下文（后端会按条数和总长度截断）。"
        >
          <textarea
            id={`${formId}-instructions`}
            rows={8}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder={"例如：\n1. 检查每个接口的鉴权与对象归属校验；\n2. 用两个不同账号对比同一资源的响应差异；\n3. 保留请求与响应证据。"}
            disabled={saving}
            required
          />
        </Field>
        <Field
          label="标签（逗号分隔）"
          htmlFor={`${formId}-tags`}
          hint="用于在列表中快速识别，例如：web, auth, recon"
        >
          <input
            id={`${formId}-tags`}
            type="text"
            value={tagsText}
            onChange={(event) => setTagsText(event.target.value)}
            placeholder="web, auth, check-list"
            disabled={saving}
          />
        </Field>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}

/* ------------------------------------------------------------------ */
/* Tools page                                                          */
/* ------------------------------------------------------------------ */

export function ToolsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = normalizeTab(searchParams.get("tab"));

  /* built-in / plugin tools */
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [externalTools, setExternalTools] = useState<ExternalTool[]>([]);
  const [agentToolIds, setAgentToolIds] = useState<string[]>([]);
  /* 0.6.2: MCP servers + skills */
  const [mcpServers, setMcpServers] = useState<McpServer[]>([]);
  const [mcpLoadError, setMcpLoadError] = useState("");
  const [skills, setSkills] = useState<Skill[]>([]);
  const [skillsLoadError, setSkillsLoadError] = useState("");

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [toolError, setToolError] = useState("");
  const [actionNotice, setActionNotice] = useState("");

  /* onboarding jobs (0.6.2 persisted list) */
  const [jobs, setJobs] = useState<OnboardingJob[]>([]);
  const [jobsError, setJobsError] = useState("");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [repoUrl, setRepoUrl] = useState("");
  const [starting, setStarting] = useState(false);
  const [retryingJobId, setRetryingJobId] = useState("");

  /* per-item busy maps: independent busy state per card / server / skill */
  const [toolBusy, setToolBusy] = useState<BusyMap>({});
  const [mcpBusy, setMcpBusy] = useState<BusyMap>({});
  const [skillBusy, setSkillBusy] = useState<BusyMap>({});
  const [deletingPlugin, setDeletingPlugin] = useState(false);

  /* plugin delete dialog */
  const [deleteTarget, setDeleteTarget] = useState<ExternalTool | null>(null);
  const [deleteError, setDeleteError] = useState("");

  /* MCP dialog + probe result */
  const [mcpModal, setMcpModal] = useState<{
    open: boolean;
    editing: McpServer | null;
  }>({ open: false, editing: null });
  const [mcpProbe, setMcpProbe] = useState<{
    server: McpServer;
    action: "saved" | "refresh";
  } | null>(null);
  const [mcpDeleteTarget, setMcpDeleteTarget] = useState<McpServer | null>(null);
  const [mcpDeleting, setMcpDeleting] = useState(false);
  const [mcpDeleteError, setMcpDeleteError] = useState("");

  /* skill dialog + delete */
  const [skillModal, setSkillModal] = useState<{
    open: boolean;
    editing: Skill | null;
  }>({ open: false, editing: null });
  const [skillDeleteTarget, setSkillDeleteTarget] = useState<Skill | null>(null);
  const [skillDeleting, setSkillDeleting] = useState(false);
  const [skillDeleteError, setSkillDeleteError] = useState("");

  const refresh = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const response = await api.getToolsWithExternal();
      const builtin = response.groups?.builtin ?? response.tools ?? [];
      const plugins = response.groups?.plugins ?? response.external_tools ?? [];
      setTools(builtin);
      setExternalTools(plugins);

      // 0.6.2: enabled built-ins + enabled plugins + enabled MCP tool names.
      const listed: string[] = [];
      for (const entry of Array.isArray(response.agent_tools) ? response.agent_tools : []) {
        const id = agentToolId(entry);
        if (id && !listed.includes(id)) listed.push(id);
      }
      if (listed.length > 0) {
        setAgentToolIds(listed);
      } else {
        // Compatibility with 0.6.0 / 0.6.1 responses: enabled built-ins + plugins.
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

      // MCP servers: prefer groups.mcp; fall back to /api/mcp/servers.
      if (Array.isArray(response.groups?.mcp)) {
        setMcpServers(response.groups.mcp);
        setMcpLoadError("");
      } else {
        try {
          const mcpResponse = await api.listMcpServers();
          setMcpServers(mcpResponse.servers ?? []);
          setMcpLoadError("");
        } catch (reason) {
          setMcpLoadError(errorMessage(reason, "加载 MCP 服务器失败"));
        }
      }

      // Skills are independent from /api/tools availability.
      try {
        const skillResponse = await api.listSkills();
        setSkills(skillResponse.skills ?? []);
        setSkillsLoadError("");
      } catch (reason) {
        setSkillsLoadError(errorMessage(reason, "加载技能列表失败"));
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

  const loadJobs = useCallback(async () => {
    try {
      const response = await api.listOnboardingJobs();
      const list = response.jobs ?? [];
      setJobs(list);
      setJobsError("");
      // Restore the active task's expanded detail after a page refresh.
      const active = list.find(
        (job) => job.status === "queued" || job.status === "running",
      );
      if (active) {
        setSelectedJobId((previous) =>
          previous && list.some((job) => job.id === previous) ? previous : active.id,
        );
      }
    } catch (reason) {
      setJobsError(errorMessage(reason, "读取最近接入任务失败"));
    }
  }, []);

  useEffect(() => {
    void refresh();
    void loadJobs();
  }, [refresh, loadJobs]);

  useEffect(() => {
    if (!actionNotice) return;
    const timer = window.setTimeout(() => setActionNotice(""), 4500);
    return () => window.clearTimeout(timer);
  }, [actionNotice]);

  /* Restore polling for every queued/running job (survives page refresh). */
  const activeJobKey = jobs
    .filter((job) => job.status === "queued" || job.status === "running")
    .map((job) => job.id)
    .join(",");

  useEffect(() => {
    if (!activeJobKey) return;
    const ids = activeJobKey.split(",");
    let cancelled = false;
    let ticking = false;
    const timer = window.setInterval(async () => {
      if (ticking) return;
      ticking = true;
      let finishedAny = false;
      try {
        const updates = await Promise.all(
          ids.map((id) =>
            api
              .getOnboarding(id)
              .then((job) => ({ ok: true as const, job }))
              .catch(() => ({ ok: false as const })),
          ),
        );
        if (cancelled) return;
        const changed = new Map<string, OnboardingJob>();
        for (const update of updates) {
          if (!update.ok) continue;
          changed.set(update.job.id, update.job);
          if (update.job.status === "completed" || update.job.status === "failed") {
            finishedAny = true;
          }
        }
        if (changed.size > 0) {
          setJobs((previous) =>
            previous.map((job) => changed.get(job.id) ?? job),
          );
        }
        if (finishedAny) await refresh(true);
      } finally {
        ticking = false;
      }
    }, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeJobKey, refresh]);

  const agentTools = useMemo<AgentToolEntry[]>(
    () =>
      agentToolIds.map((id) => {
        const kind = agentToolKind(id, tools, externalTools);
        if (kind === "builtin") {
          return { id, label: toolDisplayName(id), kind };
        }
        if (kind === "mcp") {
          let label = id;
          for (const server of mcpServers) {
            for (const tool of server.tools ?? []) {
              if (mcpToolFullName(server.id, tool.name) === id) {
                label = `${server.name} · ${tool.name}`;
              }
            }
          }
          return { id, label, kind };
        }
        const plugin = externalTools.find(
          (tool) => tool.id === id || tool.name === id,
        );
        if (plugin) {
          return { id: plugin.id, label: plugin.name, kind };
        }
        return { id, label: toolDisplayName(id), kind };
      }),
    [agentToolIds, tools, externalTools, mcpServers],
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

  /* ---------------- onboarding ---------------- */

  const upsertJob = useCallback((job: OnboardingJob) => {
    setJobs((previous) => {
      if (previous.some((item) => item.id === job.id)) {
        return previous.map((item) => (item.id === job.id ? job : item));
      }
      return [job, ...previous];
    });
  }, []);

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
      const takenOver = jobs.some((item) => item.id === created.job_id);
      const full = await api.getOnboarding(created.job_id);
      upsertJob(full);
      setSelectedJobId(full.id);
      setRepoUrl("");
      setActionNotice(
        takenOver
          ? "该仓库已有进行中的接入任务，已接管现有任务进度。"
          : "已开始接入任务，进度会每秒刷新并在刷新页面后恢复。",
      );
    } catch (reason) {
      setToolError(errorMessage(reason, "启动 GitHub 接入失败"));
      void loadJobs();
    } finally {
      setStarting(false);
    }
  };

  const retryOnboarding = async (jobId: string) => {
    if (retryingJobId) return;
    setRetryingJobId(jobId);
    setToolError("");
    try {
      const created = await api.retryToolOnboarding(jobId);
      const full = await api.getOnboarding(created.job_id);
      upsertJob(full);
      setSelectedJobId(full.id);
      if (full.id !== jobId) {
        setJobs((previous) => previous.filter((item) => item.id !== jobId));
      }
      setActionNotice("已重新提交接入任务。");
    } catch (reason) {
      setToolError(errorMessage(reason, "重试接入失败"));
    } finally {
      setRetryingJobId("");
    }
  };

  /* ---------------- built-in / plugin tools ---------------- */

  const enableTool = async (toolId: string) => {
    if (toolBusy[toolId]) return;
    setToolBusy((previous) => setBusyKey(previous, toolId, "enable"));
    setToolError("");
    setActionNotice("");
    try {
      await api.enableTool(toolId);
      await refresh(true);
      void loadJobs();
      setActionNotice("工具已启用，Agent 可用工具已刷新。");
    } catch (reason) {
      setToolError(errorMessage(reason, "启用工具失败"));
    } finally {
      setToolBusy((previous) => setBusyKey(previous, toolId, null));
    }
  };

  const toggleTool = async (toolId: string, enabled: boolean, label: string) => {
    if (toolBusy[toolId]) return;
    setToolBusy((previous) => setBusyKey(previous, toolId, "toggle"));
    setToolError("");
    setActionNotice("");
    try {
      await api.toggleTool(toolId, enabled);
      await refresh(true);
      void loadJobs();
      setActionNotice(
        `已${enabled ? "启用" : "停用"}「${label}」，工具列表与 Agent 可用工具已刷新。`,
      );
    } catch (reason) {
      setToolError(errorMessage(reason, `${enabled ? "启用" : "停用"}工具失败`));
    } finally {
      setToolBusy((previous) => setBusyKey(previous, toolId, null));
    }
  };

  const confirmDeleteTool = async () => {
    if (!deleteTarget || deletingPlugin) return;
    setDeletingPlugin(true);
    setDeleteError("");
    try {
      const removed = deleteTarget;
      await api.deleteTool(removed.id);
      setDeleteTarget(null);
      setToolError("");
      await refresh(true);
      void loadJobs();
      setActionNotice(`已删除插件「${removed.name}」，工具列表与 Agent 可用工具已刷新。`);
    } catch (reason) {
      setDeleteError(errorMessage(reason, "删除插件失败"));
    } finally {
      setDeletingPlugin(false);
    }
  };

  /* ---------------- MCP servers ---------------- */

  const handleMcpSaved = async (saved: McpServer) => {
    setMcpServers((previous) =>
      previous.some((item) => item.id === saved.id)
        ? previous.map((item) => (item.id === saved.id ? saved : item))
        : [...previous, saved],
    );
    setMcpProbe({ server: saved, action: "saved" });
    setMcpModal({ open: false, editing: null });
    await refresh(true);
    setActionNotice(
      `已保存 MCP 服务器「${saved.name}」；探测状态：${mcpStatusLabel(saved.status)}（${saved.tools?.length ?? 0} 个工具）。`,
    );
  };

  const handleToggleMcp = async (server: McpServer, enabled: boolean) => {
    if (mcpBusy[server.id]) return;
    setMcpBusy((previous) => setBusyKey(previous, server.id, "toggle"));
    setToolError("");
    setActionNotice("");
    try {
      const updated = await api.toggleMcpServer(server.id, enabled);
      setMcpServers((previous) =>
        previous.map((item) => (item.id === updated.id ? updated : item)),
      );
      await refresh(true);
      setActionNotice(
        `已${enabled ? "启用" : "停用"} MCP 服务器「${updated.name}」，Agent 可用工具已刷新。`,
      );
    } catch (reason) {
      setToolError(errorMessage(reason, `${enabled ? "启用" : "停用"} MCP 服务器失败`));
    } finally {
      setMcpBusy((previous) => setBusyKey(previous, server.id, null));
    }
  };

  const handleRefreshMcp = async (server: McpServer) => {
    if (mcpBusy[server.id]) return;
    setMcpBusy((previous) => setBusyKey(previous, server.id, "refresh"));
    setToolError("");
    setActionNotice("");
    try {
      const updated = await api.refreshMcpServer(server.id);
      setMcpServers((previous) =>
        previous.map((item) => (item.id === updated.id ? updated : item)),
      );
      setMcpProbe({ server: updated, action: "refresh" });
      await refresh(true);
      setActionNotice(
        `MCP 服务器「${updated.name}」探测完成：${mcpStatusLabel(updated.status)}（${updated.tools?.length ?? 0} 个工具）。`,
      );
    } catch (reason) {
      setToolError(errorMessage(reason, "刷新 MCP 工具失败"));
    } finally {
      setMcpBusy((previous) => setBusyKey(previous, server.id, null));
    }
  };

  const confirmDeleteMcp = async () => {
    if (!mcpDeleteTarget || mcpDeleting) return;
    setMcpDeleting(true);
    setMcpDeleteError("");
    try {
      const removed = mcpDeleteTarget;
      await api.deleteMcpServer(removed.id);
      setMcpServers((previous) => previous.filter((item) => item.id !== removed.id));
      setMcpDeleteTarget(null);
      setMcpProbe((previous) =>
        previous && previous.server.id === removed.id ? null : previous,
      );
      await refresh(true);
      setActionNotice(`已删除 MCP 服务器「${removed.name}」，Agent 可用工具已刷新。`);
    } catch (reason) {
      setMcpDeleteError(errorMessage(reason, "删除 MCP 服务器失败"));
    } finally {
      setMcpDeleting(false);
    }
  };

  /* ---------------- skills ---------------- */

  const handleSkillSaved = async (saved: Skill) => {
    setSkills((previous) =>
      previous.some((item) => item.id === saved.id)
        ? previous.map((item) => (item.id === saved.id ? saved : item))
        : [...previous, saved],
    );
    setSkillModal({ open: false, editing: null });
    setActionNotice(`已保存技能「${saved.name}」。`);
  };

  const handleToggleSkill = async (skill: Skill) => {
    if (skillBusy[skill.id]) return;
    setSkillBusy((previous) => setBusyKey(previous, skill.id, "toggle"));
    setToolError("");
    setActionNotice("");
    try {
      const updated = await api.toggleSkill(skill.id, !skill.enabled);
      setSkills((previous) =>
        previous.map((item) => (item.id === updated.id ? updated : item)),
      );
      setActionNotice(
        `已${updated.enabled ? "启用" : "停用"}技能「${updated.name}」，新建会话的可选技能已更新。`,
      );
    } catch (reason) {
      setToolError(errorMessage(reason, `${skill.enabled ? "停用" : "启用"}技能失败`));
    } finally {
      setSkillBusy((previous) => setBusyKey(previous, skill.id, null));
    }
  };

  const confirmDeleteSkill = async () => {
    if (!skillDeleteTarget || skillDeleting) return;
    setSkillDeleting(true);
    setSkillDeleteError("");
    try {
      const removed = skillDeleteTarget;
      await api.deleteSkill(removed.id);
      setSkills((previous) => previous.filter((item) => item.id !== removed.id));
      setSkillDeleteTarget(null);
      setActionNotice(`已删除技能「${removed.name}」。`);
    } catch (reason) {
      setSkillDeleteError(errorMessage(reason, "删除技能失败"));
    } finally {
      setSkillDeleting(false);
    }
  };

  return (
    <div className="page tools-page">
      <header className="page-head">
        <div>
          <p className="eyebrow">系统 · 工具与扩展</p>
          <h1>工具与扩展</h1>
          <p className="page-sub">
            0.6.2：内置工具、插件（GitHub 接入）、MCP 服务器（stdio 真实接入）与技能均可管理。启用的内置
            / 插件 / MCP 工具进入 Agent 可用工具；技能在新建会话时勾选，注入规划、执行与问答上下文。
          </p>
        </div>
        <div className="page-head__actions">
          <button
            type="button"
            className="btn"
            onClick={() => {
              void refresh();
              void loadJobs();
            }}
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
                : item.id === "mcp"
                  ? mcpServers.length
                  : skills.length;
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
              <span className="count">{count}</span>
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
                const busy = Boolean(toolBusy[tool.name]);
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
                        disabled={busy}
                        aria-busy={busy}
                      >
                        <Icon
                          name={
                            busy
                              ? "refresh"
                              : tool.enabled
                                ? "close"
                                : "check"
                          }
                          size={16}
                        />
                        {busy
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
          </section>

          <section className="card tools-section" aria-labelledby="onboarding-jobs-title">
            <div className="section-head">
              <div>
                <h2 id="onboarding-jobs-title">
                  最近接入任务 <span className="count">{jobs.length}</span>
                </h2>
                <p className="card__sub">
                  从后端恢复最近 50 条接入任务（按开始时间倒序）；进行中的任务每秒轮询，进入终态后自动刷新工具列表。点击任务查看阶段、日志与重试 / 启用操作。
                </p>
              </div>
            </div>
            {jobsError ? <Feedback kind="error">{jobsError}</Feedback> : null}
            {jobs.length === 0 ? (
              <p className="muted">
                {jobsError
                  ? "暂时读不到接入任务。"
                  : "还没有接入任务。在上方提交 GitHub 仓库地址后，这里会显示进度并在刷新页面后恢复。"}
              </p>
            ) : (
              <ul className="job-list">
                {jobs.map((job) => {
                  const active = job.id === selectedJobId;
                  const progress = Math.max(0, Math.min(100, job.progress ?? 0));
                  const repoLabel =
                    job.owner && job.repo
                      ? `${job.owner}/${job.repo}`
                      : job.repo || job.repo_url || "未知仓库";
                  return (
                    <li
                      key={job.id}
                      className={`job-item${active ? " is-active" : ""}`}
                    >
                      <button
                        type="button"
                        className="job-row"
                        onClick={() =>
                          setSelectedJobId(active ? null : job.id)
                        }
                        aria-expanded={active}
                        title={active ? "收起任务详情" : "查看任务详情"}
                      >
                        <span className="job-row__repo">
                          <strong>{repoLabel}</strong>
                          <small>{job.repo_url}</small>
                        </span>
                        <span
                          className={`pill ${jobTone(job.status)}`}
                          title={`status: ${job.status}`}
                        >
                          {jobStatusLabel(job.status)}
                        </span>
                        <span className="job-row__stage" title={`stage: ${job.stage}`}>
                          {onboardingStageLabel(job.stage)} · {progress}%
                        </span>
                        <span className="job-row__time muted">
                          {formatDateTime(job.started_at)}
                        </span>
                        <span className="job-row__chevron" aria-hidden="true">
                          <Icon name="chevron" size={16} />
                        </span>
                      </button>
                      {active ? (
                        <OnboardingProgress
                          job={job}
                          onEnable={(toolId) => void enableTool(toolId)}
                          onRetry={(jobId) => void retryOnboarding(jobId)}
                          busy={Boolean(job.manifest && toolBusy[job.manifest.id])}
                          retrying={retryingJobId === job.id}
                        />
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            )}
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
                {externalTools.map((tool) => {
                  const busy = Boolean(toolBusy[tool.id]);
                  const busyAction = toolBusy[tool.id];
                  return (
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
                            disabled={busy}
                            aria-busy={busyAction === "enable"}
                          >
                            <Icon name="check" size={18} />
                            {busyAction === "enable" ? "正在启用…" : "启用插件"}
                          </button>
                        ) : tool.enabled ? (
                          <button
                            type="button"
                            className="btn btn--warn"
                            onClick={() => void toggleTool(tool.id, false, tool.name)}
                            disabled={busy}
                            aria-busy={busyAction === "toggle"}
                          >
                            <Icon
                              name={busyAction === "toggle" ? "refresh" : "close"}
                              size={18}
                            />
                            {busyAction === "toggle" ? "正在停用…" : "停用"}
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
                          disabled={busy}
                        >
                          <Icon name="trash" size={18} />
                          删除
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>
      ) : tab === "mcp" ? (
        <div
          className="tools-panel-stack"
          role="tabpanel"
          id="tools-panel-mcp"
          aria-labelledby="tools-tab-mcp"
        >
          <section className="card tools-section" aria-labelledby="mcp-title">
            <div className="section-head">
              <div>
                <h2 id="mcp-title">
                  MCP 服务器 <span className="count">{mcpServers.length}</span>
                </h2>
                <p className="card__sub">
                  以 stdio（换行分隔 JSON-RPC 2.0）真实接入：保存后后端立即探测工具列表；启用服务器的工具以{" "}
                  <code>mcp__&lt;server_id&gt;__&lt;tool&gt;</code> 进入 Agent
                  可用工具，可在新建会话时作为附加工具勾选。环境变量值存入密钥存储，界面只显示键名。
                </p>
              </div>
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => setMcpModal({ open: true, editing: null })}
              >
                <Icon name="plus" size={18} />
                新增 MCP 服务器
              </button>
            </div>
            {mcpLoadError ? (
              <Feedback kind="error">
                {mcpLoadError}{" "}
                <button
                  type="button"
                  className="btn btn--sm btn--ghost"
                  onClick={() => void refresh(true)}
                >
                  重试
                </button>
              </Feedback>
            ) : null}
            {mcpServers.length === 0 ? (
              <EmptyBlock
                icon="plug"
                title="还没有 MCP 服务器"
                detail="点击右上角「新增 MCP 服务器」，填写名称、启动命令与可选参数，保存后会自动探测工具列表。"
              />
            ) : (
              <ul className="external-list">
                {mcpServers.map((server) => {
                  const busyAction = mcpBusy[server.id];
                  const busy = Boolean(busyAction);
                  const toolCount = server.tools?.length ?? 0;
                  const commandLine = [server.command, ...(server.args ?? [])]
                    .filter(Boolean)
                    .join(" ");
                  return (
                    <li key={server.id} className="external-card">
                      <div className="external-card__main">
                        <div className="external-card__head">
                          <h3>{server.name}</h3>
                          <span
                            className={`pill pill--${mcpStatusTone(server.status)}`}
                            title={`status: ${server.status}`}
                          >
                            {mcpStatusLabel(server.status)}
                          </span>
                          <span className={`pill ${server.enabled ? "pill--ok" : ""}`}>
                            {server.enabled ? "已启用" : "未启用"}
                          </span>
                        </div>
                        <div className="external-card__lines">
                          <p>
                            <span>命令</span>
                            <code>{commandLine || "—"}</code>
                          </p>
                        </div>
                        <div className="external-card__meta">
                          <span title="已注册工具数">工具数 {toolCount}</span>
                          <span>超时 {server.timeout_s} 秒</span>
                          <span title={server.env_keys?.join(", ") || ""}>
                            环境变量{" "}
                            {server.env_keys?.length
                              ? server.env_keys.join("、")
                              : "无"}
                          </span>
                          <span title={server.id}>ID {shortId(server.id, 10)}</span>
                        </div>
                        {server.last_error ? (
                          <p className="form-error" role="alert">
                            {server.last_error}
                          </p>
                        ) : null}
                        {toolCount > 0 ? (
                          <details className="edge-list">
                            <summary>工具列表（{toolCount}）</summary>
                            <ul className="mcp-tool-list">
                              {server.tools.map((tool) => (
                                <li key={tool.name}>
                                  <code>{mcpToolFullName(server.id, tool.name)}</code>
                                  <span>{tool.description || "暂无描述"}</span>
                                </li>
                              ))}
                            </ul>
                          </details>
                        ) : (
                          <p className="muted">尚未探测到工具。</p>
                        )}
                      </div>
                      <div className="external-card__actions external-card__actions--stack">
                        <button
                          type="button"
                          className="btn"
                          onClick={() => setMcpModal({ open: true, editing: server })}
                          disabled={busy}
                        >
                          <Icon name="edit" size={18} />
                          编辑
                        </button>
                        <button
                          type="button"
                          className="btn"
                          onClick={() => void handleRefreshMcp(server)}
                          disabled={busy}
                          aria-busy={busyAction === "refresh"}
                        >
                          <Icon
                            name={busyAction === "refresh" ? "refresh" : "search"}
                            size={18}
                          />
                          {busyAction === "refresh" ? "正在探测…" : "测试 / 刷新工具"}
                        </button>
                        <button
                          type="button"
                          className={`btn ${server.enabled ? "btn--warn" : "btn--primary"}`}
                          onClick={() => void handleToggleMcp(server, !server.enabled)}
                          disabled={busy}
                          aria-busy={busyAction === "toggle"}
                        >
                          <Icon
                            name={
                              busyAction === "toggle"
                                ? "refresh"
                                : server.enabled
                                  ? "close"
                                  : "check"
                            }
                            size={18}
                          />
                          {busyAction === "toggle"
                            ? "正在保存…"
                            : server.enabled
                              ? "停用"
                              : "启用"}
                        </button>
                        <button
                          type="button"
                          className="btn btn--ghost btn--danger"
                          onClick={() => {
                            setMcpDeleteError("");
                            setMcpDeleteTarget(server);
                          }}
                          disabled={busy}
                        >
                          <Icon name="trash" size={18} />
                          删除
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          {mcpProbe ? (
            <section
              className="card tools-section"
              aria-label="MCP 探测结果"
              aria-live="polite"
            >
              <div className="section-head">
                <div>
                  <h2>
                    探测结果：{mcpProbe.server.name}{" "}
                    <span
                      className={`pill pill--${mcpStatusTone(mcpProbe.server.status)}`}
                    >
                      {mcpStatusLabel(mcpProbe.server.status)}
                    </span>
                  </h2>
                  <p className="card__sub">
                    最近一次{mcpProbe.action === "refresh" ? "刷新工具" : "保存"}
                    后的探测结果；工具列表为后端实时返回，Agent 可用工具已同步刷新。
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn--sm btn--ghost"
                  onClick={() => setMcpProbe(null)}
                >
                  关闭
                </button>
              </div>
              {mcpProbe.server.last_error ? (
                <p className="form-error" role="alert">
                  {mcpProbe.server.last_error}
                </p>
              ) : null}
              {mcpProbe.server.tools?.length ? (
                <ul className="mcp-tool-list">
                  {mcpProbe.server.tools.map((tool) => (
                    <li key={tool.name}>
                      <code>{mcpToolFullName(mcpProbe.server.id, tool.name)}</code>
                      <span>{tool.description || "暂无描述"}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="muted">
                  {mcpProbe.server.status === "failed"
                    ? "探测失败，未获取到工具列表。"
                    : "未探测到工具。"}
                </p>
              )}
            </section>
          ) : null}
        </div>
      ) : (
        <div
          className="tools-panel-stack"
          role="tabpanel"
          id="tools-panel-skills"
          aria-labelledby="tools-tab-skills"
        >
          <section className="card tools-section" aria-labelledby="skills-title">
            <div className="section-head">
              <div>
                <h2 id="skills-title">
                  技能 <span className="count">{skills.length}</span>
                </h2>
                <p className="card__sub">
                  技能是可复用的说明 / 清单，不直接调用工具。在「新建会话」弹窗中勾选已启用技能后，其说明会注入规划、执行与问答上下文。内置技能可以编辑与停用，但不能删除。
                </p>
              </div>
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => setSkillModal({ open: true, editing: null })}
              >
                <Icon name="plus" size={18} />
                新增技能
              </button>
            </div>
            {skillsLoadError ? (
              <Feedback kind="error">
                {skillsLoadError}{" "}
                <button
                  type="button"
                  className="btn btn--sm btn--ghost"
                  onClick={() => void refresh(true)}
                >
                  重试
                </button>
              </Feedback>
            ) : null}
            {skills.length === 0 ? (
              <EmptyBlock
                icon="book"
                title="还没有技能"
                detail="点击右上角「新增技能」创建自定义技能；后端首次加载时也会自动播种内置技能。"
              />
            ) : (
              <ul className="external-list">
                {skills.map((skill) => {
                  const busyAction = skillBusy[skill.id];
                  const busy = Boolean(busyAction);
                  return (
                    <li key={skill.id} className="external-card skill-card">
                      <div className="external-card__main">
                        <div className="external-card__head">
                          <h3>{skill.name}</h3>
                          <span className="pill">
                            {skill.builtin ? "内置" : "自定义"}
                          </span>
                          <span className={`pill ${skill.enabled ? "pill--ok" : ""}`}>
                            {skill.enabled ? "已启用" : "未启用"}
                          </span>
                          {(skill.tags ?? []).map((tag) => (
                            <span className="chip" key={tag}>
                              {tag}
                            </span>
                          ))}
                        </div>
                        <p className="tool-info-card__desc">
                          {skill.description || "暂无描述"}
                        </p>
                        <details className="edge-list">
                          <summary>指令内容（instructions）</summary>
                          <pre>{skill.instructions || "（空）"}</pre>
                        </details>
                        {skill.updated_at || skill.created_at ? (
                          <p className="muted tool-info-card__hint">
                            更新于{" "}
                            {formatDateTime(skill.updated_at || skill.created_at)}
                            {" · "}ID <code>{skill.id}</code>
                          </p>
                        ) : null}
                      </div>
                      <div className="external-card__actions external-card__actions--stack">
                        <button
                          type="button"
                          className="btn"
                          onClick={() => setSkillModal({ open: true, editing: skill })}
                          disabled={busy}
                        >
                          <Icon name="edit" size={18} />
                          编辑
                        </button>
                        <button
                          type="button"
                          className={`btn ${skill.enabled ? "btn--warn" : "btn--primary"}`}
                          onClick={() => void handleToggleSkill(skill)}
                          disabled={busy}
                          aria-busy={busyAction === "toggle"}
                        >
                          <Icon
                            name={
                              busyAction === "toggle"
                                ? "refresh"
                                : skill.enabled
                                  ? "close"
                                  : "check"
                            }
                            size={18}
                          />
                          {busyAction === "toggle"
                            ? "正在保存…"
                            : skill.enabled
                              ? "停用"
                              : "启用"}
                        </button>
                        <button
                          type="button"
                          className="btn btn--ghost btn--danger"
                          onClick={() => {
                            setSkillDeleteError("");
                            setSkillDeleteTarget(skill);
                          }}
                          disabled={busy || skill.builtin}
                          title={
                            skill.builtin
                              ? "内置技能不可删除（可编辑或停用）"
                              : "删除该自定义技能"
                          }
                        >
                          <Icon name="trash" size={18} />
                          删除
                        </button>
                        {skill.builtin ? (
                          <span className="muted">内置技能不可删除，可编辑或停用。</span>
                        ) : null}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>
      )}

      {!loading && !loadError ? (
        <section className="card tools-section" aria-labelledby="agent-tools-title">
          <div className="section-head">
            <div>
              <h2 id="agent-tools-title">
                Agent 可用工具 <span className="count">{agentTools.length}</span>
              </h2>
              <p className="card__sub">
                启用内置工具、已启用插件与已启用 MCP 服务器工具的并集（真实可调用集合，优先读取后端{" "}
                <code>agent_tools</code>）；停用或删除后会即时移除。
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
                  title={`${tool.id} · ${agentToolKindLabel(tool.kind)}`}
                >
                  {tool.label}
                  <span className="chip__sub">{agentToolKindLabel(tool.kind)}</span>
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
          if (!deletingPlugin) setDeleteTarget(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setDeleteTarget(null)}
              disabled={deletingPlugin}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void confirmDeleteTool()}
              disabled={deletingPlugin}
              aria-busy={deletingPlugin}
            >
              {deletingPlugin ? "正在删除…" : "确认删除"}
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

      <Modal
        open={Boolean(mcpDeleteTarget)}
        title="删除 MCP 服务器"
        subtitle={mcpDeleteTarget?.name}
        size="sm"
        onClose={() => {
          if (!mcpDeleting) setMcpDeleteTarget(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setMcpDeleteTarget(null)}
              disabled={mcpDeleting}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void confirmDeleteMcp()}
              disabled={mcpDeleting}
              aria-busy={mcpDeleting}
            >
              {mcpDeleting ? "正在删除…" : "确认删除"}
            </button>
          </>
        }
      >
        <p>
          确认删除 MCP 服务器 <strong>「{mcpDeleteTarget?.name}」</strong> 吗？
        </p>
        <p className="muted">
          将删除该服务器的配置、已保存的环境变量密钥（
          {mcpDeleteTarget?.env_keys?.length
            ? mcpDeleteTarget.env_keys.join("、")
            : "无"}
          ）及其注册的 MCP 工具；已创建会话不受影响，但后续会话无法再调用这些工具。
        </p>
        {mcpDeleteError ? (
          <p className="form-error" role="alert">
            {mcpDeleteError}
          </p>
        ) : null}
      </Modal>

      <Modal
        open={Boolean(skillDeleteTarget)}
        title="删除技能"
        subtitle={skillDeleteTarget?.name}
        size="sm"
        onClose={() => {
          if (!skillDeleting) setSkillDeleteTarget(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setSkillDeleteTarget(null)}
              disabled={skillDeleting}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void confirmDeleteSkill()}
              disabled={skillDeleting}
              aria-busy={skillDeleting}
            >
              {skillDeleting ? "正在删除…" : "确认删除"}
            </button>
          </>
        }
      >
        <p>
          确认删除技能 <strong>「{skillDeleteTarget?.name}」</strong> 吗？
        </p>
        <p className="muted">
          删除后新建会话时不再可选该技能；已创建会话保存的技能引用不会被改写。内置技能不能删除。
        </p>
        {skillDeleteError ? (
          <p className="form-error" role="alert">
            {skillDeleteError}
          </p>
        ) : null}
      </Modal>

      <McpServerModal
        open={mcpModal.open}
        editing={mcpModal.editing}
        onClose={() => setMcpModal({ open: false, editing: null })}
        onSaved={handleMcpSaved}
      />

      <SkillModal
        open={skillModal.open}
        editing={skillModal.editing}
        onClose={() => setSkillModal({ open: false, editing: null })}
        onSaved={handleSkillSaved}
      />
    </div>
  );
}
