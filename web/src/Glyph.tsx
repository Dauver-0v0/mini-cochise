import type { PanelId } from "./mock";

export function Glyph({ id }: { id: PanelId }) {
  const common = {
    width: 28,
    height: 28,
    viewBox: "0 0 28 28",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.4,
    strokeLinecap: "square" as const,
    strokeLinejoin: "miter" as const,
    "aria-hidden": true,
  };

  if (id === "auto-tools") {
    return (
      <svg {...common}>
        <path d="M5 14h18M14 5v18" />
        <path d="M8 8l12 12M20 8L8 20" opacity=".65" />
        <rect x="10" y="10" width="8" height="8" />
      </svg>
    );
  }
  if (id === "asset-grid") {
    return (
      <svg {...common}>
        <rect x="5" y="5" width="7" height="7" />
        <rect x="16" y="5" width="7" height="7" />
        <rect x="5" y="16" width="7" height="7" />
        <path d="M16 16h7v7M16 23h7" />
        <path d="M14 5v18M5 14h18" opacity=".45" />
      </svg>
    );
  }
  if (id === "field-records") {
    return (
      <svg {...common}>
        <path d="M7 6h14v16H7z" />
        <path d="M10 10h8M10 14h8M10 18h5" />
        <path d="M4 9V4h5M24 19v5h-5" opacity=".55" />
      </svg>
    );
  }
  if (id === "failure-vault") {
    return (
      <svg {...common}>
        <path d="M14 5l10 18H4L14 5z" />
        <path d="M14 11v5M14 19v1.5" />
      </svg>
    );
  }
  if (id === "intel-repository") {
    return (
      <svg {...common}>
        <path d="M5 7l9-3 9 3v14l-9 3-9-3V7z" />
        <path d="M14 4v20M8 10h3M17 10h3M8 15h3M17 15h3" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <path d="M6 9h16M6 14h16M6 19h16" />
      <rect x="9" y="6" width="4" height="6" fill="var(--bg, #0b0d0e)" />
      <rect x="16" y="11" width="4" height="6" fill="var(--bg, #0b0d0e)" />
      <rect x="11" y="16" width="4" height="6" fill="var(--bg, #0b0d0e)" />
    </svg>
  );
}
