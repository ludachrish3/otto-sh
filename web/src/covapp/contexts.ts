// Context grouping: the runs & contexts page treats every
// `RunJson` sharing a `label` as ONE context — the common case is a
// multi-host run (same otto test invocation, several hosts/DUTs), but a
// unit harvest or a one-off manual capture is just a context with a single
// member. Pure module, no React — `groupContexts`/`searchHaystack` are
// consumed directly by contexts.test.ts and by RunsPage.tsx's render/filter
// logic.
//
// A label is one product's identity (store v9, `<host>/<product>`), not one
// tier's: the same product captured in `manual` and in `bench` is ONE
// context with captures in both tiers. So a context carries every tier it
// has a capture in (`tiers`), and its per-capture metadata (board/labs/
// captured_at/tester/ticket/note/base_commit) stays on each member run —
// callers list `ctx.runs`, never read one run as the context's.
//
// Line counts are never computed here. A context's total and per-file
// counts are read off the tree's `Stats.lines.ctx_tier_sets` rollup (spa_data.py's
// `_file_stats`, the one place that decides "lines this label hit") through
// the tier pin's predicate (`selectedHits`), which counts a line once however
// many of the label's captures hit it. Summing per-run `run_contrib` counts
// would credit such a line once per capture.
//
// The tier pin narrows a scope here, in ONE place (`resolveScope`): its
// member runs are cut to the selected tiers. Two kinds of empty stay apart:
// a context and product that do not match are no scope at all (`undefined`),
// decided before any narrowing; a scope the selection empties is a live
// scope (`emptiedBySelection`) that reads 0 everywhere.
import { pinnableProducts } from "./breakdown";
import { ownEntry } from "./ownEntry";
import { EVERY_TIER, isTierSelected, selectedHits, type TierSelection } from "./tiers";
import type { DirNode, IndexPayload, RunJson, StatBucket } from "./types";

/** What the numerator is narrowed to: a context (run label), a product, or
 * both — the single value every page recomputes against, so a page never
 * has to compose the two independent pins (`?ctx=`, `?product=`) itself.
 * `Context` satisfies it (`ctxLabel` = `label`, `product` = `null`), which
 * is why a ctx-only scope can stay the `Context` object itself. */
export interface FocusScope {
  /** Display: "nightly", "app", or "nightly · app". */
  label: string;
  /** `""` when there is no single tier to take a dot or tint from (a
   * product, which usually spans tiers, or a context with captures in several
   * tiers) — callers must treat `""` as "no tier dot/tint", never look it up
   * in `tier_colors`. A bare product still has per-tier figures: they come
   * from its member runs, not from this field. */
  tier: string;
  /** Member runs whose tier the selection keeps — the file-page numerator
   * (`hitInScope`). Empty only when `emptiedBySelection`. */
  runs: RunJson[];
  /** Every member run BEFORE the tier narrowing: the file page's hit cells
   * show an unselected tier's real member-run hits, dimmed. Equal to `runs`
   * when the selection cut nothing. */
  memberRuns: RunJson[];
  ctxLabel: string | null;
  product: string | null;
  /** A bare product in a report that recorded no run contexts: its lines
   * carry no run map, so `hitInScope` reads each line's or branch's product
   * fold (`record.product[product]`) in the member runs' tiers. Every other scope
   * reads the line's run map for its member runs. */
  readsProductFold: boolean;
  /** The tier selection left this scope no member run: it is still the
   * pinned scope (never "no scope") and reads 0 everywhere. */
  emptiedBySelection: boolean;
}

/** A product pin alone (no context): the one scope whose per-tier columns are
 * the product's own figures. A multi-tier context and a context composed with
 * a product also span tiers (`tier: ""`), but keep declining. */
export function isBareProduct(
  scope: FocusScope,
): scope is FocusScope & { ctxLabel: null; product: string } {
  return scope.ctxLabel === null && scope.product !== null;
}

