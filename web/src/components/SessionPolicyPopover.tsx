import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import {
  api,
  type PermissionMode,
  type SessionPatch,
  type SessionRecord,
} from "../api";
import {
  PERMISSION_MODE_META,
  sessionPermissionMode,
} from "../labels";
import { Icon, TERMINAL_STATUSES, errorMessage } from "./ui";

const PERMISSION_ORDER: PermissionMode[] = ["qa", "sandbox", "full"];
const MAX_SCOPE_ITEMS = 100;
const MAX_SCOPE_ITEM_LENGTH = 512;

/** Trim, drop empties and de-duplicate case-insensitively (first spelling kept). */
export function normalizeScopeList(value: unknown): string[] {
  const raw: unknown[] = Array.isArray(value)
    ? value
    : typeof value === "string"
      ? value.split(/[\n,，;；]+/)
      : [];
  const seen = new Set<string>();
  const result: string[] = [];
  for (const item of raw) {
    if (typeof item !== "string") continue;
    const trimmed = item.trim();
    if (!trimmed) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(trimmed);
  }
  return result;
}

function sameScope(left: string[], right: string[]): boolean {
  if (left.length !== right.length) return false;
  const rightSet = new Set(right.map((item) => item.toLowerCase()));
  return left.every((item) => rightSet.has(item.toLowerCase()));
}

