import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type Provider,
  type RoleAssignment,
  type RoleMap,
  type Settings,
  type SettingsPatch,
  type StorageInfo,
  type StorageMigrateResult,
  type StorageSource,
  type ThemeName,
} from "../api";
import { applyAppearance, clampFontScale, useApp } from "../state";
import { Modal } from "../components/Modal";
import { ProviderFormModal } from "../components/ProviderFormModal";
import {
  EmptyBlock,
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  TermEn,
  copyText,
  errorMessage,
  formatClock,
  formatDateTime,
} from "../components/ui";

type RoleKey = "planner" | "executor" | "compressor";
type BudgetKey =
  | "max_planner_rounds"
  | "max_executor_steps"
  | "max_total_steps"
  | "max_run_tokens"
  | "max_run_seconds";

const ROLES: Array<{ key: RoleKey; label: string; en: string; desc: string }> = [
  {
    key: "planner",
    label: "规划器",
    en: "Planner",
    desc: "规划器：拆解目标，决定每一轮调用哪些工具。",
  },
  {
    key: "executor",
    label: "执行器",
    en: "Executor",
    desc: "执行器：根据规划调用工具并归纳返回结果。",
  },
  {
    key: "compressor",
    label: "上下文压缩器",
    en: "Compressor",
    desc: "上下文压缩器：上下文过长时生成摘要，保留关键证据。",
  },
];

const BUDGET_FIELDS: Array<{
  key: BudgetKey;
  label: string;
  en: string;
  hint: string;
  min: number;
}> = [
  {
    key: "max_planner_rounds",
    label: "规划器最大轮数",
    en: "Planner",
    hint: "单次会话中规划器最多规划多少轮",
    min: 1,
  },
  {
    key: "max_executor_steps",
    label: "执行器最大步数",
    en: "Executor",
    hint: "单轮规划中执行器最多执行多少步工具调用",
    min: 1,
  },
  {
    key: "max_total_steps",
    label: "会话总步数上限",
    en: "Total steps",
    hint: "整个会话累计工具调用上限",
    min: 1,
  },
  {
    key: "max_run_tokens",
    label: "单次运行 Token 上限",
    en: "Run tokens",
    hint: "输入与输出 Token 累计上限",
    min: 1,
  },
  {
    key: "max_run_seconds",
    label: "单次运行时长上限（秒）",
    en: "Run time",
    hint: "超过后后端终止本次运行",
    min: 1,
  },
];

function storageSourceText(source?: StorageSource | string | null): string {
  if (source === "env") return "环境变量 MINI_COCHISE_DATA_DIR";
  if (source === "config") return "配置文件";
  if (source === "default") return "默认路径";
  return source || "—";
}

/** 0.6.2 migration results may be counts or lists; normalize both. */
function migrationCount(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (Array.isArray(value)) return value.length;
  if (value && typeof value === "object") return Object.keys(value).length;
  return 0;
}

function migrationEntries(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => {
    if (typeof item === "string") return item;
    try {
      return JSON.stringify(item);
    } catch {
      return String(item);
    }
  });
}

const THEMES: Array<{
  id: ThemeName;
  label: string;
  desc: string;
  colors: [string, string, string];
}> = [
  {
    id: "obsidian",
    label: "黑曜 Obsidian",
    desc: "深蓝黑底 + 冰蓝强调色",
    colors: ["#0b1220", "#101a2b", "#38bdf8"],
  },
  {
    id: "amber",
    label: "琥珀 Amber",
    desc: "暖黑底 + 琥珀强调色",
    colors: ["#120e08", "#1f1810", "#f59e0b"],
  },
  {
    id: "mint",
    label: "薄荷 Mint",
    desc: "墨绿底 + 薄荷强调色",
    colors: ["#06110f", "#0d1f1c", "#2dd4bf"],
  },
];

interface SettingsForm {
  theme: ThemeName;
  default_mode: "mock" | "live";
  font_scale: number;
  cache_enabled: boolean;
  approval_default: boolean;
  roles: RoleMap;
  budgets: Record<BudgetKey, string>;
}

function normalizeRoles(roles: Partial<RoleMap> | undefined): RoleMap {
  return {
    planner: {
      provider_id: roles?.planner?.provider_id ?? null,
      model: roles?.planner?.model ?? null,
    },
    executor: {
      provider_id: roles?.executor?.provider_id ?? null,
      model: roles?.executor?.model ?? null,
    },
    compressor: {
      provider_id: roles?.compressor?.provider_id ?? null,
      model: roles?.compressor?.model ?? null,
    },
  };
}

function formFromSettings(settings: Settings): SettingsForm {
  const budgets = settings.budgets ?? ({} as Settings["budgets"]);
  return {
    theme:
      settings.theme === "amber" || settings.theme === "mint"
        ? settings.theme
        : "obsidian",
    default_mode: settings.default_mode === "live" ? "live" : "mock",
    font_scale: clampFontScale(
      typeof settings.font_scale === "number" ? settings.font_scale : 1,
    ),
    cache_enabled: Boolean(settings.cache_enabled),
    approval_default: Boolean(settings.approval_default),
    roles: normalizeRoles(settings.roles),
    budgets: {
      max_planner_rounds: String(budgets.max_planner_rounds ?? 6),
      max_executor_steps: String(budgets.max_executor_steps ?? 8),
      max_total_steps: String(budgets.max_total_steps ?? 30),
      max_run_tokens: String(budgets.max_run_tokens ?? 120000),
      max_run_seconds: String(budgets.max_run_seconds ?? 900),
    },
  };
}

interface TestState {
  state: "testing" | "ok" | "fail";
  message?: string;
  latency?: number;
  model?: string;
}

