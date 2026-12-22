// The StatsCard key-column header has to describe whatever `rows` actually
// put in that column. Three pages built the label with their own inline
// ternary and two of them disagreed in the COMPOSED case: with both a
// ticket and a context active, DirectoryPage checked the ticket first and
// said "Ticket" while FilePage checked the context first and said
// "Context" — for a row whose key cell reads `PROJ-1 · manual` on both.
// One shared function now answers it, so the pages cannot drift again.
import { describe, expect, it } from "vitest";

import type { TierStatRow } from "./chrome/StatsCard";
import { type FocusScope, resolveScope } from "./contexts";
import {
  type Count,
  chunkTierRows,
  focusedFileRow,
  focusedTreeRow,
  hitInScope,
  keyColumnLabel,
  pctOf,
  type RowFilter,
  rowCounts,
  scopeLine,
  scopeTierHits,
  tierRows,
} from "./format";
import { emptyStats } from "./stats";
import { makeIndex, makeRun, tierSetsFor } from "./testUtils";
import { EVERY_TIER, type TierSelection } from "./tiers";
import type { FileChunk, IndexPayload, LineJson, Stats } from "./types";

/** A literal typed as the `LineJson` it stands for, so `hitInScope` (which
 * takes only the credit fields) does not reject its other keys. */
const asLine = (record: LineJson): LineJson => record;

describe("keyColumnLabel", () => {
  it("names both dimensions when a ticket and a context compose", () => {
    // The row's key cell is `${ticketId} · ${ctx.label}` (tickets.ts's
    // ticketTreeRow/ticketFileRow), so naming only one of them mislabels it.
    expect(keyColumnLabel({ ticket: true, context: true, product: false })).toBe(
      "Ticket · Context",
    );
  });

  it("names the ticket alone when only a ticket is pinned", () => {
    expect(keyColumnLabel({ ticket: true, context: false, product: false })).toBe("Ticket");
  });

  it("names the context alone when only a run focus is active", () => {
    expect(keyColumnLabel({ ticket: false, context: true, product: false })).toBe("Context");
  });

  it("falls back to the per-tier matrix header", () => {
    expect(keyColumnLabel({ ticket: false, context: false, product: false })).toBe("Tier");
  });

  // Per-product spec §10: the product is a THIRD independent dimension, so
  // the header names every pin that is actually narrowing the row.
  it("names the product alone when only a product is pinned", () => {
    expect(keyColumnLabel({ ticket: false, context: false, product: true })).toBe("Product");
  });

  it("names a context ∧ product composition", () => {
    expect(keyColumnLabel({ ticket: false, context: true, product: true })).toBe(
      "Context · Product",
    );
  });

  it("names a ticket ∧ product composition", () => {
    expect(keyColumnLabel({ ticket: true, context: false, product: true })).toBe(
      "Ticket · Product",
    );
  });

  it("names all three when a ticket, a context and a product compose", () => {
    expect(keyColumnLabel({ ticket: true, context: true, product: true })).toBe(
      "Ticket · Context · Product",
    );
  });
});

describe("focusedTreeRow under a product scope", () => {
  const index = makeIndex({ tier_colors: { system: "green" } });
  const stats = emptyStats({
    lines: {
      tier_sets: { "0": 12 },
      total: 20,
      hit: 12,
      per_tier: { system: 12 },
      asserted_per_tier: {},
      asserted_only: 0,
      ctx_product_tier_sets: {},
      ctx_tier_sets: tierSetsFor({ nightly: 5 }),
      product_tier_sets: tierSetsFor({ app: 7 }),
    },
    ctx_lines: { nightly: 5 },
    product_lines: { app: 7 },
  });

  const appIndex = makeIndex({
    tier_colors: { system: "green" },
    products: ["app"],
    runs: [makeRun({ id: 1, label: "h/app", tier: "system", product: "app" })],
  });

  it("a bare product scope reads product_lines, carries no tier dot, and leads with its tier rows", () => {
    const scope = resolveScope(appIndex, null, "app", EVERY_TIER, { contextsRecorded: true });
    if (scope === undefined) throw new Error("unresolved");
    const rows = focusedTreeRow(appIndex, stats, scope, EVERY_TIER);
    // system is the product's only tier: a real figure there, "—" elsewhere.
    expect(rows.map((r) => r.key)).toEqual(["system", "unit", "ctx"]);
    expect(rows[0]?.line).toEqual([7, 20]);
    expect(rows[1]?.line).toBeNull();
    const row = rows[2];
    expect(row?.label).toBe("app");
    expect(row?.line).toEqual([7, 20]);
    expect(row?.dotColor).toBeUndefined();
  });

  it("a context's and a composed scope's card keeps its single summary row", () => {
    const nightlyIndex = makeIndex({
      tier_colors: { system: "green" },
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "nightly", tier: "system", product: "app" }),
        makeRun({ id: 2, label: "nightly", tier: "unit", product: "app" }),
      ],
    });
    for (const product of [null, "app"]) {
      const scope = resolveScope(nightlyIndex, "nightly", product, EVERY_TIER, {
        contextsRecorded: true,
      });
      if (scope === undefined) throw new Error("unresolved");
      expect(focusedTreeRow(nightlyIndex, stats, scope, EVERY_TIER).map((r) => r.key)).toEqual([
        "ctx",
      ]);
    }
  });

  it("a ctx ∧ product scope reads the context's own count and keeps its tier dot", () => {
    // A label determines its product, so the context's count IS the pair's.
    const [row] = focusedTreeRow(
      index,
      stats,
      {
        label: "nightly · app",
        tier: "system",
        runs: [],
        memberRuns: [],
        ctxLabel: "nightly",
        product: "app",
        readsProductFold: false,
        emptiedBySelection: false,
      },
      EVERY_TIER,
    );
    expect(row.line).toEqual([5, 20]);
    expect(row.dotColor).toBe("green");
  });
});

