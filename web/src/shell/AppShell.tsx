import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Link,
  NavLink,
  Outlet,
  matchPath,
  useLocation,
  useNavigate,
} from "react-router-dom";
import type { SessionRecord } from "../api";
import { isQaSession, sessionStateLabel } from "../labels";
import { useApp } from "../state";
import { NewSessionModal } from "../components/NewSessionModal";
import { SessionActionsMenu } from "../components/SessionActionsMenu";
import {
  Feedback,
  Icon,
  formatTime,
  sessionTitle,
  shortId,
  sortSessions,
} from "../components/ui";

function navClass({ isActive }: { isActive: boolean }): string {
  return `nav-item${isActive ? " is-active" : ""}`;
}

export function AppShell() {
  const {
    settings,
    apiOnline,
    workspace,
    setWorkspace,
    rememberContext,
    lastProjectId,
    lastSessionId,
  } = useApp();
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [isMobile, setIsMobile] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia("(max-width: 1080px)").matches,
  );
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const sidebarRef = useRef<HTMLElement>(null);
  const wasMobileOpenRef = useRef(false);
  const [newSessionOpen, setNewSessionOpen] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);

  const routeSessionId =
    matchPath("/projects/:id/sessions/:sessionId", location.pathname)?.params
      .sessionId ??
    matchPath("/sessions/:id/report", location.pathname)?.params.id ??
    matchPath("/sessions/:id", location.pathname)?.params.id ??
    null;

  const project = workspace.project;
  const activeProjectId = project?.id ?? lastProjectId ?? null;
  const activeSessionId =
    routeSessionId ?? workspace.activeSessionId ?? lastSessionId ?? null;
  const projectLink = activeProjectId ? `/projects/${activeProjectId}` : "/";
  const reportLink = activeSessionId
    ? `/sessions/${activeSessionId}/report`
    : "/history?tab=sessions";
  const sessions = project ? workspace.sessions : [];
  const onProjectRoute = location.pathname.startsWith("/projects/");
  const onHistoryRoute = location.pathname.startsWith("/history");

  const workspaceRef = useRef(workspace);
  workspaceRef.current = workspace;

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname, location.search]);

  useEffect(() => {
    if (onHistoryRoute) setHistoryOpen(true);
  }, [onHistoryRoute]);

  useEffect(() => {
    if (!mobileOpen) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileOpen(false);
    };
    document.addEventListener("keydown", handleKey);
    return () => document.removeEventListener("keydown", handleKey);
  }, [mobileOpen]);

  useEffect(() => {
    const query = window.matchMedia("(max-width: 1080px)");
    const handleChange = () => setIsMobile(query.matches);
    handleChange();
    query.addEventListener("change", handleChange);
    return () => query.removeEventListener("change", handleChange);
  }, []);

  /* Mobile drawer focus management: focus first item on open, return on close. */
  useEffect(() => {
    if (!isMobile) {
      wasMobileOpenRef.current = mobileOpen;
      return;
    }
    if (mobileOpen) {
      wasMobileOpenRef.current = true;
      const first = sidebarRef.current?.querySelector<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      );
      first?.focus();
    } else if (wasMobileOpenRef.current) {
      wasMobileOpenRef.current = false;
      if (sidebarRef.current?.contains(document.activeElement)) {
        menuButtonRef.current?.focus();
      }
    }
  }, [mobileOpen, isMobile]);

  const openSession = useCallback(
    (target: SessionRecord) => {
      const current = workspaceRef.current;
      const pid = target.project_id ?? current.projectId ?? current.project?.id ?? null;
      setWorkspace({
        ...current,
        projectId: pid ?? current.projectId,
        sessions: [target, ...current.sessions.filter((item) => item.id !== target.id)],
        activeSessionId: target.id,
      });
      if (pid) {
        rememberContext(pid, target.id);
        navigate(`/projects/${pid}/sessions/${target.id}`);
      } else {
        navigate(`/sessions/${target.id}`);
      }
    },
    [navigate, rememberContext, setWorkspace],
  );

  const handleSessionCreated = useCallback(
    (created: SessionRecord) => {
      setNewSessionOpen(false);
      openSession(created);
    },
    [openSession],
  );

  const handleSessionForked = useCallback(
    (created: SessionRecord) => {
      openSession(created);
    },
    [openSession],
  );

  /* 0.6.2: drop a deleted session from the sidebar and leave its route. */
  const handleSessionDeleted = useCallback(
    (sessionId: string) => {
      const current = workspaceRef.current;
      const nextSessions = current.sessions.filter((item) => item.id !== sessionId);
      const projectId =
        current.projectId ?? current.project?.id ?? lastProjectId ?? null;
      const encoded = encodeURIComponent(sessionId);
      const onDeletedRoute =
        location.pathname.includes(`/sessions/${sessionId}`) ||
        location.pathname.includes(`/sessions/${encoded}`);
      setWorkspace({
        ...current,
        sessions: nextSessions,
        activeSessionId:
          current.activeSessionId === sessionId
            ? null
            : current.activeSessionId,
      });
      if (current.activeSessionId === sessionId) {
        rememberContext(projectId, null);
      }
      if (onDeletedRoute) {
        if (projectId) {
          rememberContext(projectId, null);
          navigate(`/projects/${projectId}`, { replace: true });
        } else {
          rememberContext(null, null);
          navigate("/", { replace: true });
        }
      }
    },
    [
      lastProjectId,
      location.pathname,
      navigate,
      rememberContext,
      setWorkspace,
    ],
  );

  const handleSessionUpdated = useCallback(
    (next: SessionRecord) => {
      const current = workspaceRef.current;
      setWorkspace({
        ...current,
        sessions: current.sessions.map((item) =>
          item.id === next.id ? { ...item, ...next } : item,
        ),
      });
    },
    [setWorkspace],
  );

  const sortedSessions = useMemo(() => sortSessions(sessions), [sessions]);
  const activeSessions = useMemo(
    () => sortedSessions.filter((session) => !session.archived),
    [sortedSessions],
  );
  const archivedSessions = useMemo(
    () => sortedSessions.filter((session) => session.archived),
    [sortedSessions],
  );

  const renderSessionItem = (session: SessionRecord) => {
    const active =
      session.id === activeSessionId ||
      (location.pathname.includes("/sessions/") &&
        location.pathname.includes(session.id));
    const title = sessionTitle(session);
    return (
      <li
        key={session.id}
        className={`session-row${session.archived ? " is-archived" : ""}`}
      >
        <Link
          to={`/projects/${project?.id ?? session.project_id}/sessions/${session.id}`}
          className={`session-link${active ? " is-active" : ""}`}
          aria-current={active ? "page" : undefined}
          title={`${title} · 会话 ${session.id}`}
        >
          <span
            className={`status-dot status-dot--${session.status}`}
            aria-hidden="true"
          />
          <span className="session-link__body">
            <span className="session-link__title">
              {session.pinned ? (
                <Icon name="pin" size={13} className="session-link__pin" />
              ) : null}
              {title}
            </span>
            <span className="session-link__meta">
              {sessionStateLabel(session)} ·{" "}
              {isQaSession(session)
                ? "只读"
                : session.mode === "live"
                  ? "实时"
                  : "模拟"}{" "}
              ·{" "}
              {shortId(session.id, 6)} · {formatTime(session.created_at)}
              {session.archived ? " · 已归档" : ""}
            </span>
          </span>
        </Link>
        <SessionActionsMenu
          session={session}
          onUpdated={handleSessionUpdated}
          onForked={handleSessionForked}
          onDeleted={handleSessionDeleted}
          triggerClassName="session-row__menu"
        />
      </li>
    );
  };

  const apiLabel =
    apiOnline === null ? "连接中…" : apiOnline ? "服务在线" : "服务离线";

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        跳到主内容
      </a>

      <header className="mobile-bar">
        <button
          ref={menuButtonRef}
          type="button"
          className="icon-btn mobile-bar__menu"
          aria-label={mobileOpen ? "收起导航菜单" : "打开导航菜单"}
          aria-controls="app-sidebar"
          aria-expanded={mobileOpen}
          onClick={() => setMobileOpen((open) => !open)}
        >
          <Icon name={mobileOpen ? "close" : "menu"} size={24} />
        </button>
        <Link className="mobile-bar__brand" to="/">
          <span className="brand-mark" aria-hidden="true">
            MC
          </span>
          <span>MINI COCHISE</span>
        </Link>
        <span
          className={`conn-dot${
            apiOnline === false ? " conn-dot--off" : apiOnline ? " conn-dot--on" : ""
          }`}
          role="status"
          aria-label={apiLabel}
          title={apiLabel}
        />
      </header>

      {mobileOpen ? (
        <div
          className="sidebar-backdrop"
          role="presentation"
          onClick={() => setMobileOpen(false)}
        />
      ) : null}

      <aside
        ref={sidebarRef}
        id="app-sidebar"
        className={`sidebar${mobileOpen ? " is-open" : ""}`}
        aria-label="全局导航"
        aria-hidden={isMobile && !mobileOpen ? true : undefined}
        inert={isMobile && !mobileOpen}
      >
        <div className="sidebar__brand">
          <Link className="brand" to="/" aria-label="Mini Cochise 主页">
            <span className="brand-mark" aria-hidden="true">
              <span className="brand-mark__bubble brand-mark__bubble--a" />
              <span className="brand-mark__bubble brand-mark__bubble--b" />
              <span className="brand-mark__bubble brand-mark__bubble--c" />
            </span>
            <span className="brand__text">
              <strong>MINI COCHISE</strong>
              <small>Agent Console · 0.6.2</small>
            </span>
          </Link>
        </div>

        <nav className="sidebar__nav" aria-label="主导航">
          <p className="nav-section__label">工作区</p>
          <NavLink to="/" end className={navClass}>
            <Icon name="home" />
            <span>主页</span>
          </NavLink>
          <NavLink
            to={projectLink}
            end={false}
            className={({ isActive }) =>
              `nav-item${
                isActive || (onProjectRoute && projectLink !== "/") ? " is-active" : ""
              }`
            }
          >
            <Icon name="folder" />
            <span>项目</span>
            {project ? (
              <span className="nav-item__hint" title={project.name}>
                {project.name}
              </span>
            ) : null}
          </NavLink>
          <NavLink
            to={reportLink}
            end={false}
            className={({ isActive }) =>
              `nav-item${
                isActive || location.pathname.endsWith("/report") ? " is-active" : ""
              }`
            }
          >
            <Icon name="report" />
            <span>报告</span>
          </NavLink>

          <p className="nav-section__label">
            当前项目
            {project ? <span className="nav-section__meta">{project.name}</span> : null}
          </p>
          {project ? (
            <div className="sidebar__project">
              <button
                type="button"
                className="btn btn--primary btn--sm sidebar__new"
                onClick={() => setNewSessionOpen(true)}
              >
                <Icon name="plus" size={18} />
                新建会话
              </button>
              <div className="sidebar__sessions" aria-label="当前项目会话列表">
                {sessions.length === 0 ? (
                  <p className="sidebar__empty">还没有会话，点击上方按钮开始第一次检测。</p>
                ) : (
                  <>
                    {activeSessions.length > 0 ? (
                      <ul className="session-list">
                        {activeSessions.map(renderSessionItem)}
                      </ul>
                    ) : (
                      <p className="sidebar__empty">
                        全部会话已归档，点击下方「显示归档」查看。
                      </p>
                    )}
                    {archivedSessions.length > 0 ? (
                      <>
                        <button
                          type="button"
                          className="session-archive-toggle"
                          aria-expanded={showArchived}
                          onClick={() => setShowArchived((open) => !open)}
                        >
                          <Icon
                            name="archive"
                            size={15}
                            className={showArchived ? "is-open" : undefined}
                          />
                          {showArchived ? "隐藏归档" : "显示归档"} (
                          {archivedSessions.length})
                        </button>
                        {showArchived ? (
                          <ul className="session-list session-list--archived">
                            {archivedSessions.map(renderSessionItem)}
                          </ul>
                        ) : null}
                      </>
                    ) : null}
                  </>
                )}
              </div>
            </div>
          ) : (
            <p className="sidebar__empty sidebar__empty--block">
              在主页选择或新建一个项目后，这里会列出项目会话。
            </p>
          )}

          <p className="nav-section__label">数据</p>
          <NavLink to="/assets" className={navClass}>
            <Icon name="graph" />
            <span>资产台账</span>
          </NavLink>
          <div className="nav-group">
            <button
              type="button"
              className={`nav-item nav-group__toggle${onHistoryRoute ? " is-active" : ""}`}
              aria-expanded={historyOpen}
              aria-controls="nav-history-children"
              onClick={() => {
                if (!historyOpen) {
                  setHistoryOpen(true);
                  navigate("/history");
                } else {
                  setHistoryOpen(false);
                }
              }}
            >
              <Icon name="history" />
              <span>历史记录</span>
              <Icon
                name="chevron"
                size={16}
                className={`nav-group__chevron${historyOpen ? " is-open" : ""}`}
              />
            </button>
            <div
              id="nav-history-children"
              className={`nav-group__children${historyOpen ? " is-open" : ""}`}
            >
              <NavLink to="/history" end className="nav-item nav-item--child">
                <span>会话历史</span>
              </NavLink>
              <NavLink
                to="/history?tab=records"
                className="nav-item nav-item--child"
              >
                <span>运行档案</span>
              </NavLink>
              <NavLink
                to="/history?tab=failures"
                className="nav-item nav-item--child"
              >
                <span>失败记录</span>
              </NavLink>
              <NavLink
                to="/history?tab=knowledge"
                className="nav-item nav-item--child"
              >
                <span>知识仓库</span>
              </NavLink>
            </div>
          </div>

          <p className="nav-section__label">系统</p>
          <NavLink to="/tools" className={navClass}>
            <Icon name="tools" />
            <span>工具与扩展</span>
          </NavLink>
          <NavLink to="/settings" className={navClass}>
            <Icon name="settings" />
            <span>设置</span>
          </NavLink>
        </nav>

        <div className="sidebar__footer">
          <div
            className={`api-status${
              apiOnline === false ? " api-status--off" : apiOnline ? " api-status--on" : ""
            }`}
            role="status"
          >
            <span className="api-status__dot" aria-hidden="true" />
            <span>{apiLabel}</span>
          </div>
          <span className="sidebar__theme">
            主题 {settings?.theme === "amber" ? "琥珀" : settings?.theme === "mint" ? "薄荷" : "黑曜"}
          </span>
        </div>
      </aside>

      <main id="main-content" className="app-main" tabIndex={-1}>
        {apiOnline === false ? (
          <div className="app-offline" role="alert">
            <Feedback kind="error">
              连接后端服务失败：当前展示的数据可能不是最新。请确认后端已在 127.0.0.1:9167 启动后刷新页面。
            </Feedback>
          </div>
        ) : null}
        <Outlet />
      </main>

      <NewSessionModal
        open={newSessionOpen}
        project={project}
        onClose={() => setNewSessionOpen(false)}
        onCreated={handleSessionCreated}
      />
    </div>
  );
}
