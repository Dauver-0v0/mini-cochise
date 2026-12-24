import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import {
  api,
  type ApiEvent,
  type ApprovalItem,
  type ChatMessage,
  type ConsoleExecResult,
  type Graph,
  type GraphNode,
  type Project,
  type ProjectDetail,
  type SessionRecord,
  type SseState,
} from "../api";
import { useApp } from "../state";
import {
  PERMISSION_MODE_META,
  sessionPermissionMode,
  sessionStateLabel,
} from "../labels";
import { AssetBubbleGraph } from "../components/AssetBubbleGraph";
import { ChatPanel, type ChatPanelHandle } from "../components/ChatPanel";
import {
  ControlTerminal,
  type ConsoleHostTarget,
} from "../components/ControlTerminal";
import { NewSessionModal } from "../components/NewSessionModal";
import { ProjectSettingsModal } from "../components/ProjectSettingsModal";
import { SessionActionsMenu } from "../components/SessionActionsMenu";
import { SessionPolicyPopover } from "../components/SessionPolicyPopover";
import {
  EmptyBlock,
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  StatusPill,
  TERMINAL_STATUSES,
  errorMessage,
  formatTokens,
  sessionTitle,
  shortId,
  sortSessions,
} from "../components/ui";

function eventKey(event: ApiEvent): string {
  return (
    event.id ??
    `${event.ts}|${event.event}|${event.tool ?? ""}|${event.args_summary ?? ""}|${
      event.result_summary ?? ""
    }`
  );
}

/** Cheap structural equality used to keep polling from replacing identical payloads. */
function sameJson(previous: unknown, next: unknown): boolean {
  if (previous === next) return true;
  try {
    return JSON.stringify(previous) === JSON.stringify(next);
  } catch {
    return false;
  }
}

function lastEventFingerprint(events?: ApiEvent[]): string {
  if (!events || events.length === 0) return "0";
  return `${events.length}|${eventKey(events[events.length - 1])}`;
}

function lastMessageFingerprint(messages?: ChatMessage[]): string {
  if (!messages || messages.length === 0) return "0";
  const last = messages[messages.length - 1];
  return `${messages.length}|${last.id ?? ""}|${last.ts ?? ""}|${
    last.kind ?? ""
  }|${last.content ?? ""}`;
}

/* ------------------------------------------------------------------ */
/* Agent drawer preference (open/closed + the session it belongs to)   */
/* ------------------------------------------------------------------ */

const DRAWER_PREF_KEY = "mini-cochise.workspace.agentDrawer.v1";

interface DrawerPreference {
  open: boolean;
  sessionId: string | null;
}

function readDrawerPreference(): DrawerPreference | null {
  try {
    const raw = window.localStorage.getItem(DRAWER_PREF_KEY);
    if (!raw) return null;
    if (raw === "1" || raw === "0") {
      return { open: raw === "1", sessionId: null };
    }
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const record = parsed as { open?: unknown; sessionId?: unknown };
    if (typeof record.open !== "boolean") return null;
    return {
      open: record.open,
      sessionId: typeof record.sessionId === "string" ? record.sessionId : null,
    };
  } catch {
    return null;
  }
}

function writeDrawerPreference(preference: DrawerPreference): void {
  try {
    window.localStorage.setItem(DRAWER_PREF_KEY, JSON.stringify(preference));
  } catch {
    /* localStorage may be unavailable (private mode / quota); ignore. */
  }
}

/**
 * Session snapshots contain the full event/message history. Comparing only
 * the append-only tails plus the remaining metadata keeps the previous
 * object identity when a poll returned an unchanged snapshot, so memoized
 * children (chat timeline, bubble graph) skip needless re-renders.
 */
function sameSessionSnapshot(previous: SessionRecord, next: SessionRecord): boolean {
  if (previous === next) return true;
  if (previous.id !== next.id) return false;
  if (lastEventFingerprint(previous.events) !== lastEventFingerprint(next.events)) {
    return false;
  }
  if (
    lastMessageFingerprint(previous.messages) !==
    lastMessageFingerprint(next.messages)
  ) {
    return false;
  }
  if (!sameJson(previous.approvals ?? [], next.approvals ?? [])) return false;
  const head: Partial<SessionRecord> = { ...previous };
  delete head.events;
  delete head.messages;
  delete head.approvals;
  const nextHead: Partial<SessionRecord> = { ...next };
  delete nextHead.events;
  delete nextHead.messages;
  delete nextHead.approvals;
  return sameJson(head, nextHead);
}

