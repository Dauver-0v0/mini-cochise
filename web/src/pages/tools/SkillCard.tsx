import { useId, useState } from "react";
import type { Skill } from "../../api";
import { formatDateTime } from "../../components/ui";
import {
  CatalogIcon,
  CatalogIconButton,
  CatalogSwitch,
  MetaChip,
} from "./CatalogUI";

export function SkillCard({
  skill,
  busyAction,
  onToggle,
  onEdit,
  onDelete,
}: {
  skill: Skill;
  busyAction?: string;
  onToggle: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsId = useId();
  const busy = Boolean(busyAction);
  const updatedAt = skill.updated_at || skill.created_at;
  const busyText = "正在保存…";

  return (
    <li
      className={`catalog-card catalog-card--skill${
        detailsOpen ? " is-expanded" : ""
      }`}
    >
      <div className="catalog-card__top">
        <CatalogIcon
          name={skill.builtin ? "book" : "sparkles"}
          tone={skill.builtin ? "violet" : "amber"}
        />
        <div className="catalog-card__heading">
          <div className="catalog-card__titleline">
            <h3 title={skill.name}>{skill.name}</h3>
            {skill.id && skill.id !== skill.name ? (
              <code className="catalog-card__tag" title={skill.id}>
                {skill.id}
              </code>
            ) : null}
          </div>
        </div>
        <CatalogSwitch
          checked={skill.enabled}
          busy={busyAction === "toggle"}
          disabled={busy}
          label={`启用技能「${skill.name}」`}
          title={
            busy
              ? busyText
              : skill.enabled
                ? "已启用，点击停用"
                : "已停用，点击启用"
          }
          onChange={onToggle}
        />
      </div>

      <p
        className={`catalog-card__desc${
          skill.description ? "" : " is-placeholder"
        }`}
      >
        {skill.description || "暂无描述"}
      </p>

      <div className="catalog-card__chips">
        <MetaChip
          tone={skill.builtin ? "violet" : "amber"}
          title={skill.builtin ? "内置技能" : "自定义技能"}
        >
          {skill.builtin ? "内置" : "自定义"}
        </MetaChip>
        {(skill.tags ?? []).map((tag) => (
          <MetaChip key={tag}>{tag}</MetaChip>
        ))}
      </div>

      {detailsOpen ? (
        <div id={detailsId} className="catalog-card__details">
          <div className="catalog-detail-note">
            <span className="catalog-detail-note__label">
              指令内容（instructions）
            </span>
            <pre className="catalog-pre">
              {skill.instructions || "（空）"}
            </pre>
          </div>
          <p className="catalog-detail-meta">
            ID <code>{skill.id}</code>
            {updatedAt ? <> · 更新于 {formatDateTime(updatedAt)}</> : null}
          </p>
        </div>
      ) : null}

      <div className="catalog-card__footer">
        <div className="catalog-card__actions">
          <CatalogIconButton
            icon="book"
            active={detailsOpen}
            expanded={detailsOpen}
            controls={detailsId}
            onClick={() => setDetailsOpen((open) => !open)}
            label={`${detailsOpen ? "收起" : "查看"}技能「${skill.name}」的指令内容`}
            title={detailsOpen ? "收起指令内容" : "查看指令内容"}
          />
          <CatalogIconButton
            icon="edit"
            disabled={busy}
            onClick={onEdit}
            label={`编辑技能「${skill.name}」`}
            title={busy ? busyText : "编辑技能"}
          />
          <CatalogIconButton
            icon="trash"
            danger
            disabled={busy || skill.builtin}
            onClick={onDelete}
            label={`删除技能「${skill.name}」`}
            title={
              skill.builtin
                ? "内置技能不可删除（可编辑或停用）"
                : busy
                  ? busyText
                  : "删除自定义技能"
            }
          />
        </div>
      </div>
    </li>
  );
}
