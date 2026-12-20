import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  BrowserRouter,
  Link,
  Navigate,
  Route,
  Routes,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { Glyph } from "./Glyph";
import { ConsoleArtwork } from "./ConsoleArtwork";
import { DataDrawer as Drawer } from "./DataDrawer";
import {
  api,
  type ApiEvent,
  type SessionMode,
  type SessionRecord,
} from "./api";
import type { Tone } from "./mock";
import {
  buildNodes,
  eventLabels,
  eventTone,
  eventText,
  type NodeStatus,
  type TaskNode,
} from "./workspace";

function Ambient() {
  return (
    <div className="ambient" aria-hidden="true">
      <div className="ambient__grid" />
      <div className="vignette" />
    </div>
  );
}

function TopBar({ apiOnline }: { apiOnline: boolean | null }) {
  const label = apiOnline === null ? "正在连接" : apiOnline ? "服务在线" : "服务离线";
  return (
    <header className="topbar topbar--muted">
      <Link className="brand session-brand" to="/" aria-label="Mini Cochise · 返回工作台">
        <span className="brand__mark" aria-hidden="true">
          <span />
          <span />
          <span />
        </span>
        <span className="brand__name">MINI COCHISE</span>
      </Link>
      <div className="topbar__right">
        <div className="link-state" role="status">
          <span
            className={`link-state__dot${apiOnline === false ? " link-state__dot--off" : ""}`}
            aria-hidden="true"
          />
          <span>{label}</span>
        </div>
      </div>
    </header>
  );
}

const hubViews = [
  { id: "asset-grid", label: "资产台账" },
  { id: "field-records", label: "历史记录" },
  { id: "failure-vault", label: "失败记录" },
  { id: "intel-repository", label: "知识仓库" },
] as const;

