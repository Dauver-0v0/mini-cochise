import type { CSSProperties, ReactNode } from "react";
import type { SessionRecord, SessionStatus } from "../api";

/* ------------------------------------------------------------------ */
/* Formatting helpers                                                  */
/* ------------------------------------------------------------------ */

export function formatDateTime(ts?: string | null): string {
  if (!ts) return "—";
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return String(ts);
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatTime(ts?: string | null): string {
  if (!ts) return "--:--";
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return String(ts);
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatClock(date: Date): string {
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function shortId(id?: string | null, length = 8): string {
  if (!id) return "—";
  return id.length > length ? id.slice(0, length) : id;
}

export function errorMessage(error: unknown, fallback = "请求失败"): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === "string" && error) return error;
  return fallback;
}

export function splitLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function splitTags(text: string): string[] {
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const part of text.split(/[,，]/)) {
    const value = part.trim();
    if (value && !seen.has(value)) {
      seen.add(value);
      tags.push(value);
    }
  }
  return tags;
}

export function sessionTimestamp(session: SessionRecord): number {
  const value = Date.parse(session.updated_at || session.created_at || "");
  return Number.isFinite(value) ? value : 0;
}

export function sessionTitle(
  session: Pick<SessionRecord, "display_title" | "title" | "task_title" | "task_id">,
): string {
  const display = (session.display_title ?? "").trim();
  if (display) return display;
  const custom = (session.title ?? "").trim();
  if (custom) return custom;
  return session.task_title || session.task_id || "未命名会话";
}

/** Pinned first, then newest (updated_at || created_at) first. */
export function sortSessions(list: SessionRecord[]): SessionRecord[] {
  return [...list].sort(
    (left, right) =>
      Number(Boolean(right.pinned)) - Number(Boolean(left.pinned)) ||
      sessionTimestamp(right) - sessionTimestamp(left),
  );
}

/** Copy text with navigator.clipboard and a legacy execCommand fallback. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.focus();
    area.select();
    const copied = document.execCommand("copy");
    document.body.removeChild(area);
    return copied;
  } catch {
    return false;
  }
}

export const TERMINAL_STATUSES: ReadonlySet<SessionStatus> = new Set<SessionStatus>([
  "completed",
  "failed",
  "stopped",
]);

const STATUS_LABELS: Record<string, string> = {
  pending: "等待中",
  running: "运行中",
  stopping: "正在停止",
  completed: "已完成",
  failed: "失败",
  stopped: "已停止",
};

export function sessionStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return `${minutes} 分 ${rest} 秒`;
}

/** 0.6.2: grouped integer token counts, e.g. 120,000. */
export function formatTokens(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return Math.round(value).toLocaleString("zh-CN");
}

export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `$${Number(value).toFixed(4)}`;
}

/* ------------------------------------------------------------------ */
/* Icons                                                               */
/* ------------------------------------------------------------------ */

