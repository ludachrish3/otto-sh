// Ticket context: a report-wide DENOMINATOR filter —
// deliberately the OPPOSITE arithmetic direction from run focus (focus.tsx's
// `?ctx=`, which narrows the NUMERATOR: only that run's hits count, but all
// code stays in view). Pinning a ticket (`?ticket=<id>`, also focus.tsx)
// narrows the DENOMINATOR instead: only that ticket's lines are in scope at
// all. The two compose (focus.tsx's `ctx`/`ticket` are independent hash-
// query params, neither ever clears the other), so "PROJ-412's lines, as
// proven by the manual run" is expressible: ticket scoping picks the
// denominator (which lines exist at all), then a focused context's existing
// numerator logic (ctx_lines / member-run hits) applies on top of that
// narrowed set.
//
// Two callers, two precision levels, because of where each one's data comes
// from:
//   - DirectoryPage scopes a whole subtree using a loaded `TicketChunk`
//     (cov_data/tickets/<chunk>.js) — which carries only per-file OWNED
//     counts and the covered lines as tier-signature counts (`tier_sets`),
//     plus the owned ranges per signature (`owned_by_signature`, read by
//     `ticketMissingRanges`), never the real hit line identities.
//     `ticketChunkScope` hands those counts to `scopeTreeToTicket` —
//     loading every file's own chunk just to scope a directory listing
//     isn't reasonable, so this is the coarsest precision level.
//   - FilePage already has ONE file's full `FileChunk` loaded (per-line
//     `LineJson.ticket`/`hits`/`run`) once the user is looking at it, so
//     `ticketFileRow` computes an EXACT owned/hit count directly from real
//     per-line data, no placeholder arrays involved.

import type { TierStatRow } from "./chrome/StatsCard";
import type { FocusScope } from "./contexts";
import {
  type Count,
  cardCount,
  lineHasMemberHit,
  rowCounts,
  type TierFigure,
  tierFigureRows,
} from "./format";
import {
  coalesceRanges,
  isTierSelected,
  lineCovered,
  selectedHits,
  signatureCounts,
  type TierSelection,
  tierHits,
} from "./tiers";
import type {
  DirNode,
  FileChunk,
  FileNode,
  IndexPayload,
  Stats,
  TicketChunk,
  TicketSummary,
  TicketTotals,
} from "./types";

/** One file's `Stats["lines"]` recomputed against the ticket's OWN lines: `total` is the
 * ticket's owned-line count (never the file's whole-project count) — the entire point of a
 * denominator filter is that a file where the ticket touched 12 of 400 coverable lines
 * reports coverage of those 12, not of the 400 — and `tier_sets` is the chunk's own map.
 * Those two are the whole scoping: every ticket-scoped figure (the tree's columns, the
 * stats card, `ticketTreeRow`) is read off `tier_sets` through the predicate
 * (`rowCounts`), so nothing derives a second copy. There is no whole-file fallback: a
 * whole-file numerator over a ticket denominator is the anti-goal, so a file the chunk
 * carries no `tier_sets` for reads as unhit, never as the project's numbers.
 *
 * Every other `Stats` field carries over from the file's ORIGINAL whole-file stats
 * verbatim and is never read under a ticket: `lines.hit`, `per_tier`,
 * `asserted_per_tier` and `asserted_only` (the signatures determine those figures, and
 * the readers take them from there), and branches/flags/`ctx_lines`/`product_lines`/
 * the run- and product-scoped signature maps, none of which exists in a per-ticket
 * form. Branch % declines under a ticket (not tracked per ticket, as it is not per run),
 * and every caller that has both a ticket and a scope pinned DECLINES the composed
 * number outright rather than reading a run-scoped map against the ticket-scoped
 * denominator (`ticketTreeRow`'s `scope` branch below, and `rowCounts`). */