function Hub() {
  const [drawer, setDrawer] = useState<"auto-tools" | "settings" | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [mode, setMode] = useState<SessionMode>("mock");
  const [targetUrl, setTargetUrl] = useState("");
  const [instructions, setInstructions] = useState("");
  const [apiOnline, setApiOnline] = useState<boolean | null>(null);
  const [launching, setLaunching] = useState(false);
  const [launchError, setLaunchError] = useState("");
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const requestedView = searchParams.get("view");
  const view = hubViews.find((item) => item.id === requestedView);
  const headingRef = useRef<HTMLDivElement>(null);
  const previousView = useRef(view?.id);

  useEffect(() => {
    if (previousView.current !== view?.id) {
      previousView.current = view?.id;
      headingRef.current?.querySelector("h1")?.focus();
    }
  }, [view?.id]);

  useEffect(() => {
    let disposed = false;
    api
      .getSettings()
      .then((settings) => {
        if (disposed) return;
        setApiOnline(true);
        setMode(settings.default_mode);
        document.documentElement.dataset.theme = settings.theme;
      })
      .catch(() => {
        if (!disposed) setApiOnline(false);
      });
    return () => {
      disposed = true;
    };
  }, []);

  const navigateToSession = useCallback(async () => {
    if (launching) return;
    setLaunching(true);
    setLaunchError("");
    try {
      const customTarget = targetUrl.trim();
      const session = customTarget
        ? await api.createSession("P01", mode, {
            target_url: customTarget,
            instructions: instructions.trim() || undefined,
          })
        : await api.createSession("P01", mode);
      navigate(`/session/${session.id}`);
    } catch (error) {
      setLaunchError(error instanceof Error ? error.message : "session launch failed");
    } finally {
      setLaunching(false);
    }
  }, [instructions, launching, mode, navigate, targetUrl]);

  const closeDrawer = useCallback(() => setDrawer(null), []);
  const closeMenu = () => setMenuOpen(false);
  const apiLabel = apiOnline === null ? "正在连接" : apiOnline ? "服务在线" : "服务离线";

  return (
    <div className="console">
      <a className="console-skip" href="#console-content">跳到主内容</a>
      <div className="console-sidebar">
        <div className="console-sidebar__head">
          <Link className="console-brand" to="/" onClick={closeMenu}>
            <span className="console-brand__mark" aria-hidden="true">MC</span>
            <strong>MINI COCHISE</strong>
          </Link>
          <button
            type="button"
            className="console-menu-toggle"
            aria-controls="console-navigation"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((open) => !open)}
          >
            {menuOpen ? "收起" : "菜单"}
            <span aria-hidden="true">{menuOpen ? "−" : "+"}</span>
          </button>
        </div>
        <nav
          id="console-navigation"
          className={`console-nav${menuOpen ? " is-open" : ""}`}
          aria-label="主导航"
        >
          <p className="console-nav__label">工作区</p>
          <Link className="console-nav__item" to="/" onClick={closeMenu} aria-current={!view ? "page" : undefined}>
            <svg viewBox="0 0 28 28" aria-hidden="true"><path d="M5 12l9-7 9 7v10H5zM11 22v-7h6v7" /></svg>
            工作台
          </Link>
          <Link
            className="console-nav__item"
            to="?view=asset-grid"
            onClick={closeMenu}
            aria-current={view?.id === "asset-grid" ? "page" : undefined}
          >
            <Glyph id="asset-grid" /> 资产台账
          </Link>
          <details className="console-nav__group" key={view?.id ?? "home"} open={Boolean(view && view.id !== "asset-grid")}>
            <summary className="console-nav__item">
              <Glyph id="field-records" />
              运行档案
              <span className="console-nav__chevron" aria-hidden="true">›</span>
            </summary>
            <ul>
              {hubViews.slice(1).map((item) => (
                <li key={item.id}>
                  <Link
                    className="console-nav__item console-nav__item--child"
                    to={`?view=${item.id}`}
                    onClick={closeMenu}
                    aria-current={view?.id === item.id ? "page" : undefined}
                  >
                    {item.label}
                  </Link>
                </li>
              ))}
            </ul>
          </details>
          <p className="console-nav__label console-nav__label--secondary">系统</p>
          <button className="console-nav__item" type="button" aria-haspopup="dialog" onClick={() => setDrawer("auto-tools")}>
            <Glyph id="auto-tools" /> 工具管理
          </button>
          <button className="console-nav__item" type="button" aria-haspopup="dialog" onClick={() => setDrawer("settings")}>
            <Glyph id="settings" /> 设置
          </button>
        </nav>
      </div>

      <div className="console-main">
        <header className="console-bar">
          <p className={`console-service${apiOnline ? " is-online" : ""}`} role="status">
            <i aria-hidden="true" />{apiLabel}
          </p>
        </header>

        <main className="console-content" id="console-content" tabIndex={-1}>
          <div className="console-view" ref={headingRef}>
            {view ? (
              <Drawer key={view.id} panelId={view.id} heading={view.label} />
            ) : (
              <>
                <header className="console-pagehead">
                  <h1 tabIndex={-1}>工作台</h1>
                </header>
                <section className="console-hero" aria-label="会话启动">
                  <div className="console-hero__content">
                    <div className="console-mode" role="group" aria-label="会话模式">
                      <button type="button" aria-pressed={mode === "mock"} onClick={() => setMode("mock")}>模拟</button>
                      <button type="button" aria-pressed={mode === "live"} onClick={() => setMode("live")}>实时</button>
                    </div>
                    <label className="console-field">
                      <span>目标地址</span>
                      <input
                        type="url"
                        value={targetUrl}
                        onChange={(event) => setTargetUrl(event.target.value)}
                        placeholder="http://192.168.132.11:8080/（留空则使用 P01 演示）"
                        aria-label="目标地址"
                      />
                    </label>
                    <label className="console-field">
                      <span>检测指令</span>
                      <input
                        type="text"
                        value={instructions}
                        onChange={(event) => setInstructions(event.target.value)}
                        placeholder="说明要检测的目标、范围和产出（例如：识别服务与入口）"
                        aria-label="检测指令"
                      />
                    </label>
                    <button
                      type="button"
                      className="console-primary"
                      onClick={navigateToSession}
                      aria-label="启动会话"
                      aria-busy={launching}
                      disabled={launching}
                    >
                      {launching ? "正在启动…" : targetUrl.trim() ? "启动检测" : "启动会话"}
                      <span aria-hidden="true">↗</span>
                    </button>
                    {launchError ? <p className="console-hero__error" role="alert">{launchError}</p> : null}
                  </div>
                  <ConsoleArtwork />
                </section>
              </>
            )}
          </div>
        </main>
      </div>
      {drawer ? <Drawer panelId={drawer} onClose={closeDrawer} /> : null}
    </div>
  );
}