// The one line-membership rule (`hitInScope`): a context scope reads the
// line's per-run map; a bare product reads it too when the report recorded
// run contexts, and the line's product fold for the scope's selected tiers
// when it did not (the only report whose lines carry a product fold).
describe("hitInScope", () => {
  // Run 1: `app` in system. Run 2: productless, also system. Run 3: `app` in unit.
  const index = makeIndex({
    products: ["app"],
    runs: [
      makeRun({ id: 1, label: "h1/app", tier: "system", product: "app" }),
      makeRun({ id: 2, label: "system", tier: "system", product: "" }),
      makeRun({ id: 3, label: "h3/app", tier: "unit", product: "app" }),
    ],
    breakdown: { contexts: false, products: true },
  });
  const appScope = resolveScope(index, null, "app", EVERY_TIER, {
    contextsRecorded: false,
  }) as FocusScope;
  const unitOnly: TierSelection = { indices: new Set([1]), hideAsserted: false };
  const appUnitScope = resolveScope(index, null, "app", unitOnly, {
    contextsRecorded: false,
  }) as FocusScope;
  // The same report with run contexts recorded (the default).
  const onIndex = { ...index, breakdown: { contexts: true, products: true } };
  const onAppScope = resolveScope(onIndex, null, "app", EVERY_TIER, {
    contextsRecorded: true,
  }) as FocusScope;
  const onAppUnitScope = resolveScope(onIndex, null, "app", unitOnly, {
    contextsRecorded: true,
  }) as FocusScope;
  const runHit = (run: Record<string, number>): LineJson => ({
    hits: { system: 4 },
    branches: [],
    state: null,
    run,
  });

  it("contexts on: a product scope reads its member runs' run map, no product fold needed", () => {
    expect(hitInScope(runHit({ "1": 4 }), onAppScope)).toBe(true);
    expect(hitInScope(runHit({ "3": 1 }), onAppScope)).toBe(true);
    // Run 2 names no product: its hit is no `app` hit.
    expect(hitInScope(runHit({ "2": 4 }), onAppScope)).toBe(false);
  });

  it("contexts on: a product scope counts only its runs in the selected tiers", () => {
    expect(hitInScope(runHit({ "1": 4 }), onAppUnitScope)).toBe(false);
    expect(hitInScope(runHit({ "1": 4, "3": 1 }), onAppUnitScope)).toBe(true);
  });

  it("contexts on: focusedFileRow counts product-scope lines off the run map", () => {
    const chunk: FileChunk = {
      stamp: "stamp-1",
      chunk: "a.c",
      path: "a.c",
      source: "a\nb\nc\n",
      lines: {
        "1": { hits: { system: 3 }, branches: [], state: null, run: { "1": 3 } },
        "2": { hits: { system: 3 }, branches: [], state: null, run: { "2": 3 } },
        // Run 3 is `app` in unit: the summary counts it, the system row does not.
        "3": { hits: { unit: 1 }, branches: [], state: null, run: { "3": 1 } },
      },
      excluded: [],
    };
    const rows = focusedFileRow(onIndex, chunk, onAppScope, EVERY_TIER);
    expect(rows.find((r) => r.key === "ctx")?.line).toEqual([2, 3]);
    expect(rows.find((r) => r.key === "system")?.line).toEqual([1, 3]);
  });

  it("contexts off: a product scope reads the line's product fold, no run map needed", () => {
    expect(
      hitInScope(
        asLine({ hits: { system: 4 }, branches: [], state: null, product: { app: { system: 4 } } }),
        appScope,
      ),
    ).toBe(true);
  });

  it("a line only the productless run hit is not in the product scope", () => {
    // Tier `system` was hit (by run 2, in its run map), and `app` has a
    // system run, but the line's product fold names no `app` hit: neither a
    // tier hit nor a non-member run's credit puts the line in scope.
    expect(
      hitInScope(
        asLine({ hits: { system: 4 }, branches: [], state: null, run: { "2": 4 } }),
        appScope,
      ),
    ).toBe(false);
  });

  it("a product hit counts only in the scope's selected tiers", () => {
    const systemHit: LineJson = {
      hits: { system: 4 },
      branches: [],
      state: null,
      product: { app: { system: 4 } },
    };
    expect(hitInScope(systemHit, appUnitScope)).toBe(false);
    expect(
      hitInScope({ ...systemHit, product: { app: { system: 4, unit: 1 } } }, appUnitScope),
    ).toBe(true);
  });

  it("a context scope reads the line's run map for its member runs", () => {
    const ctx = resolveScope(onIndex, "h1/app", null, EVERY_TIER, {
      contextsRecorded: true,
    }) as FocusScope;
    expect(hitInScope(asLine({ hits: {}, branches: [], state: null, run: { "1": 2 } }), ctx)).toBe(
      true,
    );
    expect(hitInScope(asLine({ hits: {}, branches: [], state: null, run: { "3": 2 } }), ctx)).toBe(
      false,
    );
    // A product fold alone never puts a line in a context scope.
    expect(
      hitInScope(
        asLine({ hits: {}, branches: [], state: null, product: { app: { system: 2 } } }),
        ctx,
      ),
    ).toBe(false);
  });

  it("scopeTierHits: a product reads its run map per tier, absent where it has no run", () => {
    const hits = scopeTierHits(
      runHit({ "1": 4, "2": 9, "3": 2 }),
      onAppScope,
      onAppScope.memberRuns,
    );
    // Run 2 is productless and not a member; `manual` has no `app` run.
    expect([...hits]).toEqual([
      ["system", 4],
      ["unit", 2],
    ]);
  });

  it("scopeTierHits: contexts off reads each folded tier once; a tier with runs but no hit is 0", () => {
    const line = {
      hits: {},
      branches: [],
      state: null,
      product: { app: { system: 4 } },
      run: { "3": 9 },
    };
    expect([...scopeTierHits(line, appScope, appScope.memberRuns)]).toEqual([
      ["system", 4],
      ["unit", 0],
    ]);
  });

  it("scopeTierHits reads own keys only: a tier or product named like an Object.prototype member", () => {
    const protoIndex = makeIndex({
      products: ["app", "constructor"],
      runs: [
        makeRun({ id: 1, label: "h1/app", tier: "unit", product: "app" }),
        makeRun({ id: 2, label: "h2/app", tier: "toString", product: "app" }),
        makeRun({ id: 3, label: "h3/c", tier: "unit", product: "constructor" }),
      ],
    });
    const off = resolveScope(protoIndex, null, "app", EVERY_TIER, {
      contextsRecorded: false,
    }) as FocusScope;
    const on = resolveScope(protoIndex, null, "app", EVERY_TIER, {
      contextsRecorded: true,
    }) as FocusScope;
    const folded = { hits: {}, branches: [], state: null, product: { app: { unit: 3 } } };
    const ran = { hits: {}, branches: [], state: null, run: { "1": 3 } };
    const viaFold = [...scopeTierHits(folded, off, off.memberRuns).values()];
    expect(viaFold).toEqual([3, 0]);
    expect(viaFold).toEqual([...scopeTierHits(ran, on, on.memberRuns).values()]);
    // A product named `constructor` with no entry on the line reads 0.
    const ctor = resolveScope(protoIndex, null, "constructor", EVERY_TIER, {
      contextsRecorded: false,
    }) as FocusScope;
    expect([...scopeTierHits(folded, ctor, ctor.memberRuns).values()]).toEqual([0]);
  });

  it("scopeTierHits: no line, no hits", () => {
    expect(scopeTierHits(undefined, onAppScope, onAppScope.memberRuns).size).toBe(0);
  });

  it("hitInScope is the selected runs' tiers only: member-run tiers cut by the pin do not count", () => {
    const line = runHit({ "1": 4 });
    expect(hitInScope(line, onAppUnitScope)).toBe(false);
    expect([...scopeTierHits(line, onAppUnitScope, onAppUnitScope.memberRuns)]).toEqual([
      ["system", 4],
      ["unit", 0],
    ]);
  });

  it("no line record is never in scope", () => {
    expect(hitInScope(undefined, appScope)).toBe(false);
  });

  it("focusedFileRow counts product-scope lines off the product fold with contexts off", () => {
    const chunk: FileChunk = {
      stamp: "stamp-1",
      chunk: "a.c",
      path: "a.c",
      source: "a\nb\nc\n",
      lines: {
        "1": { hits: { system: 3 }, branches: [], state: null, product: { app: { system: 3 } } },
        "2": { hits: { system: 3 }, branches: [], state: null },
        // The product's unit hit: the summary counts it, the system row does not.
        "3": { hits: { unit: 1 }, branches: [], state: null, product: { app: { unit: 1 } } },
      },
      excluded: [],
    };
    const rows = focusedFileRow(index, chunk, appScope, EVERY_TIER);
    expect(rows.find((r) => r.key === "ctx")?.line).toEqual([2, 3]);
    expect(rows.find((r) => r.key === "system")?.line).toEqual([1, 3]);
  });
});

