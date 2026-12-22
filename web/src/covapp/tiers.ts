// The tier pin's one predicate. A signature (`"0"`, `"0+1"`, `"0*+2"`) names the
// tiers that hit a line, branch, context or product; this module is the only
// place that reads one, mirroring `tier_signature` in
// `src/otto/coverage/renderer/spa_data.py` (indices ascending, joined by `+`,
// an asserted tier suffixed `*`).
import { ownEntry } from "./ownEntry";
import type { BranchJson, IndexPayload, LineJson } from "./types";

/** The tiers a pin keeps. `indices === null` is no pin: every tier counts. */
export interface TierSelection {
  indices: ReadonlySet<number> | null;
  hideAsserted: boolean;
}

/** Map tier NAMES to a selection over `tier_order` indices; unknown names are
 * ignored, and an empty result (or no `index`, as on the guard screen) is no pin. */
export function selectionFor(
  index: IndexPayload | null,
  tiers: readonly string[],
  hideAsserted: boolean,
): TierSelection {
  if (index === null || tiers.length === 0) return { indices: null, hideAsserted };
  const picked = new Set<number>();
  for (const name of tiers) {
    const i = index.tier_order.indexOf(name);
    if (i >= 0) picked.add(i);
  }
  return { indices: picked.size > 0 ? picked : null, hideAsserted };
}

/** Whether `tier` (an index) is kept by the pin. */
export function isTierSelected(sel: TierSelection, tier: number): boolean {
  return sel.indices === null || sel.indices.has(tier);
}

/** One tier in a signature: its `tier_order` index and whether it is starred
 * (its hits on that line are asserted-only). A signature is its parts in
 * ascending tier order, so the first part is the highest-precedence tier. */
export interface SignaturePart {
  tier: number;
  asserted: boolean;
}

/** A signature string (`"0*+2"`) as its parts. */
function parseSignature(sig: string): SignaturePart[] {
  return sig.split("+").map((part) => {
    const asserted = part.endsWith("*");
    return { tier: Number(asserted ? part.slice(0, -1) : part), asserted };
  });
}

/** Whether one part counts: its tier is selected and, under hide-asserted, not starred. */
function partCounts(part: SignaturePart, sel: TierSelection): boolean {
  if (sel.hideAsserted && part.asserted) return false;
  return isTierSelected(sel, part.tier);
}

/** The predicate over a signature's parts: some part counts under `sel`. A caller
 * that asks several selections of one line or branch builds its parts once
 * (`lineParts`, `branchParts`) and asks this per selection. */
export function partsCount(parts: readonly SignaturePart[], sel: TierSelection): boolean {
  return parts.some((part) => partCounts(part, sel));
}

/** No pin and nothing hidden: every tier's every hit counts (the unfiltered figure). */
export const EVERY_TIER: TierSelection = { indices: null, hideAsserted: false };
/** No pin, asserted hits hidden: only real hits count. */
const REAL_HITS_ONLY: TierSelection = { indices: null, hideAsserted: true };

/** One tier's own figure for a line or branch: `tier` is in `parts` and counts on its
 * own, with or without hide-asserted (no selection object is built per call). */
export function tierCounts(
  parts: readonly SignaturePart[],
  tier: number,
  hideAsserted: boolean,
): boolean {
  const sel = hideAsserted ? REAL_HITS_ONLY : EVERY_TIER;
  return parts.some((part) => part.tier === tier && partCounts(part, sel));
}

/** The predicate: some tier in `sig` is selected and, under hide-asserted, not asserted. */
export function signatureCounts(sig: string, sel: TierSelection): boolean {
  return partsCount(parseSignature(sig), sel);
}

/** Count of the items in a signature map that the selection keeps (exact union). */
export function selectedHits(map: Record<string, number> | undefined, sel: TierSelection): number {
  let total = 0;
  for (const [sig, n] of Object.entries(map ?? {})) {
    if (signatureCounts(sig, sel)) total += n;
  }
  return total;
}

/** One tier's own count, derived from the signatures. */
export function tierHits(
  map: Record<string, number> | undefined,
  tier: number,
  hideAsserted: boolean,
): number {
  return selectedHits(map, onlyTier(tier, hideAsserted));
}

/** A line's signature from its per-tier `hits` and `asserted`, `null` when no tier hit it.
 * A tier counts only with a positive hit (an asserted tier with zero hits is not in the
 * signature), as in `tier_signature`; every tier that hit a line is in `tier_order`
 * (the store registers it), so walking `tierOrder` never skips one. */
