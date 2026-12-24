import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { useSearchParams } from "react-router-dom";
import {
  api,
  type ExternalTool,
  type McpImportResult,
  type McpLogs,
  type McpServer,
  type McpToolInfo,
  type McpToolPolicyPatch,
  type OnboardingJob,
  type Skill,
  type ToolInfo,
} from "../api";
import {
  agentToolId,
  agentToolKind,
  agentToolKindLabel,
  capabilityLabel,
  mcpApprovalLabel,
  mcpRiskLabel,
  mcpStatusLabel,
  mcpToolFullName,
  toolCategoryLabel,
  toolDisplayName,
} from "../labels";
import { Modal } from "../components/Modal";
import {
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  errorMessage,
} from "../components/ui";
import { BuiltinToolCard } from "./tools/BuiltinToolCard";
import { CatalogEmpty, CatalogIconButton } from "./tools/CatalogUI";
import { ExternalPluginCard } from "./tools/ExternalPluginCard";
import { McpProbeResult } from "./tools/McpProbeResult";
import { McpServerCard } from "./tools/McpServerCard";
import { PluginDiscovery } from "./tools/PluginDiscovery";
import { PluginOnboarding } from "./tools/PluginOnboarding";
import { SkillCard } from "./tools/SkillCard";
import { McpServerModal } from "./tools/McpServerModal";
import { McpImportModal } from "./tools/McpImportModal";
import { SkillModal } from "./tools/SkillModal";

type ToolTab = "builtin" | "plugins" | "mcp" | "skills";

const TABS: Array<{ id: ToolTab; label: string }> = [
  { id: "builtin", label: "内置工具" },
  { id: "plugins", label: "插件" },
  { id: "mcp", label: "MCP 服务器" },
  { id: "skills", label: "技能" },
];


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

function includesQuery(
  query: string,
  values: Array<string | null | undefined>,
): boolean {
  return values.some((value) => value?.toLowerCase().includes(query));
}

function SearchEmpty({
  label,
  onClear,
}: {
  label: string;
  onClear: () => void;
}) {
  const title = label.startsWith("MCP")
    ? `没有匹配的 ${label}`
    : `没有匹配的${label}`;
  return (
    <CatalogEmpty
      icon="search"
      tone="sky"
      title={title}
      detail="换个关键词，或清除搜索查看全部。"
    >
      <button type="button" className="btn" onClick={onClear}>
        <Icon name="close" size={16} />
        清除搜索
      </button>
    </CatalogEmpty>
  );
}