// Task 11: "hide asserted coverage" — a line/count asserted in a tier no
// longer counts as proof that tier (or "all tiers") covers it. Both
// recompute helpers default `hideAsserted` to `false`, so every existing
// call site (which never passes the new argument) stays byte-identical.
const HIDE_ASSERTED: TierSelection = { indices: null, hideAsserted: true };

describe("chunkTierRows: hideAsserted (Task 11)", () => {
  function makeChunk(): FileChunk {
    return {
      stamp: "stamp-1",
      chunk: "src_a.c",
      path: "src/a.c",
      source: "l1\nl2\nl3",
      lines: {
        // line1: asserted-only in "bench" — its sole evidence is an override.
        "1": { hits: { bench: 1 }, branches: [], state: null, asserted: { bench: [0] } },
        // line2: a REAL bench hit — recorded, not override-sourced.
        "2": { hits: { bench: 1 }, branches: [], state: null },
        // line3: unhit in every tier.
        "3": { hits: { bench: 0 }, branches: [], state: null },
      },
      excluded: [],
    };
  }

  it("counts asserted lines as hit by default (hideAsserted omitted)", () => {
    const index = makeIndex({ tier_order: ["bench"], tier_labels: {}, tier_colors: {} });
    const rows = chunkTierRows(index, makeChunk());
    const bench = rows.find((r) => r.key === "bench");
    const all = rows.find((r) => r.key === "all");
    expect(bench?.line).toEqual([2, 3]);
    expect(all?.line).toEqual([2, 3]);
  });

  it("subtracts asserted-only lines from both the tier row and the all-tiers row when hideAsserted", () => {
    const index = makeIndex({ tier_order: ["bench"], tier_labels: {}, tier_colors: {} });
    const rows = chunkTierRows(index, makeChunk(), HIDE_ASSERTED);
    const bench = rows.find((r) => r.key === "bench");
    const all = rows.find((r) => r.key === "all");
    // line1 no longer counts (its only hit is asserted); line2 still does.
    expect(bench?.line).toEqual([1, 3]);
    expect(all?.line).toEqual([1, 3]);
  });

  it("never changes the denominator (lineTotal) or branch counts", () => {
    const index = makeIndex({ tier_order: ["bench"], tier_labels: {}, tier_colors: {} });
    const hidden = chunkTierRows(index, makeChunk(), HIDE_ASSERTED);
    const shown = chunkTierRows(index, makeChunk(), EVERY_TIER);
    expect(hidden.find((r) => r.key === "bench")?.line?.[1]).toBe(
      shown.find((r) => r.key === "bench")?.line?.[1],
    );
    expect(hidden.find((r) => r.key === "all")?.branch).toEqual(
      shown.find((r) => r.key === "all")?.branch,
    );
  });
});

describe("tierRows: hideAsserted (Task 11)", () => {
  function makeStats() {
    return emptyStats({
      lines: {
        tier_sets: { "0*": 2, "0": 3 },
        total: 10,
        hit: 5,
        per_tier: { bench: 5 },
        asserted_per_tier: { bench: 2 },
        asserted_only: 2,
      },
    });
  }

  it("counts every hit with no pin", () => {
    const index = makeIndex({ tier_order: ["bench"], tier_labels: {}, tier_colors: {} });
    const rows = tierRows(index, makeStats(), EVERY_TIER);
    expect(rows.find((r) => r.key === "bench")?.line).toEqual([5, 10]);
    expect(rows.find((r) => r.key === "all")?.line).toEqual([5, 10]);
  });

  it("drops the asserted-only lines when the selection hides asserted", () => {
    const index = makeIndex({ tier_order: ["bench"], tier_labels: {}, tier_colors: {} });
    const rows = tierRows(index, makeStats(), { indices: null, hideAsserted: true });
    expect(rows.find((r) => r.key === "bench")?.line).toEqual([3, 10]);
    expect(rows.find((r) => r.key === "all")?.line).toEqual([3, 10]);
  });
});

describe("scopeLine", () => {
  it("names the tier selection by label, then hide-asserted", () => {
    expect(scopeLine("src", { hideAsserted: true, tierLabels: ["System", "Unit"] })).toBe(
      "src · tiers: System, Unit · asserted hidden",
    );
  });

  it("names the tier selection alone", () => {
    expect(scopeLine("src", { hideAsserted: false, tierLabels: ["Unit"] })).toBe(
      "src · tiers: Unit",
    );
  });

  it("appends only the asserted suffix without a tier pin", () => {
    expect(scopeLine("whole project", { hideAsserted: true, tierLabels: [] })).toBe(
      "whole project · asserted hidden",
    );
  });

  it("returns the scope unchanged with no pins", () => {
    expect(scopeLine("src", { hideAsserted: false, tierLabels: [] })).toBe("src");
  });
});