export function lineSignature(
  line: LineJson | undefined,
  tierOrder: readonly string[],
): string | null {
  const parts = lineParts(line, tierOrder);
  if (parts.length === 0) return null;
  return parts.map((p) => (p.asserted ? `${p.tier}*` : String(p.tier))).join("+");
}

/** A line's signature as parts (`lineSignature`'s one builder); `[]` when no tier hit
 * it or there is no line. */
export function lineParts(
  line: LineJson | undefined,
  tierOrder: readonly string[],
): SignaturePart[] {
  if (line === undefined) return [];
  return hitsParts(line.hits, (tier) => lineAssertedIn(line, tier), tierOrder);
}

/** A branch's signature as parts; never starred (branches carry no assertion). */
export function branchParts(branch: BranchJson, tierOrder: readonly string[]): SignaturePart[] {
  return hitsParts(branch.hits, () => false, tierOrder);
}

/** THE "are `tier`'s hits on `line` asserted (override-sourced)" decision: `tier` is an
 * OWN key of `line.asserted`, as `tier in lr.asserted` is in `tier_signature` (a dict
 * membership test). Never a plain lookup: a tier named `toString` would find
 * `Object.prototype`'s member. The emitter writes the key only while the tier's
 * SOLE hits come from an override, so presence is the whole test. The signature's `*`
 * (`lineParts`) and the file page's hit-cell marker both ask it. */
export function lineAssertedIn(line: LineJson | undefined, tier: string): boolean {
  const asserted = line?.asserted;
  return asserted !== undefined && Object.hasOwn(asserted, tier);
}

/** The parts of per-tier `hits`: each tier with a positive (own) hit, starred when
 * `isAsserted` says so. */
function hitsParts(
  hits: Record<string, number>,
  isAsserted: (tier: string) => boolean,
  tierOrder: readonly string[],
): SignaturePart[] {
  const parts: SignaturePart[] = [];
  tierOrder.forEach((tier, i) => {
    if ((ownEntry(hits, tier) ?? 0) > 0) {
      parts.push({ tier: i, asserted: isAsserted(tier) });
    }
  });
  return parts;
}

/** The highest-precedence tier (first in `tierOrder`) whose hit on `line` counts under
 * `sel`, or `null` when none does: the tier a covered row tints by. Read off the line's
 * parts through the predicate, so it is `lineCovered`'s own answer. */
export function coveringTier(
  line: LineJson | undefined,
  tierOrder: readonly string[],
  sel: TierSelection,
): string | null {
  const part = lineParts(line, tierOrder).find((p) => partCounts(p, sel));
  return part === undefined ? null : (tierOrder[part.tier] ?? null);
}

/** THE "is this line covered" decision on the file page: some tier that hit `line`
 * counts under `sel` (selected and, under hide-asserted, not asserted). The card
 * (`chunkTierRows`, `ticketFileRow`), the row tint (`coveringTier`), the hit cells and
 * the palette's line states ask it — directly, or as `partsCount` over the line's
 * parts built once. */
export function lineCovered(
  line: LineJson | undefined,
  index: IndexPayload,
  sel: TierSelection,
): boolean {
  return partsCount(lineParts(line, index.tier_order), sel);
}

/** Whether a selected tier took `branch`. A tier the pin leaves out never makes a
 * branch unreachable: reachability is the pills' separate question. */
export function branchTaken(branch: BranchJson, index: IndexPayload, sel: TierSelection): boolean {
  return partsCount(branchParts(branch, index.tier_order), sel);
}

/** The selection that keeps `tier` alone: one tier's own figure over a signature map. */
function onlyTier(tier: number, hideAsserted: boolean): TierSelection {
  return { indices: new Set([tier]), hideAsserted };
}

/** Collapse line numbers into sorted inclusive `[first, last]` runs; the twin of
 * `group_ranges` in `src/otto/coverage/ticket_export.py` (shared fixture
 * `tests/_fixtures/range_groups.json`). */
export function coalesceRanges(lines: readonly number[]): [number, number][] {
  const out: [number, number][] = [];
  for (const line of [...lines].sort((a, b) => a - b)) {
    const last = out.at(-1);
    if (last !== undefined && line === last[1] + 1) last[1] = line;
    else out.push([line, line]);
  }
  return out;
}

/** The display label of the tier NAME `name`: a tier with no label shows its
 * name. Read by own key: a tier may be named `toString`. */
export function tierLabel(index: IndexPayload | null, name: string): string {
  return ownEntry(index?.tier_labels, name) ?? name;
}

/** `tierLabel` of each of `names`, in their given order. The one spelling the
 * tier pin's toast and the scope line read, so the two always name a
 * selection alike. */
export function tierLabels(index: IndexPayload | null, names: readonly string[]): string[] {
  return names.map((name) => tierLabel(index, name));
}
