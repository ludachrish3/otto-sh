// Minimal shared formatting + page-glue helpers. The ones with more than one
// caller are here because no single page owns them and the pairs DIFFER:
// `crumbsFor` is called by DirectoryPage and FilePage, `tierRows` by
// DirectoryPage and RunsPage. A shared module beats parking each in whichever
// page happened to want it first. The rest — `chunkTierRows`, `focusedFileRow`
// — have exactly one caller today (FilePage) and sit here for cohesion with
// the row shapes above, not because they are shared.
// `meta` stays a plain `ReactNode` prop on AppShell rather than growing a
// `metaLine()` builder — there is nothing today that composing a handful of
// `<b>{n}</b> label` spans inline in each page's glue code doesn't already
// cover cleanly.
import type { Crumb } from "../ui/Breadcrumbs";
import type { TierStatRow } from "./chrome/StatsCard";
import {
  type FocusScope,
  isBareProduct,
  runsByTier,
  scopeRunTiers,
  scopeTreeSets,
} from "./contexts";
import { ownEntry } from "./ownEntry";
import { pct } from "./stats";
import {
  branchParts,
  EVERY_TIER,
  isTierSelected,
  lineParts,
  partsCount,
  selectedHits,
  type TierSelection,
  tierCounts,
  tierHits,
  tierLabel,
} from "./tiers";
import type { CreditJson, FileChunk, IndexPayload, RunJson, StatBucket, Stats } from "./types";

/** Plain digit string — no thousands separators, no rounding. Counts here
 * (line/file/run totals) are page-glue text, not locale-formatted UI
 * copy. */
export function fmtCount(n: number): string {
  return String(n);
}

/** Home crumb (project name -> `#/coverage`) plus one crumb per path
 * segment, each linking to its own prefix (`#/coverage/a`, `#/coverage/a/b`,
 * …). `Breadcrumbs` (ui/Breadcrumbs.tsx) always renders the LAST item as
 * the current, non-link crumb regardless of whether it carries an `href` —
 * so giving every segment an href here is harmless, not a bug.
 *
 * Each segment is `encodeURIComponent`-ed into the href (the `label` stays
 * raw, for display) — the symmetric write-side half of App.tsx's
 * `segmentsFromWildcard`, which `decodeURIComponent`s each segment on read.
 * Without this, a legal file/dir name containing `%`/`#`/other reserved
 * characters round-trips into a `URIError` at render time (no error
 * boundary catches it — the whole app white-screens). */
export function crumbsFor(reportTitle: string, segments: string[]): Crumb[] {
  const crumbs: Crumb[] = [{ label: reportTitle, href: "#/coverage" }];
  let acc = "";
  for (const segment of segments) {
    acc += `/${encodeURIComponent(segment)}`;
    crumbs.push({ label: segment, href: `#/coverage${acc}` });
  }
  return crumbs;
}

/** `encodeURIComponent`-encodes every "/"-separated piece of a raw display
 * path, then rejoins with a literal "/" — the write-side half of App.tsx's
 * `segmentsFromWildcard` (which splits a wildcard capture on raw "/" and
 * `decodeURIComponent`s each piece). A dir/file's raw display path is never
 * pre-encoded, so a name containing `%`, `#`, or other reserved characters
 * would otherwise throw `URIError` on the next render (no error boundary
 * catches it — the whole app white-screens) once the read side tries to
 * decode it. Encoding the whole path in one shot instead of per-segment
 * would also escape the "/" separators themselves, collapsing a
 * multi-segment path into one unrecognizable segment — hence splitting
 * first. Moved here from DirectoryPage.tsx so RunsPage.tsx's
 * top-files links share the same implementation instead of a second private
 * copy — DirectoryPage.tsx now imports this instead of declaring its own. */
export function encodePath(path: string): string {
  return path.split("/").map(encodeURIComponent).join("/");
}

/** A count a row or card shows: `[hit, total]`, or `"na"` where the active
 * filter has no honest number for it (drawn as "—"). */
export type Count = [hit: number, total: number] | "na";

/** The filter a tree node's figures answer under. `ticketActive`: the
 * node's `stats` are already the TICKET-SCOPED ones (`scopeTreeToTicket`). */