// The figures function under a tier pin. The node mirrors the emitter test's
// store fixture: one line hit by system+unit, one by unit only, one manual
// line whose only evidence is an assertion, one unhit line, and a branch
// taken by unit only.
describe("rowCounts under a tier selection", () => {
  const index = makeIndex({
    tier_order: ["system", "unit", "manual"],
    tier_labels: { system: "System", unit: "Unit", manual: "Manual" },
    tier_colors: { system: "green", unit: "blue", manual: "grey" },
  });
  const stats: Stats = emptyStats({
    lines: {
      tier_sets: { "0+1": 1, "1": 1, "2*": 1 },
      total: 4,
      hit: 3,
      per_tier: { system: 1, unit: 2, manual: 1 },
      asserted_per_tier: { manual: 1 },
      asserted_only: 1,
      ctx_tier_sets: { nightly: { "0": 1 } },
      product_tier_sets: { app: { "0+1": 1, "1": 1 } },
    },
    branches: {
      tier_sets: { "1": 1 },
      total: 2,
      hit: 1,
      per_tier: { unit: 1 },
      // One branch taken by system alone for the context `nightly`; one taken
      // by both system and unit for the product `app`; and, for `nightly`
      // composed with `app` on a label that carries several products, both
      // branches taken by unit alone.
      ctx_tier_sets: { nightly: { "0": 1 } },
      product_tier_sets: { app: { "0+1": 1 } },
      ctx_product_tier_sets: { nightly: { app: { "1": 2 } } },
    },
  });
  const only = (...indices: number[]): TierSelection => ({
    indices: new Set(indices),
    hideAsserted: false,
  });
  const plain = (selection: TierSelection): RowFilter => ({
    scope: undefined,
    ticketActive: false,
    selection,
  });
  const nightly = (emptiedBySelection: boolean): FocusScope => ({
    label: "nightly",
    tier: "system",
    runs: [],
    memberRuns: [],
    ctxLabel: "nightly",
    product: null,
    readsProductFold: false,
    emptiedBySelection,
  });

  it("with no pin reads today's numbers and excludes nothing", () => {
    const counts = rowCounts(index, stats, plain(EVERY_TIER));
    expect(counts.line).toEqual([3, 4]);
    expect(counts.branch).toEqual([1, 2]);
    expect(counts.tiers).toEqual({
      system: { line: [1, 4], branch: [0, 2], excluded: false },
      unit: { line: [2, 4], branch: [1, 2], excluded: false },
      manual: { line: [1, 4], branch: [0, 2], excluded: false },
    });
  });

  it("hide asserted alone reads hit minus the asserted-only lines", () => {
    const counts = rowCounts(index, stats, plain({ indices: null, hideAsserted: true }));
    expect(counts.line).toEqual([2, 4]);
    expect(counts.tiers["manual"]).toEqual({ line: [0, 4], branch: [0, 2], excluded: false });
  });

  it("a {unit} pin counts the lines unit hit; unselected tiers keep their real count, excluded", () => {
    const counts = rowCounts(index, stats, plain(only(1)));
    expect(counts.line).toEqual([2, 4]);
    expect(counts.branch).toEqual([1, 2]);
    expect(counts.tiers["unit"]).toEqual({ line: [2, 4], branch: [1, 2], excluded: false });
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: [0, 2], excluded: true });
    expect(counts.tiers["manual"]?.excluded).toBe(true);
  });

  it("two of three tiers count a line both hit once, never the per-tier sum", () => {
    // system hit 1 line, unit 2, and they share one: the union is 2, not 3.
    const counts = rowCounts(index, stats, plain(only(0, 1)));
    expect(counts.line).toEqual([2, 4]);
    expect(counts.branch).toEqual([1, 2]);
    expect(counts.tiers["manual"]?.excluded).toBe(true);
  });

  it("Branch % follows the selection over branches.tier_sets", () => {
    expect(rowCounts(index, stats, plain(only(0))).branch).toEqual([0, 2]);
  });

  it("reads only the signatures: per_tier, hit and the asserted rollups are not consulted", () => {
    const stale: Stats = {
      ...stats,
      lines: { ...stats.lines, hit: 99, per_tier: {}, asserted_per_tier: {}, asserted_only: 0 },
      branches: { ...stats.branches, hit: 99, per_tier: {} },
    };
    expect(rowCounts(index, stale, plain(EVERY_TIER))).toEqual(
      rowCounts(index, stats, plain(EVERY_TIER)),
    );
  });

  it("a ticket alone: tier columns are the ticket-scoped counts; branches decline", () => {
    // `stats` stands in for a ticket-scoped node: its tier_sets are the ticket's.
    const counts = rowCounts(index, stats, {
      scope: undefined,
      ticketActive: true,
      selection: only(1),
    });
    expect(counts.line).toEqual([2, 4]);
    expect(counts.branch).toBe("na");
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: "na", excluded: true });
    expect(counts.tiers["unit"]).toEqual({ line: [2, 4], branch: "na", excluded: false });
  });

  it("a ticket with a context declines everything, pinned or not", () => {
    for (const selection of [EVERY_TIER, only(1)]) {
      const counts = rowCounts(index, stats, {
        scope: nightly(selection !== EVERY_TIER),
        ticketActive: true,
        selection,
      });
      expect(counts.line).toBe("na");
      expect(counts.branch).toBe("na");
      for (const tier of index.tier_order) {
        expect(counts.tiers[tier]?.line).toBe("na");
        expect(counts.tiers[tier]?.branch).toBe("na");
      }
    }
  });

  it("a context's own column mirrors Line % while its tier is selected", () => {
    const counts = rowCounts(index, stats, {
      scope: nightly(false),
      ticketActive: false,
      selection: EVERY_TIER,
    });
    expect(counts.line).toEqual([1, 4]);
    expect(counts.branch).toEqual([1, 2]);
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: [1, 2], excluded: false });
    expect(counts.tiers["unit"]).toEqual({ line: [0, 4], branch: [0, 2], excluded: false });
  });

  it("a context the pin empties reads 0, its own column dimmed with its value still computed", () => {
    const counts = rowCounts(index, stats, {
      scope: nightly(true),
      ticketActive: false,
      selection: only(1),
    });
    expect(counts.line).toEqual([0, 4]);
    expect(counts.branch).toEqual([0, 2]);
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: [1, 2], excluded: true });
    expect(counts.tiers["unit"]).toEqual({ line: [0, 4], branch: [0, 2], excluded: false });
    expect(counts.tiers["manual"]).toEqual({ line: [0, 4], branch: [0, 2], excluded: true });
  });

  // `app` has runs in system and unit, none in manual. Its signatures overlap
  // ("0+1": a line both tiers hit) and carry no asserted bits.
  const productIdx = makeIndex({
    tier_order: ["system", "unit", "manual"],
    tier_labels: { system: "System", unit: "Unit", manual: "Manual" },
    tier_colors: { system: "green", unit: "blue", manual: "grey" },
    products: ["app"],
    runs: [
      makeRun({ id: 1, label: "h1/app", tier: "system", product: "app" }),
      makeRun({ id: 2, label: "h2/app", tier: "unit", product: "app" }),
      makeRun({ id: 3, label: "m", tier: "manual", product: "" }),
    ],
  });
  const productScope = (selection: TierSelection, ctx: string | null = null) => {
    const scope = resolveScope(productIdx, ctx, "app", selection, { contextsRecorded: true });
    if (scope === undefined) throw new Error("unresolved");
    return scope;
  };

  it("a bare product's tier columns are its own per-tier hits; a tier without runs declines", () => {
    // stats.product_tier_sets.app = {"0+1": 1, "1": 1}: system 1, unit 2.
    const counts = rowCounts(productIdx, stats, {
      scope: productScope(EVERY_TIER),
      ticketActive: false,
      selection: EVERY_TIER,
    });
    expect(counts.line).toEqual([2, 4]);
    expect(counts.branch).toEqual([1, 2]);
    // The line hit in both tiers counts in both columns, and so does the branch.
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: [1, 2], excluded: false });
    expect(counts.tiers["unit"]).toEqual({ line: [2, 4], branch: [1, 2], excluded: false });
    expect(counts.tiers["manual"]).toEqual({ line: "na", branch: "na", excluded: false });
  });

  it("hide asserted changes nothing: product signatures carry no asserted bits", () => {
    const filter = (hideAsserted: boolean): RowFilter => ({
      scope: productScope(EVERY_TIER),
      ticketActive: false,
      selection: { indices: null, hideAsserted },
    });
    const shown = rowCounts(productIdx, stats, filter(false));
    expect(rowCounts(productIdx, stats, filter(true))).toEqual(shown);
  });

  it("a tier pin that leaves a product tier out keeps its real figure, excluded", () => {
    const selection = only(1);
    const counts = rowCounts(productIdx, stats, {
      scope: productScope(selection),
      ticketActive: false,
      selection,
    });
    expect(counts.line).toEqual([2, 4]);
    expect(counts.branch).toEqual([1, 2]);
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: [1, 2], excluded: true });
    expect(counts.tiers["unit"]).toEqual({ line: [2, 4], branch: [1, 2], excluded: false });
    expect(counts.tiers["manual"]).toEqual({ line: "na", branch: "na", excluded: true });
  });

  it("a pin that empties the product (manual only) keeps real excluded figures and a 0 summary", () => {
    const selection = only(2);
    const scope = productScope(selection);
    expect(scope.runs).toEqual([]);
    expect(scope.memberRuns).toHaveLength(2);
    expect(scope.emptiedBySelection).toBe(true);
    const counts = rowCounts(productIdx, stats, { scope, ticketActive: false, selection });
    expect(counts.line).toEqual([0, 4]);
    expect(counts.branch).toEqual([0, 2]);
    expect(counts.tiers["system"]).toEqual({ line: [1, 4], branch: [1, 2], excluded: true });
    expect(counts.tiers["unit"]).toEqual({ line: [2, 4], branch: [1, 2], excluded: true });
    // Manual is the one tier the pin keeps, and the product has no run in it.
    expect(counts.tiers["manual"]).toEqual({ line: "na", branch: "na", excluded: false });
  });

  it("a multi-tier context, alone or composed with a product, still declines every tier", () => {
    const idx = makeIndex({
      tier_order: ["system", "unit", "manual"],
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "nightly", tier: "system", product: "app" }),
        makeRun({ id: 2, label: "nightly", tier: "unit", product: "app" }),
      ],
    });
    for (const product of [null, "app"]) {
      const scope = resolveScope(idx, "nightly", product, EVERY_TIER, { contextsRecorded: true });
      if (scope === undefined) throw new Error("unresolved");
      expect(scope.tier).toBe("");
      const counts = rowCounts(idx, stats, { scope, ticketActive: false, selection: EVERY_TIER });
      for (const tier of idx.tier_order) {
        expect(counts.tiers[tier]?.line).toBe("na");
        expect(counts.tiers[tier]?.branch).toBe("na");
      }
      // The summary still counts: the context's own branch, or the pair's two
      // (a label with several products keeps a per-product entry).
      expect(counts.branch).toEqual(product === null ? [1, 2] : [2, 2]);
    }
  });

  it("a single-tier context: its own tier is the count, every other tier reads 0 of total", () => {
    const idx = makeIndex({
      tier_order: ["system", "unit", "manual"],
      runs: [makeRun({ id: 1, label: "nightly", tier: "system", product: "" })],
    });
    const scope = resolveScope(idx, "nightly", null, EVERY_TIER, { contextsRecorded: true });
    if (scope === undefined) throw new Error("unresolved");
    const counts = rowCounts(idx, stats, { scope, ticketActive: false, selection: EVERY_TIER });
    expect(counts.tiers["system"]?.line).toEqual([1, 4]);
    expect(counts.tiers["unit"]?.line).toEqual([0, 4]);
    expect(counts.tiers["manual"]?.line).toEqual([0, 4]);
    expect(counts.tiers["system"]?.branch).toEqual([1, 2]);
    expect(counts.tiers["unit"]?.branch).toEqual([0, 2]);
    expect(counts.tiers["manual"]?.branch).toEqual([0, 2]);
  });

  it("a branch cell is filled in exactly the tiers the line cell is, under every scope kind", () => {
    const multi = makeIndex({
      tier_order: ["system", "unit", "manual"],
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "nightly", tier: "system", product: "app" }),
        makeRun({ id: 2, label: "nightly", tier: "unit", product: "app" }),
      ],
    });
    const single = makeIndex({
      tier_order: ["system", "unit", "manual"],
      runs: [makeRun({ id: 1, label: "nightly", tier: "system", product: "" })],
    });
    // The fixture's lines and branches differ for every scope (lines: nightly
    // 1 of 4, app system 1 and unit 2 of 4; branches: nightly 1 of 2, app
    // system 1 and unit 1 of 2, nightly with app 2 of 2), so a branch figure
    // read from the line map cannot pass.
    type Cells = [Count, Count, Count];
    const cases: [IndexPayload, string | null, string | null, Cells, Count][] = [
      [productIdx, null, "app", [[1, 2], [1, 2], "na"], [1, 2]],
      [
        single,
        "nightly",
        null,
        [
          [1, 2],
          [0, 2],
          [0, 2],
        ],
        [1, 2],
      ],
      [multi, "nightly", null, ["na", "na", "na"], [1, 2]],
      [multi, "nightly", "app", ["na", "na", "na"], [2, 2]],
    ];
    for (const [idx, ctx, product, branchCells, branchSummary] of cases) {
      const scope = resolveScope(idx, ctx, product, EVERY_TIER, { contextsRecorded: true });
      if (scope === undefined) throw new Error("unresolved");
      const counts = rowCounts(idx, stats, { scope, ticketActive: false, selection: EVERY_TIER });
      expect(idx.tier_order.map((tier) => counts.tiers[tier]?.branch)).toEqual(branchCells);
      expect(counts.branch).toEqual(branchSummary);
      for (const tier of idx.tier_order) {
        const figure = counts.tiers[tier];
        expect(figure?.branch === "na").toBe(figure?.line === "na");
      }
    }
  });

  it("tierRows labels the summary row by the pin and marks unselected tiers excluded", () => {
    const pinned = tierRows(index, stats, only(1));
    expect(pinned.find((r) => r.key === "all")?.label).toBe("Selected tiers");
    expect(pinned.find((r) => r.key === "all")?.line).toEqual([2, 4]);
    expect(pinned.find((r) => r.key === "system")).toMatchObject({ line: [1, 4], excluded: true });
    expect(pinned.find((r) => r.key === "unit")).toMatchObject({ line: [2, 4], excluded: false });
    const unpinned = tierRows(index, stats, EVERY_TIER);
    expect(unpinned.find((r) => r.key === "all")?.label).toBe("All tiers");
    expect(unpinned.some((r) => r.excluded === true)).toBe(false);
  });
});

