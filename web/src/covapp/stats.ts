// Percentage math + tree lookup shared by every covapp chrome/page.
// Thresholds are ALWAYS an argument, never a module-level constant —
// they come from `IndexPayload.thresholds` (store v4, Global Constraints),
// so a report with different thresholds colors correctly without a code
// change.
import type { DirNode, FileNode, LineStatBucket, StatBucket, Stats, Thresholds } from "./types";

/** `null` when `total` is 0 (nothing to divide by — e.g. an uncoverable
 * node) rather than NaN/Infinity, so callers can render "—" instead of a
 * bogus percentage. */
export function pct(hit: number, total: number): number | null {
  return total > 0 ? (100 * hit) / total : null;
}

export type PctClass = "pct-high" | "pct-mid" | "pct-low" | "pct-na";

/** `>= high` wins over `>= medium` wins over low; `null` (no data) is its
 * own bucket, never coerced into "low". */
export function pctClass(p: number | null, thresholds: Thresholds): PctClass {
  if (p === null) return "pct-na";
  if (p >= thresholds.high) return "pct-high";
  if (p >= thresholds.medium) return "pct-mid";
  return "pct-low";
}

/** Text-color class per pct bucket — the single copy (was triplicated across
 * DirectoryPage/RunsPage/StatsCard), using the same tokens
 * EventEditor.tsx/DataWarningsBanner.tsx use for error/warning text. */
export const PCT_TEXT: Record<PctClass, string> = {
  "pct-high": "text-success-primary",
  "pct-mid": "text-warning-primary",
  "pct-low": "text-error-primary",
  "pct-na": "text-quaternary",
};

/** What marks a figure the tier pin leaves out; the titles below name what it
 * is not counted in. */
const EXCLUDED_TIER_MARK = "excluded by tier pin";
/** A figure the tier pin leaves out (an unselected tier's tree column, stats
 * card row or per-line hit cell) keeps its real value, dimmed under this
 * title: "—" stays reserved for "cannot be computed". */
export const EXCLUDED_TIER_TITLE = `${EXCLUDED_TIER_MARK}: not counted in Line %`;
/** The same mark on a branch pill's unselected tier. */
export const EXCLUDED_BRANCH_TITLE = `${EXCLUDED_TIER_MARK}: not counted in Branch %`;
export const EXCLUDED_TIER_CLASS = "opacity-50";

/** One decimal place + "%", "—" for null (mirrors the mockup's `fmt()`). */
export function fmtPct(p: number | null): string {
  if (p === null) return "—";
  return `${(Math.round(p * 10) / 10).toFixed(1)}%`;
}

/** Trivial today (the tree already carries a rolled-up `Stats` per node), and
 * UNUSED in production: nothing outside `stats.test.ts` calls it, and every
 * page reads `.stats` off the node directly (DirectoryPage and RunsPage both
 * hand `node.stats` straight to `tierRows`). It was added as a named seam for
 * a later change that needs to DERIVE stats rather than read them — focus-mode
 * filtering is the motivating case — so it is an intention, not a boundary,
 * and reaching for `.stats` violates nothing. Kept deliberately rather than
 * deleted; adopting it is what would make it a seam. */
export function nodeStats(node: DirNode | FileNode): Stats {
  return node.stats;
}

/** Walks `tree` by directory name for every segment but the last, which may
 * additionally match a file. Empty `segments` resolves to `tree` itself.
 * Returns `null` as soon as a segment can't be resolved (unknown dir, or a
 * last segment that matches neither a dir nor a file). */
export function findNode(tree: DirNode, segments: string[]): DirNode | FileNode | null {
  if (segments.length === 0) return tree;

  let current: DirNode = tree;
  for (let i = 0; i < segments.length; i++) {
    const segment = segments[i];
    const dir = current.dirs.find((d) => d.name === segment);
    if (dir) {
      current = dir;
      continue;
    }
    if (i === segments.length - 1) {
      const file = current.files.find((f) => f.name === segment);
      if (file) return file;
    }
    return null;
  }
  return current;
}

/** All-zero `Stats`: a node nothing was counted in. Test fixtures start from it,
 * and the directory page uses it for a ticket that touched nothing. `lines` and `branches` merge over complete default buckets,
 * so a caller names only the fields it sets (the scoped maps included); every
 * other override replaces its whole sub-object. */
export function emptyStats(
  overrides: Omit<Partial<Stats>, "lines" | "branches"> & {
    lines?: Partial<LineStatBucket>;
    branches?: Partial<StatBucket>;
  } = {},
): Stats {
  const { lines, branches, ...rest } = overrides;
  return {
    lines: {
      total: 0,
      hit: 0,
      per_tier: {},
      tier_sets: {},
      ctx_tier_sets: {},
      product_tier_sets: {},
      ctx_product_tier_sets: {},
      asserted_per_tier: {},
      asserted_only: 0,
      ...lines,
    },
    branches: {
      total: 0,
      hit: 0,
      per_tier: {},
      tier_sets: {},
      ctx_tier_sets: {},
      product_tier_sets: {},
      ctx_product_tier_sets: {},
      ...branches,
    },
    flags: { stale: 0, aging: 0, excluded: 0 },
    ctx_lines: {},
    product_lines: {},
    ...rest,
  };
}
