import { useState } from "react";
import type { ApprovalItem } from "../api";
import { toolDisplayName } from "../labels";
import { Icon, errorMessage, formatTime } from "./ui";

export function ApprovalCard({
  approval,
  onDecide,
}: {
  approval: ApprovalItem;
  onDecide: (decision: "allow" | "deny", reason: string) => Promise<void>;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<"" | "allow" | "deny">("");
  const [error, setError] = useState("");
  const pending = approval.status === "pending";
  const reasonId = `approval-reason-${approval.id}`;

  const submit = async (decision: "allow" | "deny") => {
    if (busy) return;
    setBusy(decision);
    setError("");
    try {
      await onDecide(decision, reason.trim());
    } catch (reasonError) {
      setError(errorMessage(reasonError, "提交审批结果失败"));
    } finally {
      setBusy("");
    }
  };

  if (!pending) {
    const allowed = approval.status === "allowed";
    return (
      <article
        className={`approval-card approval-card--${approval.status}`}
        aria-label={`工具审批（${allowed ? "已允许" : "已拒绝"}）：${approval.tool}`}
      >
        <div className="approval-card__head">
          <Icon name="shield" size={18} />
          <strong>工具审批：{toolDisplayName(approval.tool)}</strong>
          <span className="pill pill--perm-sandbox">沙箱模式</span>
          <span
            className={`pill ${allowed ? "pill--ok" : "pill--bad"}`}
          >
            {allowed ? "已允许" : "已拒绝"}
          </span>
          <time className="approval-card__time">{formatTime(approval.ts)}</time>
        </div>
        <p className="approval-card__summary">
          <code>{approval.tool}</code>
          {approval.args_summary ? <span>{approval.args_summary}</span> : null}
        </p>
        {approval.reason ? (
          <p className="approval-card__reason">原因：{approval.reason}</p>
        ) : null}
      </article>
    );
  }

  return (
    <section
      className="approval-card approval-card--pending"
      aria-label={`等待审批的工具调用：${approval.tool}`}
    >
      <div className="approval-card__head">
        <Icon name="shield" size={20} />
        <strong>需要审批：{toolDisplayName(approval.tool)}</strong>
        <span className="pill pill--perm-sandbox">沙箱模式 · 需人工确认</span>
        <time className="approval-card__time">{formatTime(approval.ts)}</time>
      </div>
      <div className="approval-card__body">
        <p className="approval-card__summary">
          <span className="approval-card__label">工具</span>
          <code>{approval.tool}</code>
        </p>
        {approval.args_summary ? (
          <pre className="approval-card__args">{approval.args_summary}</pre>
        ) : null}
        <div className="field field--compact">
          <label className="field__label" htmlFor={reasonId}>
            审批说明（可选）
          </label>
          <input
            id={reasonId}
            type="text"
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="例如：在授权范围内允许执行一次"
            disabled={busy !== ""}
          />
        </div>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="approval-card__actions">
          <button
            type="button"
            className="btn btn--ok"
            onClick={() => void submit("allow")}
            disabled={busy !== ""}
            aria-busy={busy === "allow"}
          >
            <Icon name="check" size={18} />
            {busy === "allow" ? "正在允许…" : "允许执行"}
          </button>
          <button
            type="button"
            className="btn btn--danger"
            onClick={() => void submit("deny")}
            disabled={busy !== ""}
            aria-busy={busy === "deny"}
          >
            <Icon name="close" size={18} />
            {busy === "deny" ? "正在拒绝…" : "拒绝"}
          </button>
        </div>
      </div>
    </section>
  );
}