// The file page's card under a tier pin: a line counts when a selected tier
// hit it (`lineCovered`), a branch when a selected tier took it
// (`branchTaken`); an unselected tier keeps its real figures, excluded.
describe("chunkTierRows under a tier selection", () => {
  const index = makeIndex({
    tier_order: ["system", "unit"],
    tier_labels: { system: "System", unit: "Unit" },
    tier_colors: { system: "green", unit: "blue" },
  });
  const chunk: FileChunk = {
    stamp: "stamp-1",
    chunk: "a.c",
    path: "a.c",
    source: "1\n2\n3",
    lines: {
      "1": { hits: { system: 4, unit: 0 }, branches: [], state: null },
      "2": {
        hits: { system: 1, unit: 2 },
        branches: [
          { block: 0, branch: 0, hits: { system: 1, unit: 0 }, reachable: {} },
          { block: 0, branch: 1, hits: { system: 0, unit: 3 }, reachable: {} },
        ],
        state: null,
      },
      "3": { hits: { system: 0, unit: 0 }, branches: [], state: null },
    },
    excluded: [],
  };
  const unit: TierSelection = { indices: new Set([1]), hideAsserted: false };

  it("with no pin reads every tier's hits under All tiers", () => {
    const rows = chunkTierRows(index, chunk);
    expect(rows.find((r) => r.key === "all")).toMatchObject({
      label: "All tiers",
      line: [2, 3],
      branch: [2, 2],
    });
    expect(rows.some((r) => r.excluded === true)).toBe(false);
  });

  it("a {unit} pin counts unit's lines and branches; system keeps its own, excluded", () => {
    const rows = chunkTierRows(index, chunk, unit);
    expect(rows.find((r) => r.key === "all")).toMatchObject({
      label: "Selected tiers",
      line: [1, 3],
      branch: [1, 2],
    });
    expect(rows.find((r) => r.key === "system")).toMatchObject({
      line: [2, 3],
      branch: [1, 2],
      excluded: true,
    });
    expect(rows.find((r) => r.key === "unit")).toMatchObject({
      line: [1, 3],
      branch: [1, 2],
      excluded: false,
    });
  });
});

