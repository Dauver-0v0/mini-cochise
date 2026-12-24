import { Suspense, useEffect, useRef, useState } from "react";
import {
  Link,
  NavLink,
  Outlet,
  matchPath,
  useLocation,
} from "react-router-dom";
import { useApp } from "../state";
import { Feedback, Icon, LoadingBlock } from "../components/ui";

function navClass({ isActive }: { isActive: boolean }): string {
  return `nav-item${isActive ? " is-active" : ""}`;
}

/*
 * The shell only owns global navigation. Session switching, creation and
 * per-session actions live in the project workspace header (and HistoryPage
 * for cross-project browsing), so the sidebar stays a stable, sparse index.
 */
export function AppShell() {
  const {
    settings,
    apiOnline,
    workspace,
    lastProjectId,
    lastSessionId,
  } = useApp();
  const location = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [isMobile, setIsMobile] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia("(max-width: 1080px)").matches,
  );
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const sidebarRef = useRef<HTMLElement>(null);
  const wasMobileOpenRef = useRef(false);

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
  const onProjectRoute = location.pathname.startsWith("/projects/");
  const onSessionRoute = /^\/sessions\/[^/]+\/?$/.test(location.pathname);
  const onWorkspaceRoute = onProjectRoute || onSessionRoute;
  const onReportRoute = location.pathname.endsWith("/report");

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname, location.search]);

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

  const apiLabel =
    apiOnline === null ? "连接中…" : apiOnline ? "服务在线" : "服务离线";
  const themeLabel =
    settings?.theme === "amber"
      ? "琥珀"
      : settings?.theme === "mint"
        ? "薄荷"
        : settings?.theme === "mono-light"
          ? "黑白"
          : settings?.theme === "mono-dark"
            ? "白黑"
            : "黑曜";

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
              <small>Agent Console</small>
            </span>
          </Link>
        </div>

        <nav className="sidebar__nav" aria-label="主导航">
          <p className="nav-section__label">工作区</p>
          <NavLink to="/" end className={navClass}>
            <Icon name="home" />
            <span>主页</span>
          </NavLink>
          <Link
            to={projectLink}
            className={`nav-item${onWorkspaceRoute ? " is-active" : ""}`}
            aria-current={onWorkspaceRoute ? "page" : undefined}
          >
            <Icon name="folder" />
            <span>项目</span>
            {project ? (
              <span className="nav-item__hint" title={project.name}>
                {project.name}
              </span>
            ) : null}
          </Link>
          <Link
            to={reportLink}
            className={`nav-item${onReportRoute ? " is-active" : ""}`}
            aria-current={onReportRoute ? "page" : undefined}
          >
            <Icon name="report" />
            <span>报告</span>
          </Link>

          <p className="nav-section__label">数据</p>
          <NavLink to="/assets" className={navClass}>
            <Icon name="graph" />
            <span>资产台账</span>
          </NavLink>
          <NavLink to="/history" className={navClass}>
            <Icon name="history" />
            <span>历史记录</span>
          </NavLink>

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
          <Link
            className="sidebar__theme"
            to="/settings"
            title="前往设置更换主题"
          >
            主题 {themeLabel}
          </Link>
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
        <Suspense
          fallback={
            <div className="page">
              <LoadingBlock label="正在加载页面…" />
            </div>
          }
        >
          <Outlet />
        </Suspense>
      </main>
    </div>
  );
}
