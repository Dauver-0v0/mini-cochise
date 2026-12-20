import { useEffect, useId, useState, type FormEvent } from "react";
import { api, type ReasoningEffort, type SessionRecord } from "../api";
import { Modal } from "./Modal";
import { Field, Icon, errorMessage } from "./ui";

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

const EMPTY_FORM = {
  title: "",
  instructions: "",
  reasoning: "auto" as ReasoningEffort,
  teamEnabled: false,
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
  const [title, setTitle] = useState(EMPTY_FORM.title);
  const [instructions, setInstructions] = useState(EMPTY_FORM.instructions);
  const [reasoning, setReasoning] = useState<ReasoningEffort>(EMPTY_FORM.reasoning);
  const [teamEnabled, setTeamEnabled] = useState(EMPTY_FORM.teamEnabled);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setTitle(EMPTY_FORM.title);
    setInstructions(EMPTY_FORM.instructions);
    setReasoning(EMPTY_FORM.reasoning);
    setTeamEnabled(EMPTY_FORM.teamEnabled);
    setSubmitting(false);
    setError("");
  }, [open, project?.id]);

  if (!open || !project) return null;

  const mode = project.target_url && project.target_url.trim() ? "live" : "mock";

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const trimmed = instructions.trim();
    if (!trimmed) {
      setError("请填写首条检测指令");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const created = await api.createSession({
        project_id: project.id,
        task_id: "P01",
        mode,
        instructions: trimmed,
        title: title.trim() || undefined,
        reasoning_effort: reasoning,
        team_enabled: teamEnabled,
      });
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
          ? `${project.name} · ${mode === "live" ? "实时 Live" : "模拟 Mock"}`
          : mode === "live"
            ? "实时 Live 会话"
            : "模拟 Mock 会话"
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
            <Icon name={submitting ? "refresh" : "plus"} size={18} />
            {submitting ? "正在创建…" : "创建并开始检测"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field
          label="会话标题（可选）"
          htmlFor={`${formId}-title`}
          hint="留空则使用首条指令或默认任务标题。"
        >
          <input
            id={`${formId}-title`}
            type="text"
            value={title}
            maxLength={120}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="例如：登录入口弱口令复测"
            autoComplete="off"
            disabled={submitting}
          />
        </Field>
        <Field
          label="首条检测指令"
          htmlFor={`${formId}-instructions`}
          required
          hint="每次新建都需要重新填写；不会预填或复用上一个会话的指令。"
        >
          <textarea
            id={`${formId}-instructions`}
            data-autofocus
            rows={5}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder="例如：先做一轮侦察，识别开放服务与登录入口，再验证常见 Web 漏洞并保留证据。"
            disabled={submitting}
            required
          />
        </Field>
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
        <label className="checkbox-field" htmlFor={`${formId}-team`}>
          <input
            id={`${formId}-team`}
            type="checkbox"
            checked={teamEnabled}
            onChange={(event) => setTeamEnabled(event.target.checked)}
            disabled={submitting}
          />
          <span>
            <strong>启用智能体团队协作</strong>
            <small>
              Planner 第一轮前并行运行 Scout / Pentester / Reviewer 三个专家角色，综合会诊后写入知识库与规划上下文（仅 live 会话调用真实团队模型；mock 会话使用确定性简报）。
            </small>
          </span>
        </label>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}
