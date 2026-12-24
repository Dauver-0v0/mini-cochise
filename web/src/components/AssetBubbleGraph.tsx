import {
  memo,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import type { Graph, GraphEdge, GraphNode } from "../api";
import { EmptyBlock, ErrorBlock, Icon, LoadingBlock } from "./ui";
import {
  clearBubbleLayout,
  loadBubbleLayout,
  nodeSignature,
  saveBubbleLayout,
  type BubbleLayoutPoint,
} from "./bubbleLayoutStorage";

export interface AssetBubbleGraphProps {
  graph: Graph | null;
  loading: boolean;
  error: string;
  onRetry?: () => void;
  selectedId: string | null;
  onSelect: (node: GraphNode | null) => void;
  onCommand?: (prompt: string) => void;
  /** Open the multi-host control terminal focused on this host node. */
  onOpenConsole?: (node: GraphNode) => void;
  commandDisabled?: boolean;
  emptyHint?: ReactNode;
  /**
   * Stable logical key for local hand-layout persistence, e.g. `project:<id>`
   * for project graphs and `session:<id>` for standalone session graphs.
   * Omit (or pass null) to keep layouts in memory only.
   */
  storageKey?: string | null;
}

export interface NodeTypeMeta {
  label: string;
  color: string;
}

export const NODE_TYPE_META: Record<string, NodeTypeMeta> = {
  asset: { label: "资产", color: "#22d3ee" },
  host: { label: "主机", color: "#60a5fa" },
  port: { label: "端口", color: "#a78bfa" },
  service: { label: "服务", color: "#34d399" },
  endpoint: { label: "端点", color: "#fbbf24" },
  finding: { label: "发现", color: "#fb7185" },
  evidence: { label: "证据", color: "#94a3b8" },
  kb: { label: "知识", color: "#f472b6" },
};

const FALLBACK_TYPE_META: NodeTypeMeta = { label: "其他", color: "#64748b" };

export function nodeTypeMeta(type: string): NodeTypeMeta {
  return NODE_TYPE_META[type] ?? FALLBACK_TYPE_META;
}

const TYPE_ORDER = [
  "asset",
  "host",
  "port",
  "service",
  "endpoint",
  "finding",
  "evidence",
  "kb",
];

const STAT_LABELS: Record<string, string> = {
  assets: "资产",
  hosts: "主机",
  ports: "端口",
  services: "服务",
  endpoints: "端点",
  findings: "发现",
  evidence: "证据",
  evidence_total: "证据总数",
  kb: "知识",
  messages: "消息",
  tool_calls: "工具调用",
  steps: "步数",
};

const DESIGN_W = 1500;
const DESIGN_H = 960;

interface LayoutNode {
  id: string;
  x: number;
  y: number;
  r: number;
}

interface Particle extends LayoutNode {
  vx: number;
  vy: number;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function hashString(value: string): number {
  let hash = 2166136261;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function mulberry32(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function typeOrder(type: string): number {
  const index = TYPE_ORDER.indexOf(type);
  return index < 0 ? TYPE_ORDER.length : index;
}

function baseRadius(type: string): number {
  switch (type) {
    case "asset":
      return 50;
    case "host":
      return 46;
    case "finding":
      return 44;
    case "service":
      return 38;
    case "kb":
      return 36;
    case "port":
      return 34;
    case "endpoint":
      return 32;
    case "evidence":
      return 28;
    default:
      return 32;
  }
}

/** Deterministic force-directed layout in a fixed design space. */
export function computeBubbleLayout(
  nodes: GraphNode[],
  edges: GraphEdge[],
): Map<string, LayoutNode> {
  const result = new Map<string, LayoutNode>();
  if (nodes.length === 0) return result;

  const nodeIds = new Set(nodes.map((node) => node.id));
  const adjacency = new Map<string, string[]>();
  nodes.forEach((node) => adjacency.set(node.id, []));
  edges.forEach((edge) => {
    if (
      edge.source !== edge.target &&
      nodeIds.has(edge.source) &&
      nodeIds.has(edge.target)
    ) {
      adjacency.get(edge.source)?.push(edge.target);
      adjacency.get(edge.target)?.push(edge.source);
    }
  });

  const particles: Particle[] = nodes.map((node, index) => {
    const random = mulberry32(hashString(node.id) + 7);
    const degree = adjacency.get(node.id)?.length ?? 0;
    const radius = baseRadius(node.type) + Math.min(degree, 8) * 2.2;
    const ring = 120 + typeOrder(node.type) * 48 + (index % 3) * 16;
    const angle = (index / nodes.length) * Math.PI * 2 + (random() - 0.5) * 0.9;
    return {
      id: node.id,
      x: DESIGN_W / 2 + Math.cos(angle) * ring * 1.3,
      y: DESIGN_H / 2 + Math.sin(angle) * ring * 0.8,
      r: radius,
      vx: 0,
      vy: 0,
    };
  });

  const byId = new Map(particles.map((particle) => [particle.id, particle]));
  const springs: Array<[Particle, Particle]> = [];
  edges.forEach((edge) => {
    const source = byId.get(edge.source);
    const target = byId.get(edge.target);
    if (source && target && source !== target) springs.push([source, target]);
  });

  const idealGap =
    Math.sqrt((DESIGN_W * DESIGN_H) / Math.max(particles.length, 1)) * 0.62;
  const iterations =
    particles.length > 140 ? 90 : particles.length > 70 ? 150 : 230;
  const margin = 70;

  for (let iteration = 0; iteration < iterations; iteration += 1) {
    const alpha = 1 - iteration / iterations;

    /* repulsion */
    for (let i = 0; i < particles.length; i += 1) {
      const a = particles[i];
      for (let j = i + 1; j < particles.length; j += 1) {
        const b = particles[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let dist2 = dx * dx + dy * dy;
        if (dist2 < 1) {
          dx = (i - j) * 0.7 + 0.5;
          dy = (j - i) * 0.5 + 0.7;
          dist2 = dx * dx + dy * dy;
        }
        if (dist2 > 1300 * 1300) continue;
        const dist = Math.sqrt(dist2);
        const ideal = Math.max(a.r + b.r + 58, idealGap);
        const force = ((ideal * ideal) / dist2) * alpha * 1.05;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        a.vx -= fx;
        a.vy -= fy;
        b.vx += fx;
        b.vy += fy;
      }
    }

    /* springs along edges */
    for (const [a, b] of springs) {
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 0.01;
      const desired = a.r + b.r + 96;
      const force = (dist - desired) * 0.0085 * alpha;
      const fx = (dx / dist) * force;
      const fy = (dy / dist) * force;
      a.vx += fx;
      a.vy += fy;
      b.vx -= fx;
      b.vy -= fy;
    }

    /* gravity + integration */
    for (const particle of particles) {
      particle.vx += (DESIGN_W / 2 - particle.x) * 0.0014 * alpha;
      particle.vy += (DESIGN_H / 2 - particle.y) * 0.0014 * alpha;
      particle.vx *= 0.82;
      particle.vy *= 0.82;
      particle.x = clamp(
        particle.x + particle.vx,
        margin + particle.r,
        DESIGN_W - margin - particle.r,
      );
      particle.y = clamp(
        particle.y + particle.vy,
        margin + particle.r,
        DESIGN_H - margin - particle.r,
      );
    }
  }

  particles.forEach((particle) =>
    result.set(particle.id, {
      id: particle.id,
      x: particle.x,
      y: particle.y,
      r: particle.r,
    }),
  );
  return result;
}

function shortenLabel(label: string, max: number): string {
  const text = label.trim();
  if (text.length <= max) return text;
  return `${text.slice(0, Math.max(1, max - 1))}…`;
}

/** Wrap a bubble label into at most two lines of roughly `maxChars` characters. */
function wrapBubbleLabel(
  label: string,
  maxChars: number,
  maxLines: number,
): string[] {
  const text = label.trim().replace(/\s+/g, " ");
  if (text.length <= maxChars) return [text];
  if (maxLines < 2) return [shortenLabel(text, maxChars)];
  const first = text.slice(0, maxChars);
  const spaceIndex = first.lastIndexOf(" ");
  const cut = spaceIndex >= Math.floor(maxChars * 0.45) ? spaceIndex : maxChars;
  const line1 = text.slice(0, cut).trim();
  const rest = text.slice(cut).trim();
  if (!line1) return [shortenLabel(text, maxChars)];
  if (!rest) return [line1];
  if (rest.length <= maxChars) return [line1, rest];
  return [line1, shortenLabel(rest, maxChars)];
}

function metaField(meta: unknown, keys: string[]): string {
  if (!meta || typeof meta !== "object" || Array.isArray(meta)) return "";
  const record = meta as Record<string, unknown>;
  for (const key of keys) {
    const value = record[key];
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) {
      return value
        .map((item) =>
          typeof item === "object" && item !== null
            ? JSON.stringify(item)
            : String(item),
        )
        .join(", ");
    }
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }
  return "";
}

type DragState =
  | {
      mode: "pan";
      pointerId: number;
      startX: number;
      startY: number;
      originX: number;
      originY: number;
      moved: boolean;
    }
  | {
      mode: "node";
      pointerId: number;
      id: string;
      startX: number;
      startY: number;
      origX: number;
      origY: number;
      moved: boolean;
    };

type LayoutNoticeKind = "saved" | "restored" | "reset" | "warn";

interface LayoutNotice {
  kind: LayoutNoticeKind;
  text: string;
}

/** Everything the force-directed layout depends on (labels/meta do not affect it). */
function layoutSignature(nodes: GraphNode[], edges: GraphEdge[]): string {
  let signature = "";
  for (const node of nodes) signature += `${node.id}\u0001${node.type}\u0002`;
  for (const edge of edges) signature += `${edge.source}\u0001${edge.target}\u0002`;
  return signature;
}

function AssetBubbleGraphImpl({
  graph,
  loading,
  error,
  onRetry,
  selectedId,
  onSelect,
  onCommand,
  onOpenConsole,
  commandDisabled = false,
  emptyHint,
  storageKey = null,
}: AssetBubbleGraphProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const [size, setSize] = useState({ w: 900, h: 600 });
  const [positions, setPositions] = useState<Map<string, LayoutNode>>(new Map());
  const positionsRef = useRef<Map<string, LayoutNode>>(new Map());
  const [view, setView] = useState({ x: 0, y: 0, k: 1 });
  const viewRef = useRef(view);
  viewRef.current = view;
  const userInteractedRef = useRef(false);
  const dragRef = useRef<DragState | null>(null);
  const [query, setQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState<Set<string>>(new Set());
  const [commandText, setCommandText] = useState("");
  const [sent, setSent] = useState("");
  const [layoutNotice, setLayoutNotice] = useState<LayoutNotice | null>(null);
  const [hasSavedLayout, setHasSavedLayout] = useState(false);
  const arrowId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const commandInputId = useId();

  const normalizedStorageKey =
    typeof storageKey === "string" && storageKey.trim() ? storageKey.trim() : null;
  const nodes = useMemo(() => graph?.nodes ?? [], [graph]);
  const edges = useMemo(() => graph?.edges ?? [], [graph]);
  const layoutNodes = useMemo(
    () =>
      typeFilter.size === 0
        ? nodes
        : nodes.filter((node) => typeFilter.has(node.type)),
    [nodes, typeFilter],
  );
  const layoutIds = useMemo(
    () => new Set(layoutNodes.map((node) => node.id)),
    [layoutNodes],
  );
  /* Only nodes currently passing the type filter are framed by fitView(). */
  const visibleIdsRef = useRef<Set<string>>(layoutIds);
  visibleIdsRef.current = layoutIds;
  /* The force layout is the most expensive computation here (O(n² × passes)).
     Graph polls return fresh arrays for metadata-only changes; cache the last
     layout by structure so those updates neither recompute positions nor
     reset the positions-state effect below. The layout is always computed for
     the complete node set: type filters only decide what is drawn, so hidden
     nodes keep the same coordinates (and saved hand positions) when shown. */
  const layoutSignatureValue = useMemo(
    () => layoutSignature(nodes, edges),
    [nodes, edges],
  );
  const layoutCacheRef = useRef<{
    signature: string;
    layout: Map<string, LayoutNode>;
  } | null>(null);
  const computed = useMemo(() => {
    const cached = layoutCacheRef.current;
    if (cached && cached.signature === layoutSignatureValue) return cached.layout;
    const layout = computeBubbleLayout(nodes, edges);
    layoutCacheRef.current = { signature: layoutSignatureValue, layout };
    return layout;
  }, [nodes, edges, layoutSignatureValue]);
  /* Hand-layout signature: every node's id + type only (no metadata/edges). */
  const nodeSignatureValue = useMemo(() => nodeSignature(nodes), [nodes]);

  /* Large project graphs are dominated by evidence/KB bookkeeping nodes.
     Start with the attack-surface view and keep the one-click "全部类型"
     escape hatch for evidence-level inspection. */
  const autoFilterRef = useRef(false);
  useEffect(() => {
    if (!graph) {
      autoFilterRef.current = false;
      return;
    }
    if (autoFilterRef.current) return;
    if (nodes.length >= 24) {
      autoFilterRef.current = true;
      setTypeFilter(
        new Set(["asset", "host", "port", "service", "endpoint", "finding"]),
      );
    }
  }, [graph, nodes.length]);

  const nodeById = useMemo(
    () => new Map(nodes.map((node) => [node.id, node])),
    [nodes],
  );
  const selected = selectedId
    ? nodeById.get(selectedId) ?? null
    : null;
  const selectedMeta = selected ? nodeTypeMeta(selected.type) : null;

  /* ---------- container measurement ---------- */
  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;
    const update = () => {
      const rect = element.getBoundingClientRect();
      const w = Math.max(320, Math.round(rect.width));
      const h = Math.max(260, Math.round(rect.height));
      setSize((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  /* ---------- view helpers ---------- */
  const flashLayoutNotice = useCallback((notice: LayoutNotice) => {
    setLayoutNotice(notice);
  }, []);

  /* Auto-dismiss the transient layout hint; a fresh notice restarts the timer. */
  useEffect(() => {
    if (!layoutNotice) return;
    const timer = window.setTimeout(
      () => setLayoutNotice(null),
      layoutNotice.kind === "warn" ? 5000 : 2800,
    );
    return () => window.clearTimeout(timer);
  }, [layoutNotice]);

  const fitView = useCallback(
    (positionMap?: Map<string, LayoutNode>) => {
      const map = positionMap ?? positionsRef.current;
      const element = containerRef.current;
      const width = element?.clientWidth || size.w || 900;
      const height = element?.clientHeight || size.h || 600;
      /* Frame only the nodes passing the current type filter. */
      const visible = visibleIdsRef.current;
      const points = Array.from(map.values()).filter((point) =>
        visible.has(point.id),
      );
      if (points.length === 0) {
        const next = { x: 0, y: 0, k: 1 };
        viewRef.current = next;
        setView(next);
        return;
      }
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      for (const point of points) {
        minX = Math.min(minX, point.x - point.r - 46);
        minY = Math.min(minY, point.y - point.r - 30);
        maxX = Math.max(maxX, point.x + point.r + 46);
        maxY = Math.max(maxY, point.y + point.r + 42);
      }
      const boxW = Math.max(maxX - minX, 1);
      const boxH = Math.max(maxY - minY, 1);
      const k = clamp(Math.min(width / boxW, height / boxH), 0.12, 1.55);
      const next = {
        k,
        x: width / 2 - ((minX + maxX) / 2) * k,
        y: height / 2 - ((minY + maxY) / 2) * k,
      };
      viewRef.current = next;
      setView(next);
    },
    [size.w, size.h],
  );

  const zoomAt = useCallback((factor: number, px: number, py: number) => {
    const current = viewRef.current;
    const nextK = clamp(current.k * factor, 0.12, 3.2);
    const worldX = (px - current.x) / current.k;
    const worldY = (py - current.y) / current.k;
    const next = {
      k: nextK,
      x: px - worldX * nextK,
      y: py - worldY * nextK,
    };
    viewRef.current = next;
    setView(next);
  }, []);

  const zoomCenter = (factor: number) => {
    userInteractedRef.current = true;
    const element = containerRef.current;
    const width = element?.clientWidth || size.w;
    const height = element?.clientHeight || size.h;
    zoomAt(factor, width / 2, height / 2);
  };

  const resetView = () => {
    userInteractedRef.current = false;
    fitView();
  };

  const savedFlagRef = useRef(false);
  const markSavedLayout = useCallback((value: boolean) => {
    savedFlagRef.current = value;
    setHasSavedLayout(value);
  }, []);

  /* Save the whole node map after a completed node drag. */
  const persistManualLayout = useCallback(() => {
    const key = normalizedStorageKey;
    if (!key) return;
    const record: Record<string, BubbleLayoutPoint> = {};
    for (const node of nodes) {
      const position = positionsRef.current.get(node.id);
      if (position && Number.isFinite(position.x) && Number.isFinite(position.y)) {
        record[node.id] = { x: position.x, y: position.y };
      }
    }
    if (Object.keys(record).length === 0) return;
    if (saveBubbleLayout(key, nodeSignatureValue, record)) {
      markSavedLayout(true);
      flashLayoutNotice({ kind: "saved", text: "布局已保存" });
    } else {
      flashLayoutNotice({
        kind: "warn",
        text: "本地存储不可用，布局未保存",
      });
    }
  }, [
    flashLayoutNotice,
    markSavedLayout,
    nodeSignatureValue,
    nodes,
    normalizedStorageKey,
  ]);

  /* "重新布局": discard the saved hand layout, auto-place every node + fit. */
  const relayout = useCallback(() => {
    const fresh = computeBubbleLayout(nodes, edges);
    positionsRef.current = fresh;
    setPositions(new Map(fresh));
    userInteractedRef.current = false;
    if (normalizedStorageKey) clearBubbleLayout(normalizedStorageKey);
    markSavedLayout(false);
    flashLayoutNotice({
      kind: "reset",
      text: normalizedStorageKey
        ? "已重新布局，手工布局已清除"
        : "已重新布局",
    });
    window.requestAnimationFrame(() => fitView(fresh));
  }, [
    edges,
    fitView,
    flashLayoutNotice,
    markSavedLayout,
    nodes,
    normalizedStorageKey,
  ]);

  /*
   * Reconcile positions whenever the graph scope changes:
   *  - key change (project/session switch): rebuild from that key's saved
   *    hand layout when the node signature matches, otherwise auto positions.
   *  - node set/type change under the same key: keep positions of surviving
   *    nodes, place new nodes automatically and drop the now-stale saved
   *    record (loadBubbleLayout removes signature-mismatched entries).
   *  - metadata / edge-only polls: keep every existing position untouched.
   * The restored map is rebuilt from scratch, so React StrictMode's double
   * effect run is idempotent and cannot corrupt or lose a saved layout.
   */
  const layoutScopeRef = useRef<{ key: string | null; signature: string } | null>(
    null,
  );
  useEffect(() => {
    if (!graph) {
      layoutScopeRef.current = null;
      positionsRef.current = new Map();
      setPositions(new Map());
      userInteractedRef.current = false;
      markSavedLayout(false);
      setLayoutNotice(null);
      return;
    }
    const previousScope = layoutScopeRef.current;
    const keyChanged =
      !previousScope || previousScope.key !== normalizedStorageKey;
    const signatureChanged =
      !previousScope || previousScope.signature !== nodeSignatureValue;
    const structureChanged = keyChanged || signatureChanged;
    const previous = positionsRef.current;
    const hadSavedLayout = savedFlagRef.current;
    let saved: Map<string, BubbleLayoutPoint> | null = null;
    if (structureChanged && normalizedStorageKey) {
      /* Signature mismatch or corrupt data is cleared inside loadBubbleLayout. */
      saved = loadBubbleLayout(normalizedStorageKey, nodeSignatureValue);
    }
    const next = new Map<string, LayoutNode>();
    let added = false;
    let restored = 0;
    for (const node of nodes) {
      const base = computed.get(node.id);
      if (!base) continue;
      if (keyChanged) {
        const point = saved?.get(node.id);
        if (point) {
          restored += 1;
          next.set(node.id, { ...base, x: point.x, y: point.y });
        } else {
          next.set(node.id, base);
        }
        continue;
      }
      const existing = previous.get(node.id);
      if (existing) {
        next.set(node.id, existing);
      } else {
        const point = saved?.get(node.id);
        if (point) {
          restored += 1;
          next.set(node.id, { ...base, x: point.x, y: point.y });
        } else {
          next.set(node.id, base);
        }
        added = true;
      }
    }
    layoutScopeRef.current = {
      key: normalizedStorageKey,
      signature: nodeSignatureValue,
    };
    const unchanged =
      !structureChanged && !added && next.size === previous.size;
    if (!unchanged) {
      positionsRef.current = next;
      setPositions(next);
    }

    const staleRecordCleared =
      !keyChanged &&
      signatureChanged &&
      Boolean(normalizedStorageKey) &&
      hadSavedLayout &&
      restored === 0;

    if (keyChanged) {
      markSavedLayout(restored > 0);
      if (restored > 0) {
        flashLayoutNotice({
          kind: "restored",
          text: `已恢复手工布局 · ${restored} 个节点`,
        });
      } else {
        setLayoutNotice(null);
      }
      userInteractedRef.current = false;
      if (next.size > 0) {
        window.requestAnimationFrame(() => fitView(next));
      }
    } else if (signatureChanged) {
      if (restored > 0) {
        markSavedLayout(true);
        flashLayoutNotice({
          kind: "restored",
          text: `已恢复手工布局 · ${restored} 个节点`,
        });
      } else if (staleRecordCleared) {
        markSavedLayout(false);
        flashLayoutNotice({
          kind: "warn",
          text: "节点已变化，旧的手工布局已清除",
        });
      }
      if (added && !userInteractedRef.current) {
        window.requestAnimationFrame(() => fitView(next));
      } else if (previous.size === 0 && next.size > 0) {
        userInteractedRef.current = false;
        window.requestAnimationFrame(() => fitView(next));
      }
    } else if (added && !userInteractedRef.current) {
      window.requestAnimationFrame(() => fitView(next));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    computed,
    fitView,
    flashLayoutNotice,
    graph,
    markSavedLayout,
    nodeSignatureValue,
    nodes,
    normalizedStorageKey,
  ]);

  /* Re-frame when the type filter changes (only if the user hasn't panned/zoomed). */
  useEffect(() => {
    if (!layoutScopeRef.current) return;
    if (userInteractedRef.current) return;
    if (positionsRef.current.size === 0) return;
    fitView();
  }, [layoutIds, fitView]);

  /* keep the graph framed after container resize until the user pans/zooms */
  useEffect(() => {
    if (userInteractedRef.current) return;
    if (positionsRef.current.size === 0) return;
    fitView();
  }, [size.w, size.h, fitView]);

  const hasNodes = Boolean(!loading && !error && graph && nodes.length > 0);

  /* wheel zoom (non-passive listener so preventDefault works) */
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      userInteractedRef.current = true;
      const rect = svg.getBoundingClientRect();
      const px = event.clientX - rect.left;
      const py = event.clientY - rect.top;
      const factor = Math.exp(-event.deltaY * 0.0012);
      zoomAt(factor, px, py);
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, [hasNodes, zoomAt]);

  useEffect(() => {
    setSent("");
    setCommandText("");
  }, [selectedId]);

  /* ---------- pointer interactions ---------- */
  const handleBackgroundPointerDown = (
    event: ReactPointerEvent<SVGSVGElement>,
  ) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const target = event.target as Element | null;
    if (target && target.closest("[data-node-id]")) return;
    const current = viewRef.current;
    dragRef.current = {
      mode: "pan",
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originX: current.x,
      originY: current.y,
      moved: false,
    };
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      /* pointer capture may be unavailable in older engines */
    }
  };

  const handleNodePointerDown = (
    event: ReactPointerEvent<SVGGElement>,
    node: GraphNode,
  ) => {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    event.stopPropagation();
    const position = positionsRef.current.get(node.id);
    if (!position) return;
    dragRef.current = {
      mode: "node",
      pointerId: event.pointerId,
      id: node.id,
      startX: event.clientX,
      startY: event.clientY,
      origX: position.x,
      origY: position.y,
      moved: false,
    };
    const svg = svgRef.current;
    if (svg) {
      try {
        svg.setPointerCapture(event.pointerId);
      } catch {
        /* ignore */
      }
    }
  };

  const handlePointerMove = (event: ReactPointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    if (drag.mode === "pan") {
      const dx = event.clientX - drag.startX;
      const dy = event.clientY - drag.startY;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) > 4) {
        drag.moved = true;
        userInteractedRef.current = true;
      }
      if (!drag.moved) return;
      const current = viewRef.current;
      const next = { ...current, x: drag.originX + dx, y: drag.originY + dy };
      viewRef.current = next;
      setView(next);
    } else {
      const dx = event.clientX - drag.startX;
      const dy = event.clientY - drag.startY;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) > 4) {
        drag.moved = true;
        userInteractedRef.current = true;
      }
      if (!drag.moved) return;
      const k = viewRef.current.k || 1;
      const next = new Map(positionsRef.current);
      const current = next.get(drag.id);
      if (!current) return;
      next.set(drag.id, {
        ...current,
        x: drag.origX + dx / k,
        y: drag.origY + dy / k,
      });
      positionsRef.current = next;
      setPositions(next);
    }
  };

  const finishDrag = (
    event: ReactPointerEvent<SVGSVGElement>,
    cancelled = false,
  ) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragRef.current = null;
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      /* ignore */
    }
    if (cancelled) return;
    if (drag.mode === "node") {
      if (!drag.moved) {
        onSelect(nodeById.get(drag.id) ?? null);
        return;
      }
      /* Persist only when the node really ended up somewhere else. */
      const settled = positionsRef.current.get(drag.id);
      if (
        settled &&
        (Math.abs(settled.x - drag.origX) > 0.01 ||
          Math.abs(settled.y - drag.origY) > 0.01)
      ) {
        persistManualLayout();
      }
      return;
    }
    if (!drag.moved) onSelect(null);
  };

  /* ---------- filtering ---------- */
  const q = query.trim().toLowerCase();
  const presentTypes = useMemo(() => {
    const present = new Set<string>();
    nodes.forEach((node) => present.add(node.type));
    return Array.from(present).sort((a, b) => typeOrder(a) - typeOrder(b));
  }, [nodes]);

  /* Serializing node metadata once per graph (instead of per keystroke ×
     node) keeps search responsive on large graphs. */
  const nodeSearchText = useMemo(() => {
    const map = new Map<string, string>();
    for (const node of nodes) {
      let metaText = "";
      if (node.meta !== undefined && node.meta !== null) {
        if (typeof node.meta === "string") {
          metaText = node.meta;
        } else {
          try {
            metaText = JSON.stringify(node.meta);
          } catch {
            metaText = String(node.meta);
          }
        }
      }
      map.set(
        node.id,
        [node.label, node.id, node.type, node.details ?? "", metaText]
          .join(" ")
          .toLowerCase(),
      );
    }
    return map;
  }, [nodes]);
  const queryOk = (node: GraphNode) =>
    !q || (nodeSearchText.get(node.id) ?? "").includes(q);
  const filteredNodes = useMemo(
    () =>
      typeFilter.size === 0
        ? nodes
        : nodes.filter((node) => typeFilter.has(node.type)),
    [nodes, typeFilter],
  );
  const matchedCount = useMemo(
    () => filteredNodes.filter((node) => queryOk(node)).length,
    // queryOk is a pure function of q + nodeSearchText.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [filteredNodes, nodeSearchText, q],
  );
  const visibleEdges = useMemo(
    () =>
      edges.filter((edge) => {
        const source = nodeById.get(edge.source);
        const target = nodeById.get(edge.target);
        if (!source || !target) return false;
        if (typeFilter.size === 0) return true;
        return typeFilter.has(source.type) && typeFilter.has(target.type);
      }),
    [edges, nodeById, typeFilter],
  );
  const typeCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const node of nodes) {
      counts.set(node.type, (counts.get(node.type) ?? 0) + 1);
    }
    return counts;
  }, [nodes]);
  const metaPretty = useMemo(() => {
    if (!selected?.meta) return "";
    if (typeof selected.meta === "string") return selected.meta;
    try {
      return JSON.stringify(selected.meta, null, 2);
    } catch {
      return String(selected.meta);
    }
  }, [selected?.meta]);

  const toggleType = (type: string) => {
    setTypeFilter((previous) => {
      const next = new Set(previous);
      if (next.has(type)) next.delete(type);
      else next.add(type);
      return next;
    });
  };

  const handleCommandSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const prompt = commandText.trim();
    if (!prompt || !onCommand || commandDisabled) return;
    onCommand(prompt);
    setCommandText("");
    setSent("已发送到 Agent 对话");
  };

  const host = selected
    ? metaField(selected.meta, ["host", "hostname", "ip", "domain", "address", "target"])
    : "";
  const port = selected ? metaField(selected.meta, ["port", "ports"]) : "";
  const service = selected
    ? metaField(selected.meta, ["service", "services", "protocol", "tech", "technologies", "product"])
    : "";
  const evidence = selected
    ? selected.evidence_ids?.length
      ? selected.evidence_ids
      : metaField(selected.meta, ["evidence_ids", "evidence_id", "evidence"])
          .split(", ")
          .filter(Boolean)
    : [];

  const stats = graph?.stats ?? {};

  return (
    <div className="graph-panel">
      <div className="graph-toolbar">
        <div className="graph-search">
          <Icon name="search" size={18} />
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索节点：主机 / 端口 / 服务 / 证据…"
            aria-label="搜索图节点"
            disabled={nodes.length === 0}
          />
          {query ? (
            <button
              type="button"
              className="icon-btn icon-btn--sm"
              onClick={() => setQuery("")}
              aria-label="清空搜索"
            >
              <Icon name="close" size={16} />
            </button>
          ) : null}
        </div>
        <div className="graph-legend" role="group" aria-label="按节点类型过滤">
          {presentTypes.map((type) => {
            const meta = nodeTypeMeta(type);
            const active = typeFilter.size === 0 || typeFilter.has(type);
            const count = typeCounts.get(type) ?? 0;
            return (
              <button
                key={type}
                type="button"
                className={`legend-chip${typeFilter.has(type) ? " is-on" : ""}${
                  active ? "" : " is-off"
                }`}
                style={{ "--chip-color": meta.color } as CSSProperties}
                aria-pressed={typeFilter.has(type)}
                onClick={() => toggleType(type)}
              >
                <i aria-hidden="true" />
                {meta.label}
                <span>{count}</span>
              </button>
            );
          })}
          {typeFilter.size > 0 ? (
            <button
              type="button"
              className="legend-chip legend-chip--reset"
              onClick={() => setTypeFilter(new Set())}
            >
              全部类型
            </button>
          ) : null}
        </div>
        <div className="graph-zoom" role="group" aria-label="视图控制">
          <button
            type="button"
            className="icon-btn"
            onClick={() => zoomCenter(1.2)}
            aria-label="放大"
            title="放大"
          >
            <Icon name="zoomIn" />
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={() => zoomCenter(1 / 1.2)}
            aria-label="缩小"
            title="缩小"
          >
            <Icon name="zoomOut" />
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={resetView}
            aria-label="复位视图"
            title="复位视图：仅重置缩放与平移，保留手工拖拽的节点位置"
          >
            <Icon name="fit" />
          </button>
          <button
            type="button"
            className="icon-btn"
            onClick={relayout}
            aria-label="重新布局"
            title={
              hasSavedLayout
                ? "重新布局：丢弃已保存的手工布局并自动排列"
                : "重新布局：自动排列全部节点"
            }
          >
            <Icon name="refresh" />
          </button>
        </div>
      </div>

      <div className="graph-stats" aria-label="图统计">
        <span className="stat-chip">
          <strong>{nodes.length}</strong> 节点
        </span>
        <span className="stat-chip">
          <strong>{edges.length}</strong> 连线
        </span>
        {q || typeFilter.size > 0 ? (
          <span className="stat-chip stat-chip--accent">
            匹配 {matchedCount} / {nodes.length}
          </span>
        ) : null}
        {Object.entries(stats)
          .filter(([key]) => key !== "nodes" && key !== "edges")
          .map(([key, value]) => (
            <span className="stat-chip" key={key}>
              <strong>{String(value)}</strong> {STAT_LABELS[key] ?? key}
            </span>
          ))}
        {hasSavedLayout && !layoutNotice ? (
          <span
            className="stat-chip graph-layout-saved"
            title="已保存手工拖拽布局；刷新或重新打开后自动恢复"
          >
            <Icon name="pin" size={13} />
            已保存手工布局
          </span>
        ) : null}
        {layoutNotice ? (
          <span
            className={`stat-chip graph-layout-notice graph-layout-notice--${layoutNotice.kind}`}
            role="status"
            aria-live="polite"
          >
            <Icon
              name={
                layoutNotice.kind === "saved" || layoutNotice.kind === "restored"
                  ? "check"
                  : "info"
              }
              size={14}
            />
            {layoutNotice.text}
          </span>
        ) : null}
        <span className="stat-chip stat-chip--hint">
          点击查看详情 · 拖动气泡保存布局 · 拖拽空白平移 · 滚轮缩放
        </span>
      </div>

      <div className="graph-canvas" ref={containerRef}>
        {loading ? (
          <LoadingBlock label="正在加载资产气泡图…" />
        ) : error ? (
          <ErrorBlock message={error} onRetry={onRetry} />
        ) : !graph || nodes.length === 0 ? (
          <div className="graph-empty">
            {emptyHint ?? (
              <EmptyBlock
                icon="graph"
                title="暂无资产节点"
                detail="会话产生资产、服务、发现或证据后，气泡图会在这里实时出现。"
              />
            )}
          </div>
        ) : (
          <>
            <svg
              ref={svgRef}
              className="bubble-svg"
              width={size.w}
              height={size.h}
              viewBox={`0 0 ${size.w} ${size.h}`}
              role="application"
              aria-label="资产气泡图：可拖拽平移、滚轮缩放、点击气泡查看资产详情"
              onPointerDown={handleBackgroundPointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={(event) => finishDrag(event)}
              onPointerCancel={(event) => finishDrag(event, true)}
            >
              <defs>
                <marker
                  id={arrowId}
                  viewBox="0 0 10 10"
                  refX="9"
                  refY="5"
                  markerWidth="7"
                  markerHeight="7"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 0 L 10 5 L 0 10 z" className="bubble-arrow" />
                </marker>
              </defs>
              <g transform={`translate(${view.x},${view.y}) scale(${view.k})`}>
                {visibleEdges.map((edge, index) => {
                  const sourcePos = positions.get(edge.source);
                  const targetPos = positions.get(edge.target);
                  if (!sourcePos || !targetPos) return null;
                  const dx = targetPos.x - sourcePos.x;
                  const dy = targetPos.y - sourcePos.y;
                  const dist = Math.hypot(dx, dy) || 1;
                  const ux = dx / dist;
                  const uy = dy / dist;
                  const x1 = sourcePos.x + ux * (sourcePos.r + 4);
                  const y1 = sourcePos.y + uy * (sourcePos.r + 4);
                  const x2 = targetPos.x - ux * (targetPos.r + 9);
                  const y2 = targetPos.y - uy * (targetPos.r + 9);
                  const midX = (x1 + x2) / 2;
                  const midY = (y1 + y2) / 2;
                  const source = nodeById.get(edge.source);
                  const target = nodeById.get(edge.target);
                  const dim = Boolean(q) && !(source && queryOk(source) && target && queryOk(target));
                  const showLabel =
                    visibleEdges.length <= 8 ||
                    Boolean(q) ||
                    edge.source === selectedId ||
                    edge.target === selectedId;
                  return (
                    <g
                      key={`edge-${edge.source}-${edge.target}-${edge.relation}-${index}`}
                      className={`bubble-edge${dim ? " is-dim" : ""}`}
                    >
                      <line
                        x1={x1}
                        y1={y1}
                        x2={x2}
                        y2={y2}
                        markerEnd={`url(#${arrowId})`}
                      />
                      {edge.relation && showLabel ? (
                        <text x={midX} y={midY - 7} textAnchor="middle">
                          {edge.relation}
                        </text>
                      ) : null}
                    </g>
                  );
                })}
                {filteredNodes.map((node) => {
                    const position = positions.get(node.id);
                    if (!position) return null;
                    const meta = nodeTypeMeta(node.type);
                    const isSelected = node.id === selectedId;
                    const dim = Boolean(q) && !queryOk(node);
                    const twoLines = position.r >= 36;
                    const maxChars = Math.max(
                      3,
                      Math.floor(position.r / (twoLines ? 6.4 : 6.2)),
                    );
                    const labelLines = wrapBubbleLabel(
                      node.label,
                      maxChars,
                      twoLines ? 2 : 1,
                    );
                    return (
                      <g
                        key={node.id}
                        data-node-id={node.id}
                        className={`bubble-node${isSelected ? " is-selected" : ""}${
                          dim ? " is-dim" : ""
                        }`}
                        transform={`translate(${position.x},${position.y})`}
                        style={{ "--bubble-color": meta.color } as CSSProperties}
                        tabIndex={0}
                        role="button"
                        aria-pressed={isSelected}
                        aria-label={`${meta.label}：${node.label}${
                          node.details ? `，${node.details}` : ""
                        }`}
                        onPointerDown={(event) => handleNodePointerDown(event, node)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            onSelect(node);
                          }
                        }}
                      >
                        {isSelected ? (
                          <circle className="bubble-node__halo" r={position.r + 10} />
                        ) : null}
                        <circle className="bubble-node__disc" r={position.r} />
                        {labelLines.map((lineText, lineIndex) => (
                          <text
                            key={lineIndex}
                            className="bubble-node__label"
                            textAnchor="middle"
                            x={0}
                            y={
                              labelLines.length === 1
                                ? -2
                                : lineIndex === 0
                                  ? -10
                                  : 5
                            }
                          >
                            {lineText}
                          </text>
                        ))}
                        <text
                          className="bubble-node__type"
                          textAnchor="middle"
                          y={
                            twoLines
                              ? Math.min(position.r - 9, position.r * 0.58 + 4)
                              : position.r * 0.46 + 4
                          }
                        >
                          {meta.label}
                        </text>
                        <title>{`${meta.label} · ${node.label}`}</title>
                      </g>
                    );
                  })}
              </g>
            </svg>
            {matchedCount === 0 ? (
              <div className="graph-filter-empty" role="status">
                <p>没有匹配当前搜索或过滤条件的节点。</p>
                <button
                  type="button"
                  className="btn btn--sm"
                  onClick={() => {
                    setQuery("");
                    setTypeFilter(new Set());
                  }}
                >
                  清除搜索与过滤
                </button>
              </div>
            ) : null}
          </>
        )}

        {!loading && !error && nodes.length > 0 ? (
          <div className="graph-hint" aria-hidden="true">
            拖拽空白平移 · 拖拽气泡调整位置 · 滚轮缩放
          </div>
        ) : null}

        {selected && selectedMeta && !loading && !error ? (
          <section
            className="node-detail"
            role="region"
            aria-label={`资产详情：${selected.label}`}
          >
            <div className="node-detail__head">
              <span
                className="node-type"
                style={{ "--node-color": selectedMeta.color } as CSSProperties}
              >
                <i aria-hidden="true" />
                {selectedMeta.label}
              </span>
              <h3 title={selected.label}>{selected.label}</h3>
              <button
                type="button"
                className="icon-btn"
                onClick={() => onSelect(null)}
                aria-label="关闭节点详情"
              >
                <Icon name="close" size={18} />
              </button>
            </div>
            <div className="node-detail__body">
              {selected.type === "host" && onOpenConsole ? (
                <button
                  type="button"
                  className="btn btn--primary btn--sm node-console-btn"
                  onClick={() => onOpenConsole(selected)}
                  title={`打开控制终端并定位到 ${selected.label}`}
                >
                  <Icon name="terminal" size={16} />
                  进入控制终端
                </button>
              ) : null}
              <div className="node-detail__facts">
                <div>
                  <span>节点 ID</span>
                  <code>{selected.id}</code>
                </div>
                {host ? (
                  <div>
                    <span>主机 Host</span>
                    <code>{host}</code>
                  </div>
                ) : null}
                {port ? (
                  <div>
                    <span>端口 Port</span>
                    <code>{port}</code>
                  </div>
                ) : null}
                {service ? (
                  <div>
                    <span>服务 Service</span>
                    <code>{service}</code>
                  </div>
                ) : null}
                <div className="node-detail__evidence">
                  <span>证据 Evidence</span>
                  <div className="chips chips--tight">
                    {evidence.length ? (
                      evidence.map((id, index) => (
                        <span className="chip chip--mono" key={`${id}-${index}`}>
                          {id}
                        </span>
                      ))
                    ) : (
                      <span className="muted">暂无证据 ID</span>
                    )}
                  </div>
                </div>
              </div>
              {selected.details ? (
                <p className="node-detail__text">{selected.details}</p>
              ) : null}
              {metaPretty ? (
                <details className="node-detail__meta">
                  <summary>原始元数据</summary>
                  <pre>{metaPretty}</pre>
                </details>
              ) : null}

              {onCommand || (selected.commands && selected.commands.length > 0) ? (
                <form className="node-command" onSubmit={handleCommandSubmit}>
                  <label className="node-command__label" htmlFor={commandInputId}>
                    气泡直接下命令
                  </label>
                  <div className="node-command__row">
                    <input
                      id={commandInputId}
                      type="text"
                      value={commandText}
                      onChange={(event) => setCommandText(event.target.value)}
                      placeholder={`针对「${shortenLabel(selected.label, 16)}」向 Agent 下达命令…`}
                      disabled={commandDisabled}
                    />
                    <button
                      type="submit"
                      className="btn btn--primary"
                      disabled={
                        commandDisabled || !commandText.trim() || !onCommand
                      }
                    >
                      <Icon name="send" size={18} />
                      发送
                    </button>
                  </div>
                  {selected.commands && selected.commands.length > 0 ? (
                    <div
                      className="node-command__quick"
                      role="group"
                      aria-label="快捷命令"
                    >
                      {selected.commands.map((command, index) => (
                        <button
                          key={`${command.label}-${index}`}
                          type="button"
                          className="chip-btn"
                          title={command.prompt}
                          disabled={commandDisabled || !onCommand}
                          onClick={() => {
                            if (!onCommand || commandDisabled) return;
                            onCommand(command.prompt);
                            setSent(`已发送快捷命令：${command.label}`);
                          }}
                        >
                          {command.label}
                        </button>
                      ))}
                    </div>
                  ) : null}
                  {sent ? (
                    <p className="node-command__sent" role="status">
                      {sent}
                    </p>
                  ) : null}
                </form>
              ) : null}
            </div>
          </section>
        ) : null}
      </div>
    </div>
  );
}

export const AssetBubbleGraph = memo(AssetBubbleGraphImpl);
