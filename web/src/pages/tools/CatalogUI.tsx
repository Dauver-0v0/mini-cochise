import type { ReactNode } from "react";
import { Icon } from "../../components/ui";

/** Shared colour families for catalog icon tiles. */
export type CatalogTone = "sky" | "teal" | "violet" | "amber" | "green" | "rose";

/** Compact metadata-chip tones; an empty tone renders neutral. */
export type CatalogChipTone =
  | ""
  | "neutral"
  | "ok"
  | "warn"
  | "bad"
  | "accent"
  | "violet"
  | "amber";

export function CatalogIcon({
  name,
  tone = "sky",
  size = 24,
}: {
  name: string;
  tone?: CatalogTone;
  size?: number;
}) {
  return (
    <span className={`catalog-icon catalog-icon--${tone}`} aria-hidden="true">
      <Icon name={name} size={size} />
    </span>
  );
}

export function MetaChip({
  children,
  tone = "",
  dot = false,
  mono = false,
  title,
}: {
  children: ReactNode;
  tone?: CatalogChipTone;
  dot?: boolean;
  mono?: boolean;
  title?: string;
}) {
  const toneClass = tone && tone !== "neutral" ? ` meta-chip--${tone}` : "";
  return (
    <span
      className={`meta-chip${toneClass}${mono ? " meta-chip--mono" : ""}`}
      title={title}
    >
      {dot ? <span className="meta-chip__dot" aria-hidden="true" /> : null}
      {children}
    </span>
  );
}

/**
 * Real toggle button for a catalog card. The native button stays focusable,
 * exposes role="switch" + aria-checked, and shows a spinner while saving.
 */
export function CatalogSwitch({
  checked,
  onChange,
  label,
  title,
  disabled = false,
  busy = false,
}: {
  checked: boolean;
  onChange: () => void;
  label: string;
  title: string;
  disabled?: boolean;
  busy?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      title={title}
      className={`catalog-switch${checked ? " is-on" : ""}${busy ? " is-busy" : ""}`}
      disabled={disabled}
      aria-busy={busy || undefined}
      onClick={onChange}
    >
      <span className="catalog-switch__track" aria-hidden="true">
        <span className="catalog-switch__thumb">
          {busy ? <span className="tools-spinner tools-spinner--xs" /> : null}
        </span>
      </span>
    </button>
  );
}

/** Circular icon-only card action with tooltip + accessible name. */
export function CatalogIconButton({
  icon,
  label,
  title,
  onClick,
  disabled = false,
  busy = false,
  active = false,
  danger = false,
  expanded,
  controls,
}: {
  icon: string;
  label: string;
  title: string;
  onClick: () => void;
  disabled?: boolean;
  busy?: boolean;
  active?: boolean;
  danger?: boolean;
  expanded?: boolean;
  controls?: string;
}) {
  return (
    <button
      type="button"
      className={`catalog-action${danger ? " catalog-action--danger" : ""}${
        active ? " is-active" : ""
      }`}
      aria-label={label}
      title={title}
      disabled={disabled}
      aria-busy={busy || undefined}
      aria-expanded={expanded}
      aria-controls={controls}
      onClick={onClick}
    >
      {busy ? (
        <span className="tools-spinner" aria-hidden="true" />
      ) : (
        <Icon name={icon} size={18} />
      )}
    </button>
  );
}

/** Plugin-style empty card used for empty catalogs and empty search results. */
export function CatalogEmpty({
  icon = "layers",
  tone = "sky",
  title,
  detail,
  children,
}: {
  icon?: string;
  tone?: CatalogTone;
  title: string;
  detail: string;
  children?: ReactNode;
}) {
  return (
    <div className="catalog-empty">
      <CatalogIcon name={icon} tone={tone} size={28} />
      <h3>{title}</h3>
      <p>{detail}</p>
      {children ? <div className="catalog-empty__actions">{children}</div> : null}
    </div>
  );
}
