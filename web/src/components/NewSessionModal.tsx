import { useEffect, useId, useState, type FormEvent } from "react";
import {
  api,
  type PermissionMode,
  type ReasoningEffort,
  type SessionRecord,
} from "../api";
import {
  DEFAULT_PERMISSION_MODE,
  PERMISSION_MODE_META,
} from "../labels";
import { useApp } from "../state";
import { Modal } from "./Modal";
import { Field, Icon, TermEn, errorMessage } from "./ui";

export interface NewSessionModalProps {
  open: boolean;
  project: { id: string; name?: string | null; target_url?: string | null } | null;
  onClose: () => void;
  onCreated: (session: SessionRecord) => void;
}

const REASONING_OPTIONS: Array<{ value: ReasoningEffort; label: string }> = [
  { value: "auto", label: "自动" },
  { value: "low", label: "低" },
  { value: "medium", label: "中" },
  { value: "high", label: "高" },
];

const PERMISSION_OPTIONS: Array<{
  value: PermissionMode;
  title: string;
  en: string;
  desc: string;
  tag?: string;
}> = [
  {
    value: "qa",
    title: "仅问答",
    en: "Read-only Q&A",
    desc: "只读，不调用工具",
  },
  {
    value: "sandbox",
    title: "沙箱",
    en: "Sandbox",
    desc: "高风险工具需审批",
    tag: "默认",
  },
  {
    value: "full",
    title: "完全权限",
    en: "Full access",
    desc: "跳过审批，仍受 scope/白名单/容器隔离约束",
  },
];

const EMPTY_FORM = {
  title: "",
  instructions: "",
  reasoning: "auto" as ReasoningEffort,
  teamEnabled: false,
  permission: DEFAULT_PERMISSION_MODE as PermissionMode,
};

/**
 * Shared "新建会话" dialog used by the sidebar and the project workspace.
 * Every open starts from a blank form so a previous session's instructions are
 * never reused or copied into a new session.
 */