/** A file's signature map for the runs `member` accepts, built from raw
 * evidence and the run table, never through `scopeTierHits`: each item is one
 * line's or branch's recorded `run` map and `product` fold; its signature is
 * the `+`-joined tier indices (in `tier_order`) of the member runs' tiers that
 * hit it. Contexts on: the tiers of the member runs with a positive `run`
 * entry. Contexts off: the tiers with a positive `product[foldProduct]` entry
 * (a product scope only). */
function signatureSetsOf(
  index: IndexPayload,
  member: (run: IndexPayload["runs"][number]) => boolean,
  foldProduct: string | null,
  items: {
    run?: Record<string, number> | undefined;
    product?: Record<string, Record<string, number>> | undefined;
  }[],
): Record<string, number> {
  const out: Record<string, number> = {};
  for (const item of items) {
    const hit = new Set<string>();
    if (foldProduct === null) {
      for (const run of index.runs) {
        if (member(run) && (item.run?.[String(run.id)] ?? 0) > 0) hit.add(run.tier);
      }
    } else {
      for (const [tier, n] of Object.entries(item.product?.[foldProduct] ?? {})) {
        if (n > 0) hit.add(tier);
      }
    }
    const sig = index.tier_order
      .map((tier, i) => (hit.has(tier) ? String(i) : null))
      .filter((p) => p !== null)
      .join("+");
    if (sig !== "") out[sig] = (out[sig] ?? 0) + 1;
  }
  return out;
}

/** A file's `product_tier_sets` for one product (`signatureSetsOf`). */
function tierSetsOf(
  index: IndexPayload,
  product: string,
  items: {
    run?: Record<string, number> | undefined;
    product?: Record<string, Record<string, number>> | undefined;
  }[],
  contexts: boolean,
): Record<string, number> {
  return signatureSetsOf(index, (run) => run.product === product, contexts ? null : product, items);
}

// The file page's card for a bare product: one row per tier (as the directory
// card's `focusedTreeRow`), then the summary. Tiers: app runs in system (run 1),
// unit (run 2) and manual (run 3, never hits anything); perf has no app run.
// Run 4 is a productless system run.
describe("focusedFileRow under a bare product", () => {
  const baseRuns = [
    makeRun({ id: 1, label: "h1/app", tier: "system", product: "app" }),
    makeRun({ id: 2, label: "h2/app", tier: "unit", product: "app" }),
    makeRun({ id: 3, label: "h3/app", tier: "manual", product: "app" }),
    makeRun({ id: 4, label: "system", tier: "system", product: "" }),
  ];
  const build = (contexts: boolean) =>
    makeIndex({
      tier_order: ["system", "unit", "manual", "perf"],
      tier_colors: { system: "green", unit: "blue", manual: "tan", perf: "red" },
      products: ["app"],
      runs: baseRuns,
      breakdown: { contexts, products: true },
    });
  const lineOf = (
    runs: Record<string, number>,
    fold: Record<string, Record<string, number>>,
    contexts: boolean,
  ) => ({
    hits: { system: 1 },
    branches: [],
    state: null as null,
    ...(contexts ? { run: runs } : { product: fold }),
  });
  // L1 hit in system and unit, L2 in system only, L3 by nobody, L4 only by the
  // productless run (no app hit).
  const chunkFor = (contexts: boolean): FileChunk => ({
    stamp: "stamp-1",
    chunk: "a.c",
    path: "a.c",
    source: "a\nb\nc\nd\n",
    lines: {
      "1": lineOf({ "1": 2, "2": 1 }, { app: { system: 2, unit: 1 } }, contexts),
      "2": lineOf({ "1": 1 }, { app: { system: 1 } }, contexts),
      "3": { hits: {}, branches: [], state: null },
      "4": {
        hits: { system: 1 },
        branches: [],
        state: null,
        ...(contexts ? { run: { "4": 1 } } : {}),
      },
    },
    excluded: [],
  });
  const scopeOf = (contexts: boolean, selection: TierSelection) => {
    const index = build(contexts);
    const scope = resolveScope(index, null, "app", selection, { contextsRecorded: contexts });
    if (scope === undefined) throw new Error("unresolved");
    return { index, scope };
  };

  for (const contexts of [true, false]) {
    it(`contexts ${contexts ? "on" : "off"}: leads with each tier's own line count, then the summary`, () => {
      const { index, scope } = scopeOf(contexts, EVERY_TIER);
      const rows = focusedFileRow(index, chunkFor(contexts), scope, EVERY_TIER);
      expect(rows.map((r) => r.key)).toEqual(["system", "unit", "manual", "perf", "ctx"]);
      // L1 is hit in two tiers: it counts in each.
      expect(rows.map((r) => r.line)).toEqual([[2, 4], [1, 4], [0, 4], null, [2, 4]]);
      // The fixture's file has no branches: the same tiers fill, with nothing to count.
      expect(rows.map((r) => r.branch)).toEqual([[0, 0], [0, 0], [0, 0], null, [0, 0]]);
      expect(rows.map((r) => r.excluded ?? false)).toEqual([false, false, false, false, false]);
      expect(rows[4]?.dotColor).toBeUndefined();
    });

    it(`contexts ${contexts ? "on" : "off"}: a tier the picker leaves out keeps its figure, dimmed`, () => {
      const unitOnly: TierSelection = { indices: new Set([1]), hideAsserted: false };
      const { index, scope } = scopeOf(contexts, unitOnly);
      const rows = focusedFileRow(index, chunkFor(contexts), scope, unitOnly);
      expect(rows.map((r) => r.line)).toEqual([[2, 4], [1, 4], [0, 4], null, [1, 4]]);
      expect(rows.map((r) => r.excluded ?? false)).toEqual([true, false, true, true, false]);
    });

    it(`contexts ${contexts ? "on" : "off"}: a picker that leaves the product no runs keeps every figure, all dimmed`, () => {
      const perfOnly: TierSelection = { indices: new Set([3]), hideAsserted: false };
      const { index, scope } = scopeOf(contexts, perfOnly);
      expect(scope.emptiedBySelection).toBe(true);
      const rows = focusedFileRow(index, chunkFor(contexts), scope, perfOnly);
      expect(rows.map((r) => r.line)).toEqual([[2, 4], [1, 4], [0, 4], null, [0, 4]]);
      expect(rows.map((r) => r.excluded ?? false)).toEqual([true, true, true, false, false]);
    });

    it(`contexts ${contexts ? "on" : "off"}: the card and the file's tree row show the same per-tier Line %, under each tier pin`, () => {
      const unitOnly: TierSelection = { indices: new Set([1]), hideAsserted: false };
      const perfOnly: TierSelection = { indices: new Set([3]), hideAsserted: false };
      const chunk = chunkFor(contexts);
      for (const selection of [EVERY_TIER, unitOnly, perfOnly]) {
        const { index, scope } = scopeOf(contexts, selection);
        // The tree side comes from the evidence, not from literals.
        const stats = emptyStats({
          lines: {
            tier_sets: {},
            total: Object.keys(chunk.lines).length,
            hit: 0,
            per_tier: {},
            asserted_per_tier: {},
            asserted_only: 0,
            product_tier_sets: {
              app: tierSetsOf(
                index,
                "app",
                Object.values(chunk.lines).map((l) => ({ run: l.run, product: l.product })),
                contexts,
              ),
            },
          },
        });
        const tree = focusedTreeRow(index, stats, scope, selection);
        const card = focusedFileRow(index, chunk, scope, selection);
        const pcts = (rows: typeof tree) => rows.map((r) => [r.key, pctOf(r.line ?? "na")]);
        expect(pcts(card)).toEqual(pcts(tree));
        expect(card.map((r) => [r.line, r.excluded ?? false])).toEqual(
          tree.map((r) => [r.line, r.excluded ?? false]),
        );
      }
      // Literal anchor, so the two sides cannot be wrong together.
      const { index, scope } = scopeOf(contexts, EVERY_TIER);
      expect(focusedFileRow(index, chunk, scope, EVERY_TIER).map((r) => r.line)).toEqual([
        [2, 4],
        [1, 4],
        [0, 4],
        null,
        [2, 4],
      ]);
    });
  }

  it("a context with runs in two tiers, and a context with a product, keep the single-row card", () => {
    const index = makeIndex({
      tier_order: ["system", "unit"],
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "nightly", tier: "system", product: "app" }),
        makeRun({ id: 2, label: "nightly", tier: "unit", product: "app" }),
      ],
    });
    const chunk: FileChunk = {
      stamp: "stamp-1",
      chunk: "a.c",
      path: "a.c",
      source: "a\n",
      lines: { "1": { hits: { system: 1 }, branches: [], state: null, run: { "1": 1, "2": 1 } } },
      excluded: [],
    };
    for (const product of [null, "app"]) {
      const scope = resolveScope(index, "nightly", product, EVERY_TIER, { contextsRecorded: true });
      if (scope === undefined) throw new Error("unresolved");
      const rows = focusedFileRow(index, chunk, scope, EVERY_TIER);
      expect(rows.map((r) => r.key)).toEqual(["ctx"]);
      expect(rows[0]?.line).toEqual([1, 1]);
    }
  });
});

