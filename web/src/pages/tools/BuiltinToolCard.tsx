import { useId, useState } from "react";
import type { ToolInfo } from "../../api";
import {
  toolCategoryLabel,
  toolDisplayName,
  toolHealthLabel,
  toolHealthTone,
  toolSourceLabel,
} from "../../labels";
import {
  CatalogIcon,
  CatalogIconButton,
  CatalogSwitch,
  MetaChip,
  type CatalogTone,
} from "./CatalogUI";

function builtinVisual(tool: ToolInfo): { icon: string; tone: CatalogTone } {
  const category = (tool.category || "").trim().toLowerCase();
  const name = tool.name.toLowerCase();
  if (name === "run_shell" || category === "shell") {
    return { icon: "tools", tone: "amber" };
  }
  if (name === "read_file" || category === "file") {
    return { icon: "folder", tone: "sky" };
  }
  if (name === "http_request" || category === "http") {
    return { icon: "link", tone: "violet" };
  }
  if (
    name === "submit_proof" ||
    category === "verify" ||
    category === "verification"
  ) {
    return { icon: "shield", tone: "green" };
  }
  return { icon: "tools", tone: "sky" };
}

export function BuiltinToolCard({
  tool,
  busy,
  onToggle,
}: {
  tool: ToolInfo;
  busy: boolean;
  onToggle: (enabled: boolean) => void;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsId = useId();
  const displayName = toolDisplayName(tool.name);
  const visual = builtinVisual(tool);
  const timeout =
    tool.timeout_s === null || tool.timeout_s === undefined
      ? "—"
      : `${tool.timeout_s} 秒`;

  return (
    <li
      className={`catalog-card catalog-card--builtin${
        detailsOpen ? " is-expanded" : ""
      }`}
    >
      <div className="catalog-card__top">
        <CatalogIcon name={visual.icon} tone={visual.tone} />
        <div className="catalog-card__heading">
          <div className="catalog-card__titleline">
            <h3 title={tool.name}>{displayName}</h3>
            {displayName !== tool.name ? (
              <code className="catalog-card__tag" title={tool.name}>
                {tool.name}
              </code>
            ) : null}
          </div>
        </div>
        <CatalogSwitch
          checked={tool.enabled}
          busy={busy}
          disabled={busy}
          label={`启用工具「${displayName}」`}
          title={
            busy
              ? "正在保存…"
              : tool.enabled
                ? "已启用，点击停用"
                : "已停用，点击启用"
          }
          onChange={() => onToggle(!tool.enabled)}
        />
      </div>

      <p
        className={`catalog-card__desc${
          tool.description ? "" : " is-placeholder"
        }`}
      >
        {tool.description || "暂无描述"}
      </p>

      <div className="catalog-card__chips">
        <MetaChip title={tool.category}>
          {toolCategoryLabel(tool.category)}
        </MetaChip>
        <MetaChip>超时 {timeout}</MetaChip>
        <MetaChip
          tone={toolHealthTone(tool.health)}
          dot
          title={`health: ${tool.health}${
            tool.health_detail ? ` · ${tool.health_detail}` : ""
          }`}
        >
          健康 {toolHealthLabel(tool.health)}
        </MetaChip>
      </div>

      {detailsOpen ? (
        <div id={detailsId} className="catalog-card__details">
          {tool.health_detail ? (
            <div className="catalog-detail-note">
              <span className="catalog-detail-note__label">健康详情</span>
              <span className="catalog-detail-note__text">
                {tool.health_detail}
              </span>
            </div>
          ) : null}
          <dl className="catalog-detail-grid">
            <div>
              <dt>来源</dt>
              <dd title={tool.source}>{toolSourceLabel(tool.source)}</dd>
            </div>
            <div>
              <dt>健康状态</dt>
              <dd title={`health: ${tool.health}`}>
                {toolHealthLabel(tool.health)}
              </dd>
            </div>
          </dl>
          <p className="catalog-detail-footnote">
            调用审批取决于会话权限模式与项目 RoE。
          </p>
        </div>
      ) : null}

      <div className="catalog-card__footer">
        <div className="catalog-card__actions">
          <CatalogIconButton
            icon="info"
            active={detailsOpen}
            expanded={detailsOpen}
            controls={detailsId}
            onClick={() => setDetailsOpen((open) => !open)}
            label={`${detailsOpen ? "收起" : "查看"}「${displayName}」的运行详情`}
            title={detailsOpen ? "收起详情" : "查看详情"}
          />
        </div>
      </div>
    </li>
  );
}