/** Split free-form input on newlines / commas / semicolons into scope entries. */
export function parseScopeTokens(raw: string): string[] {
  return raw
    .split(/[\n,，;；]+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

interface ScopeCommitResult {
  list: string[];
  error: string;
}

/** Apply pending input to the chip list; reports the first validation problem. */
export function addScopeTokens(existing: string[], raw: string): ScopeCommitResult {
  const list = [...existing];
  const seen = new Set(list.map((item) => item.toLowerCase()));
  for (const token of parseScopeTokens(raw)) {
    if (token.length > MAX_SCOPE_ITEM_LENGTH) {
      return {
        list,
        error: `单条检测范围最多 ${MAX_SCOPE_ITEM_LENGTH} 个字符`,
      };
    }
    const key = token.toLowerCase();
    if (seen.has(key)) continue;
    if (list.length >= MAX_SCOPE_ITEMS) {
      return { list, error: `检测范围最多添加 ${MAX_SCOPE_ITEMS} 项` };
    }
    seen.add(key);
    list.push(token);
  }
  return { list, error: "" };
}

export interface SessionPolicyPopoverProps {
  open: boolean;
  session: SessionRecord;
  /** Project scope shown as fallback when the session snapshot carries none. */
  fallbackScope?: string[];
  anchorRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  onUpdated: (next: SessionRecord) => void;
}

interface PopoverPosition {
  left: number;
  top: number;
  width: number;
  maxHeight: number;
}

const POPOVER_WIDTH = 460;
const VIEWPORT_MARGIN = 12;

function computePosition(anchor: HTMLElement | null): PopoverPosition {
  const viewportWidth = window.innerWidth || 1280;
  const viewportHeight = window.innerHeight || 720;
  const width = Math.min(POPOVER_WIDTH, viewportWidth - VIEWPORT_MARGIN * 2);
  if (!anchor) {
    return {
      left: Math.max(VIEWPORT_MARGIN, (viewportWidth - width) / 2),
      top: 76,
      width,
      maxHeight: Math.max(240, viewportHeight - 96),
    };
  }
  const rect = anchor.getBoundingClientRect();
  if (viewportWidth <= 560) {
    const top = Math.max(VIEWPORT_MARGIN, rect.bottom + 8);
    return {
      left: 10,
      top,
      width: viewportWidth - 20,
      maxHeight: Math.max(240, viewportHeight - top - 10),
    };
  }
  let left = rect.left;
  if (left + width > viewportWidth - VIEWPORT_MARGIN) {
    left = viewportWidth - width - VIEWPORT_MARGIN;
  }
  left = Math.max(VIEWPORT_MARGIN, left);
  let top = rect.bottom + 8;
  let maxHeight = viewportHeight - top - VIEWPORT_MARGIN;
  if (maxHeight < 360) {
    const above = rect.top - 8 - VIEWPORT_MARGIN;
    if (above > maxHeight) {
      maxHeight = Math.min(above, 640);
      top = rect.top - 8 - maxHeight;
    }
  }
  return {
    left,
    top: Math.max(VIEWPORT_MARGIN, top),
    width,
    maxHeight: Math.max(240, Math.min(maxHeight, viewportHeight - VIEWPORT_MARGIN * 2)),
  };
}

export function SessionPolicyPopover({
  open,
  session,
  fallbackScope,
  anchorRef,
  onClose,
  onUpdated,
}: SessionPolicyPopoverProps) {
  const titleId = useId();
  const descId = useId();
  const modeGroupName = useId();
  const scopeInputId = useId();
  const scopeErrorId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  const restoreFocusRef = useRef(false);
  onCloseRef.current = onClose;

  const currentMode = sessionPermissionMode(session);
  const isQa = currentMode === "qa";
  const currentScope = useMemo(
    () => normalizeScopeList(session.scope ?? fallbackScope ?? []),
    [session.scope, fallbackScope],
  );
  const inheritedScope = session.scope === undefined && currentScope.length > 0;

  const [modeDraft, setModeDraft] = useState<PermissionMode>(currentMode);
  const [scopeDraft, setScopeDraft] = useState<string[]>(currentScope);
  const [scopeInput, setScopeInput] = useState("");
  const [confirmingFull, setConfirmingFull] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [inputError, setInputError] = useState("");
  const [position, setPosition] = useState<PopoverPosition | null>(null);

  const modeChanged = modeDraft !== currentMode;
  const scopeDirty = !sameScope(scopeDraft, currentScope);
  const hasPendingInput = parseScopeTokens(scopeInput).length > 0;
  const dirty = modeChanged || scopeDirty || hasPendingInput;
  const running = !isQa && !TERMINAL_STATUSES.has(session.status);

  /* Reset drafts each time the popover opens, and on session switches. */
  useEffect(() => {
    if (!open) {
      setConfirmingFull(false);
      setBusy(false);
      setError("");
      setNotice("");
      setInputError("");
      setScopeInput("");
      return;
    }
    setModeDraft(currentMode);
    setScopeDraft(normalizeScopeList(session.scope ?? fallbackScope ?? []));
    setScopeInput("");
    setConfirmingFull(false);
    setBusy(false);
    setError("");
    setNotice("");
    setInputError("");
    // Only re-seed when the popover opens or the session changes; live
    // updates while open are handled by the sync effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, session.id]);

  /* Follow live session updates (e.g. SSE reload) unless the user is editing. */
  const currentScopeKey = currentScope.join("\u0001");
  const scopeDraftKey = scopeDraft.join("\u0001");
  useEffect(() => {
    if (!open) return;
    if (busy) return;
    if (modeDraft === currentMode && !scopeDirty) {
      if (modeDraft !== currentMode) setModeDraft(currentMode);
      if (scopeDraftKey !== currentScopeKey) setScopeDraft(currentScope);
      if (confirmingFull && currentMode === "full") setConfirmingFull(false);
    } else if (confirmingFull && currentMode === "full") {
      setConfirmingFull(false);
      setModeDraft("full");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, busy, currentMode, currentScopeKey]);

  /* Close the confirmation step if the session has meanwhile become full. */
  useEffect(() => {
    if (!confirmingFull) return;
    if (currentMode === "full") {
      setConfirmingFull(false);
      setModeDraft("full");
    }
  }, [confirmingFull, currentMode]);

  /* Anchor the portalled popover below the trigger button. */
  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      return;
    }
    const update = () => setPosition(computePosition(anchorRef.current));
    update();
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
    };
  }, [open, anchorRef]);

  /* Focus the checked mode radio, restore focus to the trigger on close. */
  useEffect(() => {
    if (!open) return;
    const panel = panelRef.current;
    restoreFocusRef.current = false;
    const timer = window.setTimeout(() => {
      const root = panel ?? panelRef.current;
      if (!root) return;
      const preferred = root.querySelector<HTMLElement>(
        "[data-policy-autofocus]:not([disabled])",
      );
      const fallback = root.querySelector<HTMLElement>(
        'button:not([disabled]), input:not([disabled])',
      );
      (preferred ?? fallback ?? root).focus({ preventScroll: true });
    }, 30);
    return () => {
      window.clearTimeout(timer);
      if (restoreFocusRef.current) {
        const anchor = anchorRef.current;
        if (anchor && document.contains(anchor)) {
          anchor.focus({ preventScroll: true });
        }
      }
    };
  }, [open, anchorRef]);

  /* Escape closes only the popover; outside pointerdown dismisses it. */
  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopImmediatePropagation();
      restoreFocusRef.current = true;
      onCloseRef.current();
    };
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (anchorRef.current?.contains(target)) return;
      /* Clicking elsewhere moves focus to that target; don't steal it back. */
      restoreFocusRef.current = false;
      onCloseRef.current();
    };

    document.addEventListener("keydown", handleKeyDown, true);
    document.addEventListener("pointerdown", handlePointerDown, true);
    return () => {
      document.removeEventListener("keydown", handleKeyDown, true);
      document.removeEventListener("pointerdown", handlePointerDown, true);
    };
  }, [open, anchorRef]);

  const commitScopeInput = useCallback(
    (base: string[], raw: string): ScopeCommitResult => {
      const next = addScopeTokens(base, raw);
      if (next.error) return next;
      setScopeDraft(next.list);
      setScopeInput("");
      setInputError("");
      return next;
    },
    [],
  );

  const handleScopeInputChange = (value: string) => {
    setScopeInput(value);
    if (inputError) setInputError("");
    if (error) setError("");
    if (notice) setNotice("");
    /* Typing a delimiter turns completed tokens into chips right away. */
    if (/[\n,，;；]$/.test(value)) {
      const committed = addScopeTokens(scopeDraft, value);
      if (committed.error) {
        setInputError(committed.error);
        return;
      }
      setScopeDraft(committed.list);
      setScopeInput("");
    }
  };

  const addScopeFromInput = () => {
    if (isQa || busy) return;
    if (!scopeInput.trim()) return;
    const result = commitScopeInput(scopeDraft, scopeInput);
    if (result.error) setInputError(result.error);
    else {
      setNotice("");
      setError("");
    }
  };

  const handleScopeInputKeyDown = (
    event: ReactKeyboardEvent<HTMLInputElement>,
  ) => {
    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
    event.preventDefault();
    addScopeFromInput();
  };

  const removeScopeItem = (item: string) => {
    if (isQa || busy) return;
    setScopeDraft((previous) => previous.filter((entry) => entry !== item));
    setInputError("");
    setNotice("");
    setError("");
  };

  const chooseMode = (next: PermissionMode) => {
    // qa is a separate read-only session type created from the new-session
    // dialog; an existing executable session only switches sandbox <-> full.
    if (isQa || busy || next === modeDraft || next === "qa") return;
    setError("");
    setNotice("");
    setModeDraft(next);
    if (next === "full" && currentMode !== "full") {
      setConfirmingFull(true);
    } else {
      setConfirmingFull(false);
    }
  };

  const cancelFullConfirmation = () => {
    if (busy) return;
    setConfirmingFull(false);
    setModeDraft(currentMode);
    setError("");
  };

  const submit = async () => {
    if (busy || isQa) return;
    const committed = commitScopeInput(scopeDraft, scopeInput);
    if (committed.error) {
      setInputError(committed.error);
      return;
    }
    const finalScope = committed.list;
    const nextMode = modeDraft;
    const raisingToFull = nextMode === "full" && currentMode !== "full";
    if (raisingToFull && !confirmingFull) {
      setConfirmingFull(true);
      return;
    }
    const patch: SessionPatch = {};
    if (nextMode !== currentMode) patch.permission_mode = nextMode;
    if (!sameScope(finalScope, currentScope)) patch.scope = finalScope;
    if (Object.keys(patch).length === 0) {
      setConfirmingFull(false);
      setNotice("当前设置已是最新。");
      setError("");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await api.patchSession(session.id, patch);
      const merged: SessionRecord = { ...session, ...updated };
      /* Older/partial responses may omit the new policy fields. */
      if (patch.permission_mode && updated.permission_mode === undefined) {
        merged.permission_mode = patch.permission_mode;
      }
      if (patch.scope && updated.scope === undefined) {
        merged.scope = [...patch.scope];
      }
      onUpdated(merged);
      const mergedMode = sessionPermissionMode(merged);
      const mergedScope = normalizeScopeList(
        merged.scope ?? patch.scope ?? finalScope,
      );
      setModeDraft(mergedMode);
      setScopeDraft(mergedScope);
      setScopeInput("");
      setConfirmingFull(false);
      const modeNote = patch.permission_mode
        ? `已切换到${PERMISSION_MODE_META[patch.permission_mode].label}`
        : "检测范围已保存";
      setNotice(
        `${modeNote}，实时生效。${
          !isQa && !TERMINAL_STATUSES.has(merged.status)
            ? "会话继续运行，无需停止或重启。"
            : ""
        }`,
      );
    } catch (reason) {
      setError(errorMessage(reason, "保存权限范围失败"));
    } finally {
      setBusy(false);
    }
  };

  if (!open) return null;

  const style = position
    ? {
        left: position.left,
        top: position.top,
        width: position.width,
        maxHeight: position.maxHeight,
        visibility: "visible" as const,
      }
    : {
        left: VIEWPORT_MARGIN,
        top: 76,
        width: `min(${POPOVER_WIDTH}px, calc(100vw - 24px))`,
        visibility: "hidden" as const,
      };
  const fullSelected = modeDraft === "full";
  const saveLabel =
    modeChanged && scopeDirty
      ? "保存更改"
      : modeChanged
        ? "保存权限"
        : "保存范围";

  return createPortal(
    <div
      ref={panelRef}
      id="session-policy-popover"
      className="policy-pop"
      role="dialog"
      aria-modal="false"
      aria-labelledby={titleId}
      aria-describedby={descId}
      tabIndex={-1}
      style={style}
      data-session-policy-popover="true"
    >
      <header className="policy-pop__head">
        <div className="policy-pop__heading">
          <span className="policy-pop__icon" aria-hidden="true">
            <Icon name="shield" size={18} />
          </span>
          <div>
            <h2 id={titleId}>权限范围</h2>
            <p id={descId}>
              当前：{PERMISSION_MODE_META[currentMode].badge} · {currentScope.length} 项检测范围
            </p>
          </div>
        </div>
        <button
          type="button"
          className="icon-btn policy-pop__close"
          onClick={() => {
            restoreFocusRef.current = true;
            onClose();
          }}
          aria-label="关闭权限范围设置"
          title="关闭"
        >
          <Icon name="close" size={18} />
        </button>
      </header>

      <div className="policy-pop__body">
        <fieldset className="policy-section" disabled={isQa || busy}>
          <legend className="policy-section__title">权限模式</legend>
          <div className="policy-modes" role="radiogroup" aria-label="权限模式">
            {PERMISSION_ORDER.map((mode) => {
              const meta = PERMISSION_MODE_META[mode];
              const checked = modeDraft === mode;
              const locked = isQa || mode === "qa";
              return (
                <label
                  key={mode}
                  className={`policy-mode policy-mode--${mode}${
                    checked ? " is-active" : ""
                  }${locked ? " is-locked" : ""}`}
                  title={
                    mode === "qa" && !isQa
                      ? "仅问答是独立的只读会话类型，请在新建会话时选择"
                      : undefined
                  }
                >
                  <input
                    type="radio"
                    name={modeGroupName}
                    value={mode}
                    checked={checked}
                    onChange={() => chooseMode(mode)}
                    disabled={locked || busy}
                    data-policy-autofocus={checked ? "true" : undefined}
                    aria-describedby={`${descId}-${mode}`}
                  />
                  <span className="policy-mode__body">
                    <span className="policy-mode__head">
                      <span className="policy-mode__label">{meta.label}</span>
                      <code className="policy-mode__value">{mode}</code>
                      {mode === "full" ? (
                        <Icon name="alert" size={14} className="policy-mode__warn" />
                      ) : null}
                    </span>
                    <span className="policy-mode__desc" id={`${descId}-${mode}`}>
                      {meta.description}
                    </span>
                  </span>
                </label>
              );
            })}
          </div>
          {isQa ? (
            <p className="policy-hint policy-hint--locked" role="note">
              仅问答会话为只读模式，权限模式不可切换；检测范围也不可编辑。
            </p>
          ) : (
            <p className="policy-hint">
              {running
                ? "仅问答需新建会话时选择；沙箱与完全权限可随时切换，保存后实时生效，不中断运行。"
                : "仅问答需新建会话时选择；沙箱与完全权限可随时切换，保存后实时生效。"}
            </p>
          )}
        </fieldset>

        {fullSelected && !isQa ? (
          <div className="policy-warning" role="note">
            <Icon name="alert" size={16} aria-hidden="true" />
            <p>
              <strong>完全权限</strong>
              ：后续工具调用自动执行，仍受 scope/白名单/容器隔离约束。
            </p>
          </div>
        ) : null}

        <section className="policy-section" aria-labelledby={`${descId}-scope`}>
          <div className="policy-section__head">
            <h3 className="policy-section__title" id={`${descId}-scope`}>
              检测范围 <code>scope</code>
            </h3>
            <span className="policy-section__count">{scopeDraft.length} 项</span>
          </div>
          <p className="policy-hint">
            {inheritedScope
              ? "当前继承项目范围；在此保存后仅覆盖本会话。"
              : "仅限这些域名、IP、CIDR 或 URL；留空表示不额外限定会话范围。"}
          </p>
          <div className="policy-scope" aria-label="当前检测范围">
            {scopeDraft.length ? (
              scopeDraft.map((item) => (
                <span
                  className={`policy-chip${isQa ? " policy-chip--static" : ""}`}
                  key={item}
                >
                  <span className="policy-chip__text" title={item}>
                    {item}
                  </span>
                  {!isQa ? (
                    <button
                      type="button"
                      className="policy-chip__remove"
                      onClick={() => removeScopeItem(item)}
                      disabled={busy}
                      aria-label={`移除范围：${item}`}
                      title="移除"
                    >
                      <Icon name="close" size={13} />
                    </button>
                  ) : null}
                </span>
              ))
            ) : (
              <span className="policy-scope__empty">尚未设置检测范围</span>
            )}
          </div>
          {!isQa ? (
            <>
              <div className="policy-scope__add">
                <label className="sr-only" htmlFor={scopeInputId}>
                  添加检测范围
                </label>
                <input
                  id={scopeInputId}
                  type="text"
                  value={scopeInput}
                  onChange={(event) => handleScopeInputChange(event.target.value)}
                  onKeyDown={handleScopeInputKeyDown}
                  placeholder="输入域名、IP、CIDR 或 URL，回车添加"
                  autoComplete="off"
                  spellCheck={false}
                  disabled={busy}
                  aria-invalid={inputError ? true : undefined}
                  aria-describedby={inputError ? scopeErrorId : undefined}
                />
                <button
                  type="button"
                  className="btn btn--sm policy-scope__add-btn"
                  onClick={addScopeFromInput}
                  disabled={busy || !scopeInput.trim()}
                >
                  <Icon name="plus" size={16} />
                  添加
                </button>
              </div>
              {inputError ? (
                <p className="form-error policy-input-error" id={scopeErrorId} role="alert">
                  {inputError}
                </p>
              ) : null}
            </>
          ) : null}
        </section>

        {error ? (
          <div className="policy-feedback policy-feedback--error" role="alert">
            <Icon name="alert" size={16} aria-hidden="true" />
            <span>{error}</span>
          </div>
        ) : null}
        {notice ? (
          <div className="policy-feedback policy-feedback--ok" role="status" aria-live="polite">
            <Icon name="check" size={16} aria-hidden="true" />
            <span>{notice}</span>
          </div>
        ) : null}
      </div>

      {confirmingFull && !isQa ? (
        <footer className="policy-pop__foot policy-confirm" role="group" aria-label="确认切换到完全权限">
          <div className="policy-confirm__text">
            <p className="policy-confirm__title">
              <Icon name="alert" size={16} aria-hidden="true" />
              确认切换到完全权限？
            </p>
            <p>
              确认后，后续工具调用自动执行，仍受 scope/白名单/容器隔离约束。
              {running ? "当前会话正在运行，切换后立即生效，不会停止会话。" : ""}
            </p>
          </div>
          <div className="policy-confirm__actions">
            <button
              type="button"
              className="btn btn--sm btn--ghost"
              onClick={cancelFullConfirmation}
              disabled={busy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--sm btn--warn policy-confirm__go"
              onClick={() => void submit()}
              disabled={busy}
              aria-busy={busy}
            >
              {busy ? "正在切换…" : "确认切换"}
            </button>
          </div>
        </footer>
      ) : (
        <footer className="policy-pop__foot">
          <span className="policy-pop__foot-hint">
            {isQa
              ? "只读会话无需保存"
              : dirty
                ? running
                  ? "保存后立即生效，不中断运行中的会话"
                  : "保存后立即生效"
                : "当前设置已是最新"}
          </span>
          <div className="policy-pop__foot-actions">
            <button
              type="button"
              className="btn btn--sm btn--ghost"
              onClick={onClose}
              disabled={busy}
            >
              {dirty ? "取消" : "关闭"}
            </button>
            <button
              type="button"
              className="btn btn--sm btn--primary"
              onClick={() => void submit()}
              disabled={isQa || busy || !dirty}
              aria-busy={busy}
            >
              {busy ? "正在保存…" : isQa ? "只读不可修改" : saveLabel}
            </button>
          </div>
        </footer>
      )}
    </div>,
    document.body,
  );
}
