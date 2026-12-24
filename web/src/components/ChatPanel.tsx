import {
  forwardRef,
  memo,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import {
  api,
  type ApiEvent,
  type ApprovalItem,
  type ChatMessage,
  type ReasoningEffort,
  type SessionRecord,
  type SessionPatch,
  type SseState,
} from "../api";
import {
  TEAM_ROLE_PILL,
  sessionPermissionMode,
  stopReasonLabel,
  teamRoleLabel,
  toolDisplayName,
} from "../labels";
import { ApprovalCard } from "./ApprovalCard";
import {
  Icon,
  Spinner,
  TERMINAL_STATUSES,
  errorMessage,
  formatTime,
} from "./ui";

export interface ChatPanelHandle {
  send: (content: string) => void;
  focusInput: () => void;
}

export interface ChatPanelProps {
  session: SessionRecord;
  events: ApiEvent[];
  sseState: SseState;
  approvals: ApprovalItem[];
  onDecideApproval: (
    approvalId: string,
    decision: "allow" | "deny",
    reason: string,
  ) => Promise<void>;
  onFollowUp: (next: SessionRecord) => void;
  onRefresh: () => void;
  onSessionUpdated?: (next: SessionRecord) => void;
  /** Whether the hosting drawer is currently visible. */
  drawerOpen?: boolean;
  /** When provided, the header shows a compact close button (drawer mode). */
  onClose?: () => void;
}

const EVENT_LABELS: Record<string, string> = {
  run_start: "会话启动",
  recon_start: "确定性侦察",
  recon_result: "侦察完成",
  planner: "规划中",
  task_start: "开始任务",
  tool_call: "调用工具",
  tool_result: "工具返回",
  llm_call: "模型调用",
  kb_update: "写入知识库",
  verifier: "验证结果",
  context_compaction: "压缩上下文",
  task_end: "任务结束",
  run_end: "运行结束",
  approval_required: "等待工具审批",
  approval_decision: "审批决定",
  operator_message: "处理操作员消息",
  assistant_message: "Agent 回复",
  team_start: "团队会诊开始",
  team_result: "团队专家结果",
  team_synthesis: "综合会诊",
  session_policy_updated: "权限范围已更新",
};

const CONN_LABELS: Record<SseState, string> = {
  connecting: "连接中",
  live: "实时连接",
  reconnecting: "重连中",
  ended: "已结束",
  error: "连接异常",
};

type ToolState = "running" | "success" | "failed" | "pending";

interface ToolItemData {
  tool: string;
  args: string;
  result: string;
  state: ToolState;
}

interface TeamMemberInfo {
  role: string;
  note?: string;
}

interface TeamItemData {
  variant: "start" | "result" | "synthesis";
  role?: string;
  args?: string;
  result?: string;
  members?: TeamMemberInfo[];
}

type TimelineItem =
  | { key: string; kind: "message"; ts: number; order: number; message: ChatMessage }
  | { key: string; kind: "tool"; ts: number; order: number; tool: ToolItemData }
  | { key: string; kind: "approval"; ts: number; order: number; approval: ApprovalItem }
  | { key: string; kind: "team"; ts: number; order: number; team: TeamItemData }
  | {
      key: string;
      kind: "system";
      ts: number;
      order: number;
      label: string;
      text: string;
    };

const TOOL_STATE_LABELS: Record<ToolState, string> = {
  running: "运行中",
  success: "成功",
  failed: "失败",
  pending: "未返回结果",
};

function parseTs(ts?: string | null): number {
  if (!ts) return 0;
  const value = Date.parse(ts);
  return Number.isFinite(value) ? value : 0;
}

function looksLikeFailure(text?: string | null): boolean {
  const value = (text ?? "").toLowerCase();
  return (
    value.startsWith("error") ||
    value.includes('"ok":false') ||
    value.includes('"ok": false') ||
    value.includes('"success":false') ||
    value.includes('"success": false')
  );
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function parseMaybeJson(text?: string | null): unknown | null {
  const raw = (text ?? "").trim();
  if (!raw) return null;
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
}

function stringifyValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) {
    return value.map(stringifyValue).filter(Boolean).join("；");
  }
  const record = asRecord(value);
  if (record) {
    for (const key of [
      "text",
      "title",
      "summary",
      "description",
      "detail",
      "content",
      "name",
      "value",
      "message",
      "action",
    ]) {
      if (key in record) {
        const text = stringifyValue(record[key]);
        if (text) return text;
      }
    }
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  return String(value);
}

function toStringList(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.map(stringifyValue).filter(Boolean);
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed ? [trimmed] : [];
  }
  const text = stringifyValue(value);
  return text ? [text] : [];
}

