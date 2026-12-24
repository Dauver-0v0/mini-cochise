import { useId, useState } from "react";
import type {
  McpApproval,
  McpRisk,
  McpToolInfo,
  McpToolPolicyPatch,
} from "../../api";
import {
  MCP_APPROVAL_OPTIONS,
  MCP_RISK_OPTIONS,
  mcpApprovalLabel,
  mcpApprovalTone,
  mcpRiskLabel,
  mcpRiskTone,
  mcpToolFullName,
  pillToneClass,
} from "../../labels";
import { schemaText } from "./toolsShared";

export function McpToolPolicyRow({
  serverId,
  tool,
  busy,
  onUpdate,
}: {
  serverId: string;
  tool: McpToolInfo;
  busy: boolean;
  onUpdate: (patch: McpToolPolicyPatch) => void | Promise<void>;
}) {
  const id = useId();
  const fullName = tool.full_name || mcpToolFullName(serverId, tool.name);
  const enabled = tool.enabled ?? true;
  const risk: McpRisk = tool.risk ?? "active";
  const approval: McpApproval = tool.approval ?? "inherit";
  const schema = tool.input_schema ?? { type: "object" };

  return (
    <li className="mcp-tool-item">
      <div className="mcp-tool-item__head">
        <code title={fullName}>{fullName}</code>
        <span
          className={`pill ${pillToneClass(mcpRiskTone(risk))}`}
          title={`risk: ${risk}`}
        >
          {mcpRiskLabel(risk)}
        </span>
        <span
          className={`pill ${pillToneClass(mcpApprovalTone(approval))}`}
          title={`approval: ${approval}`}
        >
          {mcpApprovalLabel(approval)}
        </span>
        <span className={`pill ${enabled ? "pill--ok" : ""}`}>
          {enabled ? "已启用" : "未启用"}
        </span>
        {busy ? (
          <span className="mcp-policy-busy" role="status" aria-live="polite">
            正在保存策略…
          </span>
        ) : null}
      </div>
      <p className="mcp-tool-item__desc">{tool.description || "暂无描述"}</p>
      <SchemaDetails schema={schema} />
      <div className="mcp-tool-item__policy">
        <label className="mcp-policy-check" htmlFor={`${id}-enabled`}>
          <input
            id={`${id}-enabled`}
            type="checkbox"
            checked={enabled}
            onChange={(event) =>
              void onUpdate({ enabled: event.target.checked })
            }
            disabled={busy}
          />
          <span>启用该工具</span>
        </label>
        <label className="mcp-policy-field" htmlFor={`${id}-risk`}>
          <span>风险等级</span>
          <select
            id={`${id}-risk`}
            value={risk}
            onChange={(event) =>
              void onUpdate({ risk: event.target.value as McpRisk })
            }
            disabled={busy}
            title={
              MCP_RISK_OPTIONS.find((option) => option.value === risk)?.hint
            }
          >
            {MCP_RISK_OPTIONS.map((option) => (
              <option key={option.value} value={option.value} title={option.hint}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="mcp-policy-field" htmlFor={`${id}-approval`}>
          <span>审批策略</span>
          <select
            id={`${id}-approval`}
            value={approval}
            onChange={(event) =>
              void onUpdate({ approval: event.target.value as McpApproval })
            }
            disabled={busy}
            title={
              MCP_APPROVAL_OPTIONS.find((option) => option.value === approval)
                ?.hint
            }
          >
            {MCP_APPROVAL_OPTIONS.map((option) => (
              <option key={option.value} value={option.value} title={option.hint}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
      </div>
    </li>
  );
}

/** Serialize the input schema only once its disclosure is opened. */
function SchemaDetails({ schema }: { schema: unknown }) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="edge-list mcp-schema"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>JSON Schema（input_schema）</summary>
      {open ? <pre>{schemaText(schema)}</pre> : null}
    </details>
  );
}