const terminalStatuses = new Set(["completed", "failed", "stopped"]);

function formatEventTime(ts: string): string {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return "--:--:--";
  return date.toLocaleTimeString("zh-CN", { hour12: false });
}

function sessionTone(status: SessionRecord["status"]): Tone {
  if (status === "completed") return "mint";
  if (status === "failed") return "red";
  if (status === "stopping" || status === "running") return "amber";
  return "cyan";
}

function nodeTone(status: NodeStatus): Tone {
  if (status === "verified") return "mint";
  if (status === "failed") return "red";
  if (status === "running") return "amber";
  return "cyan";
}

function EmptyState({
  title,
  detail,
  children,
}: {
  title: string;
  detail: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-state" role="status">
      <span className="empty-state__mark" aria-hidden="true" />

      <h2>{title}</h2>
      <p>{detail}</p>
      {children}
    </div>
  );
}

function DetailSection({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <section className="detail-section">
      <h3>{label}</h3>
      {children}
    </section>
  );
}

function NodeCard({
  node,
  selected,
  onSelect,
}: {
  node: TaskNode;
  selected: boolean;
  onSelect: (id: TaskNode["id"]) => void;
}) {
  return (
    <button
      type="button"
      className={`node-card node-card--${node.status}${selected ? " node-card--selected" : ""}`}
      onClick={() => onSelect(node.id)}
      aria-pressed={selected}
    >
      <span className="node-card__index">{node.index}</span>
      <span className="node-card__body">

        <span className="node-card__title">{node.title}</span>
      </span>
      <span className="node-card__status">{node.status}</span>
    </button>
  );
}

function EventRow({ event }: { event: ApiEvent }) {
  const tone = eventTone(event);
  const detail = eventText(event);
  return (
    <article className={`event-row tone-${tone}`}>
      <div className="event-row__meta">
        <span className="event-row__id">{event.id ?? "—"}</span>
        <span className="event-row__kind">{eventLabels[event.event] ?? event.event}</span>
      </div>
      <p className="event-row__detail">{detail || "no payload"}</p>
      <div className="event-row__foot">
        <span>{formatEventTime(event.ts)}</span>
        {event.agent ? <span>{event.agent}</span> : null}
        {event.tool ? <span>{event.tool}</span> : null}
      </div>
    </article>
  );
}