function scopeFileStats(stats: Stats, owned: number, tierSets: Record<string, number>): Stats {
  return { ...stats, lines: { ...stats.lines, total: owned, tier_sets: tierSets } };
}

function scopeFile(
  file: FileNode,
  owned: Record<string, number>,
  tierSets: Record<string, Record<string, number>>,
): FileNode | null {
  const count = owned[file.path];
  if (count === undefined) return null; // the ticket never touched this file
  return {
    ...file,
    stats: scopeFileStats(file.stats, count, tierSets[file.path] ?? {}),
  };
}

/** A directory's OWN rollup, recomputed as the sum of its (already-scoped)
 * children's `total` and `tier_sets` — the same "denominator = the ticket's lines
 * only" contract `scopeFileStats` applies to one file, aggregated one level up so a
 * directory row (`DirectoryPage`'s tree, or its top StatsCard for "this node and
 * below") reports the scoped figures too, never the original whole-subtree ones. Each
 * child is already scoped (by `scopeFile` or a nested `aggregateDirStats` call), so
 * summing here never reintroduces whole-project counts. */
function aggregateDirStats(stats: Stats, dirs: DirNode[], files: FileNode[]): Stats {
  let total = 0;
  const tier_sets: Record<string, number> = {};
  for (const child of [...dirs, ...files]) {
    total += child.stats.lines.total;
    for (const [sig, count] of Object.entries(child.stats.lines.tier_sets)) {
      tier_sets[sig] = (tier_sets[sig] ?? 0) + count;
    }
  }
  return { ...stats, lines: { ...stats.lines, total, tier_sets } };
}

/** Pure recursive filter: keeps only the files/directories a
 * pinned ticket actually touched, recomputing each surviving file's
 * `stats.lines` denominator (total) AND numerator (from the ticket's own
 * `tier_sets`, `scopeFileStats`) and each surviving directory's rollup as the
 * sum of its scoped children (`aggregateDirStats`) — never a passthrough of
 * the original, whole-project numbers. A directory left with no surviving files
 * or subdirectories is DROPPED rather than rendered as a hollow row (design
 * §6.3: hide non-participating files and the directories they empty, rather
 * than dimming — the deliberate divergence from run focus, which dims instead
 * of hiding because it narrows the numerator only, leaving all code on
 * screen). The whole call returns `null` when the ticket touched nothing
 * anywhere in this subtree — the caller (`DirectoryPage`) treats that as
 * "nothing to show here", not a crash.
 *
 * `owned`/`tierSets` are keyed by `FileNode.path` (display-relative, matching
 * `TicketChunk.files[].path`) — see `ticketChunkScope` for how
 * `DirectoryPage` builds them from a loaded `TicketChunk`. */
export function scopeTreeToTicket(
  node: DirNode,
  owned: Record<string, number>,
  tierSets: Record<string, Record<string, number>>,
): DirNode | null {
  const files = node.files
    .map((f) => scopeFile(f, owned, tierSets))
    .filter((f): f is FileNode => f !== null);
  const dirs = node.dirs
    .map((d) => scopeTreeToTicket(d, owned, tierSets))
    .filter((d): d is DirNode => d !== null);

  if (files.length === 0 && dirs.length === 0) return null;

  return { ...node, dirs, files, stats: aggregateDirStats(node.stats, dirs, files) };
}

/** Converts a loaded `TicketChunk` into the per-file `{owned, tierSets}` maps
 * `scopeTreeToTicket` consumes. A `TicketChunk` carries each file's OWNED count
 * and its covered lines as signature counts (`tier_sets`) — never the real
 * line identities of what is hit (that granularity lives in each file's own
 * `FileChunk`, not loaded for a whole tree at once just to pin a ticket). */
export function ticketChunkScope(chunk: TicketChunk): {
  owned: Record<string, number>;
  tierSets: Record<string, Record<string, number>>;
} {
  const owned: Record<string, number> = {};
  const tierSets: Record<string, Record<string, number>> = {};
  for (const file of chunk.files) {
    owned[file.path] = file.owned;
    tierSets[file.path] = file.tier_sets;
  }
  return { owned, tierSets };
}