function parseTeamMembers(raw?: string | null): TeamMemberInfo[] {
  const parsed = parseMaybeJson(raw);
  const record = asRecord(parsed);
  const list: unknown[] = record && Array.isArray(record.members)
    ? record.members
    : Array.isArray(parsed)
      ? parsed
      : typeof parsed === "string"
        ? [parsed]
        : [];
  const members: TeamMemberInfo[] = [];
  for (const item of list) {
    if (typeof item === "string") {
      members.push({ role: teamRoleLabel(item) });
      continue;
    }
    const entry = asRecord(item);
    if (!entry) continue;
    const role = String(entry.role ?? entry.id ?? entry.name ?? "").trim();
    if (!role) continue;
    const note = stringifyValue(
      entry.focus ?? entry.description ?? entry.scope ?? entry.mission ?? "",
    );
    members.push({ role: teamRoleLabel(role), note: note || undefined });
  }
  return members;
}

interface TeamSummaryData {
  assessment: string;
  findings: string[];
  actions: string[];
  gaps: string[];
  extras: Array<{ label: string; text: string }>;
}

const TEAM_FIELD_LABELS: Record<string, string> = {
  role: "角色",
  members: "成员",
  failed_members: "失败成员",
  errors: "成员错误",
  assessments: "各角色评估",
  prioritized_actions: "优先级建议",
  recommended_actions: "建议行动",
  evidence_gaps: "证据缺口",
  findings: "发现",
  assessment: "评估摘要",
  summary: "综合摘要",
  error: "错误",
};

function stringifyTeamEntry(value: unknown): string {
  const record = asRecord(value);
  if (record) {
    return Object.entries(record)
      .map(([key, item]) => {
        const text = stringifyValue(item);
        if (!text) return "";
        return `${teamRoleLabel(key)}：${text}`;
      })
      .filter(Boolean)
      .join("\n");
  }
  if (Array.isArray(value)) {
    return value.map(stringifyValue).filter(Boolean).join("、");
  }
  return stringifyValue(value);
}

function parseTeamSummary(raw?: string | null): TeamSummaryData {
  const text = (raw ?? "").trim();
  const parsed = parseMaybeJson(text);
  const record = asRecord(parsed);
  if (!record) {
    return { assessment: text, findings: [], actions: [], gaps: [], extras: [] };
  }
  const used = new Set<string>();
  const pick = (...keys: string[]): unknown => {
    for (const key of keys) {
      if (key in record) {
        used.add(key);
        return record[key];
      }
    }
    return undefined;
  };
  const assessment = stringifyValue(
    pick("assessment", "summary", "overview", "synthesis", "conclusion", "recommendation"),
  );
  const findings = toStringList(pick("findings", "observations"));
  const actions = toStringList(
    pick(
      "recommended_actions",
      "recommendations",
      "prioritized_actions",
      "priorities",
      "actions",
      "next_steps",
    ),
  );
  const gaps = toStringList(pick("evidence_gaps", "gaps"));
  const extras: Array<{ label: string; text: string }> = [];
  for (const [key, value] of Object.entries(record)) {
    if (used.has(key)) continue;
    if (key === "role") continue;
    const rendered =
      key === "members" && Array.isArray(value)
        ? value
            .map((item) => teamRoleLabel(stringifyValue(item)))
            .filter(Boolean)
            .join("、")
        : stringifyTeamEntry(value);
    if (rendered) {
      extras.push({ label: TEAM_FIELD_LABELS[key] ?? key, text: rendered });
    }
  }
  return { assessment, findings, actions, gaps, extras };
}

function describeRunEnd(event: ApiEvent): string {
  const raw = event.result_summary ?? "";
  if (!raw) return "会话运行结束";
  try {
    const payload = JSON.parse(raw) as unknown;
    if (payload && typeof payload === "object" && !Array.isArray(payload)) {
      const record = payload as Record<string, unknown>;
      const parts: string[] = [];
      if (typeof record.success === "boolean") {
        const stopReason = String(record.stop_reason ?? "");
        if (record.success) {
          parts.push("成功");
        } else if (
          ["config_error", "llm_error", "format_error", "runner_error"].includes(
            stopReason,
          )
        ) {
          parts.push("异常");
        } else {
          // Open-ended live sessions have no proof verifier. A natural finish
          // or budget stop is a completed detection, not a failed proof.
          parts.push("检测结束");
        }
      }
      if (record.stop_reason !== undefined && record.stop_reason !== null) {
        parts.push(stopReasonLabel(String(record.stop_reason)));
      }
      if (parts.length) return parts.join(" · ");
    }
  } catch {
    /* plain text summary */
  }
  return raw;
}