export interface RowFilter {
  scope: FocusScope | undefined;
  ticketActive: boolean;
  /** The tier pin (`useFocus().selection`), which carries hide-asserted too. */
  selection: TierSelection;
}

/** One tier's figures in a row: its line and branch counts and whether the
 * tier pin leaves it out (`excluded`: the tier is not selected; with no pin
 * nothing is). An excluded tier still carries its real count — the adapters
 * dim it and sort by it, never hide it. */
export interface TierFigure {
  line: Count;
  branch: Count;
  excluded: boolean;
}

/** The ONE rule for a bare product's per-tier cell: a tier the product has
 * member runs in (`runTiers`, `scopeRunTiers`) reads its count (`hits` of
 * `total`, 0 included), any other tier declines ("no data"). Shared by
 * `rowCounts` (tree and directory card) and `focusedFileRow` (file card). */
function memberTierCount(
  runTiers: ReadonlySet<string> | undefined,
  tier: string,
  hits: number,
  total: number,
): Count {
  return runTiers?.has(tier) ? [hits, total] : "na";
}

/** What one tree node shows under `filter`: its Lines, Branch and each
 * tier's figures. The ONE decision behind the directory tree's cells, its
 * column sort and the stats card's rows (`tierRows`, `focusedTreeRow`,
 * `ticketTreeRow`), so a directory's row in its parent's tree and the card on
 * its own page can never disagree, and a column can never sort by a number
 * other than the one it shows. Every count is read off a signature map
 * (`tier_sets`) through `selectedHits`/`tierHits`; percentages are the
 * adapters' business.
 *
 * - Scope (a context and/or a product) AND a ticket: everything declines.
 *   The scope's map (`scopeTreeSets`) is a whole-file numerator with no
 *   ticket cross-tab, so dividing it by the ticket-scoped total would print
 *   an out-of-range percentage (a real fixture read "333.3%"). FilePage's
 *   `ticketFileRow` recomputes this compose exactly from per-line data
 *   instead.
 * - Scope alone: line = the selection's hits in the scope's map
 *   (`scopeTreeSets`) over the node's total (0 for a scope the selection
 *   emptied: its map holds only its member runs' tiers, none of them kept).
 *   A single-tier scope's own column is that tier's count in the scope's map
 *   (`scopeTreeSets`) — Line % itself while the tier is selected, its real
 *   value (excluded) when the pin empties the scope — and every other tier
 *   reads 0 of total. A tier-spanning scope (`tier: ""`) declines every
 *   tier, except a bare product (no context): each tier it has member runs in
 *   (`scopeRunTiers`, before the pin's cut) reads that tier's count in the
 *   product's map, marked `excluded` when the pin leaves it out, and a tier
 *   it has no runs in declines. Branches follow the same rule over
 *   `branches`' own scoped maps and total, in exactly the tiers the line
 *   column fills.
 * - Otherwise (a ticket alone, or nothing): line = the selection's hits over
 *   `lines.tier_sets`, each tier its own hits there, branch likewise over
 *   `branches.tier_sets`. Under a ticket `tier_sets` is the ticket-scoped
 *   map from the chunk (`scopeTreeToTicket`), and branches decline (a ticket
 *   owns lines, not branches). */
export interface RowCounts {
  line: Count;
  branch: Count;
  tiers: Record<string, TierFigure>;
}

