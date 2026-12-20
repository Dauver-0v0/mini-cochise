import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";
import {
  api,
  type SessionPatch,
  type SessionRecord,
} from "../api";
import { Modal } from "./Modal";
import {
  Field,
  Icon,
  Spinner,
  TERMINAL_STATUSES,
  copyText,
  errorMessage,
  sessionTitle,
} from "./ui";

export interface SessionActionsMenuProps {
  session: SessionRecord;
  /** Called with the merged session after a successful PATCH. */
  onUpdated: (next: SessionRecord) => void;
  /** Called with the newly created session after a successful fork. */
  onForked: (next: SessionRecord) => void;
  /** 0.6.2: called after the session was deleted on the backend. */
  onDeleted?: (sessionId: string) => void;
  triggerClassName?: string;
}

interface MenuPosition {
  top: number;
  left: number;
  width: number;
}

interface Notice {
  kind: "ok" | "error";
  text: string;
}

const MENU_WIDTH = 232;
const MENU_ESTIMATED_HEIGHT = 430;

function sessionUrl(session: SessionRecord): string {
  const path = session.project_id
    ? `/projects/${encodeURIComponent(session.project_id)}/sessions/${encodeURIComponent(session.id)}`
    : `/sessions/${encodeURIComponent(session.id)}`;
  return `${window.location.origin}${path}`;
}

