import { describe, expect, it } from "vitest";

import {
  contextLabels,
  type FocusScope,
  groupContexts,
  productEmptiedBySelection,
  resolveScope,
  runsByTier,
  scopeTreeSets,
  searchHaystack,
} from "./contexts";
import { rowCounts } from "./format";
import { emptyStats } from "./stats";
import { ctxTree, makeIndex, makeRun, tierSetsFor } from "./testUtils";
import { EVERY_TIER, selectedHits, type TierSelection } from "./tiers";
import type { IndexPayload, RunJson, Stats } from "./types";

/** The hit lines a scoped tree row shows (`rowCounts`, the one reader of a
 * scope's signature map), under `selection`. */
function scopedHits(
  index: IndexPayload,
  stats: Stats,
  scope: FocusScope,
  selection: TierSelection,
): number | "na" {
  const line = rowCounts(index, stats, { scope, ticketActive: false, selection }).line;
  return line === "na" ? line : line[0];
}

describe("groupContexts", () => {
  it("groups two runs sharing a label into one context with a host-pill entry per run", () => {
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "nightly-full", host: "router-a" }),
      makeRun({ id: 2, label: "nightly-full", host: "router-b" }),
    ];
    const index = makeIndex({
      runs,
      run_contrib: {
        "1": { lines: 875, revoked: 0, files: [] },
        "2": { lines: 799, revoked: 0, files: [] },
      },
      tree: ctxTree({ "src/net/tcp.c": { "nightly-full": 1200 } }),
    });

    const contexts = groupContexts(index, EVERY_TIER);
    expect(contexts).toHaveLength(1);
    const ctx = contexts[0];
    expect(ctx.label).toBe("nightly-full");
    expect(ctx.runs).toHaveLength(2);
    expect(ctx.hosts).toEqual([
      ["router-a", 875, false],
      ["router-b", 799, false],
    ]);
    // Per-host rows are each capture's own count; the context total is the
    // tree's distinct-line rollup, never their sum.
    expect(ctx.lines).toBe(1200);
  });

  it("counts a context's branches off the root's branch signatures, once per branch", () => {
    // Two runs of one label took the same 7 branches; the root's signature map
    // names each branch once, so the context took 7, never 14.
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "nightly-full", tier: "system" }),
      makeRun({ id: 2, label: "nightly-full", tier: "unit" }),
      makeRun({ id: 3, label: "toString", tier: "system" }),
    ];
    const tree = ctxTree({ "src/a.c": { "nightly-full": 1 } }, 10);
    tree.stats.branches = {
      ...tree.stats.branches,
      total: 20,
      ctx_tier_sets: { "nightly-full": { "0": 4, "0+1": 3 }, toString: { "0": 2 } },
    };
    const index = makeIndex({ runs, tree });
    const [nightly, odd] = groupContexts(index, EVERY_TIER);
    expect(nightly?.branches).toBe(7);
    expect(odd?.branches).toBe(2);
    // Under a unit-only pin only the signatures unit is in count.
    const unitOnly = { indices: new Set([1]), hideAsserted: false };
    expect(groupContexts(index, unitOnly)[0]?.branches).toBe(3);
  });

  it("does not dedupe hosts: the same host display twice yields two host entries", () => {
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "dup-host", host: "bench-1" }),
      makeRun({ id: 2, label: "dup-host", host: "bench-1" }),
    ];
    const index = makeIndex({
      runs,
      run_contrib: {
        "1": { lines: 10, revoked: 0, files: [] },
        "2": { lines: 20, revoked: 0, files: [] },
      },
    });

    const [ctx] = groupContexts(index, EVERY_TIER);
    expect(ctx.hosts).toEqual([
      ["bench-1", 10, false],
      ["bench-1", 20, false],
    ]);
  });

  it("falls back host display to board, then em-dash, when host is empty", () => {
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "board-only", host: "", board: "stm32h7-rev2" }),
      makeRun({ id: 2, label: "no-host-no-board", host: "", board: "" }),
    ];
    const index = makeIndex({ runs, run_contrib: {} });
    const contexts = groupContexts(index, EVERY_TIER);
    expect(contexts.find((c) => c.label === "board-only")?.hosts).toEqual([
      ["stm32h7-rev2", 0, false],
    ]);
    expect(contexts.find((c) => c.label === "no-host-no-board")?.hosts).toEqual([["—", 0, false]]);
  });

  it("preserves insertion order of first appearance for both contexts and member runs", () => {
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "b-label", host: "h1" }),
      makeRun({ id: 2, label: "a-label", host: "h2" }),
      makeRun({ id: 3, label: "b-label", host: "h3" }),
    ];
    const index = makeIndex({ runs, run_contrib: {} });
    const contexts = groupContexts(index, EVERY_TIER);
    expect(contexts.map((c) => c.label)).toEqual(["b-label", "a-label"]);
    expect(contexts[0].runs.map((r) => r.host)).toEqual(["h1", "h3"]);
  });

  it("defaults run_contrib lookups to 0/[] when a run id has no matching entry", () => {
    const runs: RunJson[] = [makeRun({ id: 42, label: "orphan" })];
    const index = makeIndex({ runs, run_contrib: {} });
    const [ctx] = groupContexts(index, EVERY_TIER);
    expect(ctx.lines).toBe(0);
    expect(ctx.revoked).toBe(0);
    expect(ctx.files).toEqual([]);
    expect(ctx.hosts).toEqual([["router-a", 0, false]]);
  });

  it("a label captured in two tiers carries both, and spans tiers (tier '')", () => {
    // Store v9 labels a capture `<host>/<product>`, so one product captured
    // in `manual` and in `bench` shares one label: the context is both
    // tiers' captures, never the first one's tier alone.
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "h1/app", tier: "manual", host: "h1", product: "app" }),
      makeRun({ id: 2, label: "h1/app", tier: "bench", host: "h1", product: "app" }),
    ];
    const index = makeIndex({ tier_order: ["bench", "manual"], runs });
    const [ctx] = groupContexts(index, EVERY_TIER);
    expect(ctx.tiers).toEqual(["bench", "manual"]);
    expect(ctx.tier).toBe("");
  });

  it("a single-tier context keeps that tier as its scalar tier", () => {
    const runs: RunJson[] = [makeRun({ id: 1, label: "solo", tier: "unit" })];
    const [ctx] = groupContexts(makeIndex({ runs }), EVERY_TIER);
    expect(ctx.tiers).toEqual(["unit"]);
    expect(ctx.tier).toBe("unit");
  });

  it("counts a line two captures of one label both hit ONCE (the tree rollup, never a sum of runs)", () => {
    // Two captures of h1/app, one per tier, each hit the one coverable line.
    // run_contrib says 1 + 1; it is one line, as the directory view's
    // `ctx_lines` says — 100%, not 200%.
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "h1/app", tier: "manual", host: "h1", product: "app" }),
      makeRun({ id: 2, label: "h1/app", tier: "bench", host: "h1", product: "app" }),
    ];
    const index = makeIndex({
      tier_order: ["bench", "manual"],
      runs,
      total_lines: 1,
      run_contrib: {
        "1": { lines: 1, revoked: 0, files: [["src/a.c", 1]] },
        "2": { lines: 1, revoked: 0, files: [["src/a.c", 1]] },
      },
      tree: ctxTree({ "src/a.c": { "h1/app": 1 } }, 1),
    });
    const [ctx] = groupContexts(index, EVERY_TIER);
    expect(ctx.lines).toBe(1);
    expect(ctx.files).toEqual([["src/a.c", 1]]);
    // The per-host rows stay per capture: each capture's own count.
    expect(ctx.hosts).toEqual([
      ["h1 · app", 1, false],
      ["h1 · app", 1, false],
    ]);
  });

  it("reads per-file counts off the tree, sorted desc by count then asc by path", () => {
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "nightly-full" }),
      makeRun({ id: 2, label: "nightly-full" }),
      makeRun({ id: 3, label: "other" }),
    ];
    const index = makeIndex({
      runs,
      tree: ctxTree({
        "src/main.c": { "nightly-full": 5 },
        "src/net/tcp.c": { "nightly-full": 120, other: 7 },
        "src/core/sched.c": { "nightly-full": 5 },
      }),
    });
    const [nightly, other] = groupContexts(index, EVERY_TIER);
    expect(nightly.files).toEqual([
      ["src/net/tcp.c", 120],
      ["src/core/sched.c", 5],
      ["src/main.c", 5],
    ]);
    expect(nightly.lines).toBe(130);
    expect(other.files).toEqual([["src/net/tcp.c", 7]]);
  });

  describe("status", () => {
    it("is 'stale' when lines === 0 and revoked > 0", () => {
      const runs: RunJson[] = [makeRun({ id: 1, label: "smoke-2025" })];
      const index = makeIndex({
        runs,
        run_contrib: { "1": { lines: 0, revoked: 118, files: [] } },
      });
      expect(groupContexts(index, EVERY_TIER)[0].status).toBe("stale");
    });

    it("is 'aging' when any member run is aging (and not stale)", () => {
      const runs: RunJson[] = [
        makeRun({ id: 1, label: "field bring-up", aging: false }),
        makeRun({ id: 2, label: "field bring-up", aging: true }),
      ];
      const index = makeIndex({
        runs,
        run_contrib: {
          "1": { lines: 40, revoked: 0, files: [] },
          "2": { lines: 31, revoked: 0, files: [] },
        },
      });
      expect(groupContexts(index, EVERY_TIER)[0].status).toBe("aging");
      expect(groupContexts(index, EVERY_TIER)[0].aging).toBe(true);
    });

    it("'aging' is whether any member run carries its own aging flag, stale or not", () => {
      const runs: RunJson[] = [makeRun({ id: 1, label: "weird", aging: true })];
      const index = makeIndex({ runs, run_contrib: { "1": { lines: 0, revoked: 5, files: [] } } });
      const [ctx] = groupContexts(index, EVERY_TIER);
      expect([ctx.status, ctx.aging]).toEqual(["stale", true]);
      const fresh = makeIndex({ runs: [makeRun({ id: 1, label: "ok" })] });
      expect(groupContexts(fresh, EVERY_TIER)[0].aging).toBe(false);
    });

    it("is 'ok' otherwise", () => {
      const runs: RunJson[] = [makeRun({ id: 1, label: "RF cert sweep" })];
      const index = makeIndex({
        runs,
        run_contrib: { "1": { lines: 52, revoked: 0, files: [] } },
      });
      expect(groupContexts(index, EVERY_TIER)[0].status).toBe("ok");
    });

    it("prefers 'stale' over 'aging' when both conditions are technically met", () => {
      const runs: RunJson[] = [makeRun({ id: 1, label: "weird", aging: true })];
      const index = makeIndex({
        runs,
        run_contrib: { "1": { lines: 0, revoked: 5, files: [] } },
      });
      expect(groupContexts(index, EVERY_TIER)[0].status).toBe("stale");
    });

    it("an empty rollup and no run contributions keep each run's aging/ok status and never read 'stale'", () => {
      // What a contexts-off report hands groupContexts: the run-table aging
      // flag survives, and 'stale' needs revoked credits, which only the
      // (here empty) run contributions carry.
      const runs: RunJson[] = [
        makeRun({ id: 1, label: "bench-9/bl", aging: true }),
        makeRun({ id: 2, label: "smoke-2025" }),
      ];
      const index = makeIndex({
        runs,
        run_contrib: {},
      });
      const statuses = groupContexts(index, EVERY_TIER).map((ctx) => ctx.status);
      expect(statuses).toEqual(["aging", "ok"]);
      expect(statuses).not.toContain("stale");
    });

    it("a context with zero lines and zero revoked (no data at all) is 'ok', not 'stale'", () => {
      const runs: RunJson[] = [makeRun({ id: 1, label: "nodata" })];
      const index = makeIndex({ runs, run_contrib: {} });
      expect(groupContexts(index, EVERY_TIER)[0].status).toBe("ok");
    });
  });

  it("remapped is true when any member run has dirty_remap set", () => {
    const runs: RunJson[] = [
      makeRun({ id: 1, label: "field bring-up", dirty_remap: false }),
      makeRun({ id: 2, label: "field bring-up", dirty_remap: true }),
    ];
    const index = makeIndex({ runs, run_contrib: {} });
    expect(groupContexts(index, EVERY_TIER)[0].remapped).toBe(true);
  });

  it("remapped is false when no member run has dirty_remap set", () => {
    const runs: RunJson[] = [makeRun({ id: 1, label: "clean", dirty_remap: false })];
    const index = makeIndex({ runs, run_contrib: {} });
    expect(groupContexts(index, EVERY_TIER)[0].remapped).toBe(false);
  });

  it("returns [] for an empty runs list, without crashing", () => {
    const index = makeIndex({ runs: [], run_contrib: {} });
    expect(groupContexts(index, EVERY_TIER)).toEqual([]);
  });
});