export function rowCounts(index: IndexPayload, stats: Stats, filter: RowFilter): RowCounts {
  const { scope, ticketActive, selection } = filter;
  const total = stats.lines.total;
  const tiers: RowCounts["tiers"] = {};
  const excluded = (i: number) => !isTierSelected(selection, i);
  if (scope !== undefined) {
    if (ticketActive) {
      index.tier_order.forEach((tier, i) => {
        tiers[tier] = { line: "na", branch: "na", excluded: excluded(i) };
      });
      return { line: "na", branch: "na", tiers };
    }
    const runTiers = isBareProduct(scope) ? scopeRunTiers(scope) : undefined;
    // The ONE tier-column rule, asked of lines and of branches: a bucket's
    // own scoped map over its own total.
    const scoped = (bucket: StatBucket) => {
      const sets = scopeTreeSets(bucket, scope);
      const column = (tier: string, i: number): Count => {
        // Branch signatures never carry `*`, so hide-asserted changes only lines.
        const hits = () => tierHits(sets, i, selection.hideAsserted);
        return scope.tier === ""
          ? memberTierCount(runTiers, tier, hits(), bucket.total)
          : tier === scope.tier
            ? [hits(), bucket.total]
            : [0, bucket.total];
      };
      return { summary: [selectedHits(sets, selection), bucket.total] as Count, column };
    };
    const lines = scoped(stats.lines);
    const branches = scoped(stats.branches);
    index.tier_order.forEach((tier, i) => {
      tiers[tier] = {
        line: lines.column(tier, i),
        branch: branches.column(tier, i),
        excluded: excluded(i),
      };
    });
    return { line: lines.summary, branch: branches.summary, tiers };
  }
  const lineSets = stats.lines.tier_sets;
  const branches = stats.branches;
  index.tier_order.forEach((tier, i) => {
    tiers[tier] = {
      line: [tierHits(lineSets, i, selection.hideAsserted), total],
      branch: ticketActive
        ? "na"
        : [tierHits(branches.tier_sets, i, selection.hideAsserted), branches.total],
      excluded: excluded(i),
    };
  });
  return {
    line: [selectedHits(lineSets, selection), total],
    branch: ticketActive ? "na" : [selectedHits(branches.tier_sets, selection), branches.total],
    tiers,
  };
}

/** A `Count` as a StatsCard cell value (`null` draws "—"). */
export function cardCount(count: Count): [number, number] | null {
  return count === "na" ? null : count;
}

/** A count as a percentage: `"na"` when declined ("—"), `null` for a zero
 * denominator ("no lines"). The one conversion the tree's cells and sort and
 * the tickets table's Line % column read. */
export function pctOf(count: Count): number | null | "na" {
  return count === "na" ? "na" : pct(count[0], count[1]);
}

/** Every tier row's decision cell is `null` ("no data"): `Stats` (types.ts)
 * carries no per-tier decision bucket, and nothing in covapp derives one.
 * Decision coverage (paired branch blocks) would be a file-view concept, but
 * `chunkTierRows` below declines it too even with a loaded `FileChunk`'s real
 * per-line data in hand — so a decision cell reads "no data" everywhere in
 * this app, not just on tree nodes. Always appends the summary row (key
 * "all") — StatsCard's implicit contract: that row is caller-supplied, not
 * synthesized inside StatsCard itself.
 *
 * The figures are `rowCounts`'s under `selection` (the tier pin, which
 * carries hide-asserted): a tier the pin leaves out keeps its real count,
 * marked `excluded`, and the summary row reads "Selected tiers" under a pin
 * ("All tiers" without). Denominators (`stats.lines.total`) never change —
 * the pin and hide-asserted narrow what counts as PROVEN, never what's
 * coverable. */
export function tierRows(
  index: IndexPayload,
  stats: Stats,
  selection: TierSelection,
): TierStatRow[] {
  const counts = rowCounts(index, stats, { scope: undefined, ticketActive: false, selection });
  const rows: TierStatRow[] = tierFigureRows(index, counts);
  rows.push({
    key: "all",
    summary: true,
    label: summaryRowLabel(selection),
    line: cardCount(counts.line),
    branch: cardCount(counts.branch),
    decision: null,
  });
  return rows;
}

/** The stats card's per-tier rows for one `rowCounts` result: each tier's
 * line and branch, dimmed (`excluded`) where the pin leaves the tier out.
 * Shared by `tierRows`, `focusedTreeRow` (a bare product), `ticketTreeRow` and
 * the tickets page card (`ticketStatsRows`). */
export function tierFigureRows(index: IndexPayload, counts: RowCounts): TierStatRow[] {
  return index.tier_order.map((tier) => {
    const figure = counts.tiers[tier];
    return {
      key: tier,
      label: tierLabel(index, tier),
      dotColor: index.tier_colors[tier],
      line: cardCount(figure?.line ?? "na"),
      branch: cardCount(figure?.branch ?? "na"),
      decision: null,
      excluded: figure?.excluded ?? false,
    };
  });
}

