import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  api,
  ApiError,
  type Project,
  type SessionRecord,
  type Settings,
  type ThemeName,
} from "./api";

const LS_PROJECT = "mini-cochise.lastProjectId";
const LS_SESSION = "mini-cochise.lastSessionId";

function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key: string, value: string | null) {
  try {
    if (value) window.localStorage.setItem(key, value);
    else window.localStorage.removeItem(key);
  } catch {
    /* localStorage may be unavailable in private modes; ignore. */
  }
}

export function clampFontScale(value: number): number {
  if (!Number.isFinite(value)) return 1;
  return Math.min(1.25, Math.max(0.9, Math.round(value * 100) / 100));
}

export function applyAppearance(
  theme: ThemeName | undefined,
  fontScale: number | undefined,
) {
  const root = document.documentElement;
  const themes: ThemeName[] = [
    "obsidian",
    "amber",
    "mint",
    "mono-light",
    "mono-dark",
  ];
  const nextTheme: ThemeName = themes.includes(theme as ThemeName)
    ? (theme as ThemeName)
    : "obsidian";
  root.dataset.theme = nextTheme;
  root.style.setProperty("--font-scale", String(clampFontScale(fontScale ?? 1)));
}

export interface WorkspaceSnapshot {
  projectId: string | null;
  project: Project | null;
  sessions: SessionRecord[];
  activeSessionId: string | null;
}

export const EMPTY_WORKSPACE: WorkspaceSnapshot = {
  projectId: null,
  project: null,
  sessions: [],
  activeSessionId: null,
};

interface AppContextValue {
  settings: Settings | null;
  settingsLoading: boolean;
  settingsError: string;
  apiOnline: boolean | null;
  reloadSettings: () => Promise<void>;
  applySettings: (next: Settings) => void;
  workspace: WorkspaceSnapshot;
  setWorkspace: (next: WorkspaceSnapshot) => void;
  rememberContext: (projectId: string | null, sessionId: string | null) => void;
  lastProjectId: string | null;
  lastSessionId: string | null;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [settingsLoading, setSettingsLoading] = useState(true);
  const [settingsError, setSettingsError] = useState("");
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [workspace, setWorkspaceState] = useState<WorkspaceSnapshot>(EMPTY_WORKSPACE);
  const [lastProjectId, setLastProjectId] = useState<string | null>(() =>
    readStored(LS_PROJECT),
  );
  const [lastSessionId, setLastSessionId] = useState<string | null>(() =>
    readStored(LS_SESSION),
  );

  const applySettings = useCallback((next: Settings) => {
    setSettings(next);
    setApiOnline(true);
    setSettingsError("");
    applyAppearance(next.theme, next.font_scale);
  }, []);

  const reloadSettings = useCallback(async () => {
    try {
      const next = await api.getSettings();
      applySettings(next);
    } catch (error) {
      setApiOnline(false);
      setSettingsError(
        error instanceof Error ? error.message : "读取设置失败，请检查后端服务",
      );
    } finally {
      setSettingsLoading(false);
    }
  }, [applySettings]);

  useEffect(() => {
    void reloadSettings();
  }, [reloadSettings]);

  const setWorkspace = useCallback((next: WorkspaceSnapshot) => {
    /* Callers preserve referential identity for unchanged project/session
       payloads; keep the previous snapshot then so the provider (and every
       consumer of useApp) skips the re-render. */
    setWorkspaceState((previous) =>
      previous.projectId === next.projectId &&
      previous.project === next.project &&
      previous.sessions === next.sessions &&
      previous.activeSessionId === next.activeSessionId
        ? previous
        : next,
    );
  }, []);

  const rememberContext = useCallback(
    (projectId: string | null, sessionId: string | null) => {
      setLastProjectId(projectId);
      setLastSessionId(sessionId);
      writeStored(LS_PROJECT, projectId);
      writeStored(LS_SESSION, sessionId);
    },
    [],
  );

  /* Keep the sidebar populated on pages that do not load the project themselves.
     Workspace routes fetch the project/sessions and publish them via
     setWorkspace, so skip the fallback load there to avoid duplicate startup
     requests (the report route keeps it because ReportPage does not publish). */
  useEffect(() => {
    if (!lastProjectId) return;
    if (workspace.project && workspace.project.id === lastProjectId) return;
    const path = typeof window !== "undefined" ? window.location.pathname : "";
    const workspaceOwnsContext =
      path.startsWith("/projects/") ||
      (path.startsWith("/sessions/") && !path.endsWith("/report"));
    if (workspaceOwnsContext) return;
    let cancelled = false;
    Promise.all([
      api.getProject(lastProjectId),
      api
        .listProjectSessions(lastProjectId)
        .catch(() => ({ sessions: [] as SessionRecord[] })),
    ])
      .then(([project, { sessions }]) => {
        if (cancelled) return;
        setWorkspaceState((prev) => {
          if (prev.project && prev.project.id !== lastProjectId) return prev;
          return {
            projectId: project.id,
            project,
            sessions,
            activeSessionId: lastSessionId,
          };
        });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        if (error instanceof ApiError && error.status === 404) {
          writeStored(LS_PROJECT, null);
          writeStored(LS_SESSION, null);
          setLastProjectId(null);
          setLastSessionId(null);
          setWorkspaceState((prev) =>
            prev.projectId === lastProjectId ? EMPTY_WORKSPACE : prev,
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [lastProjectId, lastSessionId, workspace.project]);

  const value = useMemo<AppContextValue>(
    () => ({
      settings,
      settingsLoading,
      settingsError,
      apiOnline,
      reloadSettings,
      applySettings,
      workspace,
      setWorkspace,
      rememberContext,
      lastProjectId,
      lastSessionId,
    }),
    [
      settings,
      settingsLoading,
      settingsError,
      apiOnline,
      reloadSettings,
      applySettings,
      workspace,
      setWorkspace,
      rememberContext,
      lastProjectId,
      lastSessionId,
    ],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useApp(): AppContextValue {
  const context = useContext(AppContext);
  if (!context) {
    throw new Error("useApp must be used inside AppProvider");
  }
  return context;
}