function buildTimeline(
  session: SessionRecord,
  events: ApiEvent[],
  approvals: ApprovalItem[],
): TimelineItem[] {
  const items: TimelineItem[] = [];
  let order = 0;
  const active = !TERMINAL_STATUSES.has(session.status);

  (session.messages ?? []).forEach((message, index) => {
    items.push({
      key: `msg-${message.id ?? index}-${index}`,
      kind: "message",
      ts: parseTs(message.ts),
      order: order++,
      message,
    });
  });

  const indexed = events.map((event, index) => ({ event, index }));
  const results = indexed.filter((entry) => entry.event.event === "tool_result");
  const usedResults = new Set<number>();
  /* Per-tool FIFO queues of result indices replace the previous O(calls ×
     results) scan; tool calls are visited in ascending index order, so a
     single cursor per tool yields the exact same first-unused match. */
  const resultsByTool = new Map<string, number[]>();
  for (const entry of results) {
    const tool = entry.event.tool ?? "";
    const queue = resultsByTool.get(tool);
    if (queue) queue.push(entry.index);
    else resultsByTool.set(tool, [entry.index]);
  }
  const cursorByTool = new Map<string, number>();

  for (const { event: call, index: callIndex } of indexed) {
    if (call.event !== "tool_call") continue;
    const tool = call.tool ?? "";
    const queue = resultsByTool.get(tool) ?? [];
    let cursor = cursorByTool.get(tool) ?? 0;
    while (
      cursor < queue.length &&
      (usedResults.has(queue[cursor]) || queue[cursor] <= callIndex)
    ) {
      cursor += 1;
    }
    const resultIndex = cursor < queue.length ? queue[cursor] : -1;
    if (resultIndex >= 0) {
      usedResults.add(resultIndex);
      cursorByTool.set(tool, cursor + 1);
    }
    const match = resultIndex >= 0 ? indexed[resultIndex] : undefined;
    const resultText = match?.event.result_summary ?? "";
    const state: ToolState = match
      ? looksLikeFailure(resultText)
        ? "failed"
        : "success"
      : active
        ? "running"
        : "pending";
    items.push({
      key: `tool-${call.id ?? callIndex}`,
      kind: "tool",
      ts: parseTs(call.ts),
      order: order++,
      tool: {
        tool: call.tool ?? "tool",
        args: call.args_summary ?? "",
        result: resultText,
        state,
      },
    });
  }

  for (const entry of results) {
    if (usedResults.has(entry.index)) continue;
    const result = entry.event;
    items.push({
      key: `tool-result-${result.id ?? entry.index}`,
      kind: "tool",
      ts: parseTs(result.ts),
      order: order++,
      tool: {
        tool: result.tool ?? "tool",
        args: "",
        result: result.result_summary ?? "",
        state: looksLikeFailure(result.result_summary) ? "failed" : "success",
      },
    });
  }

  const seenApprovals = new Set<string>();
  for (const approval of approvals) {
    if (seenApprovals.has(approval.id)) continue;
    seenApprovals.add(approval.id);
    items.push({
      key: `approval-${approval.id}`,
      kind: "approval",
      ts: parseTs(approval.ts),
      order: order++,
      approval,
    });
  }

  for (const { event, index } of indexed) {
    if (event.event === "recon_start") {
      items.push({
        key: `sys-recon-start-${event.id ?? index}`,
        kind: "system",
        ts: parseTs(event.ts),
        order: order++,
        label: "侦察开始",
        text: event.args_summary ?? event.result_summary ?? "开始确定性侦察…",
      });
    } else if (event.event === "recon_result") {
      items.push({
        key: `sys-recon-result-${event.id ?? index}`,
        kind: "system",
        ts: parseTs(event.ts),
        order: order++,
        label: "侦察结果",
        text: event.result_summary ?? event.args_summary ?? "侦察完成",
      });
    } else if (event.event === "run_end") {
      items.push({
        key: `sys-run-end-${event.id ?? index}`,
        kind: "system",
        ts: parseTs(event.ts),
        order: order++,
        label: "运行结束",
        text: describeRunEnd(event),
      });
    } else if (event.event === "team_start") {
      items.push({
        key: `team-start-${event.id ?? index}`,
        kind: "team",
        ts: parseTs(event.ts),
        order: order++,
        team: {
          variant: "start",
          args: event.args_summary ?? "",
          members: parseTeamMembers(event.result_summary),
        },
      });
    } else if (event.event === "team_result") {
      items.push({
        key: `team-result-${event.id ?? index}`,
        kind: "team",
        ts: parseTs(event.ts),
        order: order++,
        team: {
          variant: "result",
          role: event.tool ?? undefined,
          args: event.args_summary ?? "",
          result: event.result_summary ?? "",
        },
      });
    } else if (event.event === "team_synthesis") {
      items.push({
        key: `team-synthesis-${event.id ?? index}`,
        kind: "team",
        ts: parseTs(event.ts),
        order: order++,
        team: {
          variant: "synthesis",
          args: event.args_summary ?? "",
          result: event.result_summary ?? "",
        },
      });
    } else if (event.event === "session_policy_updated") {
      /* 0.6.3 live policy change: keep a compact, non-blocking timeline note. */
      items.push({
        key: `sys-policy-${event.id ?? index}`,
        kind: "system",
        ts: parseTs(event.ts),
        order: order++,
        label: "权限范围",
        text: "权限或范围已更新",
      });
    }
  }

  items.sort((left, right) => left.ts - right.ts || left.order - right.order);
  return items;
}

