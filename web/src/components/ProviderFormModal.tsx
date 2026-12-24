import { useEffect, useState, type FormEvent } from "react";
import { api, type ApiStyle, type Provider } from "../api";
import { Modal } from "./Modal";
import { Feedback, Icon, errorMessage } from "./ui";

function parseModels(text: string): string[] {
  const seen = new Set<string>();
  const models: string[] = [];
  for (const part of text.split(/[\n,，]+/)) {
    const value = part.trim();
    if (value && !seen.has(value)) {
      seen.add(value);
      models.push(value);
    }
  }
  return models;
}

export function ProviderFormModal({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean;
  editing: Provider | null;
  onClose: () => void;
  onSaved: (provider: Provider) => void | Promise<void>;
}) {
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [apiStyle, setApiStyle] = useState<ApiStyle>("openai");
  const [modelsText, setModelsText] = useState("");
  const [defaultModel, setDefaultModel] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const editingId = editing?.id ?? null;

  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setBaseUrl(editing?.base_url ?? "");
    setApiKey("");
    setShowKey(false);
    setApiStyle(editing?.api_style ?? "openai");
    setModelsText((editing?.models ?? []).join("\n"));
    setDefaultModel(editing?.default_model ?? "");
    setError("");
    setSaving(false);
    // Reset the form only when the dialog opens or switches provider.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, editingId]);

  const parsedModels = parseModels(modelsText);
  const isEdit = Boolean(editing);
  const formId = "provider-form";
  const modelListId = "provider-model-options";

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const nameValue = name.trim();
    const urlValue = baseUrl.trim();
    if (!nameValue) {
      setError("请填写供应商名称");
      return;
    }
    if (!/^https?:\/\//i.test(urlValue)) {
      setError("Base URL 需以 http:// 或 https:// 开头");
      return;
    }
    const models = [...parsedModels];
    let finalDefault = defaultModel.trim();
    if (finalDefault && !models.includes(finalDefault)) models.push(finalDefault);
    if (!finalDefault && models.length > 0) finalDefault = models[0];
    if (models.length === 0 || !finalDefault) {
      setError("请至少填写一个模型，并选择默认模型");
      return;
    }
    if (!isEdit && !apiKey.trim()) {
      setError("新增供应商需要填写 API Key");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const common = {
        name: nameValue,
        base_url: urlValue,
        api_style: apiStyle,
        models,
        default_model: finalDefault,
      };
      const saved = editing
        ? await api.updateProvider(editing.id, {
            ...common,
            ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
          })
        : await api.createProvider({ ...common, api_key: apiKey.trim() });
      await onSaved(saved);
    } catch (reason) {
      setError(errorMessage(reason, "保存供应商失败"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={open}
      title={isEdit ? `编辑供应商：${editing?.name ?? ""}` : "新增模型供应商"}
      subtitle="密钥只保存在后端，接口只回显是否已配置与末 4 位。"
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
            {saving ? "正在保存…" : isEdit ? "保存修改" : "创建供应商"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <div className="field">
          <label className="field__label" htmlFor="pf-name">
            名称 <span className="field__req">*</span>
          </label>
          <input
            id="pf-name"
            type="text"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="例如：OpenAI 官方 / DeepSeek / 本地 LiteLLM"
            data-autofocus
            disabled={saving}
          />
        </div>
        <div className="field">
          <label className="field__label" htmlFor="pf-url">
            Base URL <span className="field__req">*</span>
          </label>
          <input
            id="pf-url"
            type="url"
            value={baseUrl}
            onChange={(event) => setBaseUrl(event.target.value)}
            placeholder="https://api.openai.com/v1"
            disabled={saving}
          />
          <p className="field__hint">
            OpenAI 兼容接口地址，通常以 /v1 结尾；LiteLLM 代理同样填其访问地址。
          </p>
        </div>
        <div className="field">
          <label className="field__label" htmlFor="pf-key">
            API Key {isEdit ? "" : <span className="field__req">*</span>}
          </label>
          <div className="input-with-action">
            <input
              id="pf-key"
              type={showKey ? "text" : "password"}
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={
                isEdit
                  ? editing?.api_key_set
                    ? `留空表示不更新（已配置 ${editing.api_key_hint || "…"}）`
                    : "留空表示不更新（当前未配置）"
                  : "sk-…（仅保存在后端，不会回显）"
              }
              autoComplete="new-password"
              spellCheck={false}
              disabled={saving}
            />
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => setShowKey((value) => !value)}
              aria-pressed={showKey}
              disabled={saving}
            >
              {showKey ? "隐藏" : "显示"}
            </button>
          </div>
          <p className="field__hint">
            {isEdit
              ? "留空表示保持原密钥不变；填写新值会覆盖保存。密钥永不回显。"
              : "密钥只写入后端密钥存储，页面与日志不会回显完整内容。"}
          </p>
        </div>
        <div className="field">
          <label className="field__label" htmlFor="pf-style">
            接口风格
          </label>
          <select
            id="pf-style"
            value={apiStyle}
            onChange={(event) => setApiStyle(event.target.value as ApiStyle)}
            disabled={saving}
          >
            <option value="openai">openai（标准 OpenAI 兼容）</option>
            <option value="litellm">litellm（LiteLLM 代理）</option>
          </select>
        </div>
        <div className="field">
          <label className="field__label" htmlFor="pf-models">
            模型列表 <span className="field__req">*</span>
          </label>
          <textarea
            id="pf-models"
            rows={4}
            value={modelsText}
            onChange={(event) => setModelsText(event.target.value)}
            placeholder={"每行一个，或用逗号分隔，例如：\ngpt-4o-mini\ngpt-4o\ndeepseek-chat"}
            disabled={saving}
          />
          <p className="field__hint">
            已解析 {parsedModels.length} 个模型；角色分配时会从这里选择。
          </p>
        </div>
        <div className="field">
          <label className="field__label" htmlFor="pf-default">
            默认模型 <span className="field__req">*</span>
          </label>
          <input
            id="pf-default"
            type="text"
            list={modelListId}
            value={defaultModel}
            onChange={(event) => setDefaultModel(event.target.value)}
            placeholder={parsedModels[0] ?? "例如：gpt-4o-mini"}
            disabled={saving}
          />
          <datalist id={modelListId}>
            {parsedModels.map((model) => (
              <option key={model} value={model} />
            ))}
          </datalist>
        </div>
        {error ? <Feedback kind="error">{error}</Feedback> : null}
      </form>
    </Modal>
  );
}
