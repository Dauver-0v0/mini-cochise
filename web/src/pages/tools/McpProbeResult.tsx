import type { McpServer } from "../../api";
import { Icon } from "../../components/ui";
import {
  mcpStatusLabel,
  mcpStatusTone,
  mcpToolFullName,
} from "../../labels";
import { CatalogIconButton, MetaChip } from "./CatalogUI";

export function McpProbeResult({
  probe,
  onClose,
}: {
  probe: { server: McpServer; action: "saved" | "refresh" };
  onClose: () => void;
}) {
  const { server, action } = probe;
  return (
    <section
      className="tools-surface mcp-probe"
      aria-label="MCP 探测结果"
      aria-live="polite"
    >
      <div className="mcp-probe__head">
        <div className="mcp-probe__heading">
          <span className="mcp-probe__badge" aria-hidden="true">
            <Icon name={action === "refresh" ? "refresh" : "shield"} size={18} />
          </span>
          <h2>探测结果：{server.name}</h2>
          <MetaChip
            tone={mcpStatusTone(server.status)}
            dot
            title={`status: ${server.status}`}
          >
            {mcpStatusLabel(server.status)}
          </MetaChip>
          <MetaChip>
            {action === "refresh" ? "刷新工具" : "保存配置"}
          </MetaChip>
        </div>
        <CatalogIconButton
          icon="close"
          onClick={onClose}
          label="关闭探测结果"
          title="关闭探测结果"
        />
      </div>
      {server.last_error ? (
        <p className="catalog-card__alert" role="alert">
          <Icon name="alert" size={16} />
          <span>{server.last_error}</span>
        </p>
      ) : null}
      {server.tools?.length ? (
        <ul className="mcp-probe__tools">
          {server.tools.map((tool) => (
            <li key={tool.name}>
              <code>
                {tool.full_name || mcpToolFullName(server.id, tool.name)}
              </code>
              <span>{tool.description || "暂无描述"}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mcp-probe__empty">
          {server.status === "failed"
            ? "探测失败，未获取到工具列表。"
            : "未探测到工具。"}
        </p>
      )}
    </section>
  );
}