export interface Context {
  label: string;
  /** Every tier this context has a capture in, in `tier_order` precedence
   * (a tier missing from `tier_order` follows, in first-appearance order). */
  tiers: string[];
  /** The one tier when `tiers` has exactly one, else `""` — the
   * `FocusScope` "spans tiers" value. */
  tier: string;
  /** EVERY member run, whatever the selection: the runs page lists them all.
   * `resolveScope` returns the `Context` itself as a scope only when the
   * selection keeps every one of them. */
  runs: RunJson[];
  /** The same array as `runs`: a context's members are never narrowed, so
   * the `FocusScope` half of a `Context` needs no conversion. */
  memberRuns: RunJson[];
  /** Always the context's own `label` — the `FocusScope` half of a
   * `Context`, so a ctx-only scope needs no conversion. */
  ctxLabel: string;
  /** Always `null`: a context is a run LABEL grouping, never a product
   * one (`resolveScope` builds the composed scope instead). */
  product: null;
  /** Always `false`: a context's lines are read off their run maps. */
  readsProductFold: false;
  /** `[hostDisplay, lines, excluded]` — one entry PER MEMBER RUN, each that
   * run's own `run_contrib` count, even when two runs report the same host
   * display (e.g. the same product captured in two tiers). Never
   * deduplicated. `excluded` is true when the selection leaves that run's
   * tier out (its count is still the real one). */
  hosts: [string, number, boolean][];
  /** Distinct lines a member hit, counted under the selection: the tree
   * root's `lines.ctx_tier_sets[label]` through `selectedHits`. */
  lines: number;
  /** Distinct branches a member took, counted under the selection: the tree
   * root's `branches.ctx_tier_sets[label]` through `selectedHits`, the same
   * read as `lines`. Never a sum over runs, which would count a branch once
   * per capture. */
  branches: number;
  /** Revoked CREDITS, summed over member runs (a credit is one run's hit on
   * one line, so two runs' revoked credits on one line are two). */
  revoked: number;
  /** `[displayPath, count]` from each file node's `lines.ctx_tier_sets[label]`
   * under the selection (files counting 0 are left out), sorted desc by
   * count then asc by path (ties broken deterministically). */
  files: [string, number][];
  /** From the UNFILTERED line count, so the tier pin never turns a context
   * stale. Read only when the report recorded run contexts: without them the
   * rollup is missing, and the runs page's badge reads "not recorded". */
  status: "ok" | "aging" | "stale";
  /** Some member run carries its own `aging` flag (the runs table's, recorded
   * per run whatever the breakdown): the one reading of "aging", which
   * `status` and the runs page's badge both use. */
  aging: boolean;
  remapped: boolean;
  /** The selection keeps none of this context's member runs (`lines` is 0). */
  emptiedBySelection: boolean;
}

/** Host pill text. A run captured under `cov/<host>/<product>/` names its
 * product too ("h1 · app"): with several products on one host the bare host
 * name is ambiguous, and the runs page's free-text filter searches this
 * string (`searchHaystack`). A `--tier` tracefile run (`product: ""`) keeps the
 * plain host display it has always had. */
function hostDisplay(run: RunJson): string {
  const host = run.host || run.board || "—";
  return run.product ? `${host} · ${run.product}` : host;
}

/** Each label's `[displayPath, count]` list, read off every file node's
 * `stats.lines.ctx_tier_sets` under `selection` in one walk of the tree. Desc by
 * count; ties broken asc by path so output is deterministic. */
function filesByLabel(tree: DirNode, selection: TierSelection): Map<string, [string, number][]> {
  const out = new Map<string, [string, number][]>();
  const walk = (node: DirNode) => {
    for (const child of node.dirs) walk(child);
    for (const file of node.files) {
      for (const [label, sets] of Object.entries(file.stats.lines.ctx_tier_sets)) {
        const count = selectedHits(sets, selection);
        if (count <= 0) continue;
        const list = out.get(label) ?? [];
        list.push([file.path, count]);
        out.set(label, list);
      }
    }
  };
  walk(tree);
  for (const list of out.values()) {
    list.sort(([pathA, countA], [pathB, countB]) => {
      if (countB !== countA) return countB - countA;
      return pathA < pathB ? -1 : pathA > pathB ? 1 : 0;
    });
  }
  return out;
}

const RUNS_BY_TIER = new WeakMap<readonly RunJson[], ReadonlyMap<string, readonly RunJson[]>>();

