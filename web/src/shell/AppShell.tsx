import { useCallback, useEffect, useState } from "react";
import {
  Link,
  NavLink,
  Outlet,
  matchPath,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { api } from "../api";
import { useApp } from "../state";
import {
  Feedback,
  Icon,
  errorMessage,
  formatTime,
  sessionStatusLabel,
  shortId,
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
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState("");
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

  const createSession = useCallback(async () => {
    if (!project || creating) return;
    setCreating(true);
    setCreateError("");
    try {
      const created = await api.createSession({
        task_id: "P01",
        mode: project.target_url && project.target_url.trim() ? "live" : "mock",
        project_id: project.id,
      });
      setWorkspace({
        ...workspace,
        projectId: project.id,
        project,
        sessions: [
          created,
          ...workspace.sessions.filter((item) => item.id !== created.id),
        ],
        activeSessionId: created.id,
      });
      rememberContext(project.id, created.id);
      navigate(`/projects/${project.id}/sessions/${created.id}`);
    } catch (error) {
      setCreateError(errorMessage(error, "新建会话失败"));
    } finally {
      setCreating(false);
    }
  }, [creating, navigate, project, rememberContext, setWorkspace, workspace]);

  const apiLabel =
    apiOnline === null ? "连接中…" : apiOnline ? "服务在线" : "服务离线";

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        跳到主内容
      </a>

      <header className="mobile-bar">
        <button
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
        id="app-sidebar"
        className={`sidebar${mobileOpen ? " is-open" : ""}`}
        aria-label="全局导航"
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
              <small>Agent Console · 0.5.0</small>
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
                onClick={() => void createSession()}
                disabled={creating}
              >
                <Icon name={creating ? "refresh" : "plus"} size={18} />
                {creating ? "正在新建…" : "新建会话"}
              </button>
              {createError ? (
                <p className="sidebar__error" role="alert">
                  {createError}
                </p>
              ) : null}
              <div className="sidebar__sessions" aria-label="当前项目会话列表">
                {sessions.length === 0 ? (
                  <p className="sidebar__empty">还没有会话，点击上方按钮开始第一次检测。</p>
                ) : (
                  <ul className="session-list">
                    {sessions.map((session) => {
                      const active =
                        session.id === activeSessionId ||
                        (location.pathname.includes("/sessions/") &&
                          location.pathname.includes(session.id));
                      return (
                        <li key={session.id}>
                          <Link
                            to={`/projects/${project.id}/sessions/${session.id}`}
                            className={`session-link${active ? " is-active" : ""}`}
                            aria-current={active ? "page" : undefined}
                            title={`${session.task_title || session.task_id} · 会话 ${session.id}`}
                          >
                            <span
                              className={`status-dot status-dot--${session.status}`}
                              aria-hidden="true"
                            />
                            <span className="session-link__body">
                              <span className="session-link__title">
                                {session.task_title || session.task_id}
                              </span>
                              <span className="session-link__meta">
                                {sessionStatusLabel(session.status)} ·{" "}
                                {session.mode === "live" ? "实时" : "模拟"} ·{" "}
                                {shortId(session.id, 6)} · {formatTime(session.created_at)}
                              </span>
                            </span>
                          </Link>
                        </li>
                      );
                    })}
                  </ul>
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
            <span>工具管理</span>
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
              连接后端服务失败：当前展示的数据可能不是最新。请确认后端已在 127.0.0.1:8000 启动后刷新页面。
            </Feedback>
          </div>
        ) : null}
        <Outlet />
      </main>
    </div>
  );
}