export function ProjectWorkspace() {
  const params = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { setWorkspace, rememberContext } = useApp();

  const isLegacy = !location.pathname.startsWith("/projects/");
  const projectIdParam = isLegacy ? null : params.id ?? null;
  const sessionIdParam = isLegacy ? params.id ?? null : params.sessionId ?? null;

  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [sessions, setSessions] = useState<SessionRecord[]>([]);
  const [session, setSession] = useState<SessionRecord | null>(null);
  const [events, setEvents] = useState<ApiEvent[]>([]);
  const [graph, setGraph] = useState<Graph | null>(null);
  const [graphLoading, setGraphLoading] = useState(false);
  const [graphError, setGraphError] = useState("");
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [redirecting, setRedirecting] = useState(false);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionBusy, setActionBusy] = useState<"" | "stop" | "retry">("");
  const [newSessionOpen, setNewSessionOpen] = useState(false);
  const [sseState, setSseState] = useState<SseState>("connecting");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [skillNames, setSkillNames] = useState<Record<string, string>>({});
  const [policyOpen, setPolicyOpen] = useState(false);
  const [consoleOpen, setConsoleOpen] = useState(false);
  const [consoleTarget, setConsoleTarget] = useState<ConsoleHostTarget | null>(null);
  const [initialDrawerPref] = useState<DrawerPreference | null>(() =>
    readDrawerPreference(),
  );
  const [drawerOpen, setDrawerOpen] = useState<boolean>(
    () => initialDrawerPref?.open ?? true,
  );

  const chatRef = useRef<ChatPanelHandle>(null);
  const drawerRef = useRef<HTMLDivElement>(null);
  const policyTriggerRef = useRef<HTMLButtonElement>(null);
  const drawerOpenRef = useRef(drawerOpen);
  const drawerInitializedRef = useRef(false);
  const drawerSessionRef = useRef<string | null>(null);
  const previousPendingIdsRef = useRef<Set<string>>(new Set());
  const sessionRef = useRef<SessionRecord | null>(null);
  const sessionsRef = useRef<SessionRecord[]>([]);
  const liveRef = useRef<{
    sessionId: string | null;
    projectId: string | null;
    project: ProjectDetail | null;
  }>({ sessionId: null, projectId: null, project: null });
  const graphReqRef = useRef(0);
  const reloadTimerRef = useRef<number | null>(null);
  const runEndTimerRef = useRef<number | null>(null);
  /* Monotonic ids keep late responses from overwriting newer route/session data. */
  const reloadSeqRef = useRef(0);
  /* O(1) dedupe for SSE events; kept in sync with the events state. */
  const eventKeysRef = useRef<Set<string>>(new Set());

  sessionRef.current = session;
  sessionsRef.current = sessions;
  drawerOpenRef.current = drawerOpen;
  liveRef.current = {
    sessionId: session?.id ?? null,
    projectId: project?.id ?? null,
    project,
  };

  const replaceEvents = useCallback((next: ApiEvent[]) => {
    eventKeysRef.current = new Set(next.map(eventKey));
    setEvents(next);
  }, []);

  const mergeEventsInto = useCallback((incoming?: ApiEvent[]) => {
    if (!incoming || incoming.length === 0) return;
    const keys = eventKeysRef.current;
    const fresh: ApiEvent[] = [];
    for (const event of incoming) {
      const key = eventKey(event);
      if (!keys.has(key)) {
        keys.add(key);
        fresh.push(event);
      }
    }
    if (fresh.length > 0) setEvents((previous) => [...previous, ...fresh]);
  }, []);

  const appendEvent = useCallback((event: ApiEvent) => {
    const key = eventKey(event);
    if (eventKeysRef.current.has(key)) return;
    eventKeysRef.current.add(key);
    setEvents((previous) => [...previous, event]);
  }, []);

  const loadGraphFor = useCallback(
    async (sessionId: string | null, projectId: string | null) => {
      if (!sessionId && !projectId) {
        graphReqRef.current += 1;
        setGraph(null);
        setGraphError("");
        setGraphLoading(false);
        return;
      }
      const requestId = graphReqRef.current + 1;
      graphReqRef.current = requestId;
      setGraphLoading(true);
      setGraphError("");
      try {
        // The canvas represents the whole project's attack surface. Using the
        // session graph alone made follow-up sessions look empty even though
        // earlier sessions had already discovered hosts and endpoints.
        const result = projectId
          ? await api.getProjectGraph(projectId)
          : await api.getSessionGraph(sessionId as string);
        if (graphReqRef.current !== requestId) return;
        const normalized = result ?? { nodes: [], edges: [], stats: {} };
        setGraph((previous) =>
          sameJson(previous, normalized) ? previous : normalized,
        );
      } catch (reason) {
        if (graphReqRef.current !== requestId) return;
        setGraph(null);
        setGraphError(errorMessage(reason, "加载资产气泡图失败"));
      } finally {
        if (graphReqRef.current === requestId) setGraphLoading(false);
      }
    },
    [],
  );

  const reloadData = useCallback(async () => {
    const targetSessionId = liveRef.current.sessionId;
    if (!targetSessionId) return;
    const requestId = reloadSeqRef.current + 1;
    reloadSeqRef.current = requestId;
    /* A newer reload, a route change or a session switch invalidates this one. */
    const isCurrent = () =>
      reloadSeqRef.current === requestId &&
      liveRef.current.sessionId === targetSessionId;
    try {
      const nextSession = await api.getSession(targetSessionId);
      if (!isCurrent()) return;
      setSession((previous) =>
        previous && sameSessionSnapshot(previous, nextSession)
          ? previous
          : nextSession,
      );
      mergeEventsInto(nextSession.events);

      // The session snapshot already carries approvals; only fall back to the
      // dedicated endpoint for older backends that omit the field.
      if (Array.isArray(nextSession.approvals)) {
        const nextApprovals = nextSession.approvals;
        setApprovals((previous) =>
          sameJson(previous, nextApprovals) ? previous : nextApprovals,
        );
      } else {
        api
          .getApprovals(targetSessionId)
          .then((response) => {
            if (!isCurrent()) return;
            const nextApprovals = response.approvals ?? [];
            setApprovals((previous) =>
              sameJson(previous, nextApprovals) ? previous : nextApprovals,
            );
          })
          .catch(() => undefined);
      }

      const pid = nextSession.project_id ?? liveRef.current.projectId;
      const graphPromise = pid
        ? api.getProjectGraph(pid)
        : api.getSessionGraph(targetSessionId);
      graphPromise
        .then((nextGraph) => {
          if (!isCurrent()) return;
          const normalized = nextGraph ?? { nodes: [], edges: [], stats: {} };
          setGraph((previous) =>
            sameJson(previous, normalized) ? previous : normalized,
          );
          setGraphError("");
          setGraphLoading(false);
        })
        .catch(() => undefined);

      if (pid) {
        const [listResponse, nextProject] = await Promise.all([
          api.listProjectSessions(pid).catch(() => null),
          api.getProject(pid).catch(() => null),
        ]);
        if (!isCurrent()) return;
        const currentProject = liveRef.current.project;
        const stableProject = nextProject
          ? sameJson(currentProject, nextProject)
            ? currentProject
            : nextProject
          : currentProject;
        if (stableProject !== currentProject) setProject(stableProject);
        if (listResponse) {
          const list = listResponse.sessions ?? [];
          const currentSessions = sessionsRef.current;
          const stableSessions = sameJson(currentSessions, list)
            ? currentSessions
            : list;
          if (stableSessions !== currentSessions) {
            sessionsRef.current = stableSessions;
            setSessions(stableSessions);
          }
          setWorkspace({
            projectId: pid,
            project: stableProject,
            sessions: stableSessions,
            activeSessionId: targetSessionId,
          });
        }
      }
    } catch {
      /* Transient refresh errors keep the current snapshot on screen. */
    }
  }, [mergeEventsInto, setWorkspace]);

  const scheduleReload = useCallback(() => {
    if (reloadTimerRef.current !== null) return;
    reloadTimerRef.current = window.setTimeout(() => {
      reloadTimerRef.current = null;
      void reloadData();
    }, 350);
  }, [reloadData]);

  useEffect(
    () => () => {
      if (reloadTimerRef.current !== null) {
        window.clearTimeout(reloadTimerRef.current);
        reloadTimerRef.current = null;
      }
      if (runEndTimerRef.current !== null) {
        window.clearTimeout(runEndTimerRef.current);
        runEndTimerRef.current = null;
      }
    },
    [],
  );

  /* ---------------- initial load for the current route ---------------- */
  useEffect(() => {
    let cancelled = false;
    // Invalidate any reloadData request that started for the previous route.
    reloadSeqRef.current += 1;
    if (reloadTimerRef.current !== null) {
      window.clearTimeout(reloadTimerRef.current);
      reloadTimerRef.current = null;
    }
    if (runEndTimerRef.current !== null) {
      window.clearTimeout(runEndTimerRef.current);
      runEndTimerRef.current = null;
    }
    setLoading(true);
    setRedirecting(false);
    setError("");
    setActionError("");
    setSelectedNodeId(null);
    setApprovals([]);
    replaceEvents([]);
    setSession(null);
    setSettingsOpen(false);

    (async () => {
      try {
        let pid = projectIdParam;
        let loadedSession: SessionRecord | null = null;
        if (sessionIdParam) {
          loadedSession = await api.getSession(sessionIdParam);
          if (cancelled) return;
          if (loadedSession.project_id) pid = loadedSession.project_id;
        }
        let loadedProject: ProjectDetail | null = null;
        let loadedSessions: SessionRecord[] = [];
        if (pid) {
          const [projectResponse, listResponse] = await Promise.all([
            api.getProject(pid),
            api
              .listProjectSessions(pid)
              .catch(() => ({ sessions: [] as SessionRecord[] })),
          ]);
          if (cancelled) return;
          loadedProject = projectResponse;
          loadedSessions = listResponse.sessions ?? [];
        }

        if (!loadedSession && pid && !sessionIdParam) {
          const targetId =
            loadedProject?.last_session_id &&
            loadedSessions.some((item) => item.id === loadedProject?.last_session_id)
              ? loadedProject.last_session_id
              : loadedSessions[0]?.id ?? null;
          if (targetId) {
            setRedirecting(true);
            navigate(`/projects/${pid}/sessions/${targetId}`, { replace: true });
            return;
          }
        }

        setProject(loadedProject);
        setSessions(loadedSessions);
        setSession(loadedSession);
        replaceEvents(loadedSession?.events ?? []);
        setApprovals(loadedSession?.approvals ?? []);
        const activePid = pid ?? loadedProject?.id ?? null;
        liveRef.current = {
          sessionId: loadedSession?.id ?? null,
          projectId: activePid,
          project: loadedProject,
        };
        setWorkspace({
          projectId: activePid,
          project: loadedProject,
          sessions: loadedSessions,
          activeSessionId: loadedSession?.id ?? null,
        });
        rememberContext(activePid, loadedSession?.id ?? null);
        setLoading(false);
        setRedirecting(false);

        if (loadedSession) void loadGraphFor(loadedSession.id, activePid);
        else if (activePid) void loadGraphFor(null, activePid);
        else {
          setGraph(null);
          setGraphError("");
          setGraphLoading(false);
        }

        /* The session snapshot already includes approvals; only older
           backends without the field need the dedicated endpoint. */
        if (loadedSession && !Array.isArray(loadedSession.approvals)) {
          api
            .getApprovals(loadedSession.id)
            .then((response) => {
              if (!cancelled) setApprovals(response.approvals ?? []);
            })
            .catch(() => undefined);
        }
      } catch (reason) {
        if (cancelled) return;
        setError(errorMessage(reason, "加载会话失败"));
        setLoading(false);
        setRedirecting(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    projectIdParam,
    sessionIdParam,
    isLegacy,
    navigate,
    loadGraphFor,
    rememberContext,
    replaceEvents,
    setWorkspace,
  ]);

  /* ---------------- SSE live updates ---------------- */
  const sessionKey = session?.id ?? null;
  /* Booleans only: pending -> running status churn must not reopen the stream. */
  const sessionTerminal = session ? TERMINAL_STATUSES.has(session.status) : null;

  useEffect(() => {
    if (!sessionKey || sessionTerminal === null) return;
    if (sessionTerminal) {
      setSseState("ended");
      return;
    }
    let disposed = false;
    setSseState("connecting");
    const source = new EventSource(api.eventsUrl(sessionKey));
    source.onopen = () => {
      if (!disposed) setSseState("live");
    };
    source.onmessage = (message) => {
      if (disposed) return;
      let event: ApiEvent;
      try {
        event = JSON.parse(message.data) as ApiEvent;
      } catch {
        return;
      }
      setSseState("live");
      appendEvent(event);
      if (event.event === "run_end") {
        source.close();
        setSseState("ended");
        if (reloadTimerRef.current !== null) {
          window.clearTimeout(reloadTimerRef.current);
          reloadTimerRef.current = null;
        }
        void reloadData();
        // 0.6.1: reload once more shortly after run_end so the final assistant
        // message written right after the event is not missed.
        if (runEndTimerRef.current !== null) {
          window.clearTimeout(runEndTimerRef.current);
        }
        runEndTimerRef.current = window.setTimeout(() => {
          runEndTimerRef.current = null;
          if (liveRef.current.sessionId === sessionKey) void reloadData();
        }, 500);
      } else {
        scheduleReload();
      }
    };
    source.onerror = () => {
      if (disposed) return;
      if (source.readyState === EventSource.CLOSED) setSseState("ended");
      else setSseState("reconnecting");
    };
    return () => {
      disposed = true;
      source.close();
    };
  }, [sessionKey, sessionTerminal, appendEvent, reloadData, scheduleReload]);

  /* Safety-net polling while a session is active (covers SSE drops / external stop). */
  const sessionActive = Boolean(session && !TERMINAL_STATUSES.has(session.status));
  useEffect(() => {
    if (!sessionKey || !sessionActive) return;
    const timer = window.setInterval(() => {
      void reloadData();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [sessionKey, sessionActive, reloadData]);

  /* Drop selection when the node disappeared from the refreshed graph. */
  useEffect(() => {
    if (!selectedNodeId || !graph) return;
    if (!graph.nodes.some((node) => node.id === selectedNodeId)) {
      setSelectedNodeId(null);
    }
  }, [graph, selectedNodeId]);

  const navigateToSession = useCallback(
    (target: SessionRecord) => {
      const pid = target.project_id ?? liveRef.current.projectId;
      if (pid) navigate(`/projects/${pid}/sessions/${target.id}`);
      else navigate(`/sessions/${target.id}`);
    },
    [navigate],
  );

  const handleSessionCreated = useCallback(
    (created: SessionRecord) => {
      setNewSessionOpen(false);
      setSessions((previous) => [
        created,
        ...previous.filter((item) => item.id !== created.id),
      ]);
      navigateToSession(created);
    },
    [navigateToSession],
  );

  const handleSessionForked = useCallback(
    (created: SessionRecord) => {
      setSessions((previous) => [
        created,
        ...previous.filter((item) => item.id !== created.id),
      ]);
      navigateToSession(created);
    },
    [navigateToSession],
  );

  /* 0.6.2: deleting the current session returns to the project (or home). */
  const handleSessionDeleted = useCallback(
    (sessionId: string) => {
      const pid = liveRef.current.projectId ?? project?.id ?? null;
      setSessions((previous) => previous.filter((item) => item.id !== sessionId));
      if (liveRef.current.sessionId === sessionId) {
        setSession(null);
        setEvents([]);
        setApprovals([]);
        setGraph(null);
      }
      if (pid) {
        // Remove the row from the shared sidebar immediately; the route
        // effect reloads the project and redirects to the next session.
        setWorkspace({
          projectId: pid,
          project: liveRef.current.project ?? project ?? null,
          sessions: sessionsRef.current.filter((item) => item.id !== sessionId),
          activeSessionId: null,
        });
        navigate(`/projects/${pid}`, { replace: true });
      } else {
        navigate("/", { replace: true });
      }
    },
    [navigate, project, setWorkspace],
  );

  const applySessionUpdate = useCallback(
    (next: SessionRecord) => {
      setSession((previous) =>
        previous && previous.id === next.id
          ? {
              ...previous,
              ...next,
              events:
                next.events && next.events.length
                  ? next.events
                  : previous.events,
              messages: next.messages ?? previous.messages,
            }
          : previous,
      );
      const currentList = sessionsRef.current.some((item) => item.id === next.id)
        ? sessionsRef.current.map((item) =>
            item.id === next.id ? { ...item, ...next } : item,
          )
        : [next, ...sessionsRef.current];
      sessionsRef.current = currentList;
      setSessions(currentList);
      const pid = liveRef.current.projectId;
      if (pid) {
        setWorkspace({
          projectId: pid,
          project: liveRef.current.project,
          sessions: currentList,
          activeSessionId: liveRef.current.sessionId,
        });
      }
    },
    [setWorkspace],
  );

  const stopSession = useCallback(async () => {
    if (!session || actionBusy || TERMINAL_STATUSES.has(session.status)) return;
    setActionBusy("stop");
    setActionError("");
    try {
      const updated = await api.stopSession(session.id);
      setSession((previous) =>
        previous && previous.id === updated.id
          ? {
              ...previous,
              ...updated,
              events:
                updated.events && updated.events.length
                  ? updated.events
                  : previous.events,
            }
          : previous,
      );
      void reloadData();
    } catch (reason) {
      setActionError(errorMessage(reason, "停止会话失败"));
    } finally {
      setActionBusy("");
    }
  }, [actionBusy, reloadData, session]);

  const retrySession = useCallback(async () => {
    if (!session || actionBusy) return;
    setActionBusy("retry");
    setActionError("");
    try {
      const next = await api.retrySession(session.id);
      if (next.id === session.id) {
        void reloadData();
      } else {
        setSessions((previous) => [
          next,
          ...previous.filter((item) => item.id !== next.id),
        ]);
        navigateToSession(next);
      }
    } catch (reason) {
      setActionError(errorMessage(reason, "重试会话失败"));
    } finally {
      setActionBusy("");
    }
  }, [actionBusy, navigateToSession, reloadData, session]);

  const handleFollowUp = useCallback(
    (next: SessionRecord) => {
      setSessions((previous) => [
        next,
        ...previous.filter((item) => item.id !== next.id),
      ]);
      navigateToSession(next);
    },
    [navigateToSession],
  );

  const decideApproval = useCallback(
    async (approvalId: string, decision: "allow" | "deny", reason: string) => {
      const sessionId = liveRef.current.sessionId;
      if (!sessionId) return;
      const updated = await api.decideApproval(sessionId, approvalId, {
        decision,
        reason: reason || undefined,
      });
      setApprovals((previous) =>
        previous.map((item) =>
          item.id === approvalId ? { ...item, ...updated } : item,
        ),
      );
      scheduleReload();
    },
    [scheduleReload],
  );

  const handleRefresh = useCallback(() => {
    void reloadData();
  }, [reloadData]);

  const handleSelectNode = useCallback((node: GraphNode | null) => {
    setSelectedNodeId(node ? node.id : null);
  }, []);

  const handleGraphCommand = useCallback((prompt: string) => {
    setDrawerOpen(true);
    chatRef.current?.send(prompt);
  }, []);

  const retryGraph = useCallback(() => {
    void loadGraphFor(liveRef.current.sessionId, liveRef.current.projectId);
  }, [loadGraphFor]);

  const handleConsoleExecuted = useCallback(
    (result: ConsoleExecResult) => {
      if (result.events?.length) mergeEventsInto(result.events);
      void reloadData();
    },
    [mergeEventsInto, reloadData],
  );

  const openConsoleForHost = useCallback((node: GraphNode) => {
    const label = node.label.trim();
    let targetUrl: string | undefined;
    const base = sessionRef.current?.target || liveRef.current.project?.target_url || "";
    try {
      if (base) {
        const parsed = new URL(/^https?:\/\//.test(base) ? base : `http://${base}`);
        if (label && parsed.hostname.toLowerCase() === label.toLowerCase()) {
          targetUrl = base;
        }
      }
    } catch {
      /* host node may be a bare label; keep the derived target */
    }
    setConsoleTarget({ nodeId: node.id, label, targetUrl });
    setConsoleOpen(true);
  }, []);

  const handleProjectUpdated = useCallback(
    (updated: Project) => {
      setProject((previous) =>
        previous
          ? {
              ...previous,
              ...updated,
              memory: previous.memory,
              usage: updated.usage ?? previous.usage,
            }
          : previous,
      );
      setWorkspace({
        projectId: updated.id,
        project: updated,
        sessions: sessionsRef.current,
        activeSessionId: sessionRef.current?.id ?? null,
      });
    },
    [setWorkspace],
  );

  const refreshProject = useCallback(() => {
    const pid = liveRef.current.projectId;
    if (!pid) return;
    api
      .getProject(pid)
      .then((nextProject) => {
        if (liveRef.current.projectId !== pid) return;
        setProject(nextProject);
        setWorkspace({
          projectId: pid,
          project: nextProject,
          sessions: sessionsRef.current,
          activeSessionId: liveRef.current.sessionId,
        });
      })
      .catch(() => undefined);
  }, [setWorkspace]);

  const isTerminal = session ? TERMINAL_STATUSES.has(session.status) : true;
  const permissionMode = session ? sessionPermissionMode(session) : null;
  const permissionMeta = permissionMode ? PERMISSION_MODE_META[permissionMode] : null;
  const qaSession = permissionMode === "qa";
  const consoleAvailable =
    Boolean(session) &&
    !qaSession &&
    session?.mode === "live" &&
    permissionMode === "full";
  const sessionSkillIds = useMemo(
    () => (Array.isArray(session?.skills) ? session?.skills ?? [] : []),
    [session?.skills],
  );
  const sessionSkillKey = sessionSkillIds.join(",");
  const sessionSkills = sessionSkillIds.map((id) => ({
    id,
    name: skillNames[id] ?? id,
  }));

  /* 0.6.2: resolve selected skill ids to display names (best effort). */
  useEffect(() => {
    if (sessionSkillIds.length === 0) {
      setSkillNames({});
      return;
    }
    let cancelled = false;
    api
      .listSkills()
      .then((response) => {
        if (cancelled) return;
        const map: Record<string, string> = {};
        for (const skill of response.skills ?? []) {
          map[skill.id] = skill.name;
        }
        setSkillNames(map);
      })
      .catch(() => {
        /* Old backend without /api/skills: fall back to raw ids. */
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionSkillKey]);

  const pendingApprovals = useMemo(
    () => approvals.filter((item) => item.status === "pending"),
    [approvals],
  );
  const pendingApprovalCount = pendingApprovals.length;

  /* Close the policy popover whenever the displayed session changes. */
  useEffect(() => {
    setPolicyOpen(false);
    setConsoleOpen(false);
  }, [session?.id]);

  /*
   * Drawer open state:
   *  - first visit: open by default; a stored manual toggle is honoured for the
   *    same session (so reloading after collapsing keeps it collapsed);
   *  - switching to another session (even after a remount) auto-opens it;
   *  - a newly appearing pending approval always reveals the drawer.
   */
  const routeReady = !loading && !redirecting;
  useEffect(() => {
    if (!routeReady) return;
    const currentId = session?.id ?? null;
    if (!drawerInitializedRef.current) {
      drawerInitializedRef.current = true;
      drawerSessionRef.current = currentId;
      const stored = initialDrawerPref;
      let next = stored ? stored.open : true;
      if (session) {
        if (stored && stored.sessionId && stored.sessionId !== session.id) {
          next = true;
        }
        if (pendingApprovalCount > 0) next = true;
      } else if (project) {
        /* Overview: default open unless the user closed this same context. */
        if (!stored || stored.sessionId !== null) next = true;
      }
      setDrawerOpen(next);
      return;
    }
    if (drawerSessionRef.current !== currentId) {
      drawerSessionRef.current = currentId;
      setDrawerOpen(true);
    }
  }, [routeReady, session, project, pendingApprovalCount, initialDrawerPref]);

  useEffect(() => {
    const ids = new Set(pendingApprovals.map((item) => item.id));
    const known = previousPendingIdsRef.current;
    let appeared = false;
    ids.forEach((id) => {
      if (!known.has(id)) appeared = true;
    });
    previousPendingIdsRef.current = ids;
    if (!drawerInitializedRef.current) return;
    if (appeared) setDrawerOpen(true);
  }, [pendingApprovals]);

  useEffect(() => {
    if (!drawerInitializedRef.current) return;
    if (!routeReady) return;
    writeDrawerPreference({
      open: drawerOpen,
      sessionId: session?.id ?? null,
    });
  }, [drawerOpen, session?.id, routeReady]);

  /* Esc closes the drawer, except while composing text or when a layered
     surface (policy popover, modal, menu, mobile sidebar) owns the key. */
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) {
        return;
      }
      if (!drawerOpenRef.current) return;
      if (document.querySelector("[data-session-policy-popover]")) return;
      if (document.querySelector(".modal-layer, .session-menu, .sidebar.is-open")) {
        return;
      }
      const activeElement =
        document.activeElement instanceof HTMLElement ? document.activeElement : null;
      if (activeElement && drawerRef.current?.contains(activeElement)) {
        const tag = activeElement.tagName;
        if (tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT") {
          if (
            tag === "TEXTAREA" &&
            (activeElement as HTMLTextAreaElement).value.trim().length > 0
          ) {
            /* Keep an in-progress draft; the user can still click the handle. */
            return;
          }
          activeElement.blur();
          return;
        }
      }
      setDrawerOpen(false);
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, []);

  const sessionOptions = useMemo(() => {
    const sorted = sortSessions(sessions);
    if (!session) return sorted;
    if (sorted.some((item) => item.id === session.id)) return sorted;
    return sortSessions([session, ...sorted]);
  }, [session, sessions]);

  /* Stable empty-state node so the memoized bubble graph skips re-renders
     caused by session metadata polling. Depends only on presence flags. */
  const hasSession = session !== null;
  const hasProject = project !== null;
  const newSessionBusy = actionBusy !== "";
  const graphEmptyHint = useMemo(
    () => (
      <EmptyBlock
        icon="graph"
        title={hasSession ? "还没有可展示的资产" : "这个项目还没有会话"}
        detail={
          hasSession
            ? "会话产生资产、服务、端点、发现或证据后，气泡会实时出现在这里。也可以直接在右侧给 Agent 下达指令。"
            : "点击「新建会话」开始第一次检测；检测到的资产、服务、发现和证据会在气泡图里自动展开。"
        }
      >
        {!hasSession && hasProject ? (
          <button
            type="button"
            className="btn btn--primary btn--lg"
            onClick={() => setNewSessionOpen(true)}
            disabled={newSessionBusy}
          >
            <Icon name="plus" size={20} />
            开始第一次检测
          </button>
        ) : null}
      </EmptyBlock>
    ),
    [hasSession, hasProject, newSessionBusy],
  );

  if (loading || redirecting) {
    return (
      <div className="page workspace-page">
        <LoadingBlock
          label={redirecting ? "正在打开最新会话…" : "正在加载项目工作区…"}
        />
      </div>
    );
  }

  if (error) {
    return (
      <div className="page workspace-page">
        <ErrorBlock message={error} onRetry={() => navigate(0)} />
        <div className="page-actions">
          <Link className="btn" to="/">
            <Icon name="home" size={18} />
            返回主页
          </Link>
        </div>
      </div>
    );
  }

  const titleText = session
    ? project
      ? `${project.name} / ${sessionTitle(session)}`
      : sessionTitle(session)
    : project
      ? project.name
      : "项目工作区";
  const targetText =
    session?.target ||
    project?.target_url ||
    (qaSession ? "未设置目标 · 仅问答" : "未设置目标 · P01 演示");
  /* The canvas always shows the project graph when a project is known;
     standalone (legacy) sessions use their own id. */
  const graphStorageKey = project?.id
    ? `project:${project.id}`
    : session?.project_id
      ? `project:${session.project_id}`
      : session?.id
        ? `session:${session.id}`
        : null;
  const showDrawer = Boolean(session || project);
  const handleStatusText = session
    ? qaSession
      ? "只读问答"
      : sessionStateLabel(session)
    : project
      ? "项目概览"
      : "";
  const handleTone = session ? (qaSession ? "qa" : session.status) : "idle";

  return (
    <div className="workspace-page">
      <header className="ws-header">
        <div className="ws-header__main">
          <div className="ws-header__title">
            <h1 title={titleText}>
              {project && session ? (
                <>
                  <span className="ws-header__project">{project.name}</span>
                  <span className="ws-header__slash" aria-hidden="true">
                    /
                  </span>
                  <span className="ws-header__session">{sessionTitle(session)}</span>
                </>
              ) : session ? (
                <span className="ws-header__session">{sessionTitle(session)}</span>
              ) : project ? (
                <span className="ws-header__session">{project.name}</span>
              ) : (
                "项目工作区"
              )}
            </h1>
            {session ? (
              qaSession ? (
                <span className="pill pill--ok">只读问答</span>
              ) : (
                <StatusPill status={session.status} />
              )
            ) : (
              <span className="pill">尚无会话</span>
            )}
            {session && permissionMeta && permissionMode ? (
              <button
                ref={policyTriggerRef}
                type="button"
                className={`pill pill--perm pill--perm-${permissionMode} ws-policy-trigger${
                  policyOpen ? " is-open" : ""
                }`}
                onClick={() => setPolicyOpen((open) => !open)}
                aria-haspopup="dialog"
                aria-expanded={policyOpen}
                aria-controls="session-policy-popover"
                aria-label={`权限范围：${permissionMeta.label}（${permissionMeta.badge}），点击修改`}
                title="修改当前会话的权限模式与检测范围（运行中实时生效）"
              >
                <Icon name="shield" size={14} />
                <span className="ws-policy-trigger__label">权限范围</span>
                <span className="ws-policy-trigger__value">{permissionMeta.badge}</span>
                <Icon name="chevron" size={14} className="ws-policy-trigger__chevron" />
              </button>
            ) : null}
            {session && !qaSession ? (
              <span
                className="pill ws-header__mode"
                title={session.mode === "live" ? "实时检测会话" : "模拟演示会话"}
              >
                {session.mode === "live" ? "实时" : "模拟"}
              </span>
            ) : null}
            {session?.parent_session_id ? (
              <span className="pill pill--accent">续跑</span>
            ) : null}
            {sessionSkills.map((skill) => (
              <span
                key={skill.id}
                className="pill pill--skill ws-header__skill"
                title={`已选技能：${skill.name} (${skill.id})`}
              >
                <Icon name="sparkles" size={13} />
                {skill.name}
              </span>
            ))}
          </div>
          <div className="ws-header__meta">
            <span className="meta-item ws-meta__target" title={targetText}>
              <Icon name="target" size={15} />
              <span className="ws-meta__target-text">{targetText}</span>
            </span>
            {session ? (
              qaSession ? (
                <span className="meta-item">只读问答 · 不调用工具</span>
              ) : (
                <span className="ws-metrics" aria-label="会话关键指标">
                  <span className="ws-metric">
                    <strong>{session.steps_used}</strong> 步
                  </span>
                  <span className="ws-metric">
                    <strong>{session.tool_calls}</strong> 次工具
                  </span>
                  <span className="ws-metric">
                    <strong>{formatTokens(session.total_tokens)}</strong> Token
                  </span>
                  <span className="ws-metric">
                    <strong>{session.event_count}</strong> 事件
                  </span>
                </span>
              )
            ) : project?.usage ? (
              <span className="ws-metrics" aria-label="项目累计用量">
                <span className="ws-metric">
                  <strong>{formatTokens(project.usage.total_tokens)}</strong> Token
                </span>
                <span className="ws-metric">
                  <strong>${Number(project.usage.total_cost ?? 0).toFixed(4)}</strong>
                </span>
                <span className="ws-metric">
                  <strong>{project.usage.session_count}</strong> 会话
                </span>
              </span>
            ) : null}
          </div>
        </div>
        <div className="ws-header__actions">
          {session && sessionOptions.length > 0 ? (
            <label className="ws-switch">
              <span className="sr-only">切换会话</span>
              <select
                value={session.id}
                onChange={(event) => {
                  const target = sessionOptions.find(
                    (item) => item.id === event.target.value,
                  );
                  if (target && target.id !== session.id) navigateToSession(target);
                }}
                aria-label="切换会话"
              >
                {sessionOptions.map((item) => (
                  <option key={item.id} value={item.id}>
                    {sessionTitle(item)} · {shortId(item.id, 6)} ·{" "}
                    {sessionStateLabel(item)}
                    {item.archived ? " · 已归档" : ""}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          {session ? (
            <SessionActionsMenu
              session={session}
              onUpdated={applySessionUpdate}
              onForked={handleSessionForked}
              onDeleted={handleSessionDeleted}
              triggerClassName="ws-header__menu"
            />
          ) : null}
          {project ? (
            <button
              type="button"
              className="btn btn--primary btn--sm ws-act ws-act--primary"
              onClick={() => setNewSessionOpen(true)}
              disabled={actionBusy !== ""}
            >
              <Icon name="plus" size={17} />
              新建会话
            </button>
          ) : null}
          {session && !qaSession ? (
            <>
              <button
                type="button"
                className={`btn btn--ghost btn--sm ws-act ws-console-trigger${
                  consoleOpen ? " is-active" : ""
                }`}
                onClick={() => {
                  setConsoleTarget(null);
                  setConsoleOpen(true);
                }}
                disabled={!consoleAvailable}
                aria-haspopup="dialog"
                aria-expanded={consoleOpen}
                title={
                  consoleAvailable
                    ? "打开控制终端：选择受控主机、Shell、文件管理与传输"
                    : session.mode !== "live"
                      ? "控制终端仅支持实时会话"
                      : "请先在「权限范围」中切换到完全权限"
                }
              >
                <Icon name="terminal" size={16} />
                控制终端
              </button>
              <button
                type="button"
                className="btn btn--warn btn--sm ws-act"
                onClick={() => void stopSession()}
                disabled={
                  isTerminal || session.status === "stopping" || actionBusy !== ""
                }
                aria-busy={actionBusy === "stop"}
              >
                <Icon name="stop" size={16} />
                {actionBusy === "stop" || session.status === "stopping"
                  ? "正在停止…"
                  : "停止"}
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--sm ws-act"
                onClick={() => void retrySession()}
                disabled={!isTerminal || actionBusy !== ""}
                aria-busy={actionBusy === "retry"}
              >
                <Icon name="retry" size={16} />
                {actionBusy === "retry" ? "正在重试…" : "重试"}
              </button>
              <Link
                className="btn btn--ghost btn--sm ws-act"
                to={`/sessions/${session.id}/report`}
              >
                <Icon name="report" size={16} />
                报告
              </Link>
            </>
          ) : null}
          {project ? (
            <button
              type="button"
              className="btn btn--ghost btn--sm ws-act"
              onClick={() => setSettingsOpen(true)}
            >
              <Icon name="settings" size={16} />
              项目设置
            </button>
          ) : null}
        </div>
      </header>

      {actionError ? (
        <div className="ws-alert">
          <Feedback kind="error">{actionError}</Feedback>
        </div>
      ) : null}

      <div className="ws-body">
        <div
          className={`ws-drawer-scrim${drawerOpen && showDrawer ? " is-open" : ""}`}
          aria-hidden="true"
          onClick={() => setDrawerOpen(false)}
        />

        <section className="ws-graph" aria-label="资产气泡图">
          <AssetBubbleGraph
            graph={graph}
            loading={graphLoading}
            error={graphError}
            onRetry={retryGraph}
            selectedId={selectedNodeId}
            onSelect={handleSelectNode}
            onCommand={session ? handleGraphCommand : undefined}
            commandDisabled={!session}
            onOpenConsole={session ? openConsoleForHost : undefined}
            emptyHint={graphEmptyHint}
            storageKey={graphStorageKey}
          />
        </section>

        {showDrawer ? (
          <div
            ref={drawerRef}
            id="ws-agent-drawer"
            className={`ws-drawer${drawerOpen ? " is-open" : ""}`}
            aria-hidden={!drawerOpen}
            inert={!drawerOpen}
          >
            {session ? (
              <ChatPanel
                ref={chatRef}
                session={session}
                events={events}
                sseState={sseState}
                approvals={approvals}
                onDecideApproval={decideApproval}
                onFollowUp={handleFollowUp}
                onRefresh={handleRefresh}
                onSessionUpdated={applySessionUpdate}
                drawerOpen={drawerOpen}
                onClose={() => setDrawerOpen(false)}
              />
            ) : (
              <aside
                className="chat-panel chat-panel--empty chat-overview"
                aria-label="项目概览"
              >
                <header className="chat-head">
                  <div className="chat-head__row">
                    <div className="chat-head__title">
                      <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
                        <Icon name="bot" size={20} />
                      </span>
                      <div className="chat-head__titles">
                        <h2>
                          <span>项目概览</span>
                        </h2>
                        <p>
                          {project ? project.name : "尚无会话"} · 尚无会话，先创建一次检测
                        </p>
                      </div>
                    </div>
                    <div className="chat-head__aside">
                      <button
                        type="button"
                        className="icon-btn chat-head__close"
                        onClick={() => setDrawerOpen(false)}
                        aria-label="收起对话面板"
                        title="收起对话面板"
                      >
                        <Icon name="close" size={18} />
                      </button>
                    </div>
                  </div>
                </header>
                <div className="chat-scroll">
                  {project ? (
                    <div className="project-brief">
                      <div className="project-brief__row">
                        <span>目标</span>
                        <code>{project.target_url || "未设置（使用 P01 演示）"}</code>
                      </div>
                      {project.description ? (
                        <p className="project-brief__text">{project.description}</p>
                      ) : null}
                      <div className="project-brief__row">
                        <span>检测范围</span>
                        <div className="chips chips--tight">
                          {project.scope.length ? (
                            project.scope.map((item) => (
                              <span className="chip" key={item}>
                                {item}
                              </span>
                            ))
                          ) : (
                            <span className="muted">未设置</span>
                          )}
                        </div>
                      </div>
                      <div className="project-brief__row">
                        <span>检测指令</span>
                        <p className="pre-text">
                          {project.instructions || "未填写检测指令，将使用默认侦察说明。"}
                        </p>
                      </div>
                      <div className="project-brief__row">
                        <span>工具审批</span>
                        <p>
                          {project.roe?.require_confirmation
                            ? `已开启 · ${(project.roe.confirm_tools ?? []).join("、") || "未指定工具"}`
                            : "未开启（自动执行）"}
                        </p>
                      </div>
                      {project.memory?.length ? (
                        <div className="project-brief__row">
                          <span>跨会话记忆</span>
                          <p>{project.memory.length} 条 · 新会话会自动带入</p>
                        </div>
                      ) : null}
                      {project.usage ? (
                        <div className="project-brief__row">
                          <span>累计用量与预算</span>
                          <p>
                            已用 {formatTokens(project.usage.total_tokens)} Token · $
                            {Number(project.usage.total_cost ?? 0).toFixed(4)} ·{" "}
                            {project.usage.session_count} 个会话
                            {typeof project.budget_tokens === "number" &&
                            project.budget_tokens > 0
                              ? ` · Token 上限 ${formatTokens(project.budget_tokens)}`
                              : " · Token 不限"}
                            {typeof project.budget_cost === "number" &&
                            project.budget_cost > 0
                              ? ` · 费用上限 $${project.budget_cost}`
                              : " · 费用不限"}
                          </p>
                        </div>
                      ) : null}
                      <button
                        type="button"
                        className="btn btn--primary btn--block btn--lg"
                        onClick={() => setNewSessionOpen(true)}
                        disabled={actionBusy !== ""}
                      >
                        <Icon name="plus" size={20} />
                        新建会话并开始检测
                      </button>
                    </div>
                  ) : null}
                </div>
              </aside>
            )}
          </div>
        ) : null}

        {showDrawer ? (
          <button
            type="button"
            className={`ws-drawer-handle${drawerOpen ? " is-open" : ""}`}
            aria-label="Agent 对话"
            aria-expanded={drawerOpen}
            aria-controls="ws-agent-drawer"
            title={`Agent 对话 · ${handleStatusText}${
              pendingApprovalCount > 0 ? ` · ${pendingApprovalCount} 个待审批` : ""
            } · 点击${drawerOpen ? "收起" : "展开"}`}
            onClick={() => setDrawerOpen((open) => !open)}
          >
            <span className="ws-handle__icon" aria-hidden="true">
              <Icon name="bot" size={17} />
              <i className={`ws-handle__dot ws-handle__dot--${handleTone}`} />
            </span>
            <span className="ws-handle__text" aria-hidden="true">
              Agent 对话
            </span>
            {pendingApprovalCount > 0 ? (
              <span
                className="ws-handle__badge"
                aria-hidden="true"
                title={`${pendingApprovalCount} 个待审批`}
              >
                <Icon name="shield" size={12} />
                {pendingApprovalCount > 99 ? "99+" : pendingApprovalCount}
              </span>
            ) : null}
            <span className="ws-handle__status" aria-hidden="true">
              {handleStatusText}
            </span>
            <Icon name="chevron" size={14} className="ws-handle__chevron" />
          </button>
        ) : null}
      </div>

      {project && settingsOpen ? (
        <ProjectSettingsModal
          open={settingsOpen}
          project={project}
          onClose={() => setSettingsOpen(false)}
          onProjectUpdated={handleProjectUpdated}
          onRefresh={refreshProject}
        />
      ) : null}

      <NewSessionModal
        open={newSessionOpen}
        project={project}
        onClose={() => setNewSessionOpen(false)}
        onCreated={handleSessionCreated}
      />

      {session ? (
        <ControlTerminal
          open={consoleOpen}
          session={session}
          project={project}
          initialHost={consoleTarget}
          onClose={() => setConsoleOpen(false)}
          onExecuted={handleConsoleExecuted}
        />
      ) : null}

      {session ? (
        <SessionPolicyPopover
          key={session.id}
          open={policyOpen}
          session={session}
          fallbackScope={project?.scope}
          anchorRef={policyTriggerRef}
          onClose={() => setPolicyOpen(false)}
          onUpdated={applySessionUpdate}
        />
      ) : null}
    </div>
  );
}