export function NewSessionModal({
  open,
  project,
  onClose,
  onCreated,
}: NewSessionModalProps) {
  const formId = useId();
  const { settings } = useApp();
  const [title, setTitle] = useState(EMPTY_FORM.title);
  const [instructions, setInstructions] = useState(EMPTY_FORM.instructions);
  const [reasoning, setReasoning] = useState<ReasoningEffort>(EMPTY_FORM.reasoning);
  const [teamEnabled, setTeamEnabled] = useState(EMPTY_FORM.teamEnabled);
  const [permission, setPermission] = useState<PermissionMode>(EMPTY_FORM.permission);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setTitle(EMPTY_FORM.title);
    setInstructions(EMPTY_FORM.instructions);
    setReasoning(EMPTY_FORM.reasoning);
    setTeamEnabled(EMPTY_FORM.teamEnabled);
    setPermission(EMPTY_FORM.permission);
    setSubmitting(false);
    setError("");
  }, [open, project?.id]);

  if (!open || !project) return null;

  const hasTarget = Boolean(project.target_url && project.target_url.trim());
  // Projects with a target always run live; target-less projects follow the
  // configured default_mode (0.6.1).
  const mode: "live" | "mock" = hasTarget
    ? "live"
    : settings?.default_mode === "live"
      ? "live"
      : "mock";
  const isQa = permission === "qa";
  const meta = PERMISSION_MODE_META[permission];
  const modeLabel = mode === "live" ? "实时检测" : "模拟演示";

  const handlePermissionChange = (next: PermissionMode) => {
    setPermission(next);
    if (next === "qa") setTeamEnabled(false);
    setError("");
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const trimmed = instructions.trim();
    if (!isQa && !trimmed) {
      setError("请填写首条检测指令");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const payload: Parameters<typeof api.createSession>[0] = {
        project_id: project.id,
        task_id: "P01",
        mode,
        permission_mode: permission,
        title: title.trim() || undefined,
        reasoning_effort: reasoning,
      };
      if (isQa) {
        // Read-only Q&A never starts a run or a team; only optional context is sent.
        if (trimmed) payload.instructions = trimmed;
      } else {
        payload.instructions = trimmed;
        payload.team_enabled = teamEnabled;
      }
      const created = await api.createSession(payload);
      onCreated(created);
    } catch (reason) {
      setError(errorMessage(reason, "新建会话失败"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      title="新建会话"
      subtitle={
        project.name
          ? `${project.name} · ${modeLabel} · ${meta.label}`
          : `${modeLabel}会话 · ${meta.label}`
      }
      size="md"
      onClose={() => {
        if (!submitting) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn--primary"
            disabled={submitting}
            aria-busy={submitting}
          >
            <Icon name={submitting ? "refresh" : isQa ? "send" : "plus"} size={18} />
            {submitting
              ? "正在创建…"
              : isQa
                ? "创建并提问"
                : "创建并开始检测"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field
          label="会话标题（可选）"
          htmlFor={`${formId}-title`}
          hint={
            isQa
              ? "留空则使用问题内容或“只读问答”作为标题。"
              : "留空则使用首条指令或默认任务标题。"
          }
        >
          <input
            id={`${formId}-title`}
            type="text"
            value={title}
            maxLength={120}
            onChange={(event) => setTitle(event.target.value)}
            placeholder={isQa ? "例如：项目发现梳理" : "例如：登录入口弱口令复测"}
            autoComplete="off"
            disabled={submitting}
          />
        </Field>
        <Field
          label={isQa ? "初始问题 / 上下文（可选）" : "首条检测指令"}
          htmlFor={`${formId}-instructions`}
          required={!isQa}
          hint={
            isQa
              ? "仅作为首条消息保存，不会自动触发回答；可在会话中继续提问。"
              : "每次新建都需要重新填写；不会预填或复用上一个会话的指令。"
          }
        >
          <textarea
            id={`${formId}-instructions`}
            data-autofocus
            rows={5}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder={
              isQa
                ? "例如：总结这个项目目前的高风险发现"
                : "例如：先做一轮侦察，识别开放服务与登录入口，再验证常见 Web 漏洞并保留证据。"
            }
            disabled={submitting}
            required={!isQa}
          />
        </Field>

        <fieldset className="field field--fieldset">
          <legend className="field__label">
            执行权限 <span className="field__req" aria-hidden="true">*</span>
          </legend>
          <div className="permission-cards">
            {PERMISSION_OPTIONS.map((option) => {
              const optionMeta = PERMISSION_MODE_META[option.value];
              const checked = permission === option.value;
              return (
                <label
                  key={option.value}
                  className={`permission-card permission-card--${optionMeta.tone}${
                    checked ? " is-active" : ""
                  }`}
                >
                  <input
                    type="radio"
                    name={`${formId}-permission`}
                    value={option.value}
                    checked={checked}
                    onChange={() => handlePermissionChange(option.value)}
                    disabled={submitting}
                  />
                  <span className="permission-card__body">
                    <span className="permission-card__head">
                      <strong>{option.title}</strong>
                      {option.tag ? (
                        <span className="pill pill--accent">{option.tag}</span>
                      ) : null}
                      <TermEn>{option.en}</TermEn>
                    </span>
                    <small className="permission-card__desc">{option.desc}</small>
                  </span>
                </label>
              );
            })}
          </div>
          <p className="field__hint">{meta.hint} 创建后不可修改。</p>
          {permission === "full" ? (
            <p className="permission-note permission-note--warn" role="note">
              <Icon name="alert" size={16} />
              将跳过 run_shell 等工具的逐次审批；检测范围与工具白名单保持不变，范围外请求仍会被拒绝。
            </p>
          ) : null}
          {isQa ? (
            <p className="permission-note" role="note">
              <Icon name="book" size={16} />
              仅问答不运行规划器、执行器或团队会诊，可在创建后反复提问。
            </p>
          ) : null}
        </fieldset>

        <Field label="推理等级" htmlFor={`${formId}-reasoning`}>
          <select
            id={`${formId}-reasoning`}
            value={reasoning}
            onChange={(event) =>
              setReasoning(event.target.value as ReasoningEffort)
            }
            disabled={submitting}
          >
            {REASONING_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </Field>
        {isQa ? (
          <p className="muted permission-team-note">
            团队协作已关闭：仅问答会话不会启动智能体团队会诊。
          </p>
        ) : (
          <label className="checkbox-field" htmlFor={`${formId}-team`}>
            <input
              id={`${formId}-team`}
              type="checkbox"
              checked={teamEnabled}
              onChange={(event) => setTeamEnabled(event.target.checked)}
              disabled={submitting}
            />
            <span>
              <strong>
                启用智能体团队协作 <TermEn>Agent Team</TermEn>
              </strong>
              <small>
                规划器第一轮前并行运行侦察员 / 渗透测试员 / 复核员三个专家角色，综合会诊后写入知识库与规划上下文（仅实时会话调用真实团队模型；模拟会话使用内置简报）。
              </small>
            </span>
          </label>
        )}
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}