// Branch credit follows a pinned scope as line credit does. One shared set of
// branch records, with hand-written expected counts; the tree row is built
// from the evidence (`signatureSetsOf`) and the file card from the records, and
// both must give the same figures.
describe("the file card and the tree row agree on a scope's branches", () => {
  // Runs: 1 nightly/system/app, 2 nightly/unit/app, 3 solo/system/app,
  // 4 agent-unit/unit/agent (the product with a unit run and no system run).
  const runs = [
    makeRun({ id: 1, label: "nightly", tier: "system", product: "app" }),
    makeRun({ id: 2, label: "nightly", tier: "unit", product: "app" }),
    makeRun({ id: 3, label: "solo", tier: "system", product: "app" }),
    makeRun({ id: 4, label: "agent-unit", tier: "unit", product: "agent" }),
  ];
  const build = (contexts: boolean) =>
    makeIndex({
      tier_order: ["system", "unit"],
      tier_colors: { system: "green", unit: "blue" },
      products: ["app", "agent"],
      runs,
      breakdown: { contexts, products: true },
    });
  const branch = (
    block: number,
    run: Record<string, number>,
    fold: Record<string, Record<string, number>>,
    contexts: boolean,
    reachable: Record<string, boolean> = {},
  ): LineJson["branches"][number] => ({
    block,
    branch: 0,
    hits: {},
    reachable,
    ...(Object.keys(run).length === 0 ? {} : contexts ? { run } : { product: fold }),
  });
  // B1: run 1. B2: runs 1 and 2. B3: run 2. B4: run 3. B5: run 4. B6: unreachable.
  const chunkFor = (contexts: boolean): FileChunk => ({
    stamp: "stamp-1",
    chunk: "a.c",
    path: "a.c",
    source: "a\nb\nc\n",
    lines: {
      "1": {
        hits: { system: 1 },
        state: null,
        branches: [
          branch(1, { "1": 2 }, { app: { system: 2 } }, contexts),
          branch(2, { "1": 1, "2": 1 }, { app: { system: 1, unit: 1 } }, contexts),
          branch(3, { "2": 3 }, { app: { unit: 3 } }, contexts),
        ],
      },
      "2": {
        hits: { system: 1 },
        state: null,
        branches: [
          branch(4, { "3": 1 }, { app: { system: 1 } }, contexts),
          branch(5, { "4": 1 }, { agent: { unit: 1 } }, contexts),
          branch(6, {}, {}, contexts, { system: false, unit: false }),
        ],
      },
      "3": { hits: {}, branches: [], state: null },
    },
    excluded: [],
  });
  const items = (chunk: FileChunk) =>
    Object.values(chunk.lines).flatMap((l) =>
      l.branches.map((b) => ({ run: b.run, product: b.product })),
    );

  // One scope's inputs and a tier selection -> the report, the shared file, the
  // resolved scope and the tree stats built from the same evidence.
  const fixtureFor = (
    ctx: string | null,
    product: string | null,
    contexts: boolean,
    selection: TierSelection,
  ) => {
    const index = build(contexts);
    const chunk = chunkFor(contexts);
    const scope = resolveScope(index, ctx, product, selection, { contextsRecorded: contexts });
    if (scope === undefined) throw new Error("unresolved");
    const member = (run: IndexPayload["runs"][number]) =>
      (ctx === null || run.label === ctx) && (product === null || run.product === product);
    const sets = signatureSetsOf(index, member, contexts ? null : product, items(chunk));
    const stats = emptyStats({
      lines: { total: 3 },
      branches: {
        total: 6,
        ...(ctx === null
          ? { product_tier_sets: { [product ?? ""]: sets } }
          : { ctx_tier_sets: { [ctx]: sets } }),
      },
    });
    return { index, chunk, scope, stats };
  };

  // [ctx, product, contexts recorded, expected card/tree branch cells by row]
  const cases: [string | null, string | null, boolean, ([number, number] | null)[]][] = [
    // Bare product: system B1 B2 B4, unit B2 B3, any 4 of 6.
    [
      null,
      "app",
      true,
      [
        [3, 6],
        [2, 6],
        [4, 6],
      ],
    ],
    [
      null,
      "app",
      false,
      [
        [3, 6],
        [2, 6],
        [4, 6],
      ],
    ],
    // A single-tier context and a multi-tier one keep the one summary row.
    ["solo", null, true, [[1, 6]]],
    ["nightly", null, true, [[3, 6]]],
    ["nightly", "app", true, [[3, 6]]],
  ];
  for (const [ctx, product, contexts, expected] of cases) {
    it(`${ctx ?? "no context"} / ${product ?? "no product"}, contexts ${contexts ? "on" : "off"}`, () => {
      const { index, chunk, scope, stats } = fixtureFor(ctx, product, contexts, EVERY_TIER);
      const card = focusedFileRow(index, chunk, scope, EVERY_TIER).map((r) => r.branch);
      const tree = focusedTreeRow(index, stats, scope, EVERY_TIER).map((r) => r.branch);
      expect(card).toEqual(expected);
      expect(tree).toEqual(expected);
    });
  }

  // The same shared evidence under a tier pin: one that keeps a tier the scope
  // has runs in (system), one that leaves a tier out (unit, for the scopes with a
  // system run) and, for `solo` (system only), one that leaves it no run at all.
  // Each row is [branch cell, excluded]; the states are whether each of B1..B6
  // counts as taken under the scope's selected runs.
  const system: TierSelection = { indices: new Set([0]), hideAsserted: false };
  const unit: TierSelection = { indices: new Set([1]), hideAsserted: false };
  const T = true;
  const F = false;
  type PinnedRow = [[number, number] | null, boolean];
  type PinnedCase = [
    string | null,
    string | null,
    boolean,
    string,
    TierSelection,
    PinnedRow[],
    boolean[],
  ];
  const pinnedCases: PinnedCase[] = [
    ...[true, false].flatMap((contexts): PinnedCase[] => [
      [
        null,
        "app",
        contexts,
        "system only",
        system,
        [
          [[3, 6], false],
          [[2, 6], true],
          [[3, 6], false],
        ],
        [T, T, F, T, F, F],
      ],
      [
        null,
        "app",
        contexts,
        "unit only",
        unit,
        [
          [[3, 6], true],
          [[2, 6], false],
          [[2, 6], false],
        ],
        [F, T, T, F, F, F],
      ],
      // `agent` has a run in unit only (it took B5): the system pin leaves it no
      // run. Its summary reads zero and no branch is taken; the unit column keeps
      // its real count, excluded, and system is "no data" (no run there).
      [
        null,
        "agent",
        contexts,
        "system only, which empties the product",
        system,
        [
          [null, false],
          [[1, 6], true],
          [[0, 6], false],
        ],
        [F, F, F, F, F, F],
      ],
      [
        null,
        "agent",
        contexts,
        "unit only",
        unit,
        [
          [null, true],
          [[1, 6], false],
          [[1, 6], false],
        ],
        [F, F, F, F, T, F],
      ],
    ]),
    ["solo", null, true, "system only", system, [[[1, 6], false]], [F, F, F, T, F, F]],
    ["solo", null, true, "unit only", unit, [[[0, 6], false]], [F, F, F, F, F, F]],
    ["nightly", null, true, "system only", system, [[[2, 6], false]], [T, T, F, F, F, F]],
    ["nightly", null, true, "unit only", unit, [[[2, 6], false]], [F, T, T, F, F, F]],
    ["nightly", "app", true, "system only", system, [[[2, 6], false]], [T, T, F, F, F, F]],
    ["nightly", "app", true, "unit only", unit, [[[2, 6], false]], [F, T, T, F, F, F]],
  ];
  for (const [ctx, product, contexts, pin, selection, rows, states] of pinnedCases) {
    it(`${ctx ?? "no context"} / ${product ?? "no product"}, contexts ${contexts ? "on" : "off"}, ${pin}`, () => {
      const { index, chunk, scope, stats } = fixtureFor(ctx, product, contexts, selection);
      const figures = (rs: TierStatRow[]) => rs.map((r) => [r.branch, r.excluded ?? false]);
      expect(figures(focusedFileRow(index, chunk, scope, selection))).toEqual(rows);
      expect(figures(focusedTreeRow(index, stats, scope, selection))).toEqual(rows);
      const branches = Object.values(chunk.lines).flatMap((l) => l.branches);
      expect(branches.map((b) => hitInScope(b, scope))).toEqual(states);
    });
  }

  it("a file with no branches gives the same cell pinned as unpinned", () => {
    const index = build(true);
    const chunk: FileChunk = {
      ...chunkFor(true),
      lines: { "1": { hits: { system: 1 }, branches: [], state: null, run: { "1": 1 } } },
    };
    const scope = resolveScope(index, "nightly", null, EVERY_TIER, { contextsRecorded: true });
    if (scope === undefined) throw new Error("unresolved");
    const pinned = focusedFileRow(index, chunk, scope, EVERY_TIER);
    const unpinned = chunkTierRows(index, chunk);
    expect(pinned[0]?.branch).toEqual([0, 0]);
    expect(unpinned.find((r) => r.key === "all")?.branch).toEqual([0, 0]);
  });
});

