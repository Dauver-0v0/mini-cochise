import { useEffect, useId, useState, type FormEvent } from "react";
import { api, type Skill, type SkillInput } from "../../api";
import { Modal } from "../../components/Modal";
import { Field, Icon, errorMessage, splitTags } from "../../components/ui";

export function SkillModal({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean;
  editing: Skill | null;
  onClose: () => void;
  onSaved: (skill: Skill) => void | Promise<void>;
}) {
  const formId = useId();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [tagsText, setTagsText] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setDescription(editing?.description ?? "");
    setInstructions(editing?.instructions ?? "");
    setTagsText((editing?.tags ?? []).join(", "));
    setSaving(false);
    setError("");
  }, [open, editing]);

  if (!open) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const trimmedName = name.trim();
    const trimmedInstructions = instructions.trim();
    if (!trimmedName) {
      setError("请填写技能名称");
      return;
    }
    if (!trimmedInstructions) {
      setError("请填写技能说明 / instructions");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const payload: SkillInput = {
        name: trimmedName,
        description: description.trim(),
        instructions: trimmedInstructions,
        tags: splitTags(tagsText),
      };
      const saved = editing
        ? await api.updateSkill(editing.id, payload)
        : await api.createSkill(payload);
      await onSaved(saved);
    } catch (reason) {
      setError(errorMessage(reason, editing ? "保存技能失败" : "新增技能失败"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={editing ? "编辑技能" : "新增技能"}
      subtitle={editing ? `${editing.name}${editing.builtin ? " · 内置技能" : ""}` : "可复用的说明 / 清单"}
      size="md"
      onClose={() => {
        if (!saving) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={saving}
          >
            取消
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn--primary"
            disabled={saving}
            aria-busy={saving}
          >
            <Icon name={saving ? "refresh" : "check"} size={18} />
            {saving ? "正在保存…" : "保存技能"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field label="名称" htmlFor={`${formId}-name`} required>
          <input
            id={`${formId}-name`}
            type="text"
            data-autofocus
            value={name}
            maxLength={120}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：API 越权核查清单"
            autoComplete="off"
            disabled={saving}
            required
          />
        </Field>
        <Field label="描述" htmlFor={`${formId}-desc`}>
          <input
            id={`${formId}-desc`}
            type="text"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="一句话说明这个技能适合什么场景"
            disabled={saving}
          />
        </Field>
        <Field
          label="说明 / instructions"
          htmlFor={`${formId}-instructions`}
          required
          hint="勾选该技能的会话会把这段说明注入规划 / 执行 / 问答上下文（后端会按条数和总长度截断）。"
        >
          <textarea
            id={`${formId}-instructions`}
            rows={8}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder={"例如：\n1. 检查每个接口的鉴权与对象归属校验；\n2. 用两个不同账号对比同一资源的响应差异；\n3. 保留请求与响应证据。"}
            disabled={saving}
            required
          />
        </Field>
        <Field
          label="标签（逗号分隔）"
          htmlFor={`${formId}-tags`}
          hint="用于在列表中快速识别，例如：web, auth, recon"
        >
          <input
            id={`${formId}-tags`}
            type="text"
            value={tagsText}
            onChange={(event) => setTagsText(event.target.value)}
            placeholder="web, auth, check-list"
            disabled={saving}
          />
        </Field>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Modal>
  );
}