const MessageBubble = memo(function MessageBubble({ message }: { message: ChatMessage }) {
  if (message.role === "system" || message.kind === "notice") {
    return (
      <div className="chat-system" role="note">
        <span className="chat-system__label">系统</span>
        <div className="chat-system__text">{message.content}</div>
      </div>
    );
  }
  const isUser = message.role === "user";
  return (
    <div className={`chat-row ${isUser ? "chat-row--user" : "chat-row--assistant"}`}>
      {!isUser ? (
        <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
          <Icon name="bot" size={20} />
        </span>
      ) : null}
      <div className="chat-bubble-wrap">
        <div
          className={`chat-bubble ${
            isUser ? "chat-bubble--user" : "chat-bubble--assistant"
          }${message.kind === "final" ? " chat-bubble--final" : ""}`}
        >
          {message.kind === "final" ? (
            <span className="chat-bubble__tag">最终回复</span>
          ) : null}
          <div className="chat-bubble__content">{message.content}</div>
        </div>
        <div className="chat-meta">
          <span>{isUser ? "你" : "Agent"}</span>
          <time dateTime={message.ts || undefined}>{formatTime(message.ts)}</time>
        </div>
      </div>
      {isUser ? (
        <span className="chat-avatar chat-avatar--user" aria-hidden="true">
          <Icon name="user" size={20} />
        </span>
      ) : null}
    </div>
  );
});

const ToolCallCard = memo(function ToolCallCard({ tool }: { tool: ToolItemData }) {
  const argsPreview = tool.args.replace(/\s+/g, " ").slice(0, 72);
  return (
    <details className={`tool-card tool-card--${tool.state}`}>
      <summary className="tool-card__summary">
        <span className="tool-card__icon" aria-hidden="true">
          <Icon name="tools" size={18} />
        </span>
        <span className="tool-card__name" title={tool.tool}>
          {toolDisplayName(tool.tool)}
          {toolDisplayName(tool.tool) !== tool.tool ? (
            <span className="term-en">{tool.tool}</span>
          ) : null}
        </span>
        <span className={`pill tool-card__state tool-card__state--${tool.state}`}>
          {tool.state === "running" ? (
            <span className="spinner spinner--xs" aria-hidden="true" />
          ) : null}
          {TOOL_STATE_LABELS[tool.state]}
        </span>
        {argsPreview ? (
          <span className="tool-card__preview">{argsPreview}</span>
        ) : null}
        <Icon name="chevron" size={16} className="tool-card__chevron" />
      </summary>
      <div className="tool-card__body">
        {tool.args ? (
          <div className="tool-card__section">
            <span className="tool-card__label">调用参数</span>
            <pre>{tool.args}</pre>
          </div>
        ) : null}
        {tool.result ? (
          <div className="tool-card__section">
            <span className="tool-card__label">返回结果</span>
            <pre>{tool.result}</pre>
          </div>
        ) : (
          <p className="tool-card__waiting">
            {tool.state === "running"
              ? "等待工具返回…"
              : "该工具调用没有返回结果。"}
          </p>
        )}
      </div>
    </details>
  );
});