describe("hitInScope and scopeTierHits on a branch", () => {
  const index = makeIndex({
    products: ["app"],
    runs: [
      makeRun({ id: 1, label: "h1/app", tier: "system", product: "app" }),
      makeRun({ id: 2, label: "h2/app", tier: "unit", product: "app" }),
    ],
  });
  const scope = resolveScope(index, null, "app", EVERY_TIER, {
    contextsRecorded: true,
  }) as FocusScope;

  it("reads a branch's run map per tier, as a line's", () => {
    const record = { run: { "1": 2, "2": 5 } };
    expect([...scopeTierHits(record, scope, scope.memberRuns)]).toEqual([
      ["system", 2],
      ["unit", 5],
    ]);
    expect(hitInScope(record, scope)).toBe(true);
    expect(hitInScope({ run: { "9": 1 } }, scope)).toBe(false);
    expect(hitInScope(undefined, scope)).toBe(false);
  });

  it("reads a tier named like an Object.prototype member by its own key", () => {
    const odd = makeIndex({
      tier_order: ["toString"],
      products: ["app"],
      runs: [makeRun({ id: 1, label: "h/app", tier: "toString", product: "app" })],
      breakdown: { contexts: false, products: true },
    });
    const foldScope = resolveScope(odd, null, "app", EVERY_TIER, {
      contextsRecorded: false,
    }) as FocusScope;
    expect(hitInScope({ product: { app: {} } }, foldScope)).toBe(false);
    expect(hitInScope({ product: { app: { toString: 3 } } }, foldScope)).toBe(true);
  });
});