function SessionWorkspace() {
  const { id } = useParams();
  const sessionId = id ?? "";
  const navigate = useNavigate();
  const [session, setSession] = useState<SessionRecord | null>(null);
  const [events, setEvents] = useState<ApiEvent[]>([]);
  const [selectedNodeId, setSelectedNodeId] = useState<TaskNode["id"]>("plan");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionBusy, setActionBusy] = useState<"" | "stop" | "retry">("");
  const [sseState, setSseState] = useState<
    "connecting" | "live" | "reconnecting" | "ended" | "error"
  >("connecting");
  const eventListRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let disposed = false;
    let source: EventSource | null = null;
    setLoading(true);
    setError("");
    setSseState("connecting");

    api
      .getSession(sessionId)
      .then((initial) => {
        if (disposed) return;
        setSession(initial);
        setEvents(initial.events ?? []);
        setLoading(false);
        source = new EventSource(api.eventsUrl(sessionId));
        source.onopen = () => {
          if (!disposed) setSseState("live");
        };
        source.onmessage = (message) => {
          if (disposed) return;
          try {
            const event = JSON.parse(message.data) as ApiEvent;
            setEvents((previous) =>
              event.id && previous.some((item) => item.id === event.id)
                ? previous
                : [...previous, event],
            );
            if (event.event === "run_end") {
              source?.close();
              setSseState("ended");
              api
                .getSession(sessionId)
                .then((final) => {
                  if (!disposed) setSession(final);
                })
                .catch(() => undefined);
            }
          } catch {
            // Ignore malformed SSE frames; the next frame will still be processed.
          }
        };
        source.onerror = () => {
          if (!disposed && source?.readyState !== EventSource.CLOSED) {
            setSseState("reconnecting");
          }
        };
      })
      .catch((reason: unknown) => {
        if (disposed) return;
        setError(reason instanceof Error ? reason.message : "session not found");
        setLoading(false);
        setSseState("error");
      });

    return () => {
      disposed = true;
      source?.close();
    };
  }, [sessionId]);

  useEffect(() => {
    const list = eventListRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [events.length]);

  const nodes = useMemo(
    () => (session ? buildNodes(events, session) : []),
    [events, session],
  );
  const selectedNode =
    nodes.find((node) => node.id === selectedNodeId) ?? nodes[0];
  const isTerminal = session ? terminalStatuses.has(session.status) : false;

  const stopSession = useCallback(async () => {
    if (!session || actionBusy || isTerminal) return;
    setActionBusy("stop");
    setActionError("");
    try {
      const updated = await api.stopSession(session.id);
      setSession((previous) => (previous ? { ...previous, ...updated } : updated));
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "stop failed");
    } finally {
      setActionBusy("");
    }
  }, [actionBusy, isTerminal, session]);

  const retrySession = useCallback(async () => {
    if (!session || actionBusy) return;
    setActionBusy("retry");
    setActionError("");
    try {
      const next = await api.retrySession(session.id);
      navigate(`/session/${next.id}`);
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : "retry failed");
      setActionBusy("");
    }
  }, [actionBusy, navigate, session]);

  if (!session) {
    return (
      <div className="app session-app">
        <Ambient />
        <div className="hud-frame">
          <TopBar apiOnline={error ? false : null} />
          <main className="workspace">
            {loading ? (
              <EmptyState
                title="正在恢复会话"
                detail="正在读取会话状态与事件。"
              />
            ) : (
              <EmptyState
                title="会话不存在或 API 离线"
                detail={error || "未找到该会话。"}
              >
                <Link className="return-link" to="/">
                  <span aria-hidden="true">←</span> 返回工作台
                </Link>
              </EmptyState>
            )}
          </main>
        </div>
      </div>
    );
  }

  const statusTone = sessionTone(session.status);
  return (
    <div className="app session-app">
      <Ambient />
      <div className="hud-frame">
        <TopBar apiOnline />
        <main className="workspace">
          <header className="workspace__bar">
            <div className="workspace__title">
              <p className="eyebrow">{session.mode === "mock" ? "模拟会话" : "实时会话"}</p>
              <h1>
                {session.task_id} <span>{session.task_title}</span>
              </h1>
              <p className="session-id">
                /session/{session.id} · {events.length} 条事件
              </p>
            </div>
            <div className="workspace__actions">
              <span className={`session-status tone-${statusTone}`}>
                <span className="status-dot" aria-hidden="true" />
                {session.status}
              </span>
              <button
                type="button"
                className="action-button action-button--stop"
                onClick={stopSession}
                disabled={isTerminal || actionBusy !== ""}
              >
                {actionBusy === "stop" ? "正在停止…" : "停止"}
              </button>
              <button
                type="button"
                className="action-button"
                onClick={retrySession}
                disabled={!isTerminal || actionBusy !== ""}
              >
                {actionBusy === "retry" ? "正在重试…" : "重试"}
              </button>
              <Link className="return-link" to="/">
                <span aria-hidden="true">←</span> 返回工作台
              </Link>
            </div>
          </header>

          {isTerminal ? (
              <div className={`result-strip tone-${statusTone}`} role="status">
                <span>结果</span>
                <strong>
                  {session.custom
                    ? session.status === "completed"
                      ? "检测结束"
                      : session.status === "stopped"
                        ? "已停止"
                        : "检测异常"
                    : session.success
                      ? "已验证"
                      : session.status === "stopped"
                        ? "已停止"
                        : "未通过"}
                </strong>
                <span>{session.summary || session.stop_reason || session.status}</span>
              </div>
          ) : null}
          {actionError ? (
            <p className="action-error" role="alert">
              {actionError}
            </p>
          ) : null}

          <div className="workspace__grid">
            <aside className="detail-panel cut-panel" aria-label="节点详情">
              <div className="panel-head">
                <span className="eyebrow">节点详情</span>
                <span className="panel-head__id">
                  {selectedNode ? selectedNode.index : "—"}
                </span>
              </div>
              {selectedNode ? (
                <>
                  <div className="detail-title">
                    <h2>{selectedNode.title}</h2>
                    <span className={`node-status tone-${nodeTone(selectedNode.status)}`}>
                      {selectedNode.status}
                    </span>
                  </div>

                  <p className="detail-summary">{selectedNode.summary}</p>

                  <DetailSection label="输入">
                    {selectedNode.input.length ? (
                      <ul className="detail-list">
                        {selectedNode.input.map((item, index) => (
                          <li key={`${item}-${index}`}>{item}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="detail-empty">暂无输入</p>
                    )}
                  </DetailSection>

                  <DetailSection label="工具">
                    {selectedNode.tools.length ? (
                      <div className="detail-tools">
                        {selectedNode.tools.map((tool) => (
                          <article className={`tool-card tone-${nodeTone(tool.state)}`} key={`${tool.id}-${tool.tool}`}>
                            <div className="tool-card__top">
                              <strong>{tool.tool}</strong>
                              <span>{tool.state}</span>
                            </div>
                            {tool.args ? <p>{tool.args}</p> : null}
                            {tool.result ? <p className="tool-card__result">{tool.result}</p> : null}
                          </article>
                        ))}
                      </div>
                    ) : (
                      <p className="detail-empty">暂无工具调用</p>
                    )}
                  </DetailSection>

                  <DetailSection label="观察">
                    {selectedNode.observations.length ? (
                      <ul className="detail-list detail-list--obs">
                        {selectedNode.observations.map((item, index) => (
                          <li key={`${item}-${index}`}>{item}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="detail-empty">暂无观察</p>
                    )}
                  </DetailSection>

                  <DetailSection label="证据">
                    <div className="evidence-chips">
                      {selectedNode.evidenceIds.length ? (
                        selectedNode.evidenceIds.map((evidenceId) => (
                          <span key={evidenceId}>{evidenceId}</span>
                        ))
                      ) : (
                        <span className="evidence-chip--empty">—</span>
                      )}
                    </div>
                  </DetailSection>
                </>
              ) : (
                <p className="detail-empty">暂无节点详情</p>
              )}
            </aside>

            <section className="node-graph cut-panel" aria-label="任务节点图">
              <div className="panel-head">
                <span className="eyebrow">任务节点</span>
                <span className="graph-legend">
                  <i className="legend-dot legend-dot--pending" /> pending
                  <i className="legend-dot legend-dot--running" /> running
                  <i className="legend-dot legend-dot--verified" /> verified
                  <i className="legend-dot legend-dot--failed" /> failed
                </span>
              </div>
              {events.length === 0 ? (
                <div className="graph-empty" role="status">
                  <strong>暂无任务事件</strong>
                </div>
              ) : null}
              <div className="node-flow">
                {nodes.map((node) => (
                  <NodeCard
                    key={node.id}
                    node={node}
                    selected={selectedNode?.id === node.id}
                    onSelect={setSelectedNodeId}
                  />
                ))}
              </div>
            </section>

            <aside className="events-panel cut-panel" aria-label="实时事件流">
              <div className="panel-head">
                <span className="eyebrow">实时事件</span>
                <span className={`sse-state sse-state--${sseState}`}>
                  <i />
                  {sseState === "live"
                    ? "SSE LIVE"
                    : sseState === "ended"
                      ? "STREAM ENDED"
                      : sseState === "reconnecting"
                        ? "RECONNECTING"
                        : sseState === "error"
                          ? "LINK ERROR"
                          : "CONNECTING"}
                </span>
              </div>
              <div className="event-list" ref={eventListRef}>
                {events.length ? (
                  events.map((event) => (
                    <EventRow key={event.id ?? `${event.ts}-${event.event}`} event={event} />
                  ))
                ) : (
                  <div className="empty-note">
                    <strong>暂无事件</strong>
                  </div>
                )}
              </div>
            </aside>
          </div>
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Hub />} />
        <Route path="/session/:id" element={<SessionWorkspace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