export function ToolsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = normalizeTab(searchParams.get("tab"));
  /* Display-only filter for the active tab; never mutates catalog state. */
  const [searchQuery, setSearchQuery] = useState("");
  const repoInputRef = useRef<HTMLInputElement>(null);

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
  const [mcpToolBusy, setMcpToolBusy] = useState<BusyMap>({});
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
  /* 0.6.3: MCP JSON import, per-server logs, tool policy busy handled by mcpToolBusy */
  const [mcpImportOpen, setMcpImportOpen] = useState(false);
  const [mcpLogs, setMcpLogs] = useState<Record<string, McpLogs>>({});
  const [mcpLogsError, setMcpLogsError] = useState<Record<string, string>>({});

  /* skill dialog + delete */
  const [skillModal, setSkillModal] = useState<{
    open: boolean;
    editing: Skill | null;
  }>({ open: false, editing: null });
  const [skillDeleteTarget, setSkillDeleteTarget] = useState<Skill | null>(null);
  const [skillDeleting, setSkillDeleting] = useState(false);
  const [skillDeleteError, setSkillDeleteError] = useState("");

  /* Monotonic token: overlapping silent refreshes (poll completion + card
     actions) must not let an older response overwrite newer state. */
  const refreshSeqRef = useRef(0);
  const refresh = useCallback(async (silent = false) => {
    const seq = refreshSeqRef.current + 1;
    refreshSeqRef.current = seq;
    const isCurrent = () => refreshSeqRef.current === seq;
    if (!silent) setLoading(true);
    try {
      const response = await api.getToolsWithExternal();
      if (!isCurrent()) return;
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

      // MCP servers (prefer groups.mcp, else /api/mcp/servers) and skills are
      // independent of each other; fetch them in parallel with isolated errors.
      const groupMcp = response.groups?.mcp;
      const mcpPromise: Promise<{ servers: McpServer[]; error: string }> =
        Array.isArray(groupMcp)
          ? Promise.resolve({ servers: groupMcp, error: "" })
          : api
              .listMcpServers()
              .then((value) => ({ servers: value.servers ?? [], error: "" }))
              .catch((reason: unknown) => ({
                servers: [] as McpServer[],
                error: errorMessage(reason, "加载 MCP 服务器失败"),
              }));
      const skillsPromise = api.listSkills().then(
        (value) => ({ skills: value.skills ?? [], error: "" }),
        (reason: unknown) => ({
          skills: [] as Skill[],
          error: errorMessage(reason, "加载技能列表失败"),
        }),
      );
      const [mcpResult, skillsResult] = await Promise.all([
        mcpPromise,
        skillsPromise,
      ]);
      if (!isCurrent()) return;
      setMcpServers(mcpResult.servers);
      setMcpLoadError(mcpResult.error);
      setSkills(skillsResult.skills);
      setSkillsLoadError(skillsResult.error);

      setLoadError("");
    } catch (reason) {
      if (!isCurrent()) return;
      const message = errorMessage(reason, "加载工具列表失败");
      if (silent) setToolError(message);
      else setLoadError(message);
    } finally {
      if (!silent && isCurrent()) setLoading(false);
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

  const agentTools = useMemo<AgentToolEntry[]>(() => {
    /* Index MCP tool names and plugins once instead of rescanning every server
       / plugin for each available tool id. Later MCP labels win, matching the
       previous nested-loop overwrite order. */
    const mcpLabels = new Map<string, string>();
    for (const server of mcpServers) {
      for (const tool of server.tools ?? []) {
        mcpLabels.set(
          tool.full_name || mcpToolFullName(server.id, tool.name),
          `${server.name} · ${tool.name}`,
        );
      }
    }
    const pluginByKey = new Map<string, ExternalTool>();
    for (const plugin of externalTools) {
      if (plugin.id && !pluginByKey.has(plugin.id)) pluginByKey.set(plugin.id, plugin);
      if (plugin.name && !pluginByKey.has(plugin.name)) {
        pluginByKey.set(plugin.name, plugin);
      }
    }
    return agentToolIds.map((id) => {
      const kind = agentToolKind(id, tools, externalTools);
      if (kind === "builtin") {
        return { id, label: toolDisplayName(id), kind };
      }
      if (kind === "mcp") {
        return { id, label: mcpLabels.get(id) ?? id, kind };
      }
      const plugin = pluginByKey.get(id);
      if (plugin) {
        return { id: plugin.id, label: plugin.name, kind };
      }
      return { id, label: toolDisplayName(id), kind };
    });
  }, [agentToolIds, tools, externalTools, mcpServers]);

  const agentKindCounts = useMemo(() => {
    const counts: Record<AgentToolEntry["kind"], number> = {
      builtin: 0,
      plugin: 0,
      mcp: 0,
    };
    for (const tool of agentTools) counts[tool.kind] += 1;
    return counts;
  }, [agentTools]);

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const visibleTools = useMemo(() => {
    if (!normalizedQuery) return tools;
    return tools.filter((tool) =>
      includesQuery(normalizedQuery, [
        tool.name,
        toolDisplayName(tool.name),
        tool.description,
        tool.category,
        toolCategoryLabel(tool.category),
      ]),
    );
  }, [tools, normalizedQuery]);

  const visibleExternalTools = useMemo(() => {
    if (!normalizedQuery) return externalTools;
    return externalTools.filter((tool) =>
      includesQuery(normalizedQuery, [
        tool.id,
        tool.name,
        tool.repo_url,
        tool.error,
        tool.language,
        tool.license,
        tool.commit,
        tool.adapter_type,
        (tool.capabilities ?? [])
          .map((capability) => `${capability} ${capabilityLabel(capability)}`)
          .join(" "),
      ]),
    );
  }, [externalTools, normalizedQuery]);

  const visibleMcpServers = useMemo(() => {
    if (!normalizedQuery) return mcpServers;
    return mcpServers.filter((server) => {
      const toolText = (server.tools ?? [])
        .map((tool) =>
          [tool.name, tool.full_name, tool.description]
            .filter(Boolean)
            .join(" "),
        )
        .join(" ");
      return includesQuery(normalizedQuery, [
        server.id,
        server.name,
        server.url,
        server.command,
        (server.args ?? []).join(" "),
        server.image,
        server.last_error,
        server.connection?.last_error,
        toolText,
      ]);
    });
  }, [mcpServers, normalizedQuery]);

  const visibleSkills = useMemo(() => {
    if (!normalizedQuery) return skills;
    return skills.filter((skill) =>
      includesQuery(normalizedQuery, [
        skill.id,
        skill.name,
        skill.description,
        skill.instructions,
        (skill.tags ?? []).join(" "),
      ]),
    );
  }, [skills, normalizedQuery]);

  const currentTabLabel =
    TABS.find((item) => item.id === tab)?.label ?? "工具与扩展";
  const searchTabLabel = currentTabLabel.startsWith("MCP")
    ? ` ${currentTabLabel}`
    : currentTabLabel;
  const hasSearchQuery = Boolean(normalizedQuery);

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

  const handlePluginJobStarted = useCallback(
    async (jobId: string) => {
      try {
        const full = await api.getOnboarding(jobId);
        upsertJob(full);
        setSelectedJobId(full.id);
      } catch {
        await loadJobs();
        setSelectedJobId(jobId);
      }
    },
    [loadJobs, upsertJob],
  );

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

  const handleLoadMcpLogs = async (server: McpServer) => {
    if (mcpBusy[server.id]) return;
    setMcpBusy((previous) => setBusyKey(previous, server.id, "logs"));
    setMcpLogsError((previous) => {
      const next = { ...previous };
      delete next[server.id];
      return next;
    });
    try {
      const logs = await api.getMcpLogs(server.id, 200);
      setMcpLogs((previous) => ({ ...previous, [server.id]: logs }));
    } catch (reason) {
      setMcpLogsError((previous) => ({
        ...previous,
        [server.id]: errorMessage(reason, "读取 MCP 日志失败"),
      }));
    } finally {
      setMcpBusy((previous) => setBusyKey(previous, server.id, null));
    }
  };

  const closeMcpLogs = (serverId: string) => {
    setMcpLogs((previous) => {
      const next = { ...previous };
      delete next[serverId];
      return next;
    });
    setMcpLogsError((previous) => {
      const next = { ...previous };
      delete next[serverId];
      return next;
    });
  };

  const handleUpdateMcpToolPolicy = async (
    server: McpServer,
    tool: McpToolInfo,
    patch: McpToolPolicyPatch,
  ) => {
    const key = `${server.id}::${tool.name}`;
    if (mcpToolBusy[key]) return;
    setMcpToolBusy((previous) => setBusyKey(previous, key, "policy"));
    setToolError("");
    setActionNotice("");
    try {
      const updated = await api.updateMcpToolPolicy(server.id, tool.name, patch);
      setMcpServers((previous) =>
        previous.map((item) => (item.id === updated.id ? updated : item)),
      );
      setMcpProbe((previous) =>
        previous && previous.server.id === updated.id
          ? { ...previous, server: updated }
          : previous,
      );
      // Enabling/disabling a tool changes the Agent's available tool set.
      if (patch.enabled !== undefined) await refresh(true);
      const fullName = tool.full_name || mcpToolFullName(server.id, tool.name);
      const parts: string[] = [];
      if (patch.enabled !== undefined) {
        parts.push(patch.enabled ? "已启用" : "已停用");
      }
      if (patch.risk !== undefined) {
        parts.push(`风险=${mcpRiskLabel(patch.risk)}`);
      }
      if (patch.approval !== undefined) {
        parts.push(`审批=${mcpApprovalLabel(patch.approval)}`);
      }
      setActionNotice(`已更新工具「${fullName}」策略：${parts.join("，")}。`);
    } catch (reason) {
      setToolError(errorMessage(reason, "更新 MCP 工具策略失败"));
    } finally {
      setMcpToolBusy((previous) => setBusyKey(previous, key, null));
    }
  };

  const handleMcpImported = async (result: McpImportResult) => {
    const imported = result.servers ?? [];
    if (imported.length) {
      setMcpServers((previous) => {
        const next = [...previous];
        for (const server of imported) {
          const index = next.findIndex((item) => item.id === server.id);
          if (index >= 0) next[index] = server;
          else next.push(server);
        }
        return next;
      });
    }
    await refresh(true);
    const ok = imported.length;
    const failed = result.errors?.length ?? 0;
    setActionNotice(
      `MCP 配置导入完成：成功 ${ok} 个${failed ? `，失败 ${failed} 个` : ""}。`,
    );
  };

  const confirmDeleteMcp = async () => {
    if (!mcpDeleteTarget || mcpDeleting) return;
    setMcpDeleting(true);
    setMcpDeleteError("");
    try {
      const removed = mcpDeleteTarget;
      await api.deleteMcpServer(removed.id);
      setMcpServers((previous) => previous.filter((item) => item.id !== removed.id));
      closeMcpLogs(removed.id);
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
      <header className="tools-hero">
        <div className="tools-hero__copy">
          <h1>工具与扩展</h1>
          <p className="page-sub">
            管理 Agent 可调用的工具、插件、MCP 服务器与技能。
          </p>
        </div>
        <div className="tools-hero__refresh">
          <CatalogIconButton
            icon="refresh"
            busy={loading}
            disabled={loading}
            onClick={() => {
              void refresh();
              void loadJobs();
            }}
            label="刷新工具与扩展列表"
            title={loading ? "正在刷新…" : "刷新列表"}
          />
        </div>
      </header>

      {toolError ? <Feedback kind="error">{toolError}</Feedback> : null}
      {actionNotice ? <Feedback kind="ok">{actionNotice}</Feedback> : null}

      <div className="tools-toolbar">
        <div
          className="tabs tools-tabs"
          role="tablist"
          aria-label="工具与扩展分类"
        >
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
        <div className="tools-search" role="search">
          <Icon name="search" size={18} />
          <label className="sr-only" htmlFor="tools-search-input">
            搜索{searchTabLabel}
          </label>
          <input
            id="tools-search-input"
            type="search"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape" && searchQuery) {
                event.preventDefault();
                setSearchQuery("");
              }
            }}
            placeholder={`搜索${searchTabLabel}…`}
            autoComplete="off"
            spellCheck={false}
          />
          {searchQuery ? (
            <button
              type="button"
              className="tools-search__clear"
              onClick={() => setSearchQuery("")}
              aria-label="清除搜索"
              title="清除搜索"
            >
              <Icon name="close" size={16} />
            </button>
          ) : null}
        </div>
      </div>

      {loading ? (
        <LoadingBlock label="正在加载工具列表…" />
      ) : loadError ? (
        <ErrorBlock message={loadError} onRetry={() => void refresh()} />
      ) : tab === "builtin" ? (
        <section
          className="tools-panel"
          role="tabpanel"
          id="tools-panel-builtin"
          aria-labelledby="tools-tab-builtin"
        >
          {visibleTools.length === 0 ? (
            hasSearchQuery ? (
              <SearchEmpty
                label="内置工具"
                onClear={() => setSearchQuery("")}
              />
            ) : (
              <CatalogEmpty
                icon="tools"
                tone="amber"
                title="暂无内置工具"
                detail="后端没有返回可管理的内置工具。"
              />
            )
          ) : (
            <ul className="tools-card-grid">
              {visibleTools.map((tool) => (
                <BuiltinToolCard
                  key={tool.name}
                  tool={tool}
                  busy={Boolean(toolBusy[tool.name])}
                  onToggle={(enabled) =>
                    void toggleTool(
                      tool.name,
                      enabled,
                      toolDisplayName(tool.name),
                    )
                  }
                />
              ))}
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
          <PluginDiscovery
            onJobStarted={handlePluginJobStarted}
            onNotice={setActionNotice}
          />
          <PluginOnboarding
            repoUrl={repoUrl}
            onRepoUrlChange={setRepoUrl}
            repoInputRef={repoInputRef}
            starting={starting}
            onSubmit={(event) => void startOnboarding(event)}
            jobs={jobs}
            jobsError={jobsError}
            selectedJobId={selectedJobId}
            onToggleJob={(jobId) => setSelectedJobId(jobId)}
            onEnable={(toolId) => void enableTool(toolId)}
            onRetry={(jobId) => void retryOnboarding(jobId)}
            retryingJobId={retryingJobId}
            toolBusy={toolBusy}
          />

          {visibleExternalTools.length === 0 ? (
            hasSearchQuery ? (
              <SearchEmpty
                label="插件"
                onClear={() => setSearchQuery("")}
              />
            ) : (
              <CatalogEmpty
                icon="plug"
                tone="violet"
                title="还没有接入插件"
                detail="在上方提交 GitHub 仓库地址，接入第一个插件。"
              >
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => repoInputRef.current?.focus()}
                >
                  <Icon name="plus" size={18} />
                  接入 GitHub
                </button>
              </CatalogEmpty>
            )
          ) : (
            <ul className="tools-card-grid">
              {visibleExternalTools.map((tool) => (
                <ExternalPluginCard
                  key={tool.id}
                  tool={tool}
                  busyAction={toolBusy[tool.id]}
                  onEnable={() => void enableTool(tool.id)}
                  onDisable={() =>
                    void toggleTool(tool.id, false, tool.name)
                  }
                  onDelete={() => {
                    setDeleteError("");
                    setDeleteTarget(tool);
                  }}
                />
              ))}
            </ul>
          )}
        </div>
      ) : tab === "mcp" ? (
        <div
          className="tools-panel-stack"
          role="tabpanel"
          id="tools-panel-mcp"
          aria-labelledby="tools-tab-mcp"
        >
          {mcpServers.length > 0 ? (
            <div className="tools-panel-bar">
              <button
                type="button"
                className="btn"
                onClick={() => setMcpImportOpen(true)}
              >
                <Icon name="download" size={18} />
                导入 JSON
              </button>
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => setMcpModal({ open: true, editing: null })}
              >
                <Icon name="plus" size={18} />
                新增 MCP 服务器
              </button>
            </div>
          ) : null}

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

          {visibleMcpServers.length === 0 ? (
            hasSearchQuery ? (
              <SearchEmpty
                label="MCP 服务器"
                onClear={() => setSearchQuery("")}
              />
            ) : (
              <CatalogEmpty
                icon="plug"
                tone="teal"
                title="还没有 MCP 服务器"
                detail="新增或导入配置，保存后会自动探测工具。"
              >
                <button
                  type="button"
                  className="btn"
                  onClick={() => setMcpImportOpen(true)}
                >
                  <Icon name="download" size={18} />
                  导入 JSON
                </button>
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => setMcpModal({ open: true, editing: null })}
                >
                  <Icon name="plus" size={18} />
                  新增 MCP 服务器
                </button>
              </CatalogEmpty>
            )
          ) : (
            <ul className="tools-card-grid">
              {visibleMcpServers.map((server) => (
                <McpServerCard
                  key={server.id}
                  server={server}
                  busyAction={mcpBusy[server.id]}
                  logs={mcpLogs[server.id]}
                  logsError={mcpLogsError[server.id]}
                  toolBusy={mcpToolBusy}
                  onToggle={(enabled) =>
                    void handleToggleMcp(server, enabled)
                  }
                  onEdit={() =>
                    setMcpModal({ open: true, editing: server })
                  }
                  onRefresh={() => void handleRefreshMcp(server)}
                  onLoadLogs={() => void handleLoadMcpLogs(server)}
                  onCloseLogs={() => closeMcpLogs(server.id)}
                  onDelete={() => {
                    setMcpDeleteError("");
                    setMcpDeleteTarget(server);
                  }}
                  onUpdateToolPolicy={(tool, patch) =>
                    handleUpdateMcpToolPolicy(server, tool, patch)
                  }
                />
              ))}
            </ul>
          )}

          {mcpProbe ? (
            <McpProbeResult
              probe={mcpProbe}
              onClose={() => setMcpProbe(null)}
            />
          ) : null}
        </div>
      ) : (
        <div
          className="tools-panel-stack"
          role="tabpanel"
          id="tools-panel-skills"
          aria-labelledby="tools-tab-skills"
        >
          {skills.length > 0 ? (
            <div className="tools-panel-bar">
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => setSkillModal({ open: true, editing: null })}
              >
                <Icon name="plus" size={18} />
                新增技能
              </button>
            </div>
          ) : null}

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

          {visibleSkills.length === 0 ? (
            hasSearchQuery ? (
              <SearchEmpty
                label="技能"
                onClear={() => setSearchQuery("")}
              />
            ) : (
              <CatalogEmpty
                icon="book"
                tone="amber"
                title="还没有技能"
                detail="新增一个自定义技能，保存后即可在这里管理。"
              >
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => setSkillModal({ open: true, editing: null })}
                >
                  <Icon name="plus" size={18} />
                  新增技能
                </button>
              </CatalogEmpty>
            )
          ) : (
            <ul className="tools-card-grid">
              {visibleSkills.map((skill) => (
                <SkillCard
                  key={skill.id}
                  skill={skill}
                  busyAction={skillBusy[skill.id]}
                  onToggle={() => void handleToggleSkill(skill)}
                  onEdit={() =>
                    setSkillModal({ open: true, editing: skill })
                  }
                  onDelete={() => {
                    setSkillDeleteError("");
                    setSkillDeleteTarget(skill);
                  }}
                />
              ))}
            </ul>
          )}
        </div>
      )}

      {!loading && !loadError ? (
        <details
          className="tools-agent"
          title="启用内置工具、插件与 MCP 工具的并集，以后端实时返回为准。"
        >
          <summary>
            <span className="tools-agent__label" id="agent-tools-title">
              <span className="tools-agent__icon" aria-hidden="true">
                <Icon name="layers" size={18} />
              </span>
              <span>Agent 可用工具</span>
              <span className="tools-agent__count">{agentTools.length}</span>
            </span>
            <span className="tools-agent__breakdown">
              <span>内置 {agentKindCounts.builtin}</span>
              <span>插件 {agentKindCounts.plugin}</span>
              <span>MCP {agentKindCounts.mcp}</span>
            </span>
            <span className="tools-agent__chevron" aria-hidden="true">
              <Icon name="chevron" size={18} />
            </span>
          </summary>
          <div className="tools-agent__body">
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
                    <span className="chip__sub">
                      {agentToolKindLabel(tool.kind)}
                    </span>
                    {tool.label !== tool.id ? (
                      <span className="term-en">{tool.id}</span>
                    ) : null}
                  </span>
                ))}
              </div>
            )}
          </div>
        </details>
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
          ）、HTTP Header 密钥（
          {mcpDeleteTarget?.header_keys?.length
            ? mcpDeleteTarget.header_keys.join("、")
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

      <McpImportModal
        open={mcpImportOpen}
        onClose={() => setMcpImportOpen(false)}
        onImported={handleMcpImported}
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