const ICONS: Record<string, ReactNode> = {
  home: (
    <>
      <path d="M3.5 11.2 12 4l8.5 7.2" />
      <path d="M5.8 10v10h12.4V10" />
      <path d="M10 20v-5.5h4V20" />
    </>
  ),
  folder: <path d="M3.5 6.5h5.6l2 2.6h9.4v10.4H3.5z" />,
  file: (
    <>
      <path d="M6 3.5h8l4 4v13H6z" />
      <path d="M14 3.5v4h4" />
    </>
  ),
  upload: (
    <>
      <path d="M12 16V5" />
      <path d="m7.8 9.2 4.2-4.2 4.2 4.2" />
      <path d="M5 19.5h14" />
    </>
  ),
  arrowUp: <path d="M12 19V5M6 11l6-6 6 6" />,
  report: (
    <>
      <path d="M6 3.5h8l4 4v13H6z" />
      <path d="M14 3.5v4h4" />
      <path d="M9 12h6M9 15.5h6M9 8.5h2.5" />
    </>
  ),
  graph: (
    <>
      <circle cx="6" cy="7" r="2.4" />
      <circle cx="18" cy="8" r="2.4" />
      <circle cx="12" cy="17.5" r="2.6" />
      <path d="M8 8.2 15.8 8M7.2 9.2l3.8 6M16.9 10.1l-3.8 5.6" />
    </>
  ),
  history: (
    <>
      <path d="M4 12a8 8 0 1 0 2.4-5.7" />
      <path d="M4 4.5v4h4" />
      <path d="M12 8v4.5l3 1.8" />
    </>
  ),
  tools: (
    <path d="M14.5 6.2a4 4 0 0 0-5.2 5L4 16.5 7.5 20l5.3-5.3a4 4 0 0 0 5-5.2l-2.6 2.6-2.6-.6-.6-2.6z" />
  ),
  terminal: (
    <>
      <rect x="3" y="4.2" width="18" height="15.6" rx="2.4" />
      <path d="m7 9 3 3-3 3M12.5 15h4.5" />
    </>
  ),
  play: <path d="M8 5.5v13l10.5-6.5z" />,
  settings: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 3.2v2.4M12 18.4v2.4M3.2 12h2.4M18.4 12h2.4M5.8 5.8l1.7 1.7M16.5 16.5l1.7 1.7M18.2 5.8l-1.7 1.7M7.5 16.5l-1.7 1.7" />
    </>
  ),
  menu: <path d="M4 7h16M4 12h16M4 17h16" />,
  close: <path d="M6 6l12 12M18 6 6 18" />,
  plus: <path d="M12 5v14M5 12h14" />,
  search: (
    <>
      <circle cx="10.8" cy="10.8" r="6.3" />
      <path d="m15.5 15.5 4.8 4.8" />
    </>
  ),
  refresh: (
    <>
      <path d="M20 12a8 8 0 1 1-2.4-5.7" />
      <path d="M20 4.5v4h-4" />
    </>
  ),
  stop: <rect x="6.5" y="6.5" width="11" height="11" rx="2" />,
  retry: (
    <>
      <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3" />
      <path d="M4.5 4.8v3.6h3.6" />
    </>
  ),
  download: (
    <>
      <path d="M12 4v11" />
      <path d="m7.8 10.8 4.2 4.2 4.2-4.2" />
      <path d="M5 19.5h14" />
    </>
  ),
  send: (
    <>
      <path d="M4 11.5 20 4l-6 16-3.2-6.4z" />
      <path d="M10.8 13.6 20 4" />
    </>
  ),
  shield: (
    <>
      <path d="M12 3.5 19 6v6c0 4.2-3 7-7 8.5-4-1.5-7-4.3-7-8.5V6z" />
      <path d="m9 12 2.2 2.2L15.2 10" />
    </>
  ),
  key: (
    <>
      <circle cx="8" cy="15.5" r="3.5" />
      <path d="m10.6 13 8.4-8.4M15.5 8.1l2.4 2.4M18 5.6l2.4 2.4" />
    </>
  ),
  trash: (
    <>
      <path d="M5 7h14M10 7V4.8h4V7M6.8 7l.8 12.2h8.8L17.2 7M10 10.5v5.5M14 10.5v5.5" />
    </>
  ),
  edit: (
    <>
      <path d="M5 19h3.2L19 8.2 15.8 5 5 15.8z" />
      <path d="m13.8 7 3.2 3.2" />
    </>
  ),
  check: <path d="m5 12.5 4.5 4.5L19 7.5" />,
  target: (
    <>
      <circle cx="12" cy="12" r="7.5" />
      <circle cx="12" cy="12" r="2.6" />
      <path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3" />
    </>
  ),
  bot: (
    <>
      <rect x="4.5" y="8" width="15" height="11" rx="3.2" />
      <path d="M12 8V4.5M9 13.2h.01M15 13.2h.01M9.5 16h5" />
    </>
  ),
  zoomIn: (
    <>
      <circle cx="10.8" cy="10.8" r="6.3" />
      <path d="m15.5 15.5 4.8 4.8M8.3 10.8h5M10.8 8.3v5" />
    </>
  ),
  zoomOut: (
    <>
      <circle cx="10.8" cy="10.8" r="6.3" />
      <path d="m15.5 15.5 4.8 4.8M8.3 10.8h5" />
    </>
  ),
  fit: <path d="M4.5 9V4.5H9M15 4.5h4.5V9M19.5 15v4.5H15M9 19.5H4.5V15" />,
  alert: (
    <>
      <path d="M12 4 21 19.5H3z" />
      <path d="M12 10v4.5M12 17.2h.01" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 11v5.5M12 7.6h.01" />
    </>
  ),
  arrowLeft: <path d="M19 12H5M11 6l-6 6 6 6" />,
  external: (
    <>
      <path d="M13 5h6v6" />
      <path d="M19 5 10 14" />
      <path d="M18 14v5H5V6h5" />
    </>
  ),
  user: (
    <>
      <circle cx="12" cy="8.2" r="3.6" />
      <path d="M5 20c.8-3.6 3.5-5.4 7-5.4s6.2 1.8 7 5.4" />
    </>
  ),
  sparkles: (
    <>
      <path d="M12 4l1.8 4.6L18.5 10l-4.7 1.4L12 16l-1.8-4.6L5.5 10l4.7-1.4z" />
      <path d="M18.5 15.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z" />
    </>
  ),
  book: (
    <>
      <path d="M5 5.5c2.5-1 5-1 7 .5 2-1.5 4.5-1.5 7-.5v13c-2.5-1-5-1-7 .5-2-1.5-4.5-1.5-7-.5z" />
      <path d="M12 6v13" />
    </>
  ),
  activity: <path d="M3.5 12.5h4l2.5-7 4 13 2.5-6h4" />,
  chevron: <path d="m6 9 6 6 6-6" />,
  plug: (
    <>
      <path d="M9 3.5v5M15 3.5v5M6.5 8.5h11v3.2a5.5 5.5 0 0 1-11 0z" />
      <path d="M12 17.2V21" />
    </>
  ),
  layers: (
    <>
      <path d="m12 3.5 8.5 4.5L12 12.5 3.5 8z" />
      <path d="m4 12.5 8 4.2 8-4.2M4 16.5l8 4.2 8-4.2" />
    </>
  ),
  more: (
    <>
      <circle cx="5" cy="12" r="1.5" />
      <circle cx="12" cy="12" r="1.5" />
      <circle cx="19" cy="12" r="1.5" />
    </>
  ),
  pin: (
    <>
      <path d="M9 4h6l-1 6 3.5 3.5H6.5L10 10z" />
      <path d="M12 13.5V20" />
    </>
  ),
  copy: (
    <>
      <rect x="8.5" y="8.5" width="10.5" height="11" rx="2" />
      <path d="M15.5 8.5V6.2A1.7 1.7 0 0 0 13.8 4.5H6.2A1.7 1.7 0 0 0 4.5 6.2v7.6a1.7 1.7 0 0 0 1.7 1.7h2.3" />
    </>
  ),
  link: (
    <>
      <path d="M10.2 13.8a4 4 0 0 0 5.7 0l2.8-2.8a4 4 0 0 0-5.7-5.7l-1.6 1.6" />
      <path d="M13.8 10.2a4 4 0 0 0-5.7 0l-2.8 2.8a4 4 0 0 0 5.7 5.7l1.6-1.6" />
    </>
  ),
  share: (
    <>
      <circle cx="18" cy="5.5" r="2.5" />
      <circle cx="6" cy="12" r="2.5" />
      <circle cx="18" cy="18.5" r="2.5" />
      <path d="m8.2 10.8 7.6-4.2M8.2 13.2l7.6 4.2" />
    </>
  ),
  archive: (
    <>
      <rect x="3.5" y="4.5" width="17" height="4" rx="1.2" />
      <path d="M5.2 8.5v10.2h13.6V8.5M9.5 12.5h5" />
    </>
  ),
  fork: (
    <>
      <circle cx="6.5" cy="5.5" r="2.2" />
      <circle cx="6.5" cy="18.5" r="2.2" />
      <circle cx="17.5" cy="8.5" r="2.2" />
      <path d="M6.5 7.7v8.6M8.5 6.8c3.6 0 6.8 0 6.8 3.9v5.6" />
    </>
  ),
  team: (
    <>
      <circle cx="8.5" cy="9" r="2.8" />
      <circle cx="16.5" cy="9.5" r="2.3" />
      <path d="M3.5 19c.5-3 2.6-4.5 5-4.5s4.5 1.5 5 4.5M14.5 14.6c2.8-.4 5 .9 5.6 3.7" />
    </>
  ),
  dot: <circle cx="12" cy="12" r="5" />,
};