/** The summary row's label: "Selected tiers" under a tier pin, "All tiers" without. */
export function summaryRowLabel(selection: TierSelection): string {
  return selection.indices === null ? "All tiers" : "Selected tiers";
}

/** The focused card's rows over one `RowCounts`: the `{key: "ctx"}` summary
 * row for `scope`, led by one row per tier when the scope is a bare product
 * (real per-tier figures); any other scope gets the summary row alone.
 * The ONE place that decision is made, shared by `focusedTreeRow` and
 * `focusedFileRow`, which differ only in how they count. */
function focusedRows(index: IndexPayload, scope: FocusScope, counts: RowCounts): TierStatRow[] {
  const figureRows = isBareProduct(scope) ? tierFigureRows(index, counts) : [];
  return [
    ...figureRows,
    {
      key: "ctx",
      summary: true,
      label: scope.label,
      dotColor: scope.tier ? index.tier_colors[scope.tier] : undefined,
      line: cardCount(counts.line),
      branch: cardCount(counts.branch),
      decision: null,
    },
  ];
}

/** StatsCard's focused-scope variant (spec §4, per-product §10): a single
 * `{key: "ctx"}` row in place of `tierRows`'s per-tier matrix (a bare product
 * keeps its per-tier rows ahead of that summary row) — line =
 * `rowCounts`' scoped line (hit lines credited to this scope — a context, a
 * product, or both — under `selection`, within whatever tree node `stats`
 * came from) over that
 * node's line total, and branch = the same over the node's branch total
 * (decision is `null`, "no data"). Used by DirectoryPage.tsx and RunsPage.tsx (both read a tree
 * `Stats`); FilePage.tsx uses `focusedFileRow` instead (its coverable-line
 * total/hit count comes from the loaded `FileChunk`, not a tree node).
 *
 * No tier dot for a tier-spanning scope (`tier: ""`, a bare product): there
 * is no one tier to colour it by, and `tier_colors[""]` is not a colour. */
export function focusedTreeRow(
  index: IndexPayload,
  stats: Stats,
  scope: FocusScope,
  selection: TierSelection,
): TierStatRow[] {
  return focusedRows(
    index,
    scope,
    rowCounts(index, stats, { scope, ticketActive: false, selection }),
  );
}

/** A line's or a branch's hits per tier under `scope`, for the tiers `runs`
 * are in: the ONE per-tier hit read, behind `hitInScope` (over the scope's
 * selected runs) and the file page's hit cells and branch pills (over
 * `scope.memberRuns`, before the tier cut). A branch records its run credit
 * as a line does, so one read serves both.
 *
 * - A scope with a context (alone, or composed with a product) reads the
 *   record's per-run map (`record.run`), summed over `runs` in each tier.
 *   `resolveScope` already intersected a composed scope's runs. Such a scope
 *   exists only when the report recorded run contexts.
 * - A bare product reads the run map too when the report recorded run
 *   contexts. Without run contexts no record carries a run map, so the scope
 *   reads the record's product fold (`readsProductFold`, `record.product[P]`,
 *   which only such a report emits), once per tier `runs` are in. A
 *   productless run's hit is in no product's fold.
 *
 * A tier with no run in `runs` is absent from the map; a tier with runs but
 * no hits is 0. No record gives an empty map. Member-run and product hits are
 * recorded evidence, never an override's, so hide-asserted needs nothing
 * here. */
export function scopeTierHits(
  record: CreditJson | undefined,
  scope: FocusScope,
  runs: readonly RunJson[],
): Map<string, number> {
  const out = new Map<string, number>();
  if (!record) return out;
  const foldProduct = scope.readsProductFold ? scope.product : null;
  const perProduct = foldProduct !== null ? ownEntry(record.product, foldProduct) : undefined;
  const runMap = record.run;
  for (const [tier, tierRuns] of runsByTier(runs)) {
    out.set(
      tier,
      foldProduct !== null
        ? (ownEntry(perProduct, tier) ?? 0)
        : runMap
          ? tierRuns.reduce((sum, run) => sum + (runMap[String(run.id)] ?? 0), 0)
          : 0,
    );
  }
  return out;
}

