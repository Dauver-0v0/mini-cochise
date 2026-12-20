export type PanelId =
  | "auto-tools"
  | "asset-grid"
  | "field-records"
  | "failure-vault"
  | "intel-repository"
  | "settings";

export type Tone = "mint" | "cyan" | "amber" | "red";

export interface PanelDef {
  index: string;
  id: PanelId;
  zh: string;
  en: string;
  caption: string;
  tone: Tone;
}

export const panels: PanelDef[] = [
  {
    index: "01",
    id: "auto-tools",
    zh: "自动工具接入",
    en: "AUTO TOOLS",
    caption: "TOOL REGISTRY / API",
    tone: "cyan",
  },
  {
    index: "02",
    id: "asset-grid",
    zh: "资产台账",
    en: "ASSET GRID",
    caption: "SCOPE + EVIDENCE",
    tone: "mint",
  },
  {
    index: "03",
    id: "field-records",
    zh: "历史产物",
    en: "FIELD RECORDS",
    caption: "SESSIONS + TRACES",
    tone: "amber",
  },
  {
    index: "04",
    id: "failure-vault",
    zh: "错题库",
    en: "FAILURE VAULT",
    caption: "LOG-DERIVED",
    tone: "red",
  },
  {
    index: "05",
    id: "intel-repository",
    zh: "知识仓库",
    en: "INTEL REPOSITORY",
    caption: "KB FACTS",
    tone: "cyan",
  },
  {
    index: "06",
    id: "settings",
    zh: "设置",
    en: "SETTINGS",
    caption: "RUNTIME CONFIG",
    tone: "mint",
  },
];
