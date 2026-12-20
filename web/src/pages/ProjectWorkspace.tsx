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
import { NewSessionModal } from "../components/NewSessionModal";
import { ProjectSettingsModal } from "../components/ProjectSettingsModal";
import { SessionActionsMenu } from "../components/SessionActionsMenu";
import {
  EmptyBlock,
  ErrorBlock,
  Feedback,
  Icon,
  LoadingBlock,
  StatusPill,
  TERMINAL_STATUSES,
  errorMessage,
  formatDateTime,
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

function mergeEvents(previous: ApiEvent[], incoming: ApiEvent[]): ApiEvent[] {
  const seen = new Set(previous.map(eventKey));
  const merged = [...previous];
  let changed = false;
  for (const event of incoming) {
    const key = eventKey(event);
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(event);
      changed = true;
    }
  }
  return changed ? merged : previous;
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

  const chatRef = useRef<ChatPanelHandle>(null);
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

  sessionRef.current = session;
  sessionsRef.current = sessions;
  liveRef.current = {
    sessionId: session?.id ?? null,
    projectId: project?.id ?? null,
    project,
  };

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
        setGraph(
          result ?? { nodes: [], edges: [], stats: {} },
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
    try {
      const nextSession = await api.getSession(targetSessionId);
      if (liveRef.current.sessionId !== targetSessionId) return;
      setSession(nextSession);
      if (nextSession.events && nextSession.events.length) {
        setEvents((previous) =>
          mergeEvents(previous, nextSession.events ?? []),
        );
      }
      api
        .getApprovals(targetSessionId)
        .then((response) => {
          if (liveRef.current.sessionId === targetSessionId) {
            setApprovals(response.approvals ?? []);
          }
        })
        .catch(() => undefined);
      const pid = nextSession.project_id ?? liveRef.current.projectId;
      const graphPromise = pid
        ? api.getProjectGraph(pid)
        : api.getSessionGraph(targetSessionId);
      graphPromise
        .then((nextGraph) => {
          if (liveRef.current.sessionId === targetSessionId) {
            setGraph(nextGraph);
            setGraphError("");
            setGraphLoading(false);
          }
        })
        .catch(() => undefined);

      if (pid) {
        const [listResponse, nextProject] = await Promise.all([
          api.listProjectSessions(pid).catch(() => null),
          api.getProject(pid).catch(() => null),
        ]);
        if (liveRef.current.sessionId !== targetSessionId) return;
        if (nextProject) setProject(nextProject);
        if (listResponse) {
          const list = listResponse.sessions ?? [];
          setSessions(list);
          setWorkspace({
            projectId: pid,
            project: nextProject ?? liveRef.current.project,
            sessions: list,
            activeSessionId: targetSessionId,
          });
        }
      }
    } catch {
      /* Transient refresh errors keep the current snapshot on screen. */
    }
  }, [setWorkspace]);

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
    setEvents([]);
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
        setEvents(loadedSession?.events ?? []);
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

        if (loadedSession) {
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
    setWorkspace,
  ]);

  /* ---------------- SSE live updates ---------------- */
  const sessionKey = session?.id ?? null;
  const sessionStatus = session?.status ?? null;

  useEffect(() => {
    if (!sessionKey || !sessionStatus) return;
    if (TERMINAL_STATUSES.has(sessionStatus)) {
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
      setEvents((previous) => mergeEvents(previous, [event]));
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
  }, [sessionKey, sessionStatus, reloadData, scheduleReload]);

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
      if (!session) return;
      const updated = await api.decideApproval(session.id, approvalId, {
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
    [scheduleReload, session],
  );

  const handleSelectNode = useCallback((node: GraphNode | null) => {
    setSelectedNodeId(node ? node.id : null);
  }, []);

  const handleGraphCommand = useCallback((prompt: string) => {
    chatRef.current?.send(prompt);
  }, []);

  const retryGraph = useCallback(() => {
    void loadGraphFor(liveRef.current.sessionId, liveRef.current.projectId);
  }, [loadGraphFor]);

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

  const sessionOptions = useMemo(() => {
    const sorted = sortSessions(sessions);
    if (!session) return sorted;
    if (sorted.some((item) => item.id === session.id)) return sorted;
    return sortSessions([session, ...sorted]);
  }, [session, sessions]);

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

  return (
    <div className="workspace-page">
      <header className="ws-header">
        <div className="ws-header__main">
          <nav className="breadcrumbs" aria-label="面包屑">
            <Link to="/">
              <Icon name="home" size={16} />
              主页
            </Link>
            <span aria-hidden="true">/</span>
            {project ? (
              <Link to={`/projects/${project.id}`}>{project.name}</Link>
            ) : (
              <span>独立会话</span>
            )}
            {session ? (
              <>
                <span aria-hidden="true">/</span>
                <span className="breadcrumbs__current">
                  会话 {shortId(session.id, 10)}
                </span>
              </>
            ) : null}
          </nav>
          <div className="ws-header__title">
            <h1>
              {project
                ? project.name
                : session
                  ? `${session.task_id} · ${session.task_title}`
                  : "项目工作区"}
            </h1>
            {session ? (
              qaSession ? (
                <span className="pill pill--ok">问答会话</span>
              ) : (
                <StatusPill status={session.status} />
              )
            ) : (
              <span className="pill">尚无会话</span>
            )}
            {session && !qaSession ? (
              <span className="pill">
                {session.mode === "live" ? "实时检测" : "模拟演示"}
              </span>
            ) : null}
            {session && permissionMeta && permissionMode ? (
              <span
                className={`pill pill--perm pill--perm-${permissionMode}`}
                title={`${permissionMeta.hint} 权限模式在创建后不可原地切换。`}
              >
                {permissionMeta.badge}
              </span>
            ) : null}
            {session?.parent_session_id ? (
              <span className="pill pill--accent">续跑会话</span>
            ) : null}
            {sessionSkills.map((skill) => (
              <span
                key={skill.id}
                className="pill pill--skill"
                title={`已选技能：${skill.name} (${skill.id})`}
              >
                <Icon name="sparkles" size={14} />
                {skill.name}
              </span>
            ))}
            {session?.title?.trim() ? (
              <span
                className="pill ws-header__session-title"
                title={`自定义会话标题：${sessionTitle(session)}`}
              >
                {sessionTitle(session)}
              </span>
            ) : null}
          </div>
          <div className="ws-header__meta">
            <span className="meta-item">
              <Icon name="target" size={16} />
              {session?.target ||
                project?.target_url ||
                (qaSession ? "未设置目标 · 仅问答" : "未设置目标 · P01 演示")}
            </span>
            {session ? (
              <span className="meta-item">
                <Icon name="activity" size={16} />
                {qaSession ? (
                  "只读问答 · 不调用工具"
                ) : (
                  <>
                    {session.steps_used} 步 · {session.tool_calls} 次工具 ·{" "}
                    {session.total_tokens} Token · {session.event_count} 事件
                  </>
                )}
              </span>
            ) : project ? (
              <span className="meta-item">
                创建于 {formatDateTime(project.created_at)} · 更新于{" "}
                {formatDateTime(project.updated_at)}
              </span>
            ) : null}
            {session?.summary ? (
              <span className="meta-item ws-header__summary" title={session.summary}>
                {session.summary}
              </span>
            ) : null}
            {!session && project?.usage ? (
              <span className="meta-item">
                <Icon name="activity" size={16} />
                累计 {formatTokens(project.usage.total_tokens)} Token · $
                {Number(project.usage.total_cost ?? 0).toFixed(4)} ·{" "}
                {project.usage.session_count} 会话
              </span>
            ) : null}
          </div>
        </div>
        <div className="ws-header__actions">
          <div className="ws-back">
            {project ? (
              <Link className="btn btn--ghost btn--sm" to={`/projects/${project.id}`}>
                <Icon name="arrowLeft" size={16} />
                项目
              </Link>
            ) : null}
            <Link className="btn btn--ghost btn--sm" to="/">
              <Icon name="home" size={16} />
              主页
            </Link>
          </div>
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
              className="btn btn--primary"
              onClick={() => setNewSessionOpen(true)}
              disabled={actionBusy !== ""}
            >
              <Icon name="plus" size={18} />
              新建会话
            </button>
          ) : null}
          {session && !qaSession ? (
            <>
              <button
                type="button"
                className="btn btn--warn"
                onClick={() => void stopSession()}
                disabled={
                  isTerminal ||
                  session.status === "stopping" ||
                  actionBusy !== ""
                }
                aria-busy={actionBusy === "stop"}
              >
                <Icon name="stop" size={18} />
                {actionBusy === "stop" || session.status === "stopping"
                  ? "正在停止…"
                  : "停止"}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => void retrySession()}
                disabled={!isTerminal || actionBusy !== ""}
                aria-busy={actionBusy === "retry"}
              >
                <Icon name="retry" size={18} />
                {actionBusy === "retry" ? "正在重试…" : "重试"}
              </button>
              <Link className="btn" to={`/sessions/${session.id}/report`}>
                <Icon name="report" size={18} />
                报告
              </Link>
            </>
          ) : null}
          {project ? (
            <button
              type="button"
              className="btn"
              onClick={() => setSettingsOpen(true)}
            >
              <Icon name="settings" size={18} />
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
            emptyHint={
              <EmptyBlock
                icon="graph"
                title={
                  session
                    ? "还没有可展示的资产"
                    : "这个项目还没有会话"
                }
                detail={
                  session
                    ? "会话产生资产、服务、端点、发现或证据后，气泡会实时出现在这里。也可以直接在右侧给 Agent 下达指令。"
                    : "点击「新建会话」开始第一次检测；检测到的资产、服务、发现和证据会在气泡图里自动展开。"
                }
              >
                {!session && project ? (
                  <button
                    type="button"
                    className="btn btn--primary btn--lg"
                    onClick={() => setNewSessionOpen(true)}
                    disabled={actionBusy !== ""}
                  >
                    <Icon name="plus" size={20} />
                    开始第一次检测
                  </button>
                ) : null}
              </EmptyBlock>
            }
          />
        </section>

        {session ? (
          <ChatPanel
            ref={chatRef}
            session={session}
            events={events}
            sseState={sseState}
            approvals={approvals}
            onDecideApproval={decideApproval}
            onFollowUp={handleFollowUp}
            onRefresh={() => void reloadData()}
            onSessionUpdated={applySessionUpdate}
          />
        ) : (
          <aside className="chat-panel chat-panel--empty" aria-label="项目概览">
            <header className="chat-head">
              <div className="chat-head__title">
                <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
                  <Icon name="bot" size={22} />
                </span>
                <div>
                  <h2>Agent 对话</h2>
                  <p>尚无会话 · 先创建一次检测</p>
                </div>
              </div>
            </header>
            <div className="chat-scroll">
              {project ? (
                <div className="project-brief">
                  <h3>项目概览</h3>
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
    </div>
  );
}