/** Whether a line or branch counts as hit under `scope`: the ONE "hit under
 * this scope" rule, shared by `focusedFileRow`, `FilePage.tsx`'s row tinting
 * and branch pills, and `tickets.ts`'s `ticketFileRow`. A record is in scope
 * when the scope's selected runs (`scope.runs`) hit it in some tier
 * (`scopeTierHits`). */
export function hitInScope(record: CreditJson | undefined, scope: FocusScope): boolean {
  return [...scopeTierHits(record, scope, scope.runs).values()].some((n) => n > 0);
}

/** `focusedTreeRow`'s file-page counterpart: line and branch hit/total
 * computed directly from the loaded `FileChunk` rather than a tree `Stats` —
 * a line or branch counts as "hit" for this scope iff `hitInScope` (the same
 * membership rule `FilePage.tsx`'s row tinting and branch pills use), over the
 * same `lineTotal` `chunkTierRows` uses (every key in `chunk.lines`,
 * including past-EOF ones — the report emitter pins that those still
 * count) and the file's every branch (unreachable ones too). Because the
 * numerator is the scope's MEMBER RUNS, the composed ctx ∧ product case needs
 * nothing extra here — `resolveScope` already intersected the run sets, and
 * already cut them to the selected tiers (a scope the selection emptied has
 * no member run, so it reads 0): the tier pin needs nothing here for the
 * summary row. Same tier-dot rule as `focusedTreeRow`.
 *
 * A bare product also leads with one row per tier, as `focusedTreeRow` does:
 * each tier's count is the file's lines (and branches) the product hit in
 * that tier (`scopeTierHits` over `scope.memberRuns`, all tiers in one pass
 * over the lines and their branches), through `memberTierCount` and
 * `tierFigureRows` like the tree's. A tier the pin leaves out keeps its real
 * count, marked excluded (`selection`); a tier the product has no runs in is
 * "no data". A context, with or without a product, keeps its one row. */
export function focusedFileRow(
  index: IndexPayload,
  chunk: FileChunk,
  scope: FocusScope,
  selection: TierSelection,
): TierStatRow[] {
  const bare = isBareProduct(scope);
  const tally = () => ({ hit: 0, total: 0, perTier: new Map<string, number>() });
  const lineTally = tally();
  const branchTally = tally();
  const count = (record: CreditJson, into: ReturnType<typeof tally>) => {
    into.total++;
    if (hitInScope(record, scope)) into.hit++;
    if (!bare) return;
    for (const [tier, n] of scopeTierHits(record, scope, scope.memberRuns)) {
      if (n > 0) into.perTier.set(tier, (into.perTier.get(tier) ?? 0) + 1);
    }
  };
  for (const line of Object.values(chunk.lines)) {
    count(line, lineTally);
    for (const branch of line.branches) count(branch, branchTally);
  }
  const runTiers = bare ? scopeRunTiers(scope) : undefined;
  const tiers: RowCounts["tiers"] = {};
  if (bare) {
    index.tier_order.forEach((tier, i) => {
      tiers[tier] = {
        line: memberTierCount(runTiers, tier, lineTally.perTier.get(tier) ?? 0, lineTally.total),
        branch: memberTierCount(
          runTiers,
          tier,
          branchTally.perTier.get(tier) ?? 0,
          branchTally.total,
        ),
        excluded: !isTierSelected(selection, i),
      };
    });
  }
  return focusedRows(index, scope, {
    line: [lineTally.hit, lineTally.total],
    branch: [branchTally.hit, branchTally.total],
    tiers,
  });
}