export function SessionActionsMenu({
  session,
  onUpdated,
  onForked,
  onDeleted,
  triggerClassName,
}: SessionActionsMenuProps) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<MenuPosition>({
    top: 0,
    left: 0,
    width: MENU_WIDTH,
  });
  const [busyAction, setBusyAction] = useState("");
  const [notice, setNotice] = useState<Notice | null>(null);

  /* rename dialog */
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameError, setRenameError] = useState("");

  /* fork dialog */
  const [forkOpen, setForkOpen] = useState(false);
  const [forkTitle, setForkTitle] = useState("");
  const [forkContent, setForkContent] = useState("");
  const [forkBusy, setForkBusy] = useState(false);
  const [forkError, setForkError] = useState("");

  /* 0.6.2 delete dialog */
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  const renameInputId = useId();
  const forkTitleId = useId();
  const forkContentId = useId();

  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const noticeTimer = useRef<number | null>(null);

  const displayTitle = sessionTitle(session);

  const showNotice = useCallback((kind: Notice["kind"], text: string) => {
    setNotice({ kind, text });
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => {
      noticeTimer.current = null;
      setNotice(null);
    }, 3200);
  }, []);

  useEffect(
    () => () => {
      if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    },
    [],
  );

  const updatePosition = useCallback(() => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (!rect) return;
    let left = rect.right - MENU_WIDTH;
    if (left < 8) left = 8;
    if (left + MENU_WIDTH > window.innerWidth - 8) {
      left = Math.max(8, window.innerWidth - MENU_WIDTH - 8);
    }
    const spaceBelow = window.innerHeight - rect.bottom;
    const top =
      spaceBelow < MENU_ESTIMATED_HEIGHT && rect.top > MENU_ESTIMATED_HEIGHT
        ? Math.max(8, rect.top - MENU_ESTIMATED_HEIGHT - 6)
        : Math.min(rect.bottom + 6, Math.max(8, window.innerHeight - MENU_ESTIMATED_HEIGHT - 8));
    setPosition({ top, left, width: MENU_WIDTH });
  }, []);

  const closeMenu = useCallback((restoreFocus = false) => {
    setOpen(false);
    if (restoreFocus) triggerRef.current?.focus();
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    const focusTimer = window.setTimeout(() => {
      const first = menuRef.current?.querySelector<HTMLButtonElement>(
        "button:not(:disabled)",
      );
      first?.focus();
    }, 0);
    const handleResize = () => updatePosition();
    const handleScroll = () => updatePosition();
    window.addEventListener("resize", handleResize);
    window.addEventListener("scroll", handleScroll, true);
    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener("resize", handleResize);
      window.removeEventListener("scroll", handleScroll, true);
    };
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeMenu(true);
      }
    };
    const handlePointer = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (menuRef.current?.contains(target)) return;
      if (triggerRef.current?.contains(target)) return;
      closeMenu(false);
    };
    document.addEventListener("keydown", handleKey, true);
    document.addEventListener("mousedown", handlePointer);
    return () => {
      document.removeEventListener("keydown", handleKey, true);
      document.removeEventListener("mousedown", handlePointer);
    };
  }, [open, closeMenu]);

  const handleMenuKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>(
        "button:not(:disabled)",
      ) ?? [],
    );
    if (items.length === 0) return;
    const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement);
    const delta = event.key === "ArrowDown" ? 1 : -1;
    const nextIndex =
      currentIndex < 0
        ? delta > 0
          ? 0
          : items.length - 1
        : (currentIndex + delta + items.length) % items.length;
    items[nextIndex]?.focus();
  };

  const patchSession = async (
    action: string,
    patch: SessionPatch,
    successText: string,
  ) => {
    if (busyAction) return;
    setBusyAction(action);
    setOpen(false);
    try {
      const updated = await api.patchSession(session.id, patch);
      onUpdated({ ...session, ...updated });
      showNotice("ok", successText);
    } catch (reason) {
      showNotice("error", errorMessage(reason, "更新会话失败"));
    } finally {
      setBusyAction("");
    }
  };

  const copyValue = async (value: string, okText: string, failText: string) => {
    setOpen(false);
    const copied = await copyText(value);
    showNotice(copied ? "ok" : "error", copied ? okText : failText);
  };

  const openElsewhere = async () => {
    setOpen(false);
    const url = sessionUrl(session);
    const title = displayTitle;
    if (typeof navigator !== "undefined" && typeof navigator.share === "function") {
      try {
        await navigator.share({ title, url });
        return;
      } catch (reason) {
        if (reason instanceof DOMException && reason.name === "AbortError") return;
        /* Share failed for another reason: fall back to opening a new window. */
      }
    }
    window.open(url, "_blank", "noopener,noreferrer");
  };

  const openRename = () => {
    setOpen(false);
    setRenameValue(session.title ?? "");
    setRenameError("");
    setRenameBusy(false);
    setRenameOpen(true);
  };

  const submitRename = async () => {
    if (renameBusy) return;
    const trimmed = renameValue.trim();
    if (trimmed.length > 120) {
      setRenameError("标题最长 120 字");
      return;
    }
    setRenameBusy(true);
    setRenameError("");
    try {
      const updated = await api.patchSession(session.id, {
        title: trimmed ? trimmed : null,
      });
      onUpdated({ ...session, ...updated });
      setRenameOpen(false);
      showNotice("ok", trimmed ? "已重命名会话" : "已清除自定义标题");
    } catch (reason) {
      setRenameError(errorMessage(reason, "重命名会话失败"));
    } finally {
      setRenameBusy(false);
    }
  };

  const openFork = () => {
    setOpen(false);
    setForkTitle("");
    setForkContent("");
    setForkError("");
    setForkBusy(false);
    setForkOpen(true);
  };

  const openDelete = () => {
    setOpen(false);
    setDeleteError("");
    setDeleteBusy(false);
    setDeleteOpen(true);
  };

  const submitDelete = async () => {
    if (deleteBusy) return;
    setDeleteBusy(true);
    setDeleteError("");
    try {
      await api.deleteSession(session.id);
      setDeleteOpen(false);
      onDeleted?.(session.id);
      showNotice("ok", "已删除会话");
    } catch (reason) {
      // 409 (running session) surfaces the backend detail verbatim.
      setDeleteError(errorMessage(reason, "删除会话失败"));
    } finally {
      setDeleteBusy(false);
    }
  };

  const submitFork = async () => {
    if (forkBusy) return;
    const content = forkContent.trim();
    if (!content) {
      setForkError("请填写分叉后的首条指令");
      return;
    }
    const title = forkTitle.trim();
    if (title.length > 120) {
      setForkError("标题最长 120 字");
      return;
    }
    setForkBusy(true);
    setForkError("");
    try {
      const created = await api.forkSession(session.id, {
        content,
        title: title || undefined,
      });
      setForkOpen(false);
      onForked(created);
    } catch (reason) {
      setForkError(errorMessage(reason, "分叉会话失败"));
    } finally {
      setForkBusy(false);
    }
  };

  const busy = busyAction !== "";
  const sessionActive = !TERMINAL_STATUSES.has(session.status);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`icon-btn session-menu__trigger${
          triggerClassName ? ` ${triggerClassName}` : ""
        }`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`会话操作：${displayTitle}`}
        title="会话操作"
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          if (open) {
            closeMenu(false);
          } else {
            updatePosition();
            setOpen(true);
          }
        }}
      >
        {busyAction ? (
          <Spinner />
        ) : (
          <Icon name="more" size={18} />
        )}
      </button>

      {open
        ? createPortal(
            <div
              ref={menuRef}
              className="session-menu"
              role="menu"
              aria-label={`会话操作：${displayTitle}`}
              style={{
                top: position.top,
                left: position.left,
                width: position.width,
              }}
              onKeyDown={handleMenuKeyDown}
            >
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={() =>
                  void patchSession(
                    "pin",
                    { pinned: !session.pinned },
                    session.pinned ? "已取消置顶" : "已置顶",
                  )
                }
              >
                <Icon name="pin" size={16} />
                {session.pinned ? "取消置顶" : "置顶"}
              </button>
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={openRename}
              >
                <Icon name="edit" size={16} />
                重命名
              </button>
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={openFork}
              >
                <Icon name="fork" size={16} />
                分叉
              </button>
              <div className="session-menu__divider" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={() =>
                  void copyValue(session.id, "已复制会话 ID", "复制失败，请手动复制会话 ID")
                }
              >
                <Icon name="copy" size={16} />
                复制会话 ID
              </button>
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={() =>
                  void copyValue(
                    sessionUrl(session),
                    "已复制会话链接",
                    "复制失败，请手动复制会话链接",
                  )
                }
              >
                <Icon name="link" size={16} />
                复制会话链接
              </button>
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={() => void openElsewhere()}
              >
                <Icon name="share" size={16} />
                在其他应用打开
              </button>
              <div className="session-menu__divider" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="session-menu__item"
                disabled={busy}
                onClick={() =>
                  void patchSession(
                    "archive",
                    { archived: !session.archived },
                    session.archived ? "已取消归档" : "已归档",
                  )
                }
              >
                <Icon name="archive" size={16} />
                {session.archived ? "取消归档" : "归档"}
              </button>
              <div className="session-menu__divider" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="session-menu__item session-menu__item--danger"
                disabled={busy || sessionActive}
                title={
                  sessionActive
                    ? "会话正在运行，请先停止后再删除"
                    : "删除会话及其日志、报告与工作区"
                }
                onClick={openDelete}
              >
                <Icon name="trash" size={16} />
                删除会话
              </button>
              {sessionActive ? (
                <p className="session-menu__hint">
                  会话正在运行，请先停止后再删除。
                </p>
              ) : null}
            </div>,
            document.body,
          )
        : null}

      {notice
        ? createPortal(
            <div
              className={`session-toast session-toast--${notice.kind}`}
              role={notice.kind === "error" ? "alert" : "status"}
              aria-live="polite"
            >
              {notice.text}
            </div>,
            document.body,
          )
        : null}

      <Modal
        open={renameOpen}
        title="重命名会话"
        subtitle={displayTitle}
        size="sm"
        onClose={() => {
          if (!renameBusy) setRenameOpen(false);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setRenameOpen(false)}
              disabled={renameBusy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void submitRename()}
              disabled={renameBusy}
              aria-busy={renameBusy}
            >
              {renameBusy ? "正在保存…" : "保存标题"}
            </button>
          </>
        }
      >
        <Field
          label="会话标题"
          htmlFor={renameInputId}
          hint="最长 120 字；留空保存会清除自定义标题，恢复显示默认任务标题。"
        >
          <input
            id={renameInputId}
            data-autofocus
            type="text"
            value={renameValue}
            maxLength={120}
            onChange={(event) => setRenameValue(event.target.value)}
            placeholder={session.task_title || "输入会话标题"}
            disabled={renameBusy}
          />
        </Field>
        {renameError ? (
          <p className="form-error" role="alert">
            {renameError}
          </p>
        ) : null}
      </Modal>

      <Modal
        open={forkOpen}
        title="分叉会话"
        subtitle={`从「${displayTitle}」创建新会话`}
        size="md"
        onClose={() => {
          if (!forkBusy) setForkOpen(false);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setForkOpen(false)}
              disabled={forkBusy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void submitFork()}
              disabled={forkBusy}
              aria-busy={forkBusy}
            >
              <Icon name={forkBusy ? "refresh" : "fork"} size={18} />
              {forkBusy ? "正在分叉…" : "分叉并开始"}
            </button>
          </>
        }
      >
        <p className="muted">
          新会话会继承当前会话的目标、范围、RoE、团队协作与推理等级，并复制对话历史；下方填写的指令作为分叉后的新指令启动。
        </p>
        <Field label="新会话标题（可选）" htmlFor={forkTitleId}>
          <input
            id={forkTitleId}
            type="text"
            value={forkTitle}
            maxLength={120}
            onChange={(event) => setForkTitle(event.target.value)}
            placeholder="留空则默认使用首条指令的前 80 字"
            disabled={forkBusy}
          />
        </Field>
        <Field label="分叉后的首条指令" htmlFor={forkContentId} required>
          <textarea
            id={forkContentId}
            data-autofocus
            rows={4}
            value={forkContent}
            onChange={(event) => setForkContent(event.target.value)}
            placeholder="例如：基于已有发现，重点验证登录接口的弱口令与越权访问。"
            disabled={forkBusy}
            required
          />
        </Field>
        {forkError ? (
          <p className="form-error" role="alert">
            {forkError}
          </p>
        ) : null}
      </Modal>

      <Modal
        open={deleteOpen}
        title="删除会话"
        subtitle={displayTitle}
        size="sm"
        onClose={() => {
          if (!deleteBusy) setDeleteOpen(false);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setDeleteOpen(false)}
              disabled={deleteBusy}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn--danger-solid"
              onClick={() => void submitDelete()}
              disabled={deleteBusy}
              aria-busy={deleteBusy}
            >
              <Icon name={deleteBusy ? "refresh" : "trash"} size={18} />
              {deleteBusy ? "正在删除…" : "确认删除会话"}
            </button>
          </>
        }
      >
        <p>
          确认删除会话 <strong>「{displayTitle}」</strong> 吗？
        </p>
        <p className="muted">
          将永久删除该会话的消息、事件日志、运行目录（含知识库与压缩快照）、会话/项目报告文件与该会话的
          workspace；项目记忆中来自该会话的条目也会被移除。此操作不可恢复。
        </p>
        {deleteError ? (
          <p className="form-error" role="alert">
            {deleteError}
          </p>
        ) : null}
      </Modal>
    </>
  );
}
