import {
  forwardRef,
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
  type SessionRecord,
  type SseState,
} from "../api";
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

type TimelineItem =
  | { key: string; kind: "message"; ts: number; order: number; message: ChatMessage }
  | { key: string; kind: "tool"; ts: number; order: number; tool: ToolItemData }
  | { key: string; kind: "approval"; ts: number; order: number; approval: ApprovalItem }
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
  pending: "未完成",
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
        parts.push(String(record.stop_reason));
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

  for (const { event: call, index: callIndex } of indexed) {
    if (call.event !== "tool_call") continue;
    const match = results.find(
      (entry) =>
        !usedResults.has(entry.index) &&
        entry.index > callIndex &&
        (entry.event.tool ?? "") === (call.tool ?? ""),
    );
    if (match) usedResults.add(match.index);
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
        label: "Recon 开始",
        text: event.args_summary ?? event.result_summary ?? "开始确定性侦察…",
      });
    } else if (event.event === "recon_result") {
      items.push({
        key: `sys-recon-result-${event.id ?? index}`,
        kind: "system",
        ts: parseTs(event.ts),
        order: order++,
        label: "Recon 结果",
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
    }
  }

  items.sort((left, right) => left.ts - right.ts || left.order - right.order);
  return items;
}

function MessageBubble({ message }: { message: ChatMessage }) {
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
          <time>{formatTime(message.ts)}</time>
        </div>
      </div>
      {isUser ? (
        <span className="chat-avatar chat-avatar--user" aria-hidden="true">
          <Icon name="user" size={20} />
        </span>
      ) : null}
    </div>
  );
}

function ToolCallCard({ tool }: { tool: ToolItemData }) {
  const argsPreview = tool.args.replace(/\s+/g, " ").slice(0, 72);
  return (
    <details className={`tool-card tool-card--${tool.state}`}>
      <summary className="tool-card__summary">
        <span className="tool-card__icon" aria-hidden="true">
          <Icon name="tools" size={18} />
        </span>
        <span className="tool-card__name">{tool.tool}</span>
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
}

export const ChatPanel = forwardRef<ChatPanelHandle, ChatPanelProps>(
  function ChatPanel(
    {
      session,
      events,
      sseState,
      approvals,
      onDecideApproval,
      onFollowUp,
      onRefresh,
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

    const isTerminal = TERMINAL_STATUSES.has(session.status);
    const active = !isTerminal;
    const pendingApprovals = useMemo(
      () => approvals.filter((item) => item.status === "pending"),
      [approvals],
    );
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
      [onFollowUp, onRefresh, session.id],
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
          ? `正在执行：${EVENT_LABELS[lastEvent.event] ?? lastEvent.event}`
          : "Agent 正在启动…";

    const placeholder = active
      ? "输入指令；运行中发送会排队，在下一规划轮生效…"
      : "输入新指令，将自动创建续跑会话并切换…";
    const hintText = active
      ? "Enter 发送 · Shift+Enter 换行 · 运行中消息自动排队"
      : "Enter 发送 · Shift+Enter 换行 · 会话已结束，发送会自动续跑并切换到新会话";

    const suggestions = [
      "先对目标做一轮侦察，列出开放服务与入口",
      "总结目前的发现与证据",
      "下一步应该检测什么？",
    ];

    return (
      <aside className="chat-panel" aria-label="Agent 对话">
        <header className="chat-head">
          <div className="chat-head__title">
            <span className="chat-avatar chat-avatar--agent" aria-hidden="true">
              <Icon name="bot" size={22} />
            </span>
            <div>
              <h2>Agent 对话</h2>
              <p>
                {session.mode === "live" ? "实时检测" : "模拟演示"} ·{" "}
                {isTerminal ? "会话已结束" : "会话进行中"}
                {session.parent_session_id ? " · 续跑" : ""}
              </p>
            </div>
          </div>
          <span
            className={`conn conn--${shownSse}`}
            role="status"
            title="SSE 实时连接状态"
          >
            <span className="conn__dot" aria-hidden="true" />
            {CONN_LABELS[shownSse]}
          </span>
        </header>

        <div
          className="chat-scroll"
          ref={scrollRef}
          onScroll={handleScroll}
          aria-live="polite"
          aria-label="对话消息列表"
        >
          {timeline.length === 0 && !active ? (
            <div className="chat-empty">
              <span className="chat-empty__icon" aria-hidden="true">
                <Icon name="bot" size={30} />
              </span>
              <h3>还没有对话记录</h3>
              <p>
                在下方输入指令开始与 Agent 对话，或点击中间资产气泡上的快捷命令。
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
                  onDecide={(decision, reason) =>
                    onDecideApproval(item.approval.id, decision, reason)
                  }
                />
              );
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
              aria-label="给 Agent 发送消息"
            />
            <button
              type="submit"
              className="btn btn--primary composer__send"
              disabled={sending || !input.trim()}
              aria-busy={sending}
              aria-label="发送消息"
            >
              {sending ? (
                <Spinner />
              ) : (
                <Icon name="send" size={20} />
              )}
              {sending ? "发送中" : "发送"}
            </button>
          </div>
          <p className="composer__hint">{hintText}</p>
        </form>
      </aside>
    );
  },
);