/** What the tickets page shows for one ticket (or the deduped totals) under `sel`: the
 * ONE decision behind the row's cells, the column sort and the card's rows. `covered` is
 * the exact union over the ticket's `tier_sets` (`selectedHits`), `uncovered` is
 * `owned - covered`, `line` is `[covered, owned]`, and each tier's own figure is its hits
 * over the same `owned`, `excluded` when the pin leaves the tier out (it keeps its real
 * count). Tickets carry no branch data, so every tier's `branch` is `"na"`. */
export interface TicketFigures {
  owned: number;
  covered: number;
  uncovered: number;
  line: Count;
  tiers: Record<string, TierFigure>;
}

export function ticketFigures(
  t: TicketSummary | TicketTotals,
  index: IndexPayload,
  sel: TierSelection,
): TicketFigures {
  const covered = selectedHits(t.tier_sets, sel);
  const tiers: Record<string, TierFigure> = {};
  index.tier_order.forEach((tier, i) => {
    tiers[tier] = {
      line: [tierHits(t.tier_sets, i, sel.hideAsserted), t.owned],
      branch: "na",
      excluded: !isTierSelected(sel, i),
    };
  });
  return { owned: t.owned, covered, uncovered: t.owned - covered, line: [covered, t.owned], tiers };
}

/** The ticket's own lines in one chunk file that the selection does NOT count as covered:
 * the owned ranges whose signature `sel` does not count, plus the lines no tier hit
 * (`""`), coalesced into ranges. The tickets page's missing-line links read this. */
export function ticketMissingRanges(
  file: TicketChunk["files"][number],
  sel: TierSelection,
): [number, number][] {
  const lines: number[] = [];
  for (const [sig, ranges] of Object.entries(file.owned_by_signature)) {
    if (sig !== "" && signatureCounts(sig, sel)) continue;
    for (const [first, last] of ranges) {
      for (let n = first; n <= last; n++) lines.push(n);
    }
  }
  return coalesceRanges(lines);
}

/** `DirectoryPage`'s ticket-only StatsCard rows: one row per tier followed
 * by the ticket's own summary row. Branch/decision stay `null` — "no data"
 * — because neither is tracked per-ticket (same as `focusedTreeRow`'s
 * branch is `null` because it isn't tracked per-run).
 *
 * The per-tier rows exist because the emitter carries each ticket file's
 * covered lines as signature counts (`TicketChunk.files[].tier_sets`),
 * summed up the scoped tree by `aggregateDirStats`; `rowCounts` reads every
 * figure off them under `selection` (the tier pin, which carries
 * hide-asserted). The numerator is the ticket's lines that THIS tier hit and
 * the denominator is the ticket's line total, so the rows share the
 * summary's denominator and each answers "how much of this ticket did this
 * tier prove?". A tier the pin leaves out keeps its count, marked
 * `excluded`; the summary row counts the selected tiers only.
 *
 * `node` must already be the SCOPED node (`scopeTreeToTicket`'s return
 * value) — this reads its `stats.lines` directly, verbatim, doing no
 * scoping itself. The summary row carries no `dotColor`: unlike a run-focus
 * `Context`, a ticket has no single tier of its own (design §6.1: a
 * ticket's lines can span every tier).
 *
 * Optional `scope`: when a context and/or a product is ALSO pinned, `line`
 * declines to `null` ("no data", same treatment `branch`/`decision` already
 * get) rather than dividing the scope's hits in `scopeTreeSets(stats, scope)` (a whole-file
 * numerator) by `node.stats.lines.total` (the ticket-scoped denominator) —
 * the two aren't commensurable at tree granularity (no per-line ticket+run
 * cross-tab exists without loading every scoped file's own `FileChunk`), so the
 * honest answer is "we don't know", never a plausible-looking but
 * out-of-range percentage (a real fixture: 10 whole-file ctx hits over a
 * 3-line ticket scope reads "333.3%" if computed naively). Contrast
 * `ticketFileRow` below, whose OWN composed case recomputes exactly — it
 * already has one file's full per-line data, which this tree-level function
 * does not. */