/** File-page counterpart to `tierRows`: the tree's rolled-up
 * `Stats` has no per-file granularity to read a StatsCard from, so this
 * computes the same Line/Branch/summary matrix directly from a loaded
 * `FileChunk` instead — hit-vs-total over every key in `chunk.lines`
 * (INCLUDING out-of-range keys past the source's actual EOF; the report
 * emitter pins that those still count, and this mirrors it rather than
 * filtering them out), decision always `null` (branch-pair "decision"
 * coverage isn't derived here, same as `tierRows`). Appends the summary row
 * (key "all") itself — StatsCard's implicit contract (see `tierRows`) that
 * row is always caller-supplied.
 *
 * Under `selection` (the tier pin, which carries hide-asserted; default
 * `EVERY_TIER`, the file's overall coverage the meta line reads): the
 * summary counts a line `lineCovered` keeps and a branch `branchTaken`
 * keeps (the same predicate, `partsCount`, over each line's and branch's
 * parts built once), labelled "Selected tiers" under a pin ("All tiers"
 * without); each tier's row is that tier's own figure (`tierCounts`), its
 * real count kept and marked `excluded` when the
 * pin leaves it out. Denominators never change. Branches carry no
 * assertion, so hide-asserted never changes a branch count. */
export function chunkTierRows(
  index: IndexPayload,
  chunk: FileChunk,
  selection: TierSelection = EVERY_TIER,
): TierStatRow[] {
  const lineTotal = Object.keys(chunk.lines).length;
  const order = index.tier_order;
  const perTier = order.map(() => ({ line: 0, branch: 0 }));
  let lineHit = 0;
  let branchTotal = 0;
  let branchHit = 0;

  // Each line's and branch's signature is built once and asked every
  // selection: the summary's, then each tier's own.
  for (const line of Object.values(chunk.lines)) {
    const parts = lineParts(line, order);
    if (partsCount(parts, selection)) lineHit++;
    perTier.forEach((tier, i) => {
      if (tierCounts(parts, i, selection.hideAsserted)) tier.line++;
    });
    for (const branch of line.branches) {
      branchTotal++;
      const taken = branchParts(branch, order);
      if (partsCount(taken, selection)) branchHit++;
      perTier.forEach((tier, i) => {
        if (tierCounts(taken, i, false)) tier.branch++;
      });
    }
  }

  const rows: TierStatRow[] = index.tier_order.map((tier, i) => ({
    key: tier,
    label: tierLabel(index, tier),
    dotColor: index.tier_colors[tier],
    line: [perTier[i]?.line ?? 0, lineTotal],
    branch: [perTier[i]?.branch ?? 0, branchTotal],
    decision: null,
    excluded: !isTierSelected(selection, i),
  }));
  rows.push({
    key: "all",
    summary: true,
    label: summaryRowLabel(selection),
    line: [lineHit, lineTotal],
    branch: [branchHit, branchTotal],
    decision: null,
  });
  return rows;
}

/** The StatsCard key-column header, for whichever scope combination is
 * active. Shared by every page that renders one so the composed case
 * cannot drift: DirectoryPage and FilePage each used to build this inline
 * and disagreed when a ticket and a context were BOTH active, one naming
 * "Ticket" and the other "Context" for the identical `PROJ-1 · manual`
 * cell (`ticketTreeRow`/`ticketFileRow` both label that row with both
 * halves). Naming both is the only header that describes it.
 *
 * A pinned product is a third, independent dimension (per-product spec
 * §10), so the header is every active pin joined by the same " · " the row
 * label itself uses — "Product", "Context · Product", "Ticket · Product",
 * "Ticket · Context · Product" — and "Tier" only when nothing is pinned. */
export function keyColumnLabel({
  ticket,
  context,
  product,
}: {
  ticket: boolean;
  context: boolean;
  product: boolean;
}): string {
  const parts = [
    ...(ticket ? ["Ticket"] : []),
    ...(context ? ["Context"] : []),
    ...(product ? ["Product"] : []),
  ];
  return parts.length > 0 ? parts.join(" · ") : "Tier";
}

/** A StatsCard's scope line: `scope`, then every active numerator pin the
 * page does not already name, so a narrowing is never silent — the tier
 * selection by label (`· tiers: System, Unit`), then hide-asserted
 * (`· asserted hidden`). The ONE scope-line builder every page routes
 * through; with no such pin the scope comes back unchanged. */
export function scopeLine(
  scope: string,
  pins: { hideAsserted: boolean; tierLabels: readonly string[] },
): string {
  const parts = [scope];
  if (pins.tierLabels.length > 0) parts.push(`tiers: ${pins.tierLabels.join(", ")}`);
  if (pins.hideAsserted) parts.push("asserted hidden");
  return parts.join(" · ");
}