export function Icon({
  name,
  size = 20,
  className,
  style,
}: {
  name: string;
  size?: number;
  className?: string;
  style?: CSSProperties;
}) {
  return (
    <svg
      className={`icon${className ? ` ${className}` : ""}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      style={style}
    >
      {ICONS[name] ?? ICONS.dot}
    </svg>
  );
}

/* ------------------------------------------------------------------ */
/* Small presentational building blocks                                */
/* ------------------------------------------------------------------ */

export function Spinner({ label }: { label?: string }) {
  return (
    <span className="spinner-wrap" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      {label ? <span>{label}</span> : null}
    </span>
  );
}

export function LoadingBlock({ label = "正在加载…" }: { label?: string }) {
  return (
    <div className="state-block state-block--loading" role="status" aria-live="polite">
      <span className="spinner spinner--lg" aria-hidden="true" />
      <p>{label}</p>
    </div>
  );
}

export function ErrorBlock({
  message,
  onRetry,
  retryLabel = "重新加载",
}: {
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}) {
  return (
    <div className="state-block state-block--error" role="alert">
      <span className="state-block__icon" aria-hidden="true">
        <Icon name="alert" size={28} />
      </span>
      <p>{message || "加载失败"}</p>
      {onRetry ? (
        <button type="button" className="btn" onClick={onRetry}>
          <Icon name="refresh" size={18} />
          {retryLabel}
        </button>
      ) : null}
    </div>
  );
}

export function EmptyBlock({
  icon = "layers",
  title,
  detail,
  children,
}: {
  icon?: string;
  title: string;
  detail?: string;
  children?: ReactNode;
}) {
  return (
    <div className="state-block state-block--empty">
      <span className="state-block__icon" aria-hidden="true">
        <Icon name={icon} size={30} />
      </span>
      <h3>{title}</h3>
      {detail ? <p>{detail}</p> : null}
      {children ? <div className="state-block__actions">{children}</div> : null}
    </div>
  );
}

export function Feedback({
  kind = "info",
  children,
}: {
  kind?: "info" | "ok" | "error";
  children: ReactNode;
}) {
  return (
    <div
      className={`feedback feedback--${kind}`}
      role={kind === "error" ? "alert" : "status"}
    >
      <Icon name={kind === "error" ? "alert" : kind === "ok" ? "check" : "info"} size={18} />
      <div>{children}</div>
    </div>
  );
}

export function StatusPill({ status }: { status: string }) {
  return (
    <span className={`pill pill--status status-${status}`}>
      <span className="pill__dot" aria-hidden="true" />
      {sessionStatusLabel(status)}
    </span>
  );
}

/** Muted English secondary label next to a Chinese primary term. */
export function TermEn({ children }: { children: ReactNode }) {
  return (
    <span className="term-en" lang="en">
      {children}
    </span>
  );
}

export function Field({
  label,
  htmlFor,
  hint,
  required,
  children,
}: {
  label: string;
  htmlFor?: string;
  hint?: string;
  required?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="field">
      <label className="field__label" htmlFor={htmlFor}>
        {label}
        {required ? <span className="field__req" aria-hidden="true"> *</span> : null}
      </label>
      {children}
      {hint ? <p className="field__hint">{hint}</p> : null}
    </div>
  );
}