export function ticketTreeRow(
  index: IndexPayload,
  node: DirNode,
  ticketId: string,
  selection: TierSelection,
  scope?: FocusScope,
): TierStatRow[] {
  // The figures are `rowCounts`'s, the same ones the directory tree shows for
  // this node: `node.stats` is the ticket-scoped bag (`scopeTreeToTicket`).
  const counts = rowCounts(index, node.stats, { scope, ticketActive: true, selection });
  const summary: TierStatRow = {
    key: "ticket",
    label: scope ? `${ticketId} · ${scope.label}` : ticketId,
    // No `dotColor`: a tree-level ticket row never carries a tier dot (and
    // under `exactOptionalPropertyTypes` omitting it differs from `undefined`).
    line: cardCount(counts.line),
    branch: cardCount(counts.branch),
    decision: null,
  };
  // Composed with a run/product scope there is nothing honest to say per
  // tier (see this function's doc comment): the declining row is the answer.
  if (scope) return [summary];
  return [...tierFigureRows(index, counts), summary];
}

/** `FilePage`'s ticket-scoped StatsCard row — unlike `ticketTreeRow` (which
 * reads pre-scoped counts off a `DirNode`), this recomputes owned/hit
 * directly from the loaded `FileChunk`'s real per-line data (`LineJson.
 * ticket`/`hits`), which FilePage already has in full for the one file it's
 * showing — no placeholder counts needed at this granularity.
 *
 * Optional `scope` composes run/product focus's numerator with the ticket's
 * denominator (spec's headline example: "PROJ-412's lines, as proven by the
 * manual run") — a line counts toward `hit` only if BOTH the ticket owns it
 * AND a member run of `scope` hit it (`lineHasMemberHit`, the same per-run
 * membership test `FilePage.tsx`'s own row tinting and `format.ts`'s
 * `focusedFileRow` use); without `scope`, `lineCovered` under `selection`
 * (the tier pin, which carries hide-asserted) — the file page's one "is this
 * line covered" decision, the one `chunkTierRows` asks. A product (or
 * ctx ∧ product) scope needs no extra handling: `resolveScope` already
 * reduced it to the member runs this reads, cut to the selected tiers (a
 * scope the selection emptied has no member run, so it reads 0). The `scope`
 * branch needs no hide-asserted narrowing: `lineHasMemberHit` reads
 * `line.run` (a run actually recording hits), which an override never
 * populates — real per-run evidence is never asserted-only by construction. */
export function ticketFileRow(
  index: IndexPayload,
  chunk: FileChunk,
  ticketId: string,
  selection: TierSelection,
  scope?: FocusScope,
): TierStatRow[] {
  const memberIds = scope ? new Set(scope.runs.map((r) => r.id)) : null;
  let owned = 0;
  let hit = 0;
  for (const line of Object.values(chunk.lines)) {
    if (!line.ticket?.includes(ticketId)) continue;
    owned++;
    const isHit = memberIds
      ? lineHasMemberHit(line, memberIds)
      : lineCovered(line, index, selection);
    if (isHit) hit++;
  }
  return [
    {
      key: "ticket",
      label: scope ? `${ticketId} · ${scope.label}` : ticketId,
      // No dot for a tier-spanning scope (a bare product): `tier` is `""`
      // there, which is not a key into `tier_colors`.
      ...(scope?.tier ? { dotColor: index.tier_colors[scope.tier] } : {}),
      line: [hit, owned],
      branch: null,
      decision: null,
    },
  ];
}