export function SettingsPage() {
  const { applySettings } = useApp();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [form, setForm] = useState<SettingsForm | null>(null);
  const [baseline, setBaseline] = useState<SettingsForm | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [savedAt, setSavedAt] = useState("");
  const [providerActionError, setProviderActionError] = useState("");
  const [providerModal, setProviderModal] = useState<{
    open: boolean;
    editing: Provider | null;
  }>({ open: false, editing: null });
  const [deletingProvider, setDeletingProvider] = useState<Provider | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [tests, setTests] = useState<Record<string, TestState>>({});
  const [storage, setStorage] = useState<StorageInfo | null>(null);
  const [storageInput, setStorageInput] = useState("");
  const [storageLoading, setStorageLoading] = useState(true);
  const [storageError, setStorageError] = useState("");
  const [storageSaving, setStorageSaving] = useState(false);
  const [storageSaveError, setStorageSaveError] = useState("");
  const [storageNotice, setStorageNotice] = useState("");
  const [storageConfirmOpen, setStorageConfirmOpen] = useState(false);
  const [storageAck, setStorageAck] = useState(false);
  const [storageCopied, setStorageCopied] = useState(false);
  /* 0.6.2: project-scoped layout migration */
  const [migrationBusy, setMigrationBusy] = useState<"" | "scan" | "migrate">("");
  const [migrationError, setMigrationError] = useState("");
  const [migrationResult, setMigrationResult] = useState<StorageMigrateResult | null>(
    null,
  );
  const [migrationConfirmOpen, setMigrationConfirmOpen] = useState(false);
  const savedRef = useRef<Settings | null>(null);
  savedRef.current = settings;

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      const next = await api.getSettings();
      setSettings(next);
      applySettings(next);
      const nextProviders = await api
        .listProviders()
        .then((response) => response.providers ?? [])
        .catch(() => next.providers ?? []);
      setProviders(nextProviders);
      const initialForm = formFromSettings(next);
      setForm(initialForm);
      setBaseline(initialForm);
    } catch (reason) {
      setLoadError(errorMessage(reason, "加载设置失败"));
    } finally {
      setLoading(false);
    }
  }, [applySettings]);

  useEffect(() => {
    void load();
  }, [load]);

  const loadStorage = useCallback(async () => {
    setStorageLoading(true);
    setStorageError("");
    try {
      const info = await api.getStorage();
      setStorage(info);
      setStorageInput(info.pending_data_dir?.trim() || info.data_dir || "");
      setStorageSaveError("");
      setStorageNotice("");
    } catch (reason) {
      setStorageError(errorMessage(reason, "加载数据目录配置失败"));
    } finally {
      setStorageLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStorage();
  }, [loadStorage]);

  const saveStorage = async () => {
    if (!storage || storageSaving || storage.source === "env") return;
    setStorageSaving(true);
    setStorageSaveError("");
    setStorageNotice("");
    const previousRunning = storage.resolved_path || storage.data_dir || "（默认）";
    try {
      const trimmed = storageInput.trim();
      const result = await api.updateStorage(trimmed);
      let latest: StorageInfo | null = null;
      try {
        latest = await api.getStorage();
      } catch {
        latest = null;
      }
      let nextResolved = result.pending_resolved_path || result.resolved_path || "";
      let nextDir = result.pending_data_dir || result.data_dir || "";
      if (latest) {
        setStorage(latest);
        nextDir = latest.pending_data_dir?.trim() || latest.data_dir || nextDir;
        nextResolved =
          latest.pending_resolved_path || latest.resolved_path || nextResolved;
        setStorageInput(nextDir);
      } else {
        setStorage((previous) =>
          previous
            ? {
                ...previous,
                config_path: result.config_path || previous.config_path,
                restart_required: result.restart_required,
                pending_data_dir: result.pending_data_dir ?? result.data_dir,
                pending_resolved_path:
                  result.pending_resolved_path ?? result.resolved_path,
                pending_source: result.pending_source ?? result.source,
              }
            : previous,
        );
        setStorageInput(result.pending_data_dir ?? result.data_dir ?? "");
      }
      setStorageConfirmOpen(false);
      setStorageNotice(
        `已保存，重启后端后生效：重启前仍使用「${previousRunning}」，重启后切换为「${
          nextResolved || nextDir || "—"
        }」。旧目录数据不会自动迁移。`,
      );
    } catch (reason) {
      setStorageConfirmOpen(false);
      setStorageSaveError(errorMessage(reason, "保存数据目录失败"));
    } finally {
      setStorageSaving(false);
      setStorageAck(false);
    }
  };

  const requestStorageSave = () => {
    if (!storage || storageSaving || storage.source === "env") return;
    const raw = storageInput.trim();
    if (raw.includes("\u0000")) {
      setStorageSaveError("数据目录不能包含空字符。");
      return;
    }
    setStorageSaveError("");
    setStorageAck(false);
    setStorageConfirmOpen(true);
  };

  const copyRunningPath = async () => {
    if (!storage) return;
    const copied = await copyText(storage.resolved_path || "");
    if (copied) {
      setStorageCopied(true);
      window.setTimeout(() => setStorageCopied(false), 2000);
    } else {
      setStorageSaveError("复制失败，请手动选择路径复制。");
    }
  };

  const runMigration = async (dryRun: boolean) => {
    if (migrationBusy) return;
    setMigrationBusy(dryRun ? "scan" : "migrate");
    setMigrationError("");
    setMigrationResult(null);
    if (!dryRun) setMigrationConfirmOpen(false);
    try {
      const result = await api.migrateStorage({ dry_run: dryRun, mode: "copy" });
      setMigrationResult(result);
      if (!dryRun) {
        try {
          setStorage(await api.getStorage());
        } catch {
          /* keep the previous storage snapshot; result is already shown */
        }
      }
    } catch (reason) {
      setMigrationError(
        errorMessage(reason, dryRun ? "扫描旧数据失败" : "迁移旧数据失败"),
      );
    } finally {
      setMigrationBusy("");
    }
  };

  /* Live appearance preview while editing. */
  useEffect(() => {
    if (!form) return;
    applyAppearance(form.theme, form.font_scale);
  }, [form?.theme, form?.font_scale]);

  /* Restore the saved appearance when leaving the page. */
  useEffect(
    () => () => {
      const saved = savedRef.current;
      if (saved) applyAppearance(saved.theme, saved.font_scale);
    },
    [],
  );

  const dirty = useMemo(
    () =>
      Boolean(
        form && baseline && JSON.stringify(form) !== JSON.stringify(baseline),
      ),
    [form, baseline],
  );

  const patchForm = (patch: Partial<SettingsForm>) => {
    setForm((previous) => (previous ? { ...previous, ...patch } : previous));
    setSavedAt("");
  };

  const refreshProvidersAndRoles = useCallback(async () => {
    try {
      const listResponse = await api.listProviders();
      setProviders(listResponse.providers ?? []);
    } catch (reason) {
      setProviderActionError(errorMessage(reason, "刷新供应商列表失败"));
    }
    try {
      const fresh = await api.getSettings();
      setSettings(fresh);
      applySettings(fresh);
      const freshRoles = normalizeRoles(fresh.roles);
      setForm((previous) =>
        previous ? { ...previous, roles: freshRoles } : previous,
      );
      setBaseline((previous) =>
        previous ? { ...previous, roles: freshRoles } : previous,
      );
    } catch {
      /* keep the current role form when refreshing settings fails */
    }
  }, [applySettings]);

  const handleSave = async () => {
    if (!form || saving) return;
    const parsedBudgets = {} as Record<BudgetKey, number>;
    for (const field of BUDGET_FIELDS) {
      const raw = form.budgets[field.key].trim();
      const value = Number(raw);
      if (
        !raw ||
        !Number.isFinite(value) ||
        !Number.isInteger(value) ||
        value < field.min
      ) {
        setSaveError(`「${field.label}」需为不小于 ${field.min} 的整数`);
        return;
      }
      parsedBudgets[field.key] = value;
    }
    const roles: RoleMap = {
      planner: { ...form.roles.planner },
      executor: { ...form.roles.executor },
      compressor: { ...form.roles.compressor },
    };
    for (const role of ROLES) {
      const assignment = roles[role.key];
      if (assignment.provider_id && !assignment.model) {
        setSaveError(`请为 ${role.label} 选择模型，或将其供应商设为未指定`);
        return;
      }
      if (!assignment.provider_id) {
        roles[role.key] = { provider_id: null, model: null };
      }
    }
    setSaving(true);
    setSaveError("");
    setSavedAt("");
    try {
      const payload: SettingsPatch = {
        cache_enabled: form.cache_enabled,
        approval_default: form.approval_default,
        theme: form.theme,
        default_mode: form.default_mode,
        font_scale: clampFontScale(form.font_scale),
        roles,
        budgets: {
          ...(settings?.budgets ?? {
            max_planner_rounds: 6,
            max_executor_steps: 8,
            max_total_steps: 30,
            max_run_tokens: 120000,
            max_run_seconds: 900,
          }),
          ...parsedBudgets,
        },
      };
      const next = await api.updateSettings(payload);
      setSettings(next);
      applySettings(next);
      const nextProviders = await api
        .listProviders()
        .then((response) => response.providers ?? [])
        .catch(() => next.providers ?? providers);
      setProviders(nextProviders);
      const normalized = formFromSettings(next);
      setForm(normalized);
      setBaseline(normalized);
      setSavedAt(formatClock(new Date()));
    } catch (reason) {
      setSaveError(errorMessage(reason, "保存设置失败"));
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    if (!baseline) return;
    setForm(baseline);
    setSaveError("");
    setSavedAt("");
  };

  const setRoleProvider = (role: RoleKey, providerId: string) => {
    const provider = providers.find((item) => item.id === providerId) ?? null;
    const assignment: RoleAssignment = provider
      ? {
          provider_id: provider.id,
          model:
            provider.default_model || provider.models?.[0] || null,
        }
      : { provider_id: null, model: null };
    setForm((previous) =>
      previous
        ? { ...previous, roles: { ...previous.roles, [role]: assignment } }
        : previous,
    );
    setSavedAt("");
  };

  const setRoleModel = (role: RoleKey, model: string) => {
    setForm((previous) =>
      previous
        ? {
            ...previous,
            roles: {
              ...previous.roles,
              [role]: { ...previous.roles[role], model: model || null },
            },
          }
        : previous,
    );
    setSavedAt("");
  };

  const handleProviderSaved = async () => {
    setProviderModal({ open: false, editing: null });
    setProviderActionError("");
    await refreshProvidersAndRoles();
  };

  const confirmDeleteProvider = async () => {
    if (!deletingProvider || deleteBusy) return;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      await api.deleteProvider(deletingProvider.id);
      setDeletingProvider(null);
      setTests((previous) => {
        const next = { ...previous };
        delete next[deletingProvider.id];
        return next;
      });
      await refreshProvidersAndRoles();
    } catch (reason) {
      setDeleteError(errorMessage(reason, "删除供应商失败"));
    } finally {
      setDeleteBusy(false);
    }
  };

  const testProvider = async (provider: Provider) => {
    setTests((previous) => ({
      ...previous,
      [provider.id]: { state: "testing" },
    }));
    try {
      const result = await api.testProvider(
        provider.id,
        provider.default_model || provider.models?.[0] || undefined,
      );
      setTests((previous) => ({
        ...previous,
        [provider.id]: {
          state: result.ok ? "ok" : "fail",
          message: result.message,
          latency: result.latency_ms,
          model: result.model,
        },
      }));
    } catch (reason) {
      setTests((previous) => ({
        ...previous,
        [provider.id]: {
          state: "fail",
          message: errorMessage(reason, "测试连接请求失败"),
        },
      }));
    }
  };

  if (loading) {
    return (
      <div className="page settings-page">
        <LoadingBlock label="正在加载设置…" />
      </div>
    );
  }
  if (loadError) {
    return (
      <div className="page settings-page">
        <ErrorBlock message={loadError} onRetry={() => void load()} />
      </div>
    );
  }
  if (!settings || !form) return null;

  const rolesUsing = (providerId: string) =>
    ROLES.filter((role) => form.roles[role.key].provider_id === providerId).map(
      (role) => role.label,
    );
  const deletingUsedBy = deletingProvider
    ? rolesUsing(deletingProvider.id)
    : [];
  const storagePendingDir = storage
    ? storage.pending_data_dir?.trim() || storage.data_dir || ""
    : "";
  const storagePendingResolved = storage
    ? storage.pending_resolved_path?.trim() || storage.resolved_path || ""
    : "";
  const storagePendingSource = storage
    ? storage.pending_source ?? storage.source
    : "default";
  const hasPendingSwitch = Boolean(storage?.restart_required);
  const envLocked =
    storage?.source === "env" || storage?.pending_source === "env";
  const storageDirty = storage
    ? storageInput.trim() !== storagePendingDir.trim()
    : false;
  const storageTargetPreview =
    storageInput.trim() || storage?.default_path || "默认目录";
  const migration = storage?.migration;

  return (
    <div className="page settings-page">
      <header className="page-head">
        <div>
          <p className="eyebrow">系统 · Settings</p>
          <h1>设置</h1>
          <p className="page-sub">
            管理模型供应商、角色分配、预算上限、默认模式、外观与数据目录。页面底部的「保存设置」保存基础设置；供应商增删改与测试连接即时生效；数据目录在卡片内单独保存并需重启后端生效。
          </p>
        </div>
      </header>

      <section className="card settings-info" aria-label="当前配置状态">
        <h2>当前配置状态</h2>
        <div className="info-badges">
          <span
            className={`badge ${settings.live_configured ? "badge--ok" : "badge--warn"}`}
          >
            实时检测配置：{settings.live_configured ? "已就绪" : "未就绪"}
          </span>
          <span
            className={`badge ${
              settings.api_key_configured ? "badge--ok" : "badge--warn"
            }`}
          >
            环境 API Key：{settings.api_key_configured ? "已配置" : "未配置"}
          </span>
          <span
            className={`badge ${settings.mock_available ? "badge--ok" : "badge--warn"}`}
          >
            模拟模式：{settings.mock_available ? "可用" : "不可用"}
          </span>
          <span className="badge">API 版本 {settings.api_version || "—"}</span>
        </div>
        <div className="info-grid info-grid--four">
          <div>
            <span>设置存储来源</span>
            <code>{settings.settings_source || "—"}</code>
          </div>
          <div>
            <span>回退配置来源</span>
            <code>{settings.config_source || "—"}</code>
          </div>
          <div>
            <span>默认会话模式</span>
            <strong>{form.default_mode === "live" ? "实时检测" : "模拟演示"}</strong>
          </div>
          <div>
            <span>新项目默认审批</span>
            <strong>{form.approval_default ? "需要审批" : "自动执行"}</strong>
          </div>
        </div>
      </section>

      {/* ------------------------- data directory ------------------------- */}
      <section className="card settings-section" aria-labelledby="storage-title">
        <div className="section-head">
          <div>
            <h2 id="storage-title">
              数据目录
              {envLocked ? (
                <span
                  className="pill pill--warn storage-lock"
                  title="由环境变量 MINI_COCHISE_DATA_DIR 控制；请修改环境变量并重启后端"
                >
                  由环境变量控制
                </span>
              ) : null}
              {hasPendingSwitch ? (
                <span className="pill pill--accent storage-lock">待重启生效</span>
              ) : null}
            </h2>
            <p className="card__sub">
              项目、会话、报告、设置、资产数据库与供应商密钥的存放根目录。解析顺序：环境变量
              MINI_COCHISE_DATA_DIR &gt; 配置文件 data_dir &gt; 默认 logs；相对路径相对项目根目录解析，修改后重启后端生效。所有项目共用该数据目录；0.6.2
              起新建/写入采用项目级布局 <code>projects/&lt;project_id&gt;/</code>。
            </p>
          </div>
        </div>
        {storageLoading ? (
          <LoadingBlock label="正在读取数据目录配置…" />
        ) : storageError ? (
          <ErrorBlock
            message={storageError}
            onRetry={() => void loadStorage()}
          />
        ) : storage ? (
          <>
            <Feedback kind="info">
              <strong>切换目录不会自动迁移旧数据；</strong>
              项目、会话、资产库、供应商配置与密钥都在数据目录内（
              <code>&lt;data_dir&gt;/settings.json</code>、<code>&lt;data_dir&gt;/secrets.json</code>
              ）。保存新目录后，旧目录文件仍留在原路径，需要手动复制；新目录初始为空，需要重新配置模型供应商与密钥。
            </Feedback>

            <div className="storage-state-grid">
              <div className="storage-state storage-state--running">
                <span className="storage-state__label">正在使用的目录（当前运行值）</span>
                <code className="storage-state__path">
                  {storage.resolved_path || "—"}
                </code>
                <div className="storage-state__meta">
                  <span>
                    配置值：<code>{storage.data_dir || "（默认）"}</code>
                  </span>
                  <span className="pill" title="source">
                    {storageSourceText(storage.source)}
                  </span>
                  <button
                    type="button"
                    className="btn btn--sm btn--ghost"
                    onClick={() => void copyRunningPath()}
                  >
                    <Icon name="copy" size={15} />
                    {storageCopied ? "已复制" : "复制路径"}
                  </button>
                </div>
              </div>
              {hasPendingSwitch ? (
                <div className="storage-state storage-state--pending" role="status">
                  <span className="storage-state__label">
                    重启后切换为
                    <span className="pill pill--warn">待重启</span>
                  </span>
                  <code className="storage-state__path">
                    {storagePendingResolved || "—"}
                  </code>
                  <div className="storage-state__meta">
                    <span>
                      待生效配置值：<code>{storagePendingDir || "（默认）"}</code>
                    </span>
                    <span className="pill" title="pending_source">
                      {storageSourceText(storagePendingSource)}
                    </span>
                  </div>
                </div>
              ) : null}
            </div>

            <details className="storage-advanced">
              <summary>高级信息</summary>
              <div className="info-grid info-grid--four">
                <div>
                  <span>默认目录（default_path）</span>
                  <code>{storage.default_path || "—"}</code>
                </div>
                <div>
                  <span>当前来源（source）</span>
                  <strong>{storageSourceText(storage.source)}</strong>
                </div>
                <div>
                  <span>待生效来源（pending_source）</span>
                  <strong>{storageSourceText(storagePendingSource)}</strong>
                </div>
                <div>
                  <span>配置文件（config_path）</span>
                  <code>{storage.config_path || "configs/storage.json"}</code>
                </div>
              </div>
            </details>

            <details className="storage-structure">
              <summary>数据目录里有什么</summary>
              <p className="muted">
                0.6.2 起新建/写入采用项目级布局：<code>projects/&lt;project_id&gt;/</code>{" "}
                下存放项目配置、会话元数据/事件日志/运行目录与报告；全局文件仍在数据目录根下。0.6.1
                的旧布局 <code>workspace/…</code> 与 <code>sessions/…</code>{" "}
                仍可读取，可用下方「项目级存储 / 迁移」区扫描并复制到新布局。
              </p>
              <ul className="storage-structure__list">
                <li>
                  <code>projects/&lt;project_id&gt;/</code>
                  <span>
                    项目级目录：<code>project.json</code>、<code>sessions/&lt;sid&gt;.json|.jsonl</code>、
                    <code>sessions/&lt;sid&gt;/</code>（KB / 压缩快照）、<code>reports/</code>
                  </span>
                </li>
                <li>
                  <code>sessions/</code>
                  <span>0.6.1 旧布局：每个会话的 JSONL 事件、工具调用与审批记录（仍可读取）</span>
                </li>
                <li>
                  <code>workspace/projects/</code>
                  <span>0.6.1 旧布局：项目配置与会话状态（仍可读取）</span>
                </li>
                <li>
                  <code>workspace/sessions/ · workspace/reports/</code>
                  <span>0.6.1 旧布局：会话元数据与报告 JSON / Markdown（仍可读取）</span>
                </li>
                <li>
                  <code>_trash/</code>
                  <span>清理项目数据时移入的回收目录</span>
                </li>
                <li className="is-sensitive">
                  <code>secrets.json</code>
                  <span>各供应商 API Key 与 MCP 环境变量密钥 —— 勿分享或公开备份</span>
                  <span className="pill pill--bad">敏感</span>
                </li>
                <li>
                  <code>settings.json</code>
                  <span>模型供应商、角色分配、预算、默认模式（含供应商 Base URL）</span>
                </li>
                <li>
                  <code>skills.json · mcp_servers.json</code>
                  <span>技能定义与 MCP 服务器配置（环境变量值存于 secrets）</span>
                </li>
                <li>
                  <code>assets.sqlite3</code>
                  <span>资产台账：资产、关系、观察与证据</span>
                </li>
                <li>
                  <code>ui_settings.json</code>
                  <span>界面主题、字号缓存</span>
                </li>
                <li>
                  <code>*.jsonl / lab.jsonl</code>
                  <span>历史运行与实验日志</span>
                </li>
              </ul>
            </details>

            <div className="storage-migration" aria-labelledby="storage-migration-title">
              <div className="section-head">
                <div>
                  <h3 id="storage-migration-title">项目级存储 / 迁移</h3>
                  <p className="card__sub">
                    0.6.2 起项目、会话、日志与报告按项目写入{" "}
                    <code>projects/&lt;project_id&gt;/</code>；旧布局中能归属到已知项目/会话的文件可在这里扫描并复制迁移，无法归属的文件会被跳过。
                  </p>
                </div>
              </div>

              <div className="storage-state-grid">
                <div className="storage-state">
                  <span className="storage-state__label">当前存储布局（layout）</span>
                  <code className="storage-state__path">
                    {storage.layout || "—"}
                  </code>
                  <div className="storage-state__meta">
                    <span
                      className={`pill ${
                        storage.layout === "project-scoped" ? "pill--ok" : "pill--warn"
                      }`}
                    >
                      {storage.layout === "project-scoped"
                        ? "项目级布局"
                        : storage.layout
                          ? storage.layout
                          : "旧版后端未返回"}
                    </span>
                  </div>
                </div>
                <div className="storage-state">
                  <span className="storage-state__label">旧数据统计（migration）</span>
                  {migration ? (
                    <>
                      <div className="storage-state__meta">
                        <span
                          className={`pill ${
                            migration.available ? "pill--warn" : "pill--ok"
                          }`}
                        >
                          {migration.available
                            ? "存在可迁移旧数据"
                            : "没有待迁移旧数据"}
                        </span>
                        <span className="muted">available: {String(migration.available)}</span>
                      </div>
                      <div className="migration-stats">
                        <span>
                          旧项目 <strong>{migration.legacy_projects ?? 0}</strong>
                        </span>
                        <span>
                          旧会话 <strong>{migration.legacy_sessions ?? 0}</strong>
                        </span>
                        <span>
                          旧日志 <strong>{migration.legacy_logs ?? 0}</strong>
                        </span>
                        <span>
                          旧报告 <strong>{migration.legacy_reports ?? 0}</strong>
                        </span>
                      </div>
                    </>
                  ) : (
                    <p className="muted">
                      当前后端未返回 migration 信息（0.6.1 或更早版本）；迁移按钮仍会调用新接口。
                    </p>
                  )}
                </div>
              </div>

              <div className="modal-inline-actions">
                <button
                  type="button"
                  className="btn"
                  onClick={() => void runMigration(true)}
                  disabled={migrationBusy !== ""}
                  aria-busy={migrationBusy === "scan"}
                >
                  <Icon name={migrationBusy === "scan" ? "refresh" : "search"} size={18} />
                  {migrationBusy === "scan" ? "正在扫描…" : "扫描旧数据"}
                </button>
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => {
                    setMigrationError("");
                    setMigrationConfirmOpen(true);
                  }}
                  disabled={migrationBusy !== ""}
                  aria-busy={migrationBusy === "migrate"}
                >
                  <Icon name="download" size={18} />
                  迁移旧数据（复制）
                </button>
                <span className="muted">
                  「扫描旧数据」只统计不写入；「迁移旧数据（复制）」复制后需重启后端生效，旧文件保留。
                </span>
              </div>

              {migrationError ? <Feedback kind="error">{migrationError}</Feedback> : null}

              {migrationResult ? (
                <div className="migration-result" role="status" aria-live="polite">
                  <Feedback kind="ok">
                    <strong>
                      {migrationResult.dry_run
                        ? "扫描完成（未写入任何文件）"
                        : "迁移完成（复制模式）"}
                    </strong>
                    {migrationResult.message ? ` · ${migrationResult.message}` : ""}
                    {!migrationResult.dry_run
                      ? " · 迁移后需重启后端生效；旧文件仍保留在原位置。"
                      : ""}
                  </Feedback>
                  <div className="info-grid info-grid--four">
                    <div>
                      <span>copied（{migrationResult.dry_run ? "将复制" : "已复制"}）</span>
                      <strong>{migrationCount(migrationResult.copied)}</strong>
                    </div>
                    <div>
                      <span>skipped（跳过）</span>
                      <strong>{migrationCount(migrationResult.skipped)}</strong>
                    </div>
                    <div>
                      <span>conflicts（冲突，不覆盖）</span>
                      <strong>{migrationCount(migrationResult.conflicts)}</strong>
                    </div>
                    <div>
                      <span>errors（错误）</span>
                      <strong>{migrationCount(migrationResult.errors)}</strong>
                    </div>
                  </div>
                  <p className="field__hint">
                    模式：{migrationResult.mode} · 扫描文件：{migrationResult.scanned ?? "—"} · 需重启：
                    {migrationResult.restart_required === false ? "否" : "是"}
                  </p>
                  {(["conflicts", "errors", "skipped"] as const).map((key) => {
                    const entries = migrationEntries(migrationResult[key]);
                    if (entries.length === 0) return null;
                    const label =
                      key === "conflicts" ? "冲突明细" : key === "errors" ? "错误明细" : "跳过明细";
                    return (
                      <details className="edge-list" key={key}>
                        <summary>
                          {label}（{entries.length}）
                        </summary>
                        <ul>
                          {entries.slice(0, 100).map((entry, index) => (
                            <li key={`${key}-${index}`}>
                              <code>{entry}</code>
                            </li>
                          ))}
                        </ul>
                      </details>
                    );
                  })}
                </div>
              ) : null}
            </div>

            <div className="field">
              <label className="field__label" htmlFor="storage-data-dir">
                修改数据目录（保存后需重启后端）
              </label>
              <div className="input-with-action">
                <input
                  id="storage-data-dir"
                  type="text"
                  value={storageInput}
                  onChange={(event) => {
                    setStorageInput(event.target.value);
                    setStorageSaveError("");
                    setStorageNotice("");
                  }}
                  placeholder={`留空使用默认：${storage.default_path}`}
                  disabled={envLocked || storageSaving}
                  aria-describedby="storage-data-dir-hint"
                  title={
                    envLocked
                      ? "由环境变量 MINI_COCHISE_DATA_DIR 控制"
                      : "相对路径相对项目根目录解析；不支持 UNC 路径、盘符根目录或系统目录"
                  }
                />
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setStorageInput("");
                    setStorageSaveError("");
                    setStorageNotice("");
                  }}
                  disabled={envLocked || storageSaving || storageInput === ""}
                  title={
                    envLocked
                      ? "由环境变量 MINI_COCHISE_DATA_DIR 控制"
                      : "填入默认目录；仍需点击「保存数据目录」并在确认后重启生效"
                  }
                >
                  填入默认目录
                </button>
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={requestStorageSave}
                  disabled={envLocked || storageSaving || !storageDirty}
                  aria-busy={storageSaving}
                  title={
                    envLocked
                      ? "由环境变量 MINI_COCHISE_DATA_DIR 控制"
                      : !storageDirty
                        ? "当前输入与已保存的配置一致"
                        : "保存前会再次确认"
                  }
                >
                  <Icon name={storageSaving ? "refresh" : "check"} size={18} />
                  {storageSaving ? "正在保存…" : "保存数据目录"}
                </button>
              </div>
              {envLocked ? (
                <p className="field__hint" id="storage-data-dir-hint">
                  当前由环境变量 <code>MINI_COCHISE_DATA_DIR</code>{" "}
                  控制，输入框与按钮已锁定；请修改环境变量并重启后端。
                </p>
              ) : (
                <p className="field__hint" id="storage-data-dir-hint">
                  留空并保存表示恢复默认路径；保存前会弹出确认，保存后需重启后端才能生效，且不会自动迁移旧数据。
                  {storage.config_path ? (
                    <>
                      {" "}
                      配置文件：<code>{storage.config_path}</code>
                    </>
                  ) : null}
                </p>
              )}
            </div>
            {storageSaveError ? (
              <Feedback kind="error">{storageSaveError}</Feedback>
            ) : null}
            {storageNotice ? (
              <Feedback kind="ok">{storageNotice}</Feedback>
            ) : null}
            {storage.restart_required && !storageNotice ? (
              <Feedback kind="info">
                已保存的数据目录配置与当前运行目录不一致：重启后端后才会切换到新目录；重启前继续使用「
                {storage.resolved_path || storage.data_dir}」，数据不会自动迁移。
              </Feedback>
            ) : null}
          </>
        ) : null}
      </section>

      {/* ------------------------- providers ------------------------- */}
      <section className="card settings-section" aria-labelledby="providers-title">
        <div className="section-head">
          <div>
            <h2 id="providers-title">模型供应商</h2>
            <p className="card__sub">
              可接入多个 OpenAI 兼容或 LiteLLM 厂商。密钥只显示“已配置 + 末 4 位”，编辑时留空表示保持原密钥不变。
            </p>
          </div>
          <button
            type="button"
            className="btn btn--primary"
            onClick={() => setProviderModal({ open: true, editing: null })}
          >
            <Icon name="plus" size={18} />
            新增供应商
          </button>
        </div>
        {providerActionError ? (
          <Feedback kind="error">{providerActionError}</Feedback>
        ) : null}
        {providers.length === 0 ? (
          <EmptyBlock
            icon="plug"
            title="还没有模型供应商"
            detail="点击右上角「新增供应商」，填写名称、Base URL、API Key 与模型列表，即可为规划器 / 执行器 / 上下文压缩器分别分配模型。"
          >
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => setProviderModal({ open: true, editing: null })}
            >
              <Icon name="plus" size={18} />
              新增供应商
            </button>
          </EmptyBlock>
        ) : (
          <ul className="provider-list">
            {providers.map((provider) => {
              const usedBy = rolesUsing(provider.id);
              const test = tests[provider.id];
              return (
                <li key={provider.id} className="provider-card">
                  <div className="provider-card__main">
                    <div className="provider-card__title">
                      <h3>{provider.name}</h3>
                      <span className="pill">{provider.api_style}</span>
                      {usedBy.length ? (
                        <span className="pill pill--accent">
                          用于 {usedBy.join(" / ")}
                        </span>
                      ) : null}
                    </div>
                    <code className="provider-card__url">{provider.base_url}</code>
                    <div className="provider-card__meta">
                      <span>
                        <Icon name="key" size={16} />
                        {provider.api_key_set
                          ? `密钥已配置 ${provider.api_key_hint || "…"}`
                          : "密钥未配置"}
                      </span>
                      <span>
                        默认模型：<strong>{provider.default_model || "—"}</strong>
                      </span>
                      <span>更新于 {formatDateTime(provider.updated_at)}</span>
                    </div>
                    <div className="chips chips--tight">
                      {(provider.models ?? []).length ? (
                        provider.models.map((model) => (
                          <span
                            key={model}
                            className={`chip${
                              model === provider.default_model ? " chip--accent" : ""
                            }`}
                          >
                            {model}
                          </span>
                        ))
                      ) : (
                        <span className="muted">未登记模型</span>
                      )}
                    </div>
                    {test ? (
                      <p
                        className={`test-result test-result--${test.state}`}
                        role="status"
                      >
                        {test.state === "testing" ? (
                          <>
                            <span className="spinner spinner--xs" aria-hidden="true" />
                            正在测试连接…
                          </>
                        ) : test.state === "ok" ? (
                          <>
                            <Icon name="check" size={16} />
                            连接成功 · {test.model || provider.default_model} ·{" "}
                            {test.latency ?? "—"} ms · {test.message}
                          </>
                        ) : (
                          <>
                            <Icon name="alert" size={16} />
                            连接失败{test.model ? ` · ${test.model}` : ""}：
                            {test.message}
                          </>
                        )}
                      </p>
                    ) : null}
                  </div>
                  <div className="provider-card__actions">
                    <button
                      type="button"
                      className="btn btn--sm"
                      onClick={() => void testProvider(provider)}
                      disabled={test?.state === "testing"}
                      aria-busy={test?.state === "testing"}
                    >
                      <Icon name="plug" size={16} />
                      {test?.state === "testing" ? "测试中…" : "测试连接"}
                    </button>
                    <button
                      type="button"
                      className="btn btn--sm"
                      onClick={() =>
                        setProviderModal({ open: true, editing: provider })
                      }
                    >
                      <Icon name="edit" size={16} />
                      编辑
                    </button>
                    <button
                      type="button"
                      className="btn btn--sm btn--ghost btn--danger"
                      onClick={() => {
                        setDeleteError("");
                        setDeletingProvider(provider);
                      }}
                    >
                      <Icon name="trash" size={16} />
                      删除
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* ------------------------- roles ------------------------- */}
      <section className="card settings-section" aria-labelledby="roles-title">
        <div className="section-head">
          <div>
            <h2 id="roles-title">角色分配</h2>
            <p className="card__sub">
              为规划器 / 执行器 / 上下文压缩器分别选择供应商与模型，可来自不同厂商。修改后点击页面底部「保存设置」生效。
            </p>
          </div>
        </div>
        <div className="role-grid">
          {ROLES.map((role) => {
            const assignment = form.roles[role.key];
            const provider =
              providers.find((item) => item.id === assignment.provider_id) ?? null;
            const models = provider ? [...(provider.models ?? [])] : [];
            if (assignment.model && !models.includes(assignment.model)) {
              models.push(assignment.model);
            }
            return (
              <div className="role-card" key={role.key}>
                <div className="role-card__head">
                  <h3 title={role.en}>
                    {role.label} <TermEn>{role.en}</TermEn>
                  </h3>
                  <p>{role.desc}</p>
                </div>
                <div className="role-card__fields">
                  <div className="field field--compact">
                    <label
                      className="field__label"
                      htmlFor={`role-provider-${role.key}`}
                    >
                      供应商
                    </label>
                    <select
                      id={`role-provider-${role.key}`}
                      value={assignment.provider_id ?? ""}
                      onChange={(event) =>
                        setRoleProvider(role.key, event.target.value)
                      }
                    >
                      <option value="">未指定（使用默认模型配置）</option>
                      {providers.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field field--compact">
                    <label
                      className="field__label"
                      htmlFor={`role-model-${role.key}`}
                    >
                      模型
                    </label>
                    <select
                      id={`role-model-${role.key}`}
                      value={assignment.model ?? ""}
                      onChange={(event) =>
                        setRoleModel(role.key, event.target.value)
                      }
                      disabled={!provider}
                    >
                      {!provider ? <option value="">请先选择供应商</option> : null}
                      {provider && !assignment.model ? (
                        <option value="">请选择模型</option>
                      ) : null}
                      {models.map((model) => (
                        <option key={model} value={model}>
                          {model}
                          {model === provider?.default_model ? "（默认）" : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
                <p className="role-card__resolved">
                  {provider ? (
                    <>
                      当前：<strong>{provider.name}</strong> /{" "}
                      <code>{assignment.model || "未选择模型"}</code>
                    </>
                  ) : (
                    "当前未指定供应商，使用默认模型配置（回退到 configs/eval.yaml / 环境变量）。"
                  )}
                </p>
                {assignment.provider_id && !provider ? (
                  <p className="form-error">引用的供应商已不存在，请重新选择。</p>
                ) : null}
              </div>
            );
          })}
        </div>
      </section>

      {/* ------------------------- budgets ------------------------- */}
      <section className="card settings-section" aria-labelledby="budgets-title">
        <div className="section-head">
          <div>
            <h2 id="budgets-title">预算上限</h2>
            <p className="card__sub">
              限制单次会话的规划轮数、执行步数、Token 与时长，防止循环与成本失控。
            </p>
          </div>
        </div>
        <div className="budget-grid">
          {BUDGET_FIELDS.map((field) => (
            <div className="field" key={field.key}>
              <label className="field__label" htmlFor={`budget-${field.key}`}>
                {field.label} <TermEn>{field.en}</TermEn>
              </label>
              <input
                id={`budget-${field.key}`}
                type="number"
                min={field.min}
                step={1}
                inputMode="numeric"
                value={form.budgets[field.key]}
                onChange={(event) =>
                  patchForm({
                    budgets: {
                      ...form.budgets,
                      [field.key]: event.target.value,
                    },
                  })
                }
              />
              <p className="field__hint">{field.hint}</p>
            </div>
          ))}
        </div>
      </section>

      {/* ------------------------- appearance ------------------------- */}
      <section className="card settings-section" aria-labelledby="appearance-title">
        <div className="section-head">
          <div>
            <h2 id="appearance-title">外观与默认模式</h2>
            <p className="card__sub">
              主题与字号缩放会立即预览；点击底部「保存设置」后写入后端，并在所有页面生效。
            </p>
          </div>
        </div>

        <div className="field">
          <span className="field__label" id="theme-label">
            主题
          </span>
          <div className="theme-options" role="radiogroup" aria-labelledby="theme-label">
            {THEMES.map((theme) => (
              <button
                key={theme.id}
                type="button"
                role="radio"
                aria-checked={form.theme === theme.id}
                className={`theme-card${form.theme === theme.id ? " is-active" : ""}`}
                onClick={() => patchForm({ theme: theme.id })}
              >
                <span className="theme-card__swatches" aria-hidden="true">
                  {theme.colors.map((color, index) => (
                    <i key={index} style={{ background: color }} />
                  ))}
                </span>
                <strong>{theme.label}</strong>
                <small>{theme.desc}</small>
              </button>
            ))}
          </div>
        </div>

        <div className="field">
          <label className="field__label" htmlFor="font-scale">
            字号缩放 <span className="field__value">{form.font_scale.toFixed(2)}×</span>
          </label>
          <input
            id="font-scale"
            type="range"
            min={0.9}
            max={1.25}
            step={0.05}
            value={form.font_scale}
            onChange={(event) =>
              patchForm({ font_scale: clampFontScale(Number(event.target.value)) })
            }
          />
          <p className="field__hint">
            范围 0.90–1.25。基准字号 17px，当前预览约为{" "}
            {(17 * form.font_scale).toFixed(1)}px。
          </p>
        </div>

        <fieldset className="field field--fieldset">
          <legend className="field__label">默认会话模式</legend>
          <div className="radio-row">
            <label
              className={`radio-card${form.default_mode === "mock" ? " is-active" : ""}`}
            >
              <input
                type="radio"
                name="default-mode"
                value="mock"
                checked={form.default_mode === "mock"}
                onChange={() => patchForm({ default_mode: "mock" })}
              />
              <span>
                <strong>模拟 mock</strong>
                <small>使用内置演示任务，不访问真实目标。</small>
              </span>
            </label>
            <label
              className={`radio-card${form.default_mode === "live" ? " is-active" : ""}`}
            >
              <input
                type="radio"
                name="default-mode"
                value="live"
                checked={form.default_mode === "live"}
                onChange={() => patchForm({ default_mode: "live" })}
              />
              <span>
                <strong>实时 live</strong>
                <small>使用已配置的供应商与模型真实执行；项目有目标时固定为实时。</small>
              </span>
            </label>
          </div>
        </fieldset>

        <label className="checkbox-field" htmlFor="cache-enabled">
          <input
            id="cache-enabled"
            type="checkbox"
            checked={form.cache_enabled}
            onChange={(event) => patchForm({ cache_enabled: event.target.checked })}
          />
          <span>
            <strong>启用 LLM 缓存</strong>
            <small>相同提示词与模型参数命中缓存，减少重复调用开销。</small>
          </span>
        </label>

        <label className="checkbox-field" htmlFor="approval-default">
          <input
            id="approval-default"
            type="checkbox"
            checked={form.approval_default}
            onChange={(event) =>
              patchForm({ approval_default: event.target.checked })
            }
          />
          <span>
            <strong>新项目默认开启工具审批</strong>
            <small>
              新建项目表单的审批复选框初始值来自这里；沙箱会话执行 run_shell 等确认工具前会在对话里请求允许 / 拒绝。
            </small>
          </span>
        </label>
      </section>

      <div className="settings-savebar" role="region" aria-label="保存设置">
        <div
          className="settings-savebar__status"
          role={saveError ? "alert" : "status"}
          aria-live="polite"
        >
          {saveError ? (
            <span className="text-bad">
              <Icon name="alert" size={18} />
              {saveError}
            </span>
          ) : savedAt ? (
            <span className="text-ok">
              <Icon name="check" size={18} />
              设置已保存 · {savedAt}
            </span>
          ) : dirty ? (
            <span className="text-warn">
              <Icon name="info" size={18} />
              有未保存的修改
            </span>
          ) : (
            <span className="muted">当前显示已保存的设置（数据目录单独保存）</span>
          )}
        </div>
        <div className="settings-savebar__actions">
          <button
            type="button"
            className="btn btn--ghost"
            onClick={handleReset}
            disabled={!dirty || saving}
          >
            撤销更改
          </button>
          <button
            type="button"
            className="btn btn--primary btn--lg"
            onClick={() => void handleSave()}
            disabled={!dirty || saving}
            aria-busy={saving}
          >
            <Icon name={saving ? "refresh" : "check"} size={20} />
            {saving ? "正在保存…" : "保存设置"}
          </button>
        </div>
      </div>

      <Modal
        open={storageConfirmOpen}
        title="切换数据目录？"
        size="sm"
        onClose={() => {
          if (!storageSaving) setStorageConfirmOpen(false);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setStorageConfirmOpen(false)}
              disabled={storageSaving}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void saveStorage()}
              disabled={storageSaving || !storageAck}
              aria-busy={storageSaving}
            >
              <Icon name={storageSaving ? "refresh" : "check"} size={18} />
              {storageSaving ? "正在保存…" : "确认保存（重启后生效）"}
            </button>
          </>
        }
      >
        <div className="storage-confirm">
          <p>
            <span>正在使用：</span>
            <code>{storage?.resolved_path || "—"}</code>
          </p>
          <p>
            <span>重启后切换为：</span>
            <code>{storageTargetPreview}</code>
          </p>
          <Feedback kind="info">
            <ul className="storage-confirm__list">
              <li>
                <strong>不会自动迁移旧数据：</strong>旧目录文件仍留在原路径，可手动复制到新目录。
              </li>
              <li>
                新目录初始为空：项目、会话、资产库需要重新创建或手动复制。
              </li>
              <li>
                项目 / 会话 / 资产库 / 供应商配置与密钥都在数据目录内（
                <code>workspace/settings.json</code>、<code>workspace/secrets.json</code>
                ）；切换后需要在新目录重新配置模型供应商与密钥。
              </li>
              <li>保存后必须重启后端才会切换到新目录。</li>
            </ul>
          </Feedback>
          <label className="checkbox-field" htmlFor="storage-confirm-ack">
            <input
              id="storage-confirm-ack"
              type="checkbox"
              checked={storageAck}
              onChange={(event) => setStorageAck(event.target.checked)}
              disabled={storageSaving}
            />
            <span>
              <strong>我已了解：切换目录不会自动迁移旧数据</strong>
            </span>
          </label>
          {storageSaveError ? (
            <p className="form-error" role="alert">
              {storageSaveError}
            </p>
          ) : null}
        </div>
      </Modal>

      <Modal
        open={migrationConfirmOpen}
        title="迁移旧数据（复制）"
        size="sm"
        onClose={() => {
          if (migrationBusy !== "migrate") setMigrationConfirmOpen(false);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setMigrationConfirmOpen(false)}
              disabled={migrationBusy === "migrate"}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void runMigration(false)}
              disabled={migrationBusy === "migrate"}
              aria-busy={migrationBusy === "migrate"}
            >
              <Icon name={migrationBusy === "migrate" ? "refresh" : "download"} size={18} />
              {migrationBusy === "migrate" ? "正在迁移…" : "确认迁移（复制）"}
            </button>
          </>
        }
      >
        <p>
          将把旧布局（<code>workspace/…</code>、<code>sessions/…</code>）中能归属到已知项目 / 会话的文件
          <strong>复制</strong>到项目级目录 <code>projects/&lt;project_id&gt;/</code>。
        </p>
        <Feedback kind="info">
          <ul className="storage-confirm__list">
            <li>
              <strong>迁移后需重启后端：</strong>响应返回 restart_required；旧布局在重启前仍可读取。
            </li>
            <li>
              <strong>旧文件保留：</strong>复制模式不会删除源文件，原文仍留在旧路径。
            </li>
            <li>目标已存在且内容不同会记为冲突，不会覆盖；内容相同则跳过。</li>
            <li>
              无法归属到已知项目 / 会话的文件会被跳过；有运行中会话时后端会拒绝迁移（409），请先停止运行中的会话。
            </li>
          </ul>
        </Feedback>
        {migrationError ? (
          <p className="form-error" role="alert">
            {migrationError}
          </p>
        ) : null}
      </Modal>

      <ProviderFormModal
        open={providerModal.open}
        editing={providerModal.editing}
        onClose={() => setProviderModal({ open: false, editing: null })}
        onSaved={handleProviderSaved}
      />

      <Modal
        open={Boolean(deletingProvider)}
        title="删除供应商"
        size="sm"
        onClose={() => {
          if (!deleteBusy) setDeletingProvider(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setDeletingProvider(null)}
              disabled={deleteBusy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void confirmDeleteProvider()}
              disabled={deleteBusy}
              aria-busy={deleteBusy}
            >
              {deleteBusy ? "正在删除…" : "确认删除"}
            </button>
          </>
        }
      >
        <p>
          确认删除供应商 <strong>「{deletingProvider?.name}」</strong> 吗？
        </p>
        <p className="muted">
          密钥与模型列表会从后端移除。
          {deletingUsedBy.length
            ? `当前被 ${deletingUsedBy.join(" / ")} 引用，删除后对应角色分配会被清空，需要重新选择供应商。`
            : "当前没有角色引用该供应商。"}
        </p>
        {deleteError ? <Feedback kind="error">{deleteError}</Feedback> : null}
      </Modal>
    </div>
  );
}
