import { useCallback, useEffect, useId, useState, type FormEvent } from "react";
import {
  api,
  type McpImportResult,
  type McpRuntime,
  type McpTemplate,
} from "../../api";
import { Modal } from "../../components/Modal";
import { Field, Icon, errorMessage } from "../../components/ui";
import {
  mcpRuntimeLabel,
  mcpStatusLabel,
  mcpTransportLabel,
} from "../../labels";
import { MCP_JSON_PLACEHOLDER, templateImportText } from "./toolsShared";

export function McpImportModal({
  open,
  onClose,
  onImported,
}: {
  open: boolean;
  onClose: () => void;
  onImported: (result: McpImportResult) => void | Promise<void>;
}) {
  const formId = useId();
  const [jsonText, setJsonText] = useState("");
  const [templates, setTemplates] = useState<McpTemplate[]>([]);
  const [templatesLoading, setTemplatesLoading] = useState(false);
  const [templatesError, setTemplatesError] = useState("");
  const [selectedTemplateId, setSelectedTemplateId] = useState("");
  const [runtime, setRuntime] = useState<McpRuntime>("container");
  const [timeoutS, setTimeoutS] = useState("30");
  const [enabled, setEnabled] = useState(true);
  const [probe, setProbe] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<McpImportResult | null>(null);

  const loadTemplates = useCallback(async () => {
    setTemplatesLoading(true);
    setTemplatesError("");
    try {
      const response = await api.listMcpTemplates();
      setTemplates(response.templates ?? []);
    } catch (reason) {
      setTemplatesError(errorMessage(reason, "加载 MCP 模板失败"));
    } finally {
      setTemplatesLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setJsonText("");
    setSelectedTemplateId("");
    setRuntime("container");
    setTimeoutS("30");
    setEnabled(true);
    setProbe(false);
    setImporting(false);
    setError("");
    setResult(null);
    void loadTemplates();
  }, [open, loadTemplates]);

  if (!open) return null;

  const selectedTemplate =
    templates.find((item) => item.id === selectedTemplateId) ?? null;

  const handleTemplateChange = (value: string) => {
    setSelectedTemplateId(value);
    setError("");
    if (!value) return;
    const template = templates.find((item) => item.id === value);
    if (template) setJsonText(templateImportText(template));
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (importing) return;
    setError("");
    setResult(null);
    const raw = jsonText.trim();
    if (!raw) {
      setError('请粘贴 JSON 配置，例如 {"mcpServers": {...}}');
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch (parseError) {
      setError(
        `JSON 解析失败：${
          parseError instanceof Error ? parseError.message : String(parseError)
        }`,
      );
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      setError('导入内容需为 JSON 对象，例如 {"mcpServers": {...}}');
      return;
    }
    const record = parsed as Record<string, unknown>;
    let servers: Record<string, unknown>;
    if (record.mcpServers !== undefined) {
      const inner = record.mcpServers;
      if (!inner || typeof inner !== "object" || Array.isArray(inner)) {
        setError(
          'mcpServers 需为服务器对象映射，例如 {"mcpServers": {"name": {...}}}',
        );
        return;
      }
      servers = inner as Record<string, unknown>;
    } else {
      servers = record;
    }
    if (Object.keys(servers).length === 0) {
      setError("mcpServers 为空，请至少填写一个服务器");
      return;
    }
    const timeout = Number(timeoutS.trim() || "30");
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 300) {
      setError("超时需为 1–300 的整数秒");
      return;
    }
    setImporting(true);
    try {
      const response = await api.importMcpServers({
        mcpServers: servers,
        runtime,
        timeout_s: timeout,
        probe,
        enabled,
      });
      setResult(response);
      await onImported(response);
    } catch (reason) {
      setError(errorMessage(reason, "导入 MCP 配置失败"));
    } finally {
      setImporting(false);
    }
  };

  return (
    <Modal
      open={open}
      title="导入 MCP 配置"
      subtitle="粘贴 mcpServers JSON，可一次导入多个 stdio / HTTP 服务器"
      size="lg"
      onClose={() => {
        if (!importing) onClose();
      }}
      footer={
        <>
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onClose}
            disabled={importing}
          >
            关闭
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn--primary"
            disabled={importing}
            aria-busy={importing}
          >
            <Icon name={importing ? "refresh" : "plus"} size={18} />
            {importing ? "正在导入…" : "导入服务器"}
          </button>
        </>
      }
    >
      <form id={formId} className="form-stack" onSubmit={handleSubmit} noValidate>
        <Field
          label="从模板填充（可选）"
          htmlFor={`${formId}-template`}
          hint={
            selectedTemplate?.description ||
            "选择模板会把示例配置填入下方 JSON；占位符如 [ALLOWED_DIR]、[API_BASE_URL] 需手动替换。"
          }
        >
          <select
            id={`${formId}-template`}
            value={selectedTemplateId}
            onChange={(event) => handleTemplateChange(event.target.value)}
            disabled={importing || templatesLoading}
          >
            <option value="">
              {templatesLoading
                ? "正在加载模板…"
                : templates.length
                  ? "请选择模板…"
                  : "暂无可用模板"}
            </option>
            {templates.map((template) => (
              <option key={template.id} value={template.id}>
                {template.name || template.id}
              </option>
            ))}
          </select>
        </Field>
        {templatesError ? (
          <p className="form-error" role="alert">
            {templatesError}{" "}
            <button
              type="button"
              className="btn btn--sm btn--ghost"
              onClick={() => void loadTemplates()}
              disabled={templatesLoading}
            >
              重试加载模板
            </button>
          </p>
        ) : null}
        <Field
          label="配置 JSON"
          htmlFor={`${formId}-json`}
          required
          hint='支持 {"mcpServers": {...}}（或直接粘贴服务器名到配置的映射）；env 值中的 ${VAR} 会从服务端环境变量替换。'
        >
          <textarea
            id={`${formId}-json`}
            className="mcp-json-textarea"
            rows={12}
            value={jsonText}
            onChange={(event) => {
              setJsonText(event.target.value);
              setError("");
            }}
            placeholder={MCP_JSON_PLACEHOLDER}
            spellCheck={false}
            autoComplete="off"
            disabled={importing}
          />
        </Field>
        <div className="form-grid">
          <Field
            label="导入后的运行环境（runtime）"
            htmlFor={`${formId}-runtime`}
            hint="container 为默认；host 仅在明确需要时选择。"
          >
            <select
              id={`${formId}-runtime`}
              value={runtime}
              onChange={(event) =>
                setRuntime(event.target.value === "host" ? "host" : "container")
              }
              disabled={importing}
            >
              <option value="container">container（容器，默认）</option>
              <option value="host">host（宿主机）</option>
            </select>
          </Field>
          <Field
            label="默认超时（秒）"
            htmlFor={`${formId}-timeout`}
            hint="1–300 秒；未在 JSON 中单独指定 timeout_s 的服务器使用该值。"
          >
            <input
              id={`${formId}-timeout`}
              type="number"
              min={1}
              max={300}
              step={1}
              value={timeoutS}
              onChange={(event) => setTimeoutS(event.target.value)}
              disabled={importing}
            />
          </Field>
        </div>
        <label className="checkbox-field" htmlFor={`${formId}-enabled`}>
          <input
            id={`${formId}-enabled`}
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
            disabled={importing}
          />
          <span>
            <strong>导入后启用这些服务器</strong>
            <small>启用后其工具会进入 Agent 可用工具，并可在新建会话时勾选为附加工具。</small>
          </span>
        </label>
        <label className="checkbox-field" htmlFor={`${formId}-probe`}>
          <input
            id={`${formId}-probe`}
            type="checkbox"
            checked={probe}
            onChange={(event) => setProbe(event.target.checked)}
            disabled={importing}
          />
          <span>
            <strong>导入后立即探测工具列表</strong>
            <small>逐个建立真实连接并执行 tools/list，可能较慢；不勾选时服务器保存为「未知」状态，可稍后在卡片上测试连接。</small>
          </span>
        </label>
        {error ? (
          <p className="form-error" role="alert">
            {error}
          </p>
        ) : null}
        {result ? (
          <div className="mcp-import-result" role="status" aria-live="polite">
            <p>
              导入完成：成功 <strong>{result.servers?.length ?? 0}</strong>{" "}
              个，失败 <strong>{result.errors?.length ?? 0}</strong> 个。
            </p>
            {result.servers?.length ? (
              <ul className="mcp-import-result__list" aria-label="导入成功的服务器">
                {result.servers.map((server) => (
                  <li key={server.id}>
                    <code>{server.name}</code>
                    <span>
                      {mcpTransportLabel(server.transport)} ·{" "}
                      {mcpRuntimeLabel(server.runtime)} ·{" "}
                      {mcpStatusLabel(server.status)}
                    </span>
                  </li>
                ))}
              </ul>
            ) : null}
            {result.errors?.length ? (
              <div className="mcp-import-errors" role="alert">
                <strong>失败项</strong>
                <ul>
                  {result.errors.map((item, index) => (
                    <li key={`${index}-${item.name}`}>
                      <code>{item.name || "（未命名）"}</code>
                      <span>{item.error}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}
      </form>
    </Modal>
  );
}