/** `runs` grouped by tier, in first-appearance order: the ONE run-tier
 * grouping. `tiersOf` (a context's tiers), `scopeRunTiers` (a scope's
 * member-run tiers, which the directory tree's per-tier columns read) and
 * `scopeTierHits` (a line's or branch's hits per tier, the file page's cells and
 * pills) all go
 * through it, so no site re-derives which tiers a set of runs covers.
 *
 * The file page asks once per line for the same `scope.runs` /
 * `scope.memberRuns` array, so the grouping is computed once per array (a
 * `WeakMap` keyed by it) and the same read-only Map comes back. No runs array
 * is modified after it is built (`groupContexts` and `resolveScope` finish
 * theirs before handing them out), so the cache never goes stale. */
export function runsByTier(runs: readonly RunJson[]): ReadonlyMap<string, readonly RunJson[]> {
  const cached = RUNS_BY_TIER.get(runs);
  if (cached) return cached;
  const out = new Map<string, RunJson[]>();
  for (const run of runs) {
    const group = out.get(run.tier);
    if (group) group.push(run);
    else out.set(run.tier, [run]);
  }
  RUNS_BY_TIER.set(runs, out);
  return out;
}

/** The distinct tiers `runs` are in (`runsByTier`'s keys). */
function runTiers(runs: readonly RunJson[]): Set<string> {
  return new Set(runsByTier(runs).keys());
}

/** The tiers `scope` has member runs in, BEFORE the tier selection's cut
 * (`scope.memberRuns`, so a tier the pin leaves out still counts). The ONE
 * "which tiers does this scope have runs in" decision: a bare product's
 * per-tier cells are real figures in exactly these tiers and "no data"
 * elsewhere. */
export function scopeRunTiers(scope: FocusScope): Set<string> {
  return runTiers(scope.memberRuns);
}

/** The distinct tiers of `runs`, in `tierOrder` precedence; a tier not in
 * `tierOrder` follows in first-appearance order. */
function tiersOf(runs: RunJson[], tierOrder: string[]): string[] {
  const seen = runTiers(runs);
  return [
    ...tierOrder.filter((tier) => seen.has(tier)),
    ...[...seen].filter((tier) => !tierOrder.includes(tier)),
  ];
}

/** Whether `selection` keeps `run`'s tier: the one per-run decision. A run
 * whose tier is missing from `tierOrder` is kept only under no pin. */
function runSelected(
  run: RunJson,
  tierOrder: readonly string[],
  selection: TierSelection,
): boolean {
  return isTierSelected(selection, tierOrder.indexOf(run.tier));
}

/** The runs whose tier `selection` keeps (`runs` itself under no pin). */
function selectedRuns(
  runs: RunJson[],
  tierOrder: readonly string[],
  selection: TierSelection,
): RunJson[] {
  if (selection.indices === null) return runs;
  return runs.filter((run) => runSelected(run, tierOrder, selection));
}

/** `runs` grouped by `label`, in order of first appearance (both the map's
 * key order and each label's own member order): the one decision of which
 * contexts exist. */
function membersByLabel(runs: RunJson[]): Map<string, RunJson[]> {
  const members = new Map<string, RunJson[]>();
  for (const run of runs) {
    const list = members.get(run.label);
    if (list) list.push(run);
    else members.set(run.label, [run]);
  }
  return members;
}

/** Every context label the report carries, whatever a selection would empty:
 * the selection-free answer to "does this label exist" (the `?ctx=` pin's
 * validation). Same grouping as `groupContexts`. */
export function contextLabels(index: IndexPayload): Set<string> {
  return new Set(membersByLabel(index.runs).keys());
}

/** Groups `payload.runs` by `label`, insertion order of first appearance
 * (both for the returned `Context[]` order and each context's own `runs`
 * member order). Line totals and per-file counts come from the tree's
 * `lines.ctx_tier_sets` rollup under `selection`; the status from the same rollup
 * UNFILTERED; the per-host rows and revoked credits from
 * `payload.run_contrib[String(run.id)]`, defensively defaulted (`?? 0`) — a
 * run with no matching entry (the data contract doesn't guarantee one)
 * contributes zero rather than throwing. */
