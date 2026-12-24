import { useId, useState } from "react";
import type {
  McpLogs,
  McpServer,
  McpToolInfo,
  McpToolPolicyPatch,
} from "../../api";
import { Icon } from "../../components/ui";
import {
  mcpConnectionLabel,
  mcpConnectionTone,
  mcpRuntimeLabel,
  mcpRuntimeTone,
  mcpStatusLabel,
  mcpStatusTone,
  mcpTransportLabel,
  mcpTransportTone,
} from "../../labels";
import {
  CatalogIcon,
  CatalogIconButton,
  CatalogSwitch,
  MetaChip,
} from "./CatalogUI";
import { McpToolPolicyRow } from "./McpToolPolicyRow";
import {
  EMPTY_MCP_CONNECTION,
  formatServerInfo,
  serverRuntime,
  serverTransport,
  truncateLog,
} from "./toolsShared";

export function McpServerCard({
  server,
  busyAction,
  logs: serverLogs,
  logsError: serverLogsError,
  toolBusy,
  onToggle,
  onEdit,
  onRefresh,
  onLoadLogs,
  onCloseLogs,
  onDelete,
  onUpdateToolPolicy,
}: {
  server: McpServer;
  busyAction?: string;
  logs?: McpLogs;
  logsError?: string;
  toolBusy: Record<string, string>;
  onToggle: (enabled: boolean) => void;
  onEdit: () => void;
  onRefresh: () => void;
  onLoadLogs: () => void;
  onCloseLogs: () => void;
  onDelete: () => void;
  onUpdateToolPolicy: (
    tool: McpToolInfo,
    patch: McpToolPolicyPatch,
  ) => void | Promise<void>;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const baseId = useId();
  const detailsId = `${baseId}-details`;
  const logsId = `${baseId}-logs`;

  const busy = Boolean(busyAction);
  const busyText =
    busyAction === "toggle"
      ? "正在保存…"
      : busyAction === "refresh"
        ? "正在测试连接…"
        : busyAction === "logs"
          ? "正在读取日志…"
          : "正在处理，请稍候";
  const toolCount = server.tools?.length ?? 0;
  const transport = serverTransport(server);
  const runtime = serverRuntime(server);
  const isHttp = transport === "http";
  const connection = server.connection ?? EMPTY_MCP_CONNECTION;
  const commandLine = [server.command, ...(server.args ?? [])]
    .filter(Boolean)
    .join(" ");
  const endpoint = isHttp
    ? server.url || "未配置 URL"
    : commandLine || "未配置启动命令";
  const endpointMissing = isHttp ? !server.url : !commandLine;
  const keyNames = isHttp ? server.header_keys ?? [] : server.env_keys ?? [];
  const latencyLabel =
    connection.latency_ms === null || connection.latency_ms === undefined
      ? "—"
      : `${connection.latency_ms} ms`;
  const serverInfoText = formatServerInfo(server.server_info);

  return (
    <li
      className={`catalog-card catalog-card--mcp${
        detailsOpen ? " is-expanded" : ""
      }`}
    >
      <div className="catalog-card__top">
        <CatalogIcon name="layers" tone="teal" />
        <div className="catalog-card__heading">
          <div className="catalog-card__titleline">
            <h3 title={server.name}>{server.name}</h3>
            <code className="catalog-card__tag" title={server.id}>
              {server.id}
            </code>
          </div>
        </div>
        <CatalogSwitch
          checked={server.enabled}
          busy={busyAction === "toggle"}
          disabled={busy}
          label={`启用 MCP 服务器「${server.name}」`}
          title={
            busy
              ? busyText
              : server.enabled
                ? "已启用，点击停用"
                : "已停用，点击启用"
          }
          onChange={() => onToggle(!server.enabled)}
        />
      </div>

      <p
        className={`catalog-card__desc catalog-card__desc--mono${
          endpointMissing ? " is-placeholder" : ""
        }`}
        title={endpoint}
      >
        {endpoint}
      </p>

      <div className="catalog-card__chips">
        <MetaChip
          tone={mcpTransportTone(transport)}
          title={`transport: ${transport}`}
        >
          {mcpTransportLabel(transport)}
        </MetaChip>
        <MetaChip
          tone={mcpRuntimeTone(runtime)}
          title={`runtime: ${runtime}`}
        >
          {mcpRuntimeLabel(runtime)}
        </MetaChip>
        <MetaChip
          tone={mcpConnectionTone(connection.state)}
          dot
          title={`connection.state: ${connection.state}`}
        >
          {mcpConnectionLabel(connection.state)}
        </MetaChip>
        <MetaChip title="已注册工具数">{toolCount} 个工具</MetaChip>
        <MetaChip
          tone={mcpStatusTone(server.status)}
          dot
          title={`探测状态 status: ${server.status}`}
        >
          {mcpStatusLabel(server.status)}
        </MetaChip>
      </div>

      {server.last_error ? (
        <p className="catalog-card__alert" role="alert">
          <Icon name="alert" size={16} />
          <span>{server.last_error}</span>
        </p>
      ) : null}
      {connection.last_error && connection.last_error !== server.last_error ? (
        <p className="catalog-card__alert" role="alert">
          <Icon name="alert" size={16} />
          <span>连接错误：{connection.last_error}</span>
        </p>
      ) : null}
      {serverLogsError ? (
        <p className="catalog-card__alert" role="alert">
          <Icon name="alert" size={16} />
          <span>{serverLogsError}</span>
        </p>
      ) : null}

      {detailsOpen ? (
        <div id={detailsId} className="catalog-card__details">
          <dl className="catalog-detail-grid">
            <div className="is-wide">
              <dt>{isHttp ? "URL" : "启动命令"}</dt>
              <dd>
                <code>{endpoint}</code>
              </dd>
            </div>
            {!isHttp && server.image ? (
              <div className="is-wide">
                <dt>镜像</dt>
                <dd>
                  <code>{server.image}</code>
                </dd>
              </div>
            ) : null}
            <div>
              <dt>协议版本</dt>
              <dd title={server.protocol_version || ""}>
                {server.protocol_version || "—"}
              </dd>
            </div>
            <div>
              <dt>服务端</dt>
              <dd title={serverInfoText}>{serverInfoText}</dd>
            </div>
            <div>
              <dt>握手延迟</dt>
              <dd title="最近一次连接握手延迟">{latencyLabel}</dd>
            </div>
            <div>
              <dt>自动重连</dt>
              <dd title="连接自动重连次数">{connection.restarts} 次</dd>
            </div>
            <div>
              <dt>活动连接</dt>
              <dd title="当前活动连接数">{connection.active_connections}</dd>
            </div>
            <div>
              <dt>超时</dt>
              <dd>{server.timeout_s} 秒</dd>
            </div>
            <div className="is-wide">
              <dt>{isHttp ? "Headers" : "环境变量"}</dt>
              <dd title={keyNames.join(", ") || ""}>
                {keyNames.length ? keyNames.join("、") : "无"}
              </dd>
            </div>
            <div className="is-wide">
              <dt>服务器 ID</dt>
              <dd>
                <code>{server.id}</code>
              </dd>
            </div>
          </dl>
        </div>
      ) : null}

      {serverLogs ? (
        <div
          id={logsId}
          className="mcp-logs"
          aria-label={`${server.name} 连接日志`}
        >
          <div className="mcp-logs__head">
            <strong>连接日志</strong>
            <span className="mcp-logs__meta">
              {mcpConnectionLabel(
                serverLogs.connection?.state ?? connection.state,
              )}{" "}
              · 重启 {serverLogs.connection?.restarts ?? connection.restarts}{" "}
              · 活动连接{" "}
              {serverLogs.connection?.active_connections ??
                connection.active_connections}
            </span>
            <button
              type="button"
              className="btn btn--sm btn--ghost"
              onClick={onCloseLogs}
            >
              收起
            </button>
          </div>
          {serverLogs.connection?.last_error &&
          serverLogs.connection.last_error !== connection.last_error ? (
            <p className="catalog-card__alert" role="alert">
              <Icon name="alert" size={16} />
              <span>{serverLogs.connection.last_error}</span>
            </p>
          ) : null}
          <div className="mcp-logs__block">
            <span className="mcp-logs__label">
              stderr（最近 200 行，最多显示 8000 字符）
            </span>
            <pre className="mcp-log-pre">
              {truncateLog(serverLogs.stderr || "") || "（无 stderr 输出）"}
            </pre>
          </div>
          <div className="mcp-logs__block">
            <span className="mcp-logs__label">
              连接通知 / 日志（{(serverLogs.logs ?? []).length} 条）
            </span>
            <pre className="mcp-log-pre">
              {truncateLog((serverLogs.logs ?? []).join("\n")) ||
                "（暂无连接日志）"}
            </pre>
          </div>
        </div>
      ) : null}

      {toolCount > 0 ? (
        <details className="mcp-tools">
          <summary>工具列表与策略（{toolCount}）</summary>
          <ul className="mcp-tool-list">
            {server.tools.map((tool) => {
              const toolKey = `${server.id}::${tool.name}`;
              return (
                <McpToolPolicyRow
                  key={tool.name}
                  serverId={server.id}
                  tool={tool}
                  busy={Boolean(toolBusy[toolKey])}
                  onUpdate={(patch) => onUpdateToolPolicy(tool, patch)}
                />
              );
            })}
          </ul>
        </details>
      ) : null}

      <div className="catalog-card__footer">
        <div className="catalog-card__actions">
          <CatalogIconButton
            icon="info"
            active={detailsOpen}
            expanded={detailsOpen}
            controls={detailsId}
            onClick={() => setDetailsOpen((open) => !open)}
            label={`${detailsOpen ? "收起" : "查看"} MCP 服务器「${server.name}」的连接详情`}
            title={detailsOpen ? "收起连接详情" : "查看连接详情"}
          />
          <CatalogIconButton
            icon="edit"
            disabled={busy}
            onClick={onEdit}
            label={`编辑 MCP 服务器「${server.name}」`}
            title={busy ? busyText : "编辑 MCP 服务器"}
          />
          <CatalogIconButton
            icon="refresh"
            busy={busyAction === "refresh"}
            disabled={busy}
            onClick={onRefresh}
            label={`测试连接并刷新「${server.name}」的工具`}
            title={
              busyAction === "refresh"
                ? "正在测试连接…"
                : busy
                  ? busyText
                  : "测试连接 / 刷新工具"
            }
          />
          <CatalogIconButton
            icon="activity"
            busy={busyAction === "logs"}
            active={Boolean(serverLogs)}
            expanded={Boolean(serverLogs)}
            controls={logsId}
            disabled={busy}
            onClick={onLoadLogs}
            label={`读取 MCP 服务器「${server.name}」的连接日志`}
            title={
              busyAction === "logs"
                ? "正在读取日志…"
                : busy
                  ? busyText
                  : serverLogs
                    ? "重新读取连接日志"
                    : "读取连接日志"
            }
          />
          <CatalogIconButton
            icon="trash"
            danger
            disabled={busy}
            onClick={onDelete}
            label={`删除 MCP 服务器「${server.name}」`}
            title={busy ? busyText : "删除 MCP 服务器"}
          />
        </div>
      </div>
    </li>
  );
}
