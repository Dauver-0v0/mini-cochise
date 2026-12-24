import { useEffect, useId, useState, type FormEvent } from "react";
import {
  api,
  type McpRuntime,
  type McpServer,
  type McpServerInput,
  type McpTransport,
} from "../../api";
import { Modal } from "../../components/Modal";
import { Field, Icon, errorMessage, splitLines } from "../../components/ui";
import { parseEnvLines, parseHeaderLines } from "./toolsShared";

export function McpServerModal({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean;
  editing: McpServer | null;
  onClose: () => void;
  onSaved: (server: McpServer) => void | Promise<void>;
}) {
  const formId = useId();
  const [name, setName] = useState("");
  const [transport, setTransport] = useState<McpTransport>("stdio");
  const [runtime, setRuntime] = useState<McpRuntime>("container");
  const [command, setCommand] = useState("");
  const [argsText, setArgsText] = useState("");
  const [envText, setEnvText] = useState("");
  const [clearEnv, setClearEnv] = useState(false);
  const [url, setUrl] = useState("");
  const [headersText, setHeadersText] = useState("");
  const [clearHeaders, setClearHeaders] = useState(false);
  const [image, setImage] = useState("");
  const [timeoutS, setTimeoutS] = useState("30");
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    setName(editing?.name ?? "");
    setTransport(editing?.transport === "http" ? "http" : "stdio");
    setRuntime(editing?.runtime === "host" ? "host" : "container");
    setCommand(editing?.command ?? "");
    setArgsText((editing?.args ?? []).join("\n"));
    setEnvText("");
    setClearEnv(false);
    setUrl(editing?.url ?? "");
    setHeadersText("");
    setClearHeaders(false);
    setImage(editing?.image ?? "");
    setTimeoutS(String(editing?.timeout_s ?? 30));
    setEnabled(editing ? Boolean(editing.enabled) : true);
    setSaving(false);
    setError("");
  }, [open, editing]);

  if (!open) return null;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const trimmedName = name.trim();
    if (!trimmedName) {
      setError("请填写服务器名称");
      return;
    }
    const timeout = Number(timeoutS.trim() || "30");
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 300) {
      setError("超时需为 1–300 的整数秒");
      return;
    }
    const payload: McpServerInput = {
      name: trimmedName,
      transport,
      runtime,
      timeout_s: timeout,
      enabled,
    };
    if (transport === "stdio") {
      const trimmedCommand = command.trim();
      if (!trimmedCommand) {
        setError("请填写启动命令");
        return;
      }
      const parsedEnv = parseEnvLines(envText);
      if (parsedEnv.error) {
        setError(parsedEnv.error);
        return;
      }
      const trimmedImage = image.trim();
      payload.command = trimmedCommand;
      payload.args = splitLines(argsText);
      // Always send the field for stdio: "" clears a previously configured
      // probe image, while a non-empty value sets it.
      payload.image = trimmedImage;
      // Contract env semantics: omit -> keep stored values; {} -> clear.
      if (clearEnv) payload.env = {};
      else if (Object.keys(parsedEnv.env).length > 0) payload.env = parsedEnv.env;
    } else {
      const trimmedUrl = url.trim();
      if (!trimmedUrl) {
        setError("请填写 HTTP URL");
        return;
      }
      if (trimmedUrl.length > 2000) {
        setError("HTTP URL 不能超过 2000 个字符");
        return;
      }
      let parsedUrl: URL;
      try {
        parsedUrl = new URL(trimmedUrl);
      } catch {
        setError("请输入合法的 HTTP(S) URL，例如 https://example.com/mcp");
        return;
      }
      if (parsedUrl.protocol !== "http:" && parsedUrl.protocol !== "https:") {
        setError("只支持 http / https 协议的 URL");
        return;
      }
      if (parsedUrl.username || parsedUrl.password) {
        setError("URL 不能包含用户名或密码，请改用 HTTP Headers");
        return;
      }
      parsedUrl.hash = "";
      const parsedHeaders = parseHeaderLines(headersText);
      if (parsedHeaders.error) {
        setError(parsedHeaders.error);
        return;
      }
      payload.url = parsedUrl.toString();
      // Contract headers semantics: omit -> keep stored values; {} -> clear.
      if (clearHeaders) payload.headers = {};
      else if (Object.keys(parsedHeaders.headers).length > 0) {
        payload.headers = parsedHeaders.headers;
      }
    }
    setSaving(true);
    setError("");
    try {
      const saved = editing
        ? await api.updateMcpServer(editing.id, payload)
        : await api.createMcpServer(payload);
      await onSaved(saved);
    } catch (reason) {
      setError(errorMessage(reason, editing ? "保存 MCP 服务器失败" : "新增 MCP 服务器失败"));
    } finally {
      setSaving(false);
    }
  };

  const existingEnvKeys = editing?.env_keys ?? [];
  const existingHeaderKeys = editing?.header_keys ?? [];
  const isHttp = transport === "http";

  return (
    <Modal
      open={open}
      title={editing ? "编辑 MCP 服务器" : "新增 MCP 服务器"}
      subtitle={
        editing
          ? `${editing.name} · ${editing.id}`
          : `${isHttp ? "Streamable HTTP" : "stdio"} · ${
              runtime === "host" ? "宿主机" : "容器"
            } · 保存后自动探测工具`
      }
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
            {saving ? "正在保存并探测…" : editing ? "保存并重新探测" : "保存并探测"}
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
            placeholder="例如：本地文件系统 MCP"
            autoComplete="off"
            disabled={saving}
            required
          />
        </Field>
        <div className="form-grid">
          <Field
            label="传输方式（transport）"
            htmlFor={`${formId}-transport`}
            hint="stdio 通过标准输入输出运行本地命令；HTTP 使用 Streamable HTTP 连接远程 MCP 端点。"
          >
            <select
              id={`${formId}-transport`}
              value={transport}
              onChange={(event) => {
                setTransport(event.target.value === "http" ? "http" : "stdio");
                setClearEnv(false);
                setClearHeaders(false);
                setError("");
              }}
              disabled={saving}
            >
              <option value="stdio">stdio（标准输入输出）</option>
              <option value="http">HTTP（Streamable HTTP）</option>
            </select>
          </Field>
          <Field
            label="运行环境（runtime）"
            htmlFor={`${formId}-runtime`}
            hint={
              runtime === "container"
                ? "container（默认）：stdio 在会话容器内运行；管理端探测使用一次性容器。"
                : "host：在宿主机直接运行命令，仅在明确需要时选择。"
            }
          >
            <select
              id={`${formId}-runtime`}
              value={runtime}
              onChange={(event) =>
                setRuntime(event.target.value === "host" ? "host" : "container")
              }
              disabled={saving}
            >
              <option value="container">container（容器，默认）</option>
              <option value="host">host（宿主机）</option>
            </select>
          </Field>
        </div>
        {!isHttp ? (
          <>
            <Field
              label="启动命令"
              htmlFor={`${formId}-command`}
              required
              hint="后端以 stdio 启动该命令并通过换行分隔的 JSON-RPC 2.0 通信（initialize → tools/list / tools/call）。"
            >
              <input
                id={`${formId}-command`}
                type="text"
                value={command}
                onChange={(event) => setCommand(event.target.value)}
                placeholder="例如：npx 或 python"
                autoComplete="off"
                disabled={saving}
                required
              />
            </Field>
            <Field
              label="参数（每行一个）"
              htmlFor={`${formId}-args`}
              hint="每个非空行作为一个命令行参数原样传递。"
            >
              <textarea
                id={`${formId}-args`}
                rows={3}
                value={argsText}
                onChange={(event) => setArgsText(event.target.value)}
                placeholder={"-y\n@modelcontextprotocol/server-filesystem\nF:\\workspace"}
                disabled={saving}
              />
            </Field>
            {runtime === "container" ? (
              <Field
                label="容器镜像（可选）"
                htmlFor={`${formId}-image`}
                hint="runtime=container 且没有会话容器时，用于一次性 docker run 探测的镜像名；留空使用后端默认方式。"
              >
                <input
                  id={`${formId}-image`}
                  type="text"
                  value={image}
                  maxLength={300}
                  onChange={(event) => setImage(event.target.value)}
                  placeholder="例如：node:20-alpine"
                  autoComplete="off"
                  disabled={saving}
                />
              </Field>
            ) : null}
            <Field
              label="环境变量（每行 KEY=VALUE）"
              htmlFor={`${formId}-env`}
              hint={
                editing
                  ? `编辑时留空表示保持原 env 不变（当前键：${
                      existingEnvKeys.length ? existingEnvKeys.join("、") : "无"
                    }）；填写后将以这些键值提交。值只保存到密钥存储，界面只显示键名。`
                  : "可选。值保存到密钥存储（secrets），界面与响应只返回键名。"
              }
            >
              <textarea
                id={`${formId}-env`}
                rows={3}
                value={envText}
                onChange={(event) => setEnvText(event.target.value)}
                placeholder={"API_KEY=...\nLOG_LEVEL=info"}
                disabled={saving || clearEnv}
              />
            </Field>
            {editing ? (
              <label className="checkbox-field" htmlFor={`${formId}-clear-env`}>
                <input
                  id={`${formId}-clear-env`}
                  type="checkbox"
                  checked={clearEnv}
                  onChange={(event) => {
                    setClearEnv(event.target.checked);
                    if (event.target.checked) setEnvText("");
                  }}
                  disabled={saving}
                />
                <span>
                  <strong>清空已有环境变量</strong>
                  <small>
                    显式提交空映射 <code>env: {"{}"}</code>，删除该服务器已保存的全部环境变量密钥；不勾选且留空则保持原 env。
                  </small>
                </span>
              </label>
            ) : null}
          </>
        ) : (
          <>
            <Field
              label="HTTP URL"
              htmlFor={`${formId}-url`}
              required
              hint="仅支持 http / https，最长 2000 字符；不能包含用户名、密码或片段。会话内调用需通过任务 scope 预检。"
            >
              <input
                id={`${formId}-url`}
                type="url"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                placeholder="https://example.com/mcp"
                autoComplete="off"
                disabled={saving}
                required
              />
            </Field>
            <Field
              label="HTTP Headers（每行 KEY=VALUE）"
              htmlFor={`${formId}-headers`}
              hint={
                editing
                  ? `编辑时留空表示保持原 headers 不变（当前键：${
                      existingHeaderKeys.length
                        ? existingHeaderKeys.join("、")
                        : "无"
                    }）；填写后将以这些键值提交。值只保存到密钥存储，界面只显示键名。`
                  : "可选，例如 Authorization=Bearer ...；值保存到密钥存储（secrets），界面与响应只返回键名。"
              }
            >
              <textarea
                id={`${formId}-headers`}
                rows={3}
                value={headersText}
                onChange={(event) => setHeadersText(event.target.value)}
                placeholder={"Authorization=Bearer ...\nX-API-Key=..."}
                disabled={saving || clearHeaders}
              />
            </Field>
            {editing ? (
              <label
                className="checkbox-field"
                htmlFor={`${formId}-clear-headers`}
              >
                <input
                  id={`${formId}-clear-headers`}
                  type="checkbox"
                  checked={clearHeaders}
                  onChange={(event) => {
                    setClearHeaders(event.target.checked);
                    if (event.target.checked) setHeadersText("");
                  }}
                  disabled={saving}
                />
                <span>
                  <strong>清空已有 HTTP Headers</strong>
                  <small>
                    显式提交空映射 <code>headers: {"{}"}</code>，删除该服务器已保存的全部 Header 密钥；不勾选且留空则保持原 headers。
                  </small>
                </span>
              </label>
            ) : null}
          </>
        )}
        <Field
          label="超时（秒）"
          htmlFor={`${formId}-timeout`}
          hint="1–300 秒，默认 30 秒；超时后后端会终止探测/调用的子进程。"
        >
          <input
            id={`${formId}-timeout`}
            type="number"
            min={1}
            max={300}
            step={1}
            value={timeoutS}
            onChange={(event) => setTimeoutS(event.target.value)}
            disabled={saving}
          />
        </Field>
        <label className="checkbox-field" htmlFor={`${formId}-enabled`}>
          <input
            id={`${formId}-enabled`}
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
            disabled={saving}
          />
          <span>
            <strong>启用该 MCP 服务器</strong>
            <small>启用后其工具会进入 Agent 可用工具，并可在新建会话时勾选为附加工具。</small>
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