export function groupContexts(payload: IndexPayload, selection: TierSelection): Context[] {
  const files = filesByLabel(payload.tree, selection);
  const rootSets = payload.tree.stats.lines.ctx_tier_sets;
  const branchSets = payload.tree.stats.branches.ctx_tier_sets;

  return [...membersByLabel(payload.runs)].map(([label, runs]) => {
    const hosts: [string, number, boolean][] = [];
    let revoked = 0;
    let anyAging = false;
    let anyRemapped = false;

    for (const run of runs) {
      const contrib = payload.run_contrib[String(run.id)];
      hosts.push([
        hostDisplay(run),
        contrib?.lines ?? 0,
        !runSelected(run, payload.tier_order, selection),
      ]);
      revoked += contrib?.revoked ?? 0;
      if (run.aging) anyAging = true;
      if (run.dirty_remap) anyRemapped = true;
    }
    const hitsIn = (sets: Record<string, Record<string, number>>, sel: TierSelection) =>
      selectedHits(ownEntry(sets, label), sel);
    const lines = hitsIn(rootSets, selection);
    const branches = hitsIn(branchSets, selection);
    const unfiltered = hitsIn(rootSets, EVERY_TIER);
    const tiers = tiersOf(runs, payload.tier_order);

    const status: Context["status"] =
      unfiltered === 0 && revoked > 0 ? "stale" : anyAging ? "aging" : "ok";

    return {
      label,
      tiers,
      tier: tiers.length === 1 ? (tiers[0] ?? "") : "",
      runs,
      memberRuns: runs,
      ctxLabel: label,
      product: null,
      readsProductFold: false,
      hosts,
      lines,
      branches,
      revoked,
      files: files.get(label) ?? [],
      status,
      aging: anyAging,
      remapped: anyRemapped,
      emptiedBySelection: selectedRuns(runs, payload.tier_order, selection).length === 0,
    };
  });
}

/** Resolves the two independent pins into the ONE scope every page's
 * numerator narrows to (per-product spec §10), under the tier `selection`.
 * Four cases:
 *   - neither pinned -> `undefined` (no narrowing at all);
 *   - ctx only -> that `Context` itself (a `Context` IS a `FocusScope`) when
 *     the selection keeps all its runs;
 *   - product only -> every run of that product, across contexts AND tiers
 *     (hence `tier: ""`);
 *   - both -> the INTERSECTION, i.e. the context's own runs of that product.
 * `undefined` for an unresolvable focus label (same defensive re-resolution
 * every page already did inline) and for an intersection that is empty — a
 * context and product that do not match are no scope at all, so callers
 * treat it as "no scope" rather than "everything at zero".
 *
 * Then, and only then, the tier narrowing: the member runs are cut to those
 * whose tier `selection` keeps. A scope that narrowing empties is RETURNED,
 * `runs: []` and `emptiedBySelection: true` — the pins still stand, and it
 * reads 0 everywhere (`rowCounts` over `scopeTreeSets`), never "no scope". The narrowed scope
 * keeps its label and `tier`, and carries the members before the cut as
 * `memberRuns`.
 *
 * A product NOT in `pinnableProducts(index)` (absent from `index.products`,
 * or any product of a report without the product breakdown) is ignored
 * (falls back to the ctx scope): `FocusProvider` (`PRODUCT_PIN.resolve`)
 * already validates `?product=` against that same list, so this is the
 * defensive half. A run with `product: ""` (a `--tier` tracefile run) matches
 * no product pin — `""` is never a member of `index.products`, which carries
 * non-empty names only.
 *
 * `report.contextsRecorded` is whether the report recorded run contexts
 * (`useFocus().breakdown.contexts`): without them a bare product's lines are
 * read off their product fold (`readsProductFold`), since no line carries a
 * run map.
 *
 * Optional `report.contexts`: a caller that already holds
 * `groupContexts(index, selection)` (RunsPage renders off that same list)
 * passes it so the grouping runs ONCE per render instead of twice. It must
 * be `groupContexts` of this same `index` and `selection` — it is used only
 * to look the focus label up. Omitted, the grouping is computed here, and
 * only when a focus is actually pinned. */