// Per-product spec §10: a pinned product narrows the NUMERATOR the same way
// a focused context does, and the two compose — `resolveScope` is the one
// place that turns the two independent pins (`?ctx=`, `?product=`) into the
// single `FocusScope` every page recomputes against.
describe("resolveScope / scopedHits", () => {
  // A label determines its product (store v9 labels a capture
  // `<host>/<product>`), so each product's captures sit under their own label.
  const index = makeIndex({
    products: ["agent", "app"],
    runs: [
      makeRun({ id: 0, label: "h1/app", product: "app", host: "h1" }),
      makeRun({ id: 1, label: "h1/agent", product: "agent", host: "h1" }),
      makeRun({ id: 2, label: "h2/app", product: "app", host: "h2" }),
    ],
  });
  const ctxLines = { "h1/app": 4, "h1/agent": 1, "h2/app": 2 };
  const productLines = { app: 6, agent: 1 };
  const stats = emptyStats({
    ctx_lines: ctxLines,
    product_lines: productLines,
    lines: {
      ctx_product_tier_sets: {},
      ctx_tier_sets: tierSetsFor(ctxLines),
      product_tier_sets: tierSetsFor(productLines),
    },
  });

  it("a bare product scope spans contexts and tiers", () => {
    const scope = resolveScope(index, null, "app", EVERY_TIER, { contextsRecorded: true });
    expect(scope).toMatchObject({ label: "app", tier: "", ctxLabel: null, product: "app" });
    expect(scope?.runs.map((r) => r.id)).toEqual([0, 2]);
    expect(scope && scopedHits(index, stats, scope, EVERY_TIER)).toBe(6);
  });

  it("ctx ∧ product intersects the run sets and reads the context's count", () => {
    const scope = resolveScope(index, "h1/app", "app", EVERY_TIER, { contextsRecorded: true });
    expect(scope).toMatchObject({ label: "h1/app · app", ctxLabel: "h1/app", product: "app" });
    expect(scope?.runs.map((r) => r.id)).toEqual([0]);
    expect(scope && scopedHits(index, stats, scope, EVERY_TIER)).toBe(4);
  });

  it("a product on a report without the product breakdown is no product scope", () => {
    const productsOff = { ...index, breakdown: { contexts: true, products: false } };
    expect(
      resolveScope(productsOff, null, "app", EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
    // With a context pinned, the product half falls away and the context stands.
    const scope = resolveScope(productsOff, "h1/app", "app", EVERY_TIER, {
      contextsRecorded: true,
    });
    expect(scope).toMatchObject({ label: "h1/app", ctxLabel: "h1/app", product: null });
  });

  it("a bare ctx scope is the Context itself", () => {
    const scope = resolveScope(index, "h1/app", null, EVERY_TIER, { contextsRecorded: true });
    expect(scope?.runs.map((r) => r.id)).toEqual([0]);
    expect(scope && scopedHits(index, stats, scope, EVERY_TIER)).toBe(4);
  });

  it("only a bare product in a report without run contexts reads the product fold", () => {
    const systemOnly: TierSelection = { indices: new Set([0]), hideAsserted: false };
    expect(
      resolveScope(index, null, "app", EVERY_TIER, { contextsRecorded: false })?.readsProductFold,
    ).toBe(true);
    expect(
      resolveScope(index, null, "app", systemOnly, { contextsRecorded: false })?.readsProductFold,
    ).toBe(true);
    expect(
      resolveScope(index, null, "app", EVERY_TIER, { contextsRecorded: true })?.readsProductFold,
    ).toBe(false);
    expect(
      resolveScope(index, "h1/app", "app", EVERY_TIER, { contextsRecorded: true })
        ?.readsProductFold,
    ).toBe(false);
    expect(
      resolveScope(index, "h1/app", null, EVERY_TIER, { contextsRecorded: true })?.readsProductFold,
    ).toBe(false);
  });

  it("an empty intersection yields no scope", () => {
    expect(
      resolveScope(index, "h2/app", "agent", EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
  });

  it("a label two products share reads the pair's own map, never the label's", () => {
    // A `--tier NAME=PATH` name is free-form: tracefile tier "h/app" (no
    // product) carries the same label as host h / product app. Run A hit
    // line 1, run B line 2; the label's map mixes both.
    const shared = makeIndex({
      tier_order: ["h/app", "system", "unit"],
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "h/app", tier: "h/app", product: "", host: "" }),
        makeRun({ id: 2, label: "h/app", tier: "system", product: "app", host: "h" }),
      ],
    });
    const fileStats = emptyStats({
      lines: {
        ctx_tier_sets: { "h/app": { "0": 1, "1": 1 } },
        ctx_product_tier_sets: { "h/app": { app: { "1": 1 } } },
      },
    });
    const pinned = { indices: new Set([0, 1]), hideAsserted: false };
    const scope = resolveScope(shared, "h/app", "app", pinned, { contextsRecorded: true });
    expect(scope?.runs.map((r) => r.id)).toEqual([2]);
    expect(scope && scopedHits(shared, fileStats, scope, pinned)).toBe(1);
    // A file only the tracefile hit carries the label's entry, empty: 0, not 1.
    const tracefileOnly = emptyStats({
      lines: { ctx_tier_sets: { "h/app": { "0": 1 } }, ctx_product_tier_sets: { "h/app": {} } },
    });
    expect(scope && scopedHits(shared, tracefileOnly, scope, pinned)).toBe(0);
    // The bare context still reads the label's whole map.
    const bare = resolveScope(shared, "h/app", null, pinned, { contextsRecorded: true });
    expect(bare && scopedHits(shared, fileStats, bare, pinned)).toBe(2);
  });

  it("the branch bucket's pair entry reads the same way: 0 for the pair, the label's whole map for the bare context", () => {
    const shared = makeIndex({
      tier_order: ["h/app", "system"],
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "h/app", tier: "h/app", product: "", host: "" }),
        makeRun({ id: 2, label: "h/app", tier: "system", product: "app", host: "h" }),
      ],
    });
    const pinned = { indices: new Set([0, 1]), hideAsserted: false };
    const pair = resolveScope(shared, "h/app", "app", pinned, { contextsRecorded: true });
    const bare = resolveScope(shared, "h/app", null, pinned, { contextsRecorded: true });
    if (pair === undefined || bare === undefined) throw new Error("scope expected");
    const both = emptyStats({
      branches: {
        ctx_tier_sets: { "h/app": { "0": 1, "1": 1 } },
        ctx_product_tier_sets: { "h/app": { app: { "1": 1 } } },
      },
    });
    const tracefileOnly = emptyStats({
      branches: { ctx_tier_sets: { "h/app": { "0": 1 } }, ctx_product_tier_sets: { "h/app": {} } },
    });
    expect(selectedHits(scopeTreeSets(both.branches, pair), pinned)).toBe(1);
    expect(selectedHits(scopeTreeSets(tracefileOnly.branches, pair), pinned)).toBe(0);
    expect(selectedHits(scopeTreeSets(both.branches, bare), pinned)).toBe(2);
    expect(selectedHits(scopeTreeSets(tracefileOnly.branches, bare), pinned)).toBe(1);
  });

  it("a label or product named like an Object.prototype member finds no entry in a map without it", () => {
    const empty = emptyStats();
    const named = (ctxLabel: string | null, product: string | null): FocusScope => ({
      label: ctxLabel ?? product ?? "",
      tier: "",
      runs: [],
      memberRuns: [],
      ctxLabel,
      product,
      readsProductFold: false,
      emptiedBySelection: false,
    });
    expect(scopeTreeSets(empty.lines, named("toString", null))).toBeUndefined();
    expect(scopeTreeSets(empty.lines, named(null, "valueOf"))).toBeUndefined();
    expect(scopeTreeSets(empty.branches, named("constructor", "hasOwnProperty"))).toBeUndefined();
  });

  it("a product absent from index.products is ignored, falling back to the ctx scope", () => {
    // `FocusProvider`/`PRODUCT_PIN.resolve` already validates `?product=` against
    // `index.products` before it reaches a page; this is the defensive half,
    // so an unknown name can never silently empty the numerator.
    expect(
      resolveScope(index, "h1/app", "ghost", EVERY_TIER, { contextsRecorded: true }),
    ).toMatchObject({
      label: "h1/app",
      product: null,
    });
    expect(
      resolveScope(index, null, "ghost", EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
  });

  it("a run with no product ('' — a --tier tracefile run) never matches a product pin", () => {
    const unnamed = makeIndex({
      products: ["app"],
      runs: [makeRun({ id: 7, label: "unit harvest", product: "" })],
    });
    expect(
      resolveScope(unnamed, null, "app", EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
  });

  it("an unresolvable focus label yields no scope, product pinned or not", () => {
    expect(
      resolveScope(index, "ghost-label", null, EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
    expect(
      resolveScope(index, "ghost-label", "app", EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
  });

  it("resolves off a caller-supplied contexts list identically (RunsPage's one-grouping path)", () => {
    const contexts = groupContexts(index, EVERY_TIER);
    expect(
      resolveScope(index, "h1/app", "app", EVERY_TIER, { contextsRecorded: true, contexts }),
    ).toEqual(resolveScope(index, "h1/app", "app", EVERY_TIER, { contextsRecorded: true }));
    expect(
      resolveScope(index, "h1/app", null, EVERY_TIER, { contextsRecorded: true, contexts }),
    ).toEqual(contexts[0]);
    expect(
      resolveScope(index, "ghost-label", null, EVERY_TIER, { contextsRecorded: true, contexts }),
    ).toBeUndefined();
  });

  it("hostDisplay appends the product and the haystack includes it", () => {
    const contexts = groupContexts(index, EVERY_TIER);
    expect(contexts.map((ctx) => ctx.hosts.map(([h]) => h))).toEqual([
      ["h1 · app"],
      ["h1 · agent"],
      ["h2 · app"],
    ]);
    expect(searchHaystack(contexts[1])).toContain("agent");
  });
});

// The tier pin narrows a scope's member runs to the selected tiers. Two
// kinds of empty stay apart: a context and product that do not match are no
// scope at all (`undefined`), before any narrowing; a scope the selection
// empties is a live scope that reads 0.
describe("scopes under a tier selection", () => {
  const SYSTEM = 0;
  const UNIT = 1;
  const only = (...tiers: number[]): TierSelection => ({
    indices: new Set(tiers),
    hideAsserted: false,
  });

  const index = makeIndex({
    products: ["app"],
    runs: [
      makeRun({ id: 1, label: "h1/app", tier: "system", product: "app", host: "h1" }),
      makeRun({ id: 2, label: "mixed/app", tier: "system", product: "app", host: "h2" }),
      makeRun({ id: 3, label: "mixed/app", tier: "unit", product: "app", host: "h2" }),
      makeRun({ id: 4, label: "unit", tier: "unit", product: "" }),
    ],
    run_contrib: {
      "1": { lines: 5, revoked: 2, files: [] },
      "2": { lines: 7, revoked: 0, files: [] },
      "3": { lines: 6, revoked: 0, files: [] },
      "4": { lines: 3, revoked: 0, files: [] },
    },
  });
  // mixed/app: 3 lines only its system capture hit, 2 only its unit capture,
  // 4 both — under {unit} it counts 2 + 4 = 6, each shared line once.
  const ctxSets = {
    "h1/app": { "0": 5 },
    "mixed/app": { "0": 3, "1": 2, "0+1": 4 },
    unit: { "1": 3 },
  };
  const stats = emptyStats({
    lines: { ctx_tier_sets: ctxSets, product_tier_sets: { app: { "0": 6, "1": 2, "0+1": 4 } } },
  });
  const tree = {
    name: "acme-fw",
    dirs: [],
    files: [
      {
        name: "a.c",
        path: "src/a.c",
        chunk: "src_a.c",
        stats: emptyStats({
          lines: { ctx_tier_sets: { "mixed/app": { "0": 3, "1": 1, "0+1": 4 } } },
        }),
      },
      {
        name: "b.c",
        path: "src/b.c",
        chunk: "src_b.c",
        stats: emptyStats({
          lines: { ctx_tier_sets: { "mixed/app": { "1": 1 }, "h1/app": { "0": 5 } } },
        }),
      },
    ],
    stats: emptyStats({ lines: { ctx_tier_sets: ctxSets } }),
  };
  const indexWithTree = { ...index, tree };

  it("each hosts entry carries its own run's excluded flag, from the selection", () => {
    const flags = (sel: TierSelection) =>
      groupContexts(indexWithTree, sel).map((c) => c.hosts.map(([, , excluded]) => excluded));
    expect(flags(EVERY_TIER)).toEqual([[false], [false, false], [false]]);
    expect(flags(only(UNIT))).toEqual([[true], [true, false], [false]]);
  });

  it("a system context under {unit} is a live scope emptied by the selection, reading 0", () => {
    const scope = resolveScope(index, "h1/app", null, only(UNIT), { contextsRecorded: true });
    expect(scope).toMatchObject({ label: "h1/app", ctxLabel: "h1/app", emptiedBySelection: true });
    expect(scope?.runs).toEqual([]);
    expect(scope && scopedHits(index, stats, scope, only(UNIT))).toBe(0);
    // The members before the cut stay on the scope, for the file page's cells.
    expect(scope?.memberRuns.map((r) => r.label)).toEqual(
      resolveScope(index, "h1/app", null, EVERY_TIER, { contextsRecorded: true })?.runs.map(
        (r) => r.label,
      ),
    );
    expect(scope?.memberRuns.length).toBeGreaterThan(0);
  });

  it("a context with a product, emptied by the selection, reads 0 too", () => {
    const scope = resolveScope(index, "h1/app", "app", only(UNIT), { contextsRecorded: true });
    expect(scope).toMatchObject({ label: "h1/app · app", emptiedBySelection: true, runs: [] });
    expect(scope && scopedHits(index, stats, scope, only(UNIT))).toBe(0);
  });

  it("a bare-tier context under a product pin stays no scope, with or without a selection", () => {
    expect(
      resolveScope(index, "unit", "app", EVERY_TIER, { contextsRecorded: true }),
    ).toBeUndefined();
    expect(
      resolveScope(index, "unit", "app", only(UNIT), { contextsRecorded: true }),
    ).toBeUndefined();
    expect(
      resolveScope(index, "unit", "app", only(SYSTEM), { contextsRecorded: true }),
    ).toBeUndefined();
  });

  it("a context spanning system and unit under {unit} counts only its unit-hit lines, each once", () => {
    const scope = resolveScope(index, "mixed/app", null, only(UNIT), { contextsRecorded: true });
    expect(scope?.runs.map((r) => r.id)).toEqual([3]);
    expect(scope?.emptiedBySelection).toBe(false);
    expect(scope && scopedHits(index, stats, scope, only(UNIT))).toBe(6);
    // The same context with its product reads the same map.
    const withProduct = resolveScope(index, "mixed/app", "app", only(UNIT), {
      contextsRecorded: true,
    });
    expect(withProduct?.runs.map((r) => r.id)).toEqual([3]);
    expect(withProduct && scopedHits(index, stats, withProduct, only(UNIT))).toBe(6);
  });

  it("a bare product under a selection reads its own signature map", () => {
    const scope = resolveScope(index, null, "app", only(UNIT), { contextsRecorded: true });
    expect(scope?.runs.map((r) => r.id)).toEqual([3]);
    expect(scope && scopedHits(index, stats, scope, only(UNIT))).toBe(6);
    expect(scope && scopedHits(index, stats, scope, EVERY_TIER)).toBe(12);
  });

  it("no pin leaves a bare context scope the Context itself, unnarrowed", () => {
    const contexts = groupContexts(index, EVERY_TIER);
    expect(
      resolveScope(index, "mixed/app", null, EVERY_TIER, { contextsRecorded: true, contexts }),
    ).toBe(contexts[1]);
    expect(contexts[1].emptiedBySelection).toBe(false);
  });

  it("productEmptiedBySelection: true only when every capture of the product is unselected", () => {
    const systemOnly = makeIndex({
      products: ["app", "agent"],
      runs: [
        makeRun({ id: 1, label: "h1/app", tier: "system", product: "app" }),
        makeRun({ id: 2, label: "h1/agent", tier: "unit", product: "agent" }),
      ],
    });
    expect(productEmptiedBySelection(systemOnly, "app", only(UNIT))).toBe(true);
    expect(productEmptiedBySelection(systemOnly, "app", only(SYSTEM))).toBe(false);
    expect(productEmptiedBySelection(systemOnly, "app", EVERY_TIER)).toBe(false);
    expect(productEmptiedBySelection(systemOnly, "agent", only(UNIT))).toBe(false);
    expect(productEmptiedBySelection(systemOnly, "ghost", only(UNIT))).toBe(false);
  });

  it("groupContexts reads lines and top files under the selection", () => {
    const [h1, mixed, unit] = groupContexts(indexWithTree, only(UNIT));
    expect(mixed.lines).toBe(6);
    expect(mixed.files).toEqual([
      ["src/a.c", 5],
      ["src/b.c", 1],
    ]);
    expect(mixed.emptiedBySelection).toBe(false);
    expect(h1.lines).toBe(0);
    expect(h1.files).toEqual([]);
    expect(h1.emptiedBySelection).toBe(true);
    expect(unit.lines).toBe(3);
  });

  it("groupContexts keeps each context's status equal to its unpinned status", () => {
    // h1/app has revoked credits; emptied by {unit} it reads 0 lines, which
    // would read "stale" if status used the filtered count — the pin never
    // turns a context stale.
    const unpinned = groupContexts(indexWithTree, EVERY_TIER);
    const pinned = groupContexts(indexWithTree, only(UNIT));
    expect(unpinned[0].status).toBe("ok");
    expect(pinned.map((ctx) => ctx.status)).toEqual(unpinned.map((ctx) => ctx.status));
  });

  it("contextLabels names every label, whatever a selection would empty", () => {
    expect(contextLabels(index)).toEqual(new Set(["h1/app", "mixed/app", "unit"]));
  });
});

describe("searchHaystack", () => {
  function haystackFor(overrides: Partial<IndexPayload> = {}): string {
    const index = makeIndex(overrides);
    return searchHaystack(groupContexts(index, EVERY_TIER)[0]);
  }

  it("includes the label, lowercased", () => {
    const runs = [makeRun({ id: 1, label: "Nightly-Full" })];
    expect(haystackFor({ runs, run_contrib: {} })).toContain("nightly-full");
  });

  it("includes every member's host display, lowercased", () => {
    const runs = [
      makeRun({ id: 1, label: "l", host: "Router-A" }),
      makeRun({ id: 2, label: "l", host: "Router-B" }),
    ];
    const hay = haystackFor({ runs, run_contrib: {} });
    expect(hay).toContain("router-a");
    expect(hay).toContain("router-b");
  });

  it("includes non-null tickets, lowercased, and skips null tickets", () => {
    const runs = [
      makeRun({ id: 1, label: "l", ticket: "FW-1204" }),
      makeRun({ id: 2, label: "l", ticket: null }),
    ];
    const hay = haystackFor({ runs, run_contrib: {} });
    expect(hay).toContain("fw-1204");
  });

  it("includes every member's board, lowercased", () => {
    const runs = [makeRun({ id: 1, label: "l", board: "STM32H7-Rev3" })];
    expect(haystackFor({ runs, run_contrib: {} })).toContain("stm32h7-rev3");
  });

  it("matches a ticket substring case-insensitively (the search filter's own use case)", () => {
    const runs = [makeRun({ id: 1, label: "field bring-up", ticket: "FW-1188" })];
    const hay = haystackFor({ runs, run_contrib: {} });
    expect(hay.includes("fw-1188".toLowerCase())).toBe(true);
    expect(hay.includes("1188")).toBe(true);
  });
});

describe("runsByTier", () => {
  const runs = [
    makeRun({ id: 1, tier: "unit" }),
    makeRun({ id: 2, tier: "e2e" }),
    makeRun({ id: 3, tier: "unit" }),
  ];

  it("groups by tier in first-appearance order", () => {
    expect([...runsByTier(runs)].map(([tier, group]) => [tier, group.map((r) => r.id)])).toEqual([
      ["unit", [1, 3]],
      ["e2e", [2]],
    ]);
  });

  it("groups one array once: the same Map object comes back", () => {
    expect(runsByTier(runs)).toBe(runsByTier(runs));
  });

  it("two arrays with equal content never share a grouping", () => {
    const copy = [...runs];
    expect(runsByTier(copy)).not.toBe(runsByTier(runs));
    expect(runsByTier(copy)).toEqual(runsByTier(runs));
  });
});
