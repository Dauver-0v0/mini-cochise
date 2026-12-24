import { useId, useState } from "react";
import type { ExternalTool } from "../../api";
import { Icon } from "../../components/ui";
import {
  adapterLabel,
  capabilityLabel,
  externalStatusLabel,
  externalStatusTone,
  networkLabel,
} from "../../labels";
import {
  CatalogIcon,
  CatalogIconButton,
  CatalogSwitch,
  MetaChip,
} from "./CatalogUI";

export function ExternalPluginCard({
  tool,
  busyAction,
  onEnable,
  onDisable,
  onDelete,
}: {
  tool: ExternalTool;
  busyAction?: string;
  onEnable: () => void;
  onDisable: () => void;
  onDelete: () => void;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsId = useId();
  const busy = Boolean(busyAction);
  const canEnable = tool.ready_to_enable;
  const switchDisabled = busy || (!tool.enabled && !canEnable);
  const busyText =
    busyAction === "enable"
      ? "正在启用…"
      : busyAction === "toggle"
        ? "正在停用…"
        : "正在处理，请稍候";
  const switchTitle = busy
    ? busyText
    : !tool.enabled && !canEnable
      ? "通过健康检查并满足启用条件后可启用"
      : tool.enabled
        ? "已启用，点击停用"
        : "已停用，点击启用";
  const capabilityText = (tool.capabilities ?? [])
    .map((capability) => capabilityLabel(capability))
    .filter(Boolean)
    .join(" · ");
  const adapter = adapterLabel(tool.adapter_type);

  return (
    <li
      className={`catalog-card catalog-card--plugin${
        detailsOpen ? " is-expanded" : ""
      }`}
    >
      <div className="catalog-card__top">
        <CatalogIcon name="plug" tone="violet" />
        <div className="catalog-card__heading">
          <div className="catalog-card__titleline">
            <h3 title={tool.name}>{tool.name}</h3>
            {tool.id && tool.id !== tool.name ? (
              <code className="catalog-card__tag" title={tool.id}>
                {tool.id}
              </code>
            ) : null}
            {tool.commit ? (
              <code
                className="catalog-card__tag"
                title={`commit ${tool.commit}`}
              >
                {tool.commit.slice(0, 7)}
              </code>
            ) : null}
          </div>
        </div>
        <CatalogSwitch
          checked={tool.enabled}
          busy={busy}
          disabled={switchDisabled}
          label={`启用插件「${tool.name}」`}
          title={switchTitle}
          onChange={() => {
            if (tool.enabled) onDisable();
            else if (canEnable) onEnable();
          }}
        />
      </div>

      <p
        className={`catalog-card__desc${
          capabilityText ? "" : " is-placeholder"
        }`}
      >
        {capabilityText || "暂无能力标签"}
      </p>

      <div className="catalog-card__chips">
        <MetaChip
          tone={externalStatusTone(tool.status)}
          dot
          title={`status: ${tool.status}`}
        >
          {externalStatusLabel(tool.status)}
        </MetaChip>
        <MetaChip title={tool.repo_url}>GitHub</MetaChip>
        {adapter !== "—" && tool.adapter_type !== "unknown" ? (
          <MetaChip title={tool.adapter_type || ""}>适配器 {adapter}</MetaChip>
        ) : null}
        {tool.language ? <MetaChip>{tool.language}</MetaChip> : null}
        <MetaChip>超时 {tool.timeout_s} 秒</MetaChip>
      </div>

      {tool.error ? (
        <p className="catalog-card__alert" role="alert">
          <Icon name="alert" size={16} />
          <span>{tool.error}</span>
        </p>
      ) : null}

      {detailsOpen ? (
        <div id={detailsId} className="catalog-card__details">
          <dl className="catalog-detail-grid">
            <div className="is-wide">
              <dt>仓库</dt>
              <dd>
                <code>{tool.repo_url || "—"}</code>
              </dd>
            </div>
            <div className="is-wide">
              <dt>版本 commit</dt>
              <dd title={tool.commit || ""}>
                <code>{tool.commit || "—"}</code>
              </dd>
            </div>
            <div>
              <dt>许可证</dt>
              <dd>{tool.license || "—"}</dd>
            </div>
            <div>
              <dt>适配器</dt>
              <dd title={tool.adapter_type || ""}>{adapter}</dd>
            </div>
            <div>
              <dt>语言</dt>
              <dd>{tool.language || "—"}</dd>
            </div>
            <div>
              <dt>网络</dt>
              <dd title={tool.network || ""}>{networkLabel(tool.network)}</dd>
            </div>
            <div>
              <dt>超时</dt>
              <dd>{tool.timeout_s} 秒</dd>
            </div>
            <div className="is-wide">
              <dt>入口</dt>
              <dd>
                <code>{tool.entrypoint || "—"}</code>
              </dd>
            </div>
            <div className="is-wide">
              <dt>健康检查</dt>
              <dd>
                {tool.healthcheck_passed ? "已通过" : tool.error || "尚未通过"}
              </dd>
            </div>
            {tool.log_path ? (
              <div className="is-wide">
                <dt>日志路径</dt>
                <dd>
                  <code>{tool.log_path}</code>
                </dd>
              </div>
            ) : null}
          </dl>
          {tool.healthcheck_output ? (
            <details className="catalog-raw">
              <summary>健康检查输出</summary>
              <pre>{tool.healthcheck_output}</pre>
            </details>
          ) : null}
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
            label={`${detailsOpen ? "收起" : "查看"}插件「${tool.name}」的详情`}
            title={detailsOpen ? "收起详情" : "查看详情"}
          />
          <CatalogIconButton
            icon="trash"
            danger
            disabled={busy}
            onClick={onDelete}
            label={`删除插件「${tool.name}」`}
            title={busy ? busyText : "删除插件"}
          />
        </div>
      </div>
    </li>
  );
}