const TeamCard = memo(function TeamCard({ team }: { team: TeamItemData }) {
  if (team.variant === "start") {
    return (
      <section className="team-card team-card--start" aria-label="团队会诊开始">
        <div className="team-card__head">
          <Icon name="team" size={18} className="team-card__icon" />
          <h3>团队会诊开始</h3>
          <span className="pill pill--accent">{TEAM_ROLE_PILL}</span>
        </div>
        {team.args ? <p className="team-card__sub">{team.args}</p> : null}
        {team.members && team.members.length ? (
          <div className="chips chips--tight">
            {team.members.map((member, index) => (
              <span
                className="chip"
                key={`${member.role}-${index}`}
                title={member.note}
              >
                {member.role}
              </span>
            ))}
          </div>
        ) : (
          <div className="chips chips--tight">
            {["侦察员 · 侦察面", "渗透测试员 · 利用与漏洞假设", "复核员 · 证据与风险复核"].map(
              (role) => (
                <span className="chip" key={role}>
                  {role}
                </span>
              ),
            )}
          </div>
        )}
      </section>
    );
  }

  const isSynthesis = team.variant === "synthesis";
  const title = isSynthesis ? "综合会诊" : teamRoleLabel(team.role);
  const summary = parseTeamSummary(team.result);
  const empty =
    !summary.assessment &&
    summary.findings.length === 0 &&
    summary.actions.length === 0 &&
    summary.gaps.length === 0 &&
    summary.extras.length === 0;

  return (
    <section
      className={`team-card team-card--${team.variant}`}
      aria-label={title}
    >
      <div className="team-card__head">
        <Icon name="team" size={18} className="team-card__icon" />
        <h3>{title}</h3>
        <span className={`pill ${isSynthesis ? "pill--ok" : "pill--accent"}`}>
          {isSynthesis ? "综合建议" : "专家角色"}
        </span>
      </div>
      {summary.assessment ? (
        <div className="team-card__section">
          <span className="team-card__label">
            {isSynthesis ? "综合摘要" : "评估摘要"}
          </span>
          <p className="team-card__text">{summary.assessment}</p>
        </div>
      ) : null}
      {summary.findings.length ? (
        <div className="team-card__section">
          <span className="team-card__label">发现</span>
          <ul className="team-card__list">
            {summary.findings.map((item, index) => (
              <li key={`finding-${index}`}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {summary.actions.length ? (
        <div className="team-card__section">
          <span className="team-card__label">
            {isSynthesis ? "优先级建议" : "建议行动"}
          </span>
          <ol className="team-card__list">
            {summary.actions.map((item, index) => (
              <li key={`action-${index}`}>{item}</li>
            ))}
          </ol>
        </div>
      ) : null}
      {summary.gaps.length ? (
        <div className="team-card__section">
          <span className="team-card__label">证据缺口</span>
          <ul className="team-card__list">
            {summary.gaps.map((item, index) => (
              <li key={`gap-${index}`}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {summary.extras.length ? (
        <div className="team-card__section">
          {summary.extras.map((extra, index) => (
            <p className="team-card__text" key={`${extra.label}-${index}`}>
              <strong>{extra.label}：</strong>
              {extra.text}
            </p>
          ))}
        </div>
      ) : null}
      {empty ? (
        <p className="team-card__sub">{team.result || "（无返回内容）"}</p>
      ) : null}
    </section>
  );
});

export const ChatPanel = memo(forwardRef<ChatPanelHandle, ChatPanelProps>(
  function ChatPanel(
    {
      session,
      events,
      sseState,
      approvals,
      onDecideApproval,
      onFollowUp,
      onRefresh,
      onSessionUpdated,
      drawerOpen = true,
      onClose,
    },
    ref,
  ) {
    const [input, setInput] = useState("");
    const [sending, setSending] = useState(false);
    const sendingRef = useRef(false);
    const [composerError, setComposerError] = useState("");
    const [flash, setFlash] = useState<{ kind: "ok" | "info"; text: string } | null>(
      null,
    );
    const textareaRef = useRef<HTMLTextAreaElement>(null);
    const scrollRef = useRef<HTMLDivElement>(null);
    const stickRef = useRef(true);
    const [showJump, setShowJump] = useState(false);
    const [localReasoning, setLocalReasoning] = useState<ReasoningEffort>(
      session.reasoning_effort ?? "auto",
    );
    const [localTeam, setLocalTeam] = useState<boolean>(
      Boolean(session.team_enabled),
    );
    const [controlBusy, setControlBusy] = useState<"" | "reasoning" | "team">("");
    const [controlError, setControlError] = useState("");
    const [controlNotice, setControlNotice] = useState("");
    const [announcement, setAnnouncement] = useState("");

    const isTerminal = TERMINAL_STATUSES.has(session.status);
    const active = !isTerminal;
    const permissionMode = sessionPermissionMode(session);
    const isQa = permissionMode === "qa";

    useEffect(() => {
      setLocalReasoning(session.reasoning_effort ?? "auto");
    }, [session.id, session.reasoning_effort]);

    useEffect(() => {
      setLocalTeam(isQa ? false : Boolean(session.team_enabled));
    }, [session.id, session.team_enabled, isQa]);

    useEffect(() => {
      setControlError("");
      setControlNotice("");
      setControlBusy("");
    }, [session.id]);

    const patchSessionControl = useCallback(
      async (
        kind: "reasoning" | "team",
        patch: SessionPatch,
        previous: ReasoningEffort | boolean,
      ) => {
        if (controlBusy) return;
        setControlBusy(kind);
        setControlError("");
        setControlNotice("");
        try {
          const updated = await api.patchSession(session.id, patch);
          onSessionUpdated?.({ ...session, ...updated });
          if (kind === "reasoning") {
            setLocalReasoning(
              updated.reasoning_effort ?? patch.reasoning_effort ?? "auto",
            );
          } else {
            setLocalTeam(Boolean(updated.team_enabled ?? patch.team_enabled));
          }
          setControlNotice(
            !isTerminal
              ? "已保存，下一轮生效（运行中的会话将在下一次 LLM 调用使用新设置）"
              : "已保存",
          );
        } catch (reason) {
          if (kind === "reasoning") {
            setLocalReasoning(previous as ReasoningEffort);
          } else {
            setLocalTeam(Boolean(previous));
          }
          setControlError(errorMessage(reason, "保存会话设置失败"));
        } finally {
          setControlBusy("");
        }
      },
      [controlBusy, isTerminal, onSessionUpdated, session],
    );

    const handleReasoningChange = (next: ReasoningEffort) => {
      const previous = localReasoning;
      if (next === previous || controlBusy) return;
      setLocalReasoning(next);
      void patchSessionControl("reasoning", { reasoning_effort: next }, previous);
    };

    const handleTeamChange = (next: boolean) => {
      if (isQa) return;
      const previous = localTeam;
      if (next === previous || controlBusy) return;
      setLocalTeam(next);
      void patchSessionControl("team", { team_enabled: next }, previous);
    };
    const pendingApprovals = useMemo(
      () => approvals.filter((item) => item.status === "pending"),
      [approvals],
    );
    const announcedRef = useRef<{
      sessionId: string;
      messages: number;
      pending: number;
      lastId: string | null;
    }>({
      sessionId: session.id,
      messages: session.messages?.length ?? 0,
      pending: pendingApprovals.length,
      lastId: null,
    });
    useEffect(() => {
      const messages = session.messages ?? [];
      const last = messages.length ? messages[messages.length - 1] : null;
      const previous = announcedRef.current;
      if (previous.sessionId !== session.id) {
        announcedRef.current = {
          sessionId: session.id,
          messages: messages.length,
          pending: pendingApprovals.length,
          lastId: last?.id ?? null,
        };
        setAnnouncement("");
        return;
      }
      if (messages.length > previous.messages && last && last.id !== previous.lastId) {
        const prefix = last.role === "user" ? "已提问" : "新回复";
        setAnnouncement(`${prefix}：${last.content.slice(0, 100)}`);
      } else if (pendingApprovals.length > previous.pending) {
        const latest = pendingApprovals[pendingApprovals.length - 1];
        setAnnouncement(`等待审批：${latest.tool}`);
      }
      announcedRef.current = {
        sessionId: session.id,
        messages: messages.length,
        pending: pendingApprovals.length,
        lastId: last?.id ?? previous.lastId,
      };
    }, [session.id, session.messages, pendingApprovals]);
    const timeline = useMemo(
      () => buildTimeline(session, events, approvals),
      [session, events, approvals],
    );
    const lastEvent = events.length ? events[events.length - 1] : null;
    const shownSse: SseState = isTerminal ? "ended" : sseState;

    const scrollToBottom = useCallback((behavior: ScrollBehavior = "auto") => {
      const element = scrollRef.current;
      if (element) element.scrollTo({ top: element.scrollHeight, behavior });
      stickRef.current = true;
      setShowJump(false);
    }, []);

    useLayoutEffect(() => {
      if (!stickRef.current) return;
      const element = scrollRef.current;
      if (element) element.scrollTop = element.scrollHeight;
    }, [timeline.length, session.id]);

    useEffect(() => {
      stickRef.current = true;
      setShowJump(false);
      const element = scrollRef.current;
      if (element) element.scrollTop = element.scrollHeight;
    }, [session.id]);

    /* Opening the drawer (or a new pending approval arriving) must reveal the
       newest messages and the approval card, even if the user had scrolled up. */
    useEffect(() => {
      if (!drawerOpen) return;
      const element = scrollRef.current;
      if (!element) return;
      stickRef.current = true;
      const frame = window.requestAnimationFrame(() => {
        element.scrollTop = element.scrollHeight;
        setShowJump(false);
      });
      return () => window.cancelAnimationFrame(frame);
    }, [drawerOpen, pendingApprovals.length, session.id]);

    useEffect(() => {
      const element = textareaRef.current;
      if (!element) return;
      element.style.height = "auto";
      element.style.height = `${Math.min(element.scrollHeight, 190)}px`;
    }, [input]);

    useEffect(() => {
      if (!flash) return;
      const timer = window.setTimeout(() => setFlash(null), 5000);
      return () => window.clearTimeout(timer);
    }, [flash]);

    const send = useCallback(
      async (raw: string) => {
        const content = raw.trim();
        if (!content || sendingRef.current) return;
        sendingRef.current = true;
        setSending(true);
        setComposerError("");
        stickRef.current = true;
        try {
          const response = await api.sendMessage(session.id, content);
          if (
            response.follow_up &&
            response.session &&
            response.session.id !== session.id
          ) {
            setInput("");
            onFollowUp(response.session);
            return;
          }
          setInput("");
          const qaResponse =
            isQa ||
            response.answer !== undefined ||
            sessionPermissionMode(response.session) === "qa";
          if (qaResponse) {
            // Read-only Q&A answers stay in the same session (no follow-up).
            if (response.session && response.session.id === session.id) {
              onSessionUpdated?.(response.session);
            }
            setFlash({ kind: "ok", text: "已回答。" });
            onRefresh();
            return;
          }
          if (response.queued) {
            setFlash({
              kind: "info",
              text: "消息已发送并进入排队，将在下一规划轮生效。",
            });
          } else {
            setFlash({ kind: "ok", text: "消息已发送。" });
          }
          onRefresh();
        } catch (reason) {
          setComposerError(errorMessage(reason, "发送消息失败"));
        } finally {
          sendingRef.current = false;
          setSending(false);
        }
      },
      [isQa, onFollowUp, onRefresh, onSessionUpdated, session.id],
    );

    useImperativeHandle(
      ref,
      () => ({
        send: (content: string) => {
          void send(content);
        },
        focusInput: () => textareaRef.current?.focus(),
      }),
      [send],
    );

    const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
      if (event.key === "Enter" && !event.shiftKey) {
        if (event.nativeEvent.isComposing) return;
        event.preventDefault();
        void send(input);
      }
    };

    const handleScroll = () => {
      const element = scrollRef.current;
      if (!element) return;
      const distance = element.scrollHeight - element.scrollTop - element.clientHeight;
      stickRef.current = distance < 140;
      setShowJump(distance > 320);
    };

    const activityText = pendingApprovals.length
      ? `等待审批：${pendingApprovals[0].tool}`
      : session.status === "stopping"
        ? "正在停止会话…"
        : lastEvent
          ? `正在执行：${EVENT_LABELS[lastEvent.event] ?? `处理中（${lastEvent.event}）`}`
          : "Agent 正在启动…";

    const placeholder = isQa
      ? "输入问题，例如：目前有哪些高优先级发现？"
      : active
        ? "输入指令；运行中发送会排队，在下一规划轮生效…"
        : "输入新指令，将自动创建续跑会话并切换…";
    const hintText = isQa
      ? "Enter 发送 · Shift+Enter 换行 · 只读回答，不调用工具、不访问目标"
      : active
        ? "Enter 发送 · Shift+Enter 换行 · 运行中消息自动排队"
        : "Enter 发送 · Shift+Enter 换行 · 会话已结束，发送会自动续跑并切换到新会话";

    const suggestions = isQa
      ? ["总结最高优先级的发现", "这些发现有哪些证据支持？", "下一步建议检测什么？"]
      : [
          "先对目标做一轮侦察，列出开放服务与入口",
          "总结目前的发现与证据",
          "下一步应该检测什么？",
        ];

    return (
      <aside className="chat-panel" aria-label="Agent 对话">
        <header className="chat-head">
          <div className="chat-head__row">
            <div className="chat-head__title">
              <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
                <Icon name="bot" size={20} />
              </span>
              <div className="chat-head__titles">
                <h2>
                  <span>Agent 对话</span>
                  {localTeam ? (
                    <span className="pill pill--team chat-head__team-badge">
                      团队协作
                    </span>
                  ) : null}
                </h2>
                <p>
                  {isQa ? (
                    <>只读问答{session.parent_session_id ? " · 分叉" : ""}</>
                  ) : (
                    <>
                      {session.mode === "live" ? "实时检测" : "模拟演示"} ·{" "}
                      {isTerminal
                        ? "已结束"
                        : session.status === "running"
                          ? "运行中"
                          : session.status === "stopping"
                            ? "正在停止"
                            : "进行中"}
                      {session.parent_session_id ? " · 续跑" : ""}
                    </>
                  )}
                </p>
              </div>
            </div>
            <div className="chat-head__controls">
              <label className="chat-control" htmlFor="chat-reasoning-effort">
                <span>推理等级</span>
                <select
                  id="chat-reasoning-effort"
                  value={localReasoning}
                  onChange={(event) =>
                    handleReasoningChange(event.target.value as ReasoningEffort)
                  }
                  disabled={controlBusy !== ""}
                  aria-label="推理等级"
                >
                  <option value="auto">自动</option>
                  <option value="low">低</option>
                  <option value="medium">中</option>
                  <option value="high">高</option>
                </select>
              </label>
              {!isQa ? (
                <label
                  className={`chat-toggle${localTeam ? " is-on" : ""}`}
                  htmlFor="chat-team-enabled"
                  title="第一轮规划前并行运行侦察员 / 渗透测试员 / 复核员团队会诊（仅实时会话）"
                >
                  <input
                    id="chat-team-enabled"
                    type="checkbox"
                    checked={localTeam}
                    onChange={(event) => handleTeamChange(event.target.checked)}
                    disabled={controlBusy !== ""}
                  />
                  <Icon name="team" size={16} />
                  <span>团队协作</span>
                </label>
              ) : null}
              {controlBusy ? (
                <span className="chat-control__saving" role="status">
                  <span className="spinner spinner--xs" aria-hidden="true" />
                  正在保存…
                </span>
              ) : null}
            </div>
            <div className="chat-head__aside">
              {isQa ? (
                <span className="pill pill--perm-qa" title="仅问答不启动执行线程，不连接事件流">
                  只读
                </span>
              ) : (
                <span
                  className={`conn conn--${shownSse}`}
                  role="status"
                  title="实时连接状态"
                >
                  <span className="conn__dot" aria-hidden="true" />
                  {CONN_LABELS[shownSse]}
                </span>
              )}
              {onClose ? (
                <button
                  type="button"
                  className="icon-btn chat-head__close"
                  onClick={onClose}
                  aria-label="收起对话面板"
                  title="收起对话面板"
                >
                  <Icon name="close" size={18} />
                </button>
              ) : null}
            </div>
          </div>
          {controlError ? (
            <p className="form-error chat-control__error" role="alert">
              {controlError}
            </p>
          ) : null}
          {controlNotice ? (
            <p className="chat-control__notice" role="status" aria-live="polite">
              {controlNotice}
            </p>
          ) : null}
        </header>

        {isQa ? (
          <p className="chat-readonly-banner" role="note">
            <Icon name="book" size={16} />
            仅问答：只读回答，不调用工具、不访问目标。
          </p>
        ) : null}

        <div
          className="sr-only"
          role="status"
          aria-live="polite"
          aria-atomic="true"
        >
          {announcement}
        </div>

        <div
          className="chat-scroll"
          ref={scrollRef}
          onScroll={handleScroll}
          role="log"
          aria-live="off"
          aria-label="对话消息列表"
        >
          {timeline.length === 0 && !active ? (
            <div className="chat-empty">
              <span className="chat-empty__icon" aria-hidden="true">
                <Icon name="bot" size={30} />
              </span>
              <h3>{isQa ? "开始只读问答" : "还没有对话记录"}</h3>
              <p>
                {isQa
                  ? "基于项目、历史会话、报告与资产记录回答。可直接提问或选择示例问题。"
                  : "在下方输入指令开始与 Agent 对话，或点击气泡上的快捷命令。"}
              </p>
              <div className="chat-suggestions">
                {suggestions.map((text) => (
                  <button
                    key={text}
                    type="button"
                    className="chip-btn"
                    onClick={() => void send(text)}
                    disabled={sending}
                  >
                    {text}
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          {timeline.map((item) => {
            if (item.kind === "message") {
              return <MessageBubble key={item.key} message={item.message} />;
            }
            if (item.kind === "tool") {
              return <ToolCallCard key={item.key} tool={item.tool} />;
            }
            if (item.kind === "approval") {
              return (
                <ApprovalCard
                  key={item.key}
                  approval={item.approval}
                  onDecideApproval={onDecideApproval}
                />
              );
            }
            if (item.kind === "team") {
              return <TeamCard key={item.key} team={item.team} />;
            }
            return (
              <div className="chat-system chat-system--event" role="note" key={item.key}>
                <span className="chat-system__label">{item.label}</span>
                <div className="chat-system__text">{item.text}</div>
              </div>
            );
          })}

          {active ? (
            <div className="chat-typing" role="status" aria-live="polite">
              <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
                <Icon name="bot" size={20} />
              </span>
              <div className="chat-typing__bubble">
                <span className="typing-dots" aria-hidden="true">
                  <i />
                  <i />
                  <i />
                </span>
                <span>{activityText}</span>
              </div>
            </div>
          ) : null}

          {isQa && sending ? (
            <div className="chat-typing" role="status" aria-live="polite">
              <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
                <Icon name="bot" size={20} />
              </span>
              <div className="chat-typing__bubble">
                <span className="typing-dots" aria-hidden="true">
                  <i />
                  <i />
                  <i />
                </span>
                <span>正在整理回答…</span>
              </div>
            </div>
          ) : null}
        </div>

        {showJump ? (
          <button
            type="button"
            className="chat-jump"
            onClick={() => scrollToBottom("smooth")}
          >
            <Icon name="chevron" size={16} />
            回到底部
          </button>
        ) : null}

        <form
          className="composer"
          onSubmit={(event) => {
            event.preventDefault();
            void send(input);
          }}
        >
          {pendingApprovals.length > 0 ? (
            <div className="composer__notice" role="status">
              <Icon name="shield" size={18} />
              有 {pendingApprovals.length} 个工具调用等待审批，请先在上方卡片选择允许或拒绝。
            </div>
          ) : null}
          {flash ? (
            <div className={`composer__flash composer__flash--${flash.kind}`} role="status">
              {flash.text}
            </div>
          ) : null}
          {composerError ? (
            <p className="form-error" role="alert">
              {composerError}
            </p>
          ) : null}
          <div className="composer__box">
            <textarea
              ref={textareaRef}
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={handleKeyDown}
              rows={1}
              placeholder={placeholder}
              aria-label={isQa ? "输入只读问答问题" : "给 Agent 发送消息"}
            />
            <button
              type="submit"
              className="btn btn--primary composer__send"
              disabled={sending || !input.trim()}
              aria-busy={sending}
              aria-label={isQa ? "提交问题" : "发送消息"}
            >
              {sending ? (
                <Spinner />
              ) : (
                <Icon name="send" size={20} />
              )}
              {sending ? (isQa ? "思考中" : "发送中") : isQa ? "提问" : "发送"}
            </button>
          </div>
          <p className="composer__hint">{hintText}</p>
        </form>
      </aside>
    );
  }),
);