export function resolveScope(
  index: IndexPayload,
  focus: string | null,
  product: string | null,
  selection: TierSelection,
  report: { contextsRecorded: boolean; contexts?: Context[] },
): FocusScope | undefined {
  const { contextsRecorded, contexts } = report;
  const ctx =
    focus === null
      ? undefined
      : (contexts ?? groupContexts(index, selection)).find((c) => c.label === focus);
  if (focus !== null && ctx === undefined) return undefined;
  let scope: FocusScope;
  if (product === null || !pinnableProducts(index).includes(product)) {
    if (ctx === undefined) return undefined;
    scope = ctx;
  } else {
    const runs = (ctx ? ctx.runs : index.runs).filter((r) => r.product === product);
    if (runs.length === 0) return undefined;
    scope = {
      label: ctx ? `${ctx.label} · ${product}` : product,
      tier: ctx ? ctx.tier : "",
      runs,
      memberRuns: runs,
      ctxLabel: ctx ? ctx.label : null,
      product,
      readsProductFold: !ctx && !contextsRecorded,
      emptiedBySelection: false,
    };
  }
  const runs = selectedRuns(scope.runs, index.tier_order, selection);
  if (runs.length === scope.runs.length) return scope;
  return {
    label: scope.label,
    tier: scope.tier,
    runs,
    memberRuns: scope.memberRuns,
    ctxLabel: scope.ctxLabel,
    product: scope.product,
    readsProductFold: scope.readsProductFold,
    emptiedBySelection: runs.length === 0,
  };
}

/** Why a picker shows a context the tier selection empties as disabled
 * (`Context.emptiedBySelection`): the ⋮ menu row and the runs page's "Focus
 * this context" button. */
export const NO_SELECTED_TIER_HIT_CONTEXT = "No selected tier hit this context";
/** The same reason for a product (`productEmptiedBySelection`). */
export const NO_SELECTED_TIER_HIT_PRODUCT = "No selected tier hit this product";

/** Whether pinning `product` under `selection` would leave it no member run:
 * the pickers show such a product disabled. `resolveScope`'s own answer for
 * the bare product, so the two can never disagree. Whether the report
 * recorded run contexts decides only which line map the scope reads, never
 * its member runs, so any value answers the same here. */
export function productEmptiedBySelection(
  index: IndexPayload,
  product: string,
  selection: TierSelection,
): boolean {
  const scope = resolveScope(index, null, product, selection, { contextsRecorded: true });
  return scope?.emptiedBySelection === true;
}

/** The signature map of what `scope` took within whatever tree node `bucket`
 * (its `lines` or its `branches`) came from, whatever the selection:
 * `product_tier_sets` for a bare product, `ctx_tier_sets` for a bare context.
 * A context with a product reads the label's `ctx_product_tier_sets` entry when
 * the node has one (a label whose runs carry more than one product: a
 * free-form `--tier` name can share a `<host>/<product>` label), and the
 * label's own `ctx_tier_sets` otherwise: such a label carries one product,
 * which `resolveScope` has already proved is the pinned one (a mismatch is no
 * scope at all). Every key is read by its own name (`ownEntry`): labels and
 * products are free-form. */
export function scopeTreeSets(
  bucket: StatBucket,
  scope: FocusScope,
): Record<string, number> | undefined {
  if (isBareProduct(scope)) return ownEntry(bucket.product_tier_sets, scope.product);
  const { ctxLabel, product } = scope;
  if (ctxLabel === null || product === null) {
    return ownEntry(bucket.ctx_tier_sets, ctxLabel ?? scope.label);
  }
  const perProduct = ownEntry(bucket.ctx_product_tier_sets, ctxLabel);
  return perProduct !== undefined
    ? ownEntry(perProduct, product)
    : ownEntry(bucket.ctx_tier_sets, ctxLabel);
}

/** Lowercase, space-joined haystack for the free-text search filter — label,
 * every member's host display (which now carries the product), every
 * non-null ticket, every board, every non-empty product.
 * Substring-matched by the caller (`haystack.includes(query.toLowerCase())`),
 * so this only needs to concatenate, not tokenize. */
export function searchHaystack(ctx: Context): string {
  const parts: string[] = [ctx.label];
  for (const [host] of ctx.hosts) parts.push(host);
  for (const run of ctx.runs) {
    if (run.ticket) parts.push(run.ticket);
    parts.push(run.board);
    if (run.product) parts.push(run.product);
  }
  return parts.join(" ").toLowerCase();
}
