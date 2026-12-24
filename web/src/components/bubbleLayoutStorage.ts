/**
 * Pure persistence helpers for hand-placed asset-bubble layouts.
 *
 * The record is scoped per graph (`project:<id>` / `session:<id>`) and guarded
 * by a structural signature of every node's `id + type`. Labels, metadata and
 * edges may change freely without invalidating a hand layout; adding/removing
 * a node or changing its type changes the signature and the stale record is
 * discarded instead of being applied to a different graph.
 */
import type { GraphNode } from "../api";

export const BUBBLE_LAYOUT_VERSION = 1;
export const BUBBLE_LAYOUT_KEY_PREFIX = "mini-cochise.bubble-layout.v1:";

export interface BubbleLayoutPoint {
  x: number;
  y: number;
}

export interface StoredBubbleLayout {
  version: number;
  signature: string;
  positions: Record<string, BubbleLayoutPoint>;
  savedAt?: string;
}

export type LayoutStorageLike = Pick<
  Storage,
  "getItem" | "setItem" | "removeItem"
>;

function defaultStorage(): LayoutStorageLike | null {
  try {
    if (typeof window === "undefined" || !window.localStorage) return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

function resolveStorage(
  storage?: LayoutStorageLike | null,
): LayoutStorageLike | null {
  if (storage !== undefined) return storage;
  return defaultStorage();
}

/** Full localStorage key for a logical graph key (project / session). */
export function bubbleLayoutStorageKey(storageKey: string): string {
  return `${BUBBLE_LAYOUT_KEY_PREFIX}${storageKey}`;
}

function fnv1a(text: string, seed: number): number {
  let hash = seed >>> 0;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

/**
 * Order-independent digest of all node ids + types. Metadata, labels, edges
 * and array ordering do not contribute. Two differently seeded FNV-1a passes
 * keep the digest compact while making accidental collisions very unlikely.
 */
export function nodeSignature(
  nodes: ReadonlyArray<Pick<GraphNode, "id" | "type">> | null | undefined,
): string {
  const list = nodes ?? [];
  if (list.length === 0) return "empty";
  const entries = list
    .map((node) => [String(node.id ?? ""), String(node.type ?? "")] as const)
    .sort((left, right) => {
      if (left[0] !== right[0]) return left[0] < right[0] ? -1 : 1;
      if (left[1] !== right[1]) return left[1] < right[1] ? -1 : 1;
      return 0;
    });
  const serialized = entries
    .map(([id, type]) => `${id.length}:${id}|${type.length}:${type}`)
    .join(";");
  const first = fnv1a(serialized, 2166136261);
  const second = fnv1a(serialized, 0x9e3779b9);
  return `n${entries.length}-${first.toString(16).padStart(8, "0")}${second
    .toString(16)
    .padStart(8, "0")}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function sanitizePositions(
  raw: unknown,
): Record<string, BubbleLayoutPoint> | null {
  if (!isRecord(raw)) return null;
  const clean: Record<string, BubbleLayoutPoint> = {};
  for (const [id, value] of Object.entries(raw)) {
    if (!id || !isRecord(value)) continue;
    const { x, y } = value;
    if (
      typeof x !== "number" ||
      typeof y !== "number" ||
      !Number.isFinite(x) ||
      !Number.isFinite(y)
    ) {
      continue;
    }
    if (Math.abs(x) > 100000 || Math.abs(y) > 100000) continue;
    clean[id] = { x, y };
  }
  return clean;
}

/** Parse + validate a raw localStorage value. Returns null when unusable. */
export function parseStoredBubbleLayout(
  raw: string | null | undefined,
  expectedSignature?: string,
): StoredBubbleLayout | null {
  if (typeof raw !== "string" || !raw.trim()) return null;
  let payload: unknown;
  try {
    payload = JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
  if (!isRecord(payload)) return null;
  if (payload.version !== BUBBLE_LAYOUT_VERSION) return null;
  if (typeof payload.signature !== "string" || !payload.signature) return null;
  if (
    expectedSignature !== undefined &&
    payload.signature !== expectedSignature
  ) {
    return null;
  }
  const positions = sanitizePositions(payload.positions);
  if (!positions) return null;
  return {
    version: BUBBLE_LAYOUT_VERSION,
    signature: payload.signature,
    positions,
    savedAt: typeof payload.savedAt === "string" ? payload.savedAt : undefined,
  };
}

/**
 * Load the saved hand layout for `storageKey` when its signature matches.
 * Missing / corrupt / stale records are removed and yield an empty map.
 * Every storage access is guarded: disabled storage behaves like "no record".
 */
export function loadBubbleLayout(
  storageKey: string | null | undefined,
  signature: string,
  storage?: LayoutStorageLike | null,
): Map<string, BubbleLayoutPoint> {
  const result = new Map<string, BubbleLayoutPoint>();
  if (!storageKey || !signature) return result;
  const store = resolveStorage(storage);
  if (!store) return result;
  const fullKey = bubbleLayoutStorageKey(storageKey);
  let raw: string | null = null;
  try {
    raw = store.getItem(fullKey);
  } catch {
    return result;
  }
  if (raw === null || raw === undefined) return result;
  const parsed = parseStoredBubbleLayout(raw, signature);
  if (!parsed) {
    /* Stale signature (node set/type changed) or corrupt payload: drop it. */
    try {
      store.removeItem(fullKey);
    } catch {
      /* storage may be read-only / unavailable; nothing else to do */
    }
    return result;
  }
  for (const [id, point] of Object.entries(parsed.positions)) {
    result.set(id, point);
  }
  return result;
}

function toPositionRecord(
  positions:
    | ReadonlyMap<string, BubbleLayoutPoint>
    | Record<string, BubbleLayoutPoint>
    | ReadonlyArray<{ id: string; x: number; y: number }>,
): Record<string, BubbleLayoutPoint> {
  const entries: Array<[string, unknown]> =
    positions instanceof Map
      ? Array.from(positions.entries())
      : Array.isArray(positions)
        ? positions.map((item) => [item.id, { x: item.x, y: item.y }])
        : Object.entries(positions as Record<string, BubbleLayoutPoint>);
  const record: Record<string, BubbleLayoutPoint> = {};
  for (const [id, value] of entries) {
    if (!id || !isRecord(value)) continue;
    const x = value.x;
    const y = value.y;
    if (
      typeof x !== "number" ||
      typeof y !== "number" ||
      !Number.isFinite(x) ||
      !Number.isFinite(y)
    ) {
      continue;
    }
    record[id] = {
      x: Math.round(x * 100) / 100,
      y: Math.round(y * 100) / 100,
    };
  }
  return record;
}

/**
 * Persist the complete hand-placed layout for the current node set.
 * Returns false when storage is unavailable / full; never throws.
 */
export function saveBubbleLayout(
  storageKey: string | null | undefined,
  signature: string,
  positions:
    | ReadonlyMap<string, BubbleLayoutPoint>
    | Record<string, BubbleLayoutPoint>
    | ReadonlyArray<{ id: string; x: number; y: number }>,
  storage?: LayoutStorageLike | null,
): boolean {
  if (!storageKey || !signature) return false;
  const store = resolveStorage(storage);
  if (!store) return false;
  const clean = toPositionRecord(positions);
  if (Object.keys(clean).length === 0) return false;
  const payload: StoredBubbleLayout = {
    version: BUBBLE_LAYOUT_VERSION,
    signature,
    positions: clean,
    savedAt: new Date().toISOString(),
  };
  try {
    store.setItem(bubbleLayoutStorageKey(storageKey), JSON.stringify(payload));
    return true;
  } catch {
    return false;
  }
}

/** Remove any saved layout for this graph (used by "重新布局"). */
export function clearBubbleLayout(
  storageKey: string | null | undefined,
  storage?: LayoutStorageLike | null,
): void {
  if (!storageKey) return;
  const store = resolveStorage(storage);
  if (!store) return;
  try {
    store.removeItem(bubbleLayoutStorageKey(storageKey));
  } catch {
    /* ignore unavailable storage */
  }
}
