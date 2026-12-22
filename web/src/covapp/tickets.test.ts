// Ticket context (Task 12 brief): a report-wide DENOMINATOR filter — the
// opposite arithmetic direction from run focus (`?ctx=`, which narrows the
// numerator: only that run's hits count, but all code stays in view).
// Pinning a ticket (`?ticket=<id>`) narrows the denominator instead: only
// that ticket's lines are in scope at all, so a file where the ticket
// touched 12 of 400 coverable lines must report coverage of those 12, never
// of the 400.
//
// Fixtures below deliberately give the ticket a STRICT SUBSET of lines in a
// STRICT SUBSET of files (never "the ticket owns every line in every file")
// — a fixture where ownership happens to be total can't distinguish a
// working denominator recompute from a no-op passthrough of the original
// stats (standing requirement: red-proof against a fixture that could fail).
import { describe, expect, it } from "vitest";
import { type Context, type FocusScope, resolveScope } from "./contexts";
import { rowCounts } from "./format";
import { emptyStats } from "./stats";
import { makeIndex, makeRun } from "./testUtils";
import {
  scopeTreeToTicket,
  ticketChunkScope,
  ticketFileRow,
  ticketMissingRanges,
  ticketTreeRow,
} from "./tickets";
import { EVERY_TIER, type TierSelection } from "./tiers";
import type { DirNode, FileChunk, Stats, TicketChunk } from "./types";

const HIDE_ASSERTED: TierSelection = { indices: null, hideAsserted: true };

/** The figures a ticket-scoped node shows, read the one way every ticket-scoped
 * figure is read (`rowCounts` over the scoped `tier_sets`): the summary `line` and
 * each tier's `line`, as `[hit, total]`. */
function scopedFigures(
  stats: Stats,
  tierOrder: string[],
  selection: TierSelection = EVERY_TIER,
): { line: unknown; tiers: Record<string, unknown> } {
  const counts = rowCounts(makeIndex({ tier_order: tierOrder }), stats, {
    scope: undefined,
    ticketActive: true,
    selection,
  });
  const tiers = Object.fromEntries(Object.entries(counts.tiers).map(([t, f]) => [t, f.line]));
  return { line: counts.line, tiers };
}

// `scopeTreeToTicket` returns `DirNode | null`. Every call below expects a
// tree back; asserting that explicitly (rather than with `!`) turns a
// contract break into a named failure instead of a TypeError three lines
// later, and keeps `noNonNullAssertion` enforced in test code.
// Params are borrowed from the real signature rather than restated, so adding
// an argument to `scopeTreeToTicket` cannot leave this wrapper silently
// accepting a stale shape.
function scopedOrThrow(...args: Parameters<typeof scopeTreeToTicket>): DirNode {
  const scoped = scopeTreeToTicket(...args);
  if (scoped === null) throw new Error("scopeTreeToTicket returned null; expected a scoped tree");
  return scoped;
}

const TREE = {
  name: "",
  dirs: [
    {
      name: "src",
      dirs: [],
      files: [
        { name: "a.c", path: "src/a.c", chunk: "a", stats: emptyStats() },
        { name: "b.c", path: "src/b.c", chunk: "b", stats: emptyStats() },
      ],
      stats: emptyStats(),
    },
    {
      name: "vendor",
      dirs: [],
      files: [{ name: "z.c", path: "vendor/z.c", chunk: "z", stats: emptyStats() }],
      stats: emptyStats(),
    },
  ],
  files: [],
  stats: emptyStats(),
} as unknown as DirNode;

describe("scopeTreeToTicket", () => {
  it("keeps only files the ticket touched", () => {
    const scoped = scopedOrThrow(TREE, { "src/a.c": 2 }, { "src/a.c": { "0": 1 } });
    expect(scoped.dirs.map((d) => d.name)).toEqual(["src"]);
    expect(scoped.dirs[0].files.map((f) => f.name)).toEqual(["a.c"]);
  });

  it("drops directories left empty rather than showing hollow rows", () => {
    const scoped = scopedOrThrow(TREE, { "src/a.c": 1 }, {});
    expect(scoped.dirs.find((d) => d.name === "vendor")).toBeUndefined();
  });

  it("returns null when the ticket touched nothing in this subtree", () => {
    expect(scopeTreeToTicket(TREE, { "other/x.c": 1 }, {})).toBeNull();
  });

  it("recomputes percentages against the ticket's lines only", () => {
    // 400 coverable lines, the ticket owns 12, 6 of those are hit:
    // the answer is 6/12, never 6/400.
    const big = {
      name: "",
      dirs: [],
      files: [
        {
          name: "big.c",
          path: "big.c",
          chunk: "big",
          stats: emptyStats({
            lines: {
              tier_sets: {},
              total: 400,
              hit: 380,
              per_tier: {},
              asserted_per_tier: {},
              asserted_only: 0,
            },
          }),
        },
      ],
      stats: emptyStats(),
    } as unknown as DirNode;
    const scoped = scopedOrThrow(big, { "big.c": 12 }, { "big.c": { "0": 6 } });
    expect(scoped.files[0].stats.lines).toMatchObject({ tier_sets: { "0": 6 }, total: 12 });
    expect(scopedFigures(scoped.files[0].stats, ["unit"])).toEqual({
      line: [6, 12],
      tiers: { unit: [6, 12] },
    });
  });

  // Directory rollups must be RECOMPUTED from their (already-scoped)
  // children, not carried over from the original whole-project aggregate —
  // otherwise a directory row would still show "this node and below" as
  // the old, unscoped denominator even though every file row beneath it
  // now reports a ticket-scoped one. Both dirs' ORIGINAL totals below are
  // deliberately implausible (999) so a passthrough (rather than a real
  // sum-of-children recompute) is caught immediately.
  it("recomputes a directory's own rollup as the sum of its scoped children, not a passthrough of the original", () => {
    const tree: DirNode = {
      name: "",
      dirs: [
        {
          name: "src",
          dirs: [],
          files: [
            {
              name: "a.c",
              path: "src/a.c",
              chunk: "a",
              stats: emptyStats({
                lines: {
                  tier_sets: {},
                  total: 999,
                  hit: 999,
                  per_tier: {},
                  asserted_per_tier: {},
                  asserted_only: 0,
                },
              }),
            },
            {
              name: "b.c",
              path: "src/b.c",
              chunk: "b",
              stats: emptyStats({
                lines: {
                  tier_sets: {},
                  total: 999,
                  hit: 999,
                  per_tier: {},
                  asserted_per_tier: {},
                  asserted_only: 0,
                },
              }),
            },
          ],
          stats: emptyStats({
            lines: {
              tier_sets: {},
              total: 999,
              hit: 999,
              per_tier: {},
              asserted_per_tier: {},
              asserted_only: 0,
            },
          }),
        },
      ],
      files: [],
      stats: emptyStats({
        lines: {
          tier_sets: {},
          total: 999,
          hit: 999,
          per_tier: {},
          asserted_per_tier: {},
          asserted_only: 0,
        },
      }),
    };
    const scoped = scopedOrThrow(
      tree,
      { "src/a.c": 3, "src/b.c": 1 }, // 3 + 1 = 4 owned total
      { "src/a.c": { "0": 1 }, "src/b.c": {} }, // 1 + 0 = 1 hit total
    );
    for (const node of [scoped.dirs[0], scoped]) {
      expect(node.stats.lines).toMatchObject({ tier_sets: { "0": 1 }, total: 4 });
      expect(scopedFigures(node.stats, ["unit"])).toEqual({
        line: [1, 4],
        tiers: { unit: [1, 4] },
      });
    }
  });
});

function makeTicketChunk(overrides: Partial<TicketChunk> = {}): TicketChunk {
  return { stamp: "stamp-1", id: "PROJ-1", files: [], ...overrides };
}

describe("ticketChunkScope", () => {
  it("builds per-file owned counts and tier_sets maps from the chunk", () => {
    const chunk = makeTicketChunk({
      files: [
        { path: "src/a.c", owned: 12, tier_sets: { "0": 6 }, owned_by_signature: {} },
        { path: "src/b.c", owned: 3, tier_sets: { "0+1": 3 }, owned_by_signature: {} },
      ],
    });
    const { owned, tierSets } = ticketChunkScope(chunk);
    expect(owned).toEqual({ "src/a.c": 12, "src/b.c": 3 });
    expect(tierSets).toEqual({ "src/a.c": { "0": 6 }, "src/b.c": { "0+1": 3 } });
  });

  it("a file the ticket never touched (owned 0) still gets an entry, never crashing scopeTreeToTicket lookups", () => {
    const chunk = makeTicketChunk({
      files: [{ path: "src/dead.c", owned: 0, tier_sets: {}, owned_by_signature: {} }],
    });
    const { owned, tierSets } = ticketChunkScope(chunk);
    expect(owned["src/dead.c"]).toBe(0);
    expect(tierSets["src/dead.c"]).toEqual({});
  });

  it("composes directly with scopeTreeToTicket end to end", () => {
    const chunk = makeTicketChunk({
      files: [
        {
          path: "src/a.c",
          owned: 12,
          tier_sets: { "0": 4, "1": 2 },
          owned_by_signature: { "": [[7, 12]] },
        },
      ],
    });
    const { owned, tierSets } = ticketChunkScope(chunk);
    const tree = {
      name: "",
      dirs: [],
      files: [
        {
          name: "a.c",
          path: "src/a.c",
          chunk: "a",
          stats: emptyStats({
            lines: {
              tier_sets: { "0": 380 },
              total: 400,
              hit: 380,
              per_tier: { unit: 380 },
              asserted_per_tier: {},
              asserted_only: 0,
            },
          }),
        },
      ],
      stats: emptyStats(),
    } as unknown as DirNode;
    const scoped = scopedOrThrow(tree, owned, tierSets);
    // Each tier reads the ticket's 4 and 2, never the file's whole-project 380.
    expect(scoped.files[0].stats.lines).toMatchObject({
      tier_sets: { "0": 4, "1": 2 },
      total: 12,
    });
    expect(scopedFigures(scoped.files[0].stats, ["unit", "system"])).toEqual({
      line: [6, 12],
      tiers: { unit: [4, 12], system: [2, 12] },
    });
  });

  it("a file the chunk carries no tier_sets for reads as unhit, never as the file's whole-project numbers", () => {
    const tree = {
      name: "",
      dirs: [],
      files: [
        {
          name: "a.c",
          path: "a.c",
          chunk: "a",
          stats: emptyStats({
            lines: {
              tier_sets: { "0": 380 },
              total: 400,
              hit: 380,
              per_tier: { unit: 380 },
              asserted_per_tier: {},
              asserted_only: 0,
            },
          }),
        },
      ],
      stats: emptyStats(),
    } as unknown as DirNode;
    const scoped = scopedOrThrow(tree, { "a.c": 5 }, {});
    expect(scoped.files[0].stats.lines).toMatchObject({ total: 5, tier_sets: {} });
    expect(scopedFigures(scoped.files[0].stats, ["unit"])).toEqual({
      line: [0, 5],
      tiers: { unit: [0, 5] },
    });
  });
});

describe("ticketMissingRanges", () => {
  const file: TicketChunk["files"][number] = {
    path: "a.c",
    owned: 8,
    tier_sets: { "0": 1, "1": 2, "0*": 1 },
    owned_by_signature: { "": [[1, 2]], "0": [[3, 3]], "1": [[4, 5]], "0*": [[6, 6]] },
  };

  it("lists the owned ranges the selection does not count, plus the unhit ones, coalesced", () => {
    expect(ticketMissingRanges(file, { indices: new Set([0]), hideAsserted: false })).toEqual([
      [1, 2],
      [4, 5],
    ]);
  });

  it("with no pin and hide-asserted on, an asserted-only line is missing too", () => {
    expect(ticketMissingRanges(file, { indices: null, hideAsserted: true })).toEqual([
      [1, 2],
      [6, 6],
    ]);
  });

  it("with no pin and nothing hidden, only the unhit lines are missing", () => {
    expect(ticketMissingRanges(file, { indices: null, hideAsserted: false })).toEqual([[1, 2]]);
  });
});

describe("ticketTreeRow", () => {
  it("returns a single 'ticket' row using the (already-scoped) node's line hit/total, with no branch/decision data", () => {
    const node: DirNode = {
      name: "src",
      dirs: [],
      files: [],
      stats: emptyStats({
        lines: {
          tier_sets: { "0": 6 },
          total: 12,
          hit: 6,
          per_tier: {},
          asserted_per_tier: {},
          asserted_only: 0,
        },
      }),
    };
    // No tiers declared, so the summary row is the whole answer.
    const rows = ticketTreeRow(makeIndex({ tier_order: [] }), node, "PROJ-1", EVERY_TIER);
    expect(rows).toEqual([
      {
        key: "ticket",
        summary: true,
        label: "PROJ-1",
        dotColor: undefined,
        line: [6, 12],
        branch: null,
        decision: null,
      },
    ]);
  });

  // Task 11: hide-asserted reads the SAME signatures `tierRows` (format.ts)
  // reads — already scoped to the ticket's own lines by
  // `scopeFileStats`/`aggregateDirStats`, so no separate ticket-scoped
  // asserted math is needed inside this function.
  describe("hideAsserted (Task 11)", () => {
    function nodeWithAsserted(): DirNode {
      return {
        name: "src",
        dirs: [],
        files: [],
        stats: emptyStats({
          lines: {
            tier_sets: { "0*": 3, "0": 1, "1": 2 },
            total: 12,
            hit: 6,
            per_tier: { system: 4, unit: 2 },
            asserted_per_tier: { system: 3 },
            asserted_only: 3,
          },
        }),
      };
    }

    it("with no pin counts every hit", () => {
      const index = makeIndex({ tier_order: ["system", "unit"] });
      const rows = ticketTreeRow(index, nodeWithAsserted(), "PROJ-1", EVERY_TIER);
      expect(rows.find((r) => r.key === "ticket")?.line).toEqual([6, 12]);
      expect(rows.find((r) => r.key === "system")?.line).toEqual([4, 12]);
      expect(rows.find((r) => r.key === "unit")?.line).toEqual([2, 12]);
    });

    it("drops the asserted-only lines from the summary row and each tier's asserted ones", () => {
      const index = makeIndex({ tier_order: ["system", "unit"] });
      const rows = ticketTreeRow(index, nodeWithAsserted(), "PROJ-1", HIDE_ASSERTED);
      expect(rows.find((r) => r.key === "ticket")?.line).toEqual([3, 12]);
      expect(rows.find((r) => r.key === "system")?.line).toEqual([1, 12]);
      expect(rows.find((r) => r.key === "unit")?.line).toEqual([2, 12]); // unaffected
    });

    it("still declines to a single row (line: null) when composed with a context, hideAsserted or not", () => {
      const index = makeIndex({ tier_order: ["system"] });
      const rows = ticketTreeRow(
        index,
        nodeWithAsserted(),
        "PROJ-1",
        HIDE_ASSERTED,
        MANUAL_RUN_CTX,
      );
      expect(rows).toHaveLength(1);
      expect(rows[0]?.line).toBeNull();
    });
  });

  it("follows the tier pin: the summary counts the selected tiers, the rest keep their count, excluded", () => {
    const index = makeIndex({ tier_order: ["system", "unit"] });
    const node: DirNode = {
      name: "src",
      dirs: [],
      files: [],
      stats: emptyStats({
        lines: {
          tier_sets: { "0": 3, "0+1": 1, "1": 2 },
          total: 10,
          hit: 6,
          per_tier: { system: 4, unit: 3 },
          asserted_per_tier: {},
          asserted_only: 0,
        },
      }),
    };
    const rows = ticketTreeRow(index, node, "PROJ-1", {
      indices: new Set([1]),
      hideAsserted: false,
    });
    expect(rows.find((r) => r.key === "ticket")?.line).toEqual([3, 10]);
    expect(rows.find((r) => r.key === "system")).toMatchObject({ line: [4, 10], excluded: true });
    expect(rows.find((r) => r.key === "unit")).toMatchObject({ line: [3, 10], excluded: false });
  });
});

const RUNS_FOR_CTX: Context["runs"] = [
  {
    id: 1,
    tier: "system",
    label: "manual run",
    source: "run",
    run_dir: "",
    board: "bench",
    host: "host-1",
    product: "",
    labs: [],
    captured_at: "2026-07-21",
    captured_at_display: "2026-07-21 00:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "abc",
    dirty_remap: false,
    aging: false,
  },
];

const MANUAL_RUN_CTX: Context = {
  label: "manual run",
  tiers: ["system"],
  tier: "system",
  runs: RUNS_FOR_CTX,
  memberRuns: RUNS_FOR_CTX,
  ctxLabel: "manual run",
  product: null,
  hosts: [["host-1", 1, false]],
  lines: 1,
  branches: 0,
  revoked: 0,
  files: [],
  status: "ok",
  aging: false,
  remapped: false,
  readsProductFold: false,
  emptiedBySelection: false,
};

function makeFileChunk(overrides: Partial<FileChunk> = {}): FileChunk {
  return {
    stamp: "stamp-1",
    chunk: "src_a.c",
    path: "src/a.c",
    source: "",
    lines: {},
    excluded: [],
    ...overrides,
  };
}

describe("ticketFileRow", () => {
  // Strict subset fixture: 5 lines total, ticket owns 3 (1, 2, 4), of which
  // 2 are hit (1, 2) — proves the row reads owned/hit counts, not the
  // chunk's overall 5-line total (which would read 2/5, a different number
  // entirely from the correct 2/3).
  const chunk = makeFileChunk({
    lines: {
      "1": { hits: { system: 1 }, branches: [], state: null, ticket: ["PROJ-1"] },
      "2": { hits: { system: 1 }, branches: [], state: null, ticket: ["PROJ-1"] },
      "3": { hits: { system: 1 }, branches: [], state: null }, // hit, but NOT owned by the ticket
      "4": { hits: {}, branches: [], state: null, ticket: ["PROJ-1"] }, // owned, not hit
      "5": { hits: {}, branches: [], state: null },
    },
  });
  const index = makeIndex({ tier_colors: { system: "green" } });

  it("recomputes owned/hit against only the lines the ticket owns (never the chunk's whole line count)", () => {
    const rows = ticketFileRow(index, chunk, "PROJ-1", EVERY_TIER);
    expect(rows).toEqual([
      {
        key: "ticket",
        summary: true,
        label: "PROJ-1",
        dotColor: undefined,
        line: [2, 3],
        branch: null,
        decision: null,
      },
    ]);
  });

  it("composes with a focused context: numerator becomes the member-run hits WITHIN the ticket's owned lines", () => {
    // Same chunk, but re-tag so the composed answer differs from the
    // ticket-only answer: line 1 is hit by the member run (run id 1), line 2
    // is hit by some OTHER, non-member run — so ticket-only hit=2 (lines 1
    // and 2 both have a truthy `hits.system`), but composed-with-context
    // hit=1 (only line 1 carries a member-run hit).
    const composedChunk = makeFileChunk({
      lines: {
        "1": {
          hits: { system: 1 },
          branches: [],
          state: null,
          ticket: ["PROJ-1"],
          run: { "1": 1 },
        },
        "2": {
          hits: { system: 1 },
          branches: [],
          state: null,
          ticket: ["PROJ-1"],
          run: { "9": 1 },
        },
        "4": { hits: {}, branches: [], state: null, ticket: ["PROJ-1"] },
      },
    });
    const rows = ticketFileRow(index, composedChunk, "PROJ-1", EVERY_TIER, MANUAL_RUN_CTX);
    expect(rows).toEqual([
      {
        key: "ticket",
        summary: true,
        label: "PROJ-1 · manual run",
        dotColor: "green",
        line: [1, 3],
        branch: null,
        decision: null,
      },
    ]);
  });

  it("contexts off: a product scope credits owned lines off the product fold, never a productless run's hit", () => {
    const productIndex = makeIndex({
      products: ["app"],
      runs: [
        makeRun({ id: 1, label: "h1/app", tier: "system", product: "app" }),
        makeRun({ id: 2, label: "system", tier: "system", product: "" }),
      ],
      breakdown: { contexts: false, products: true },
    });
    const appScope = resolveScope(productIndex, null, "app", EVERY_TIER, {
      contextsRecorded: false,
    }) as FocusScope;
    const productChunk = makeFileChunk({
      lines: {
        // Owned, folded into `app`.
        "1": {
          hits: { system: 2 },
          branches: [],
          state: null,
          ticket: ["PROJ-1"],
          product: { app: { system: 2 } },
        },
        // Owned, hit only by the productless run 2: no product fold.
        "2": { hits: { system: 5 }, branches: [], state: null, ticket: ["PROJ-1"] },
        "3": { hits: {}, branches: [], state: null, ticket: ["PROJ-1"] },
      },
    });
    const rows = ticketFileRow(productIndex, productChunk, "PROJ-1", EVERY_TIER, appScope);
    expect(rows[0]?.line).toEqual([1, 3]);
  });

  it("a file with no lines owned by the ticket at all reports 0/0 (StatsCard renders '—', not a crash)", () => {
    const rows = ticketFileRow(index, makeFileChunk(), "PROJ-1", EVERY_TIER);
    expect(rows[0].line).toEqual([0, 0]);
  });

  it("under a tier pin, an owned line counts only when a selected tier hit it", () => {
    const pinChunk = makeFileChunk({
      lines: {
        "1": { hits: { system: 1, unit: 0 }, branches: [], state: null, ticket: ["PROJ-1"] },
        "2": { hits: { system: 1, unit: 2 }, branches: [], state: null, ticket: ["PROJ-1"] },
        "3": { hits: {}, branches: [], state: null, ticket: ["PROJ-1"] },
      },
    });
    const unit: TierSelection = { indices: new Set([1]), hideAsserted: false };
    expect(ticketFileRow(index, pinChunk, "PROJ-1", EVERY_TIER)[0]?.line).toEqual([2, 3]);
    expect(ticketFileRow(index, pinChunk, "PROJ-1", unit)[0]?.line).toEqual([1, 3]);
  });

  describe("hideAsserted (Task 11)", () => {
    // line 1: asserted-only (its sole hit is override-sourced). line 2: a
    // real hit. line 3: owned, unhit. Mirrors `chunkTierRows`'s per-line
    // recompute test in format.test.ts.
    const assertedChunk = makeFileChunk({
      lines: {
        "1": {
          hits: { system: 1 },
          branches: [],
          state: null,
          ticket: ["PROJ-1"],
          asserted: { system: [0] },
        },
        "2": { hits: { system: 1 }, branches: [], state: null, ticket: ["PROJ-1"] },
        "3": { hits: {}, branches: [], state: null, ticket: ["PROJ-1"] },
      },
    });

    it("defaults to counting the asserted-only line as hit", () => {
      const rows = ticketFileRow(index, assertedChunk, "PROJ-1", EVERY_TIER);
      expect(rows[0]?.line).toEqual([2, 3]);
    });

    it("excludes the asserted-only line from hit when hideAsserted", () => {
      const rows = ticketFileRow(index, assertedChunk, "PROJ-1", HIDE_ASSERTED);
      expect(rows[0]?.line).toEqual([1, 3]);
    });

    it("never changes `owned` (the denominator)", () => {
      const shown = ticketFileRow(index, assertedChunk, "PROJ-1", EVERY_TIER);
      const hidden = ticketFileRow(index, assertedChunk, "PROJ-1", HIDE_ASSERTED);
      expect(hidden[0]?.line?.[1]).toBe(shown[0]?.line?.[1]);
    });

    it("leaves the ctx-composed branch untouched — real per-run evidence is never asserted-only", () => {
      const composedChunk = makeFileChunk({
        lines: {
          "1": {
            hits: { system: 1 },
            branches: [],
            state: null,
            ticket: ["PROJ-1"],
            run: { "1": 1 },
          },
        },
      });
      const shown = ticketFileRow(index, composedChunk, "PROJ-1", EVERY_TIER, MANUAL_RUN_CTX);
      const hidden = ticketFileRow(index, composedChunk, "PROJ-1", HIDE_ASSERTED, MANUAL_RUN_CTX);
      expect(hidden).toEqual(shown);
    });
  });
});

// Per-file per-tier counts (follow-up item 6a): before these, a TicketChunk
// carried owned/covered counts only, so a ticket-scoped subtree had no tier
// breakdown to render and `ticketTreeRow` could only offer one aggregate
// row. The fixtures below give each file a DIFFERENT tier's coverage so a
// summed rollup is distinguishable from either file's own numbers — a
// fixture where both files shared one tier would pass against a rollup
// wrongly copied onto every node.
describe("ticket-scoped per-tier counts", () => {
  const TWO_FILE_TREE = {
    name: "",
    dirs: [],
    files: [
      { name: "a.c", path: "a.c", chunk: "a", stats: emptyStats() },
      { name: "b.c", path: "b.c", chunk: "b", stats: emptyStats() },
    ],
    stats: emptyStats(),
  } as unknown as DirNode;

  const OWNED = { "a.c": 2, "b.c": 1 };
  const TIER_SETS = { "a.c": { "0": 1 }, "b.c": { "1": 1 } };
  const TIER_ORDER = ["unit", "system"];

  it("scopes each file's per-tier figures to the ticket's own lines", () => {
    const scoped = scopedOrThrow(TWO_FILE_TREE, OWNED, TIER_SETS);
    const byName = Object.fromEntries(scoped.files.map((f) => [f.name, f]));
    expect(scopedFigures(byName["a.c"].stats, TIER_ORDER).tiers).toEqual({
      unit: [1, 2],
      system: [0, 2],
    });
    expect(scopedFigures(byName["b.c"].stats, TIER_ORDER).tiers).toEqual({
      unit: [0, 1],
      system: [1, 1],
    });
  });

  it("sums tier_sets across a directory's scoped children", () => {
    const scoped = scopedOrThrow(TWO_FILE_TREE, OWNED, TIER_SETS);
    expect(scoped.stats.lines.tier_sets).toEqual({ "0": 1, "1": 1 });
    expect(scopedFigures(scoped.stats, TIER_ORDER).tiers).toEqual({
      unit: [1, 3],
      system: [1, 3],
    });
  });

  it("ticketTreeRow renders a real number per tier instead of one aggregate row", () => {
    const index = makeIndex({
      tier_order: ["unit", "system"],
      tier_labels: { unit: "Unit", system: "System" },
      tier_colors: { unit: "#111", system: "#222" },
    });
    const node = {
      stats: emptyStats({
        lines: {
          tier_sets: { "0": 1, "1": 1 },
          total: 3,
          hit: 2,
          per_tier: { unit: 1, system: 1 },
          asserted_per_tier: {},
          asserted_only: 0,
        },
      }),
    } as unknown as DirNode;

    const rows = ticketTreeRow(index, node, "PROJ-1", EVERY_TIER);

    expect(rows.map((r) => r.key)).toEqual(["unit", "system", "ticket"]);
    expect(rows[0].line).toEqual([1, 3]);
    expect(rows[1].line).toEqual([1, 3]);
    expect(rows[2].line).toEqual([2, 3]);
  });

  it("still declines to a single row when a context is ALSO focused", () => {
    // Unchanged behaviour: a ticket+context cross-tab does not exist at tree
    // granularity, so the honest answer stays "no data" (the 333.3% case).
    const index = makeIndex({ tier_order: ["unit"] });
    const node = {
      stats: emptyStats({
        lines: {
          tier_sets: { "0": 2 },
          total: 3,
          hit: 2,
          per_tier: { unit: 2 },
          asserted_per_tier: {},
          asserted_only: 0,
        },
      }),
    } as unknown as DirNode;
    const ctx = { label: "manual" } as Context;

    const rows = ticketTreeRow(index, node, "PROJ-1", EVERY_TIER, ctx);

    expect(rows).toHaveLength(1);
    expect(rows[0].line).toBeNull();
  });
});

// A ticket-scoped node's asserted figures must be the ticket's own, never the
// file's whole-file ones. The file's ORIGINAL (unscoped) stats claim 3 asserted
// "bench" lines / asserted_only 2 — implausibly large numbers a reader of the
// carried-over fields would leak — while the ticket itself owns only 1 asserted
// "bench" line, none of them asserted-only. Every figure is read off the scoped
// `tier_sets` (`scopedFigures`), under hide-asserted for the asserted ones.
describe("ticket-scoped asserted counts", () => {
  const FILE_TREE = {
    name: "",
    dirs: [],
    files: [
      {
        name: "a.c",
        path: "a.c",
        chunk: "a",
        stats: emptyStats({
          lines: {
            tier_sets: {},
            total: 999,
            hit: 999,
            per_tier: {},
            asserted_per_tier: { bench: 3 },
            asserted_only: 2,
          },
        }),
      },
    ],
    stats: emptyStats(),
  } as unknown as DirNode;

  const ORDER = ["bench", "unit"];

  it("hides the ticket's own asserted subset, not the file's whole-file counts", () => {
    // line A: bench asserted plus a real unit hit; line B: unit only.
    const scoped = scopedOrThrow(FILE_TREE, { "a.c": 2 }, { "a.c": { "0*+1": 1 } });
    expect(scopedFigures(scoped.files[0].stats, ORDER)).toEqual({
      line: [1, 2],
      tiers: { bench: [1, 2], unit: [1, 2] },
    });
    // Hide-asserted drops bench's one asserted line; line A still counts (unit is real).
    expect(scopedFigures(scoped.files[0].stats, ORDER, HIDE_ASSERTED)).toEqual({
      line: [1, 2],
      tiers: { bench: [0, 2], unit: [1, 2] },
    });
  });

  it("drops a line whose every hitting tier is asserted under hide-asserted", () => {
    const scoped = scopedOrThrow(FILE_TREE, { "a.c": 3 }, { "a.c": { "0*": 1, "1": 1 } });
    expect(scopedFigures(scoped.files[0].stats, ORDER).line).toEqual([2, 3]);
    expect(scopedFigures(scoped.files[0].stats, ORDER, HIDE_ASSERTED)).toEqual({
      line: [1, 3],
      tiers: { bench: [0, 3], unit: [1, 3] },
    });
  });

  it("sums the scoped signatures across a directory's children, asserted ones included", () => {
    const dir = {
      name: "",
      dirs: [{ name: "src", dirs: [], files: FILE_TREE.files, stats: emptyStats() }],
      files: [],
      stats: emptyStats(),
    } as unknown as DirNode;
    const scoped = scopedOrThrow(dir, { "a.c": 2 }, { "a.c": { "0*+1": 1 } });
    expect(scoped.stats.lines.tier_sets).toEqual({ "0*+1": 1 });
    expect(scopedFigures(scoped.stats, ORDER, HIDE_ASSERTED)).toEqual({
      line: [1, 2],
      tiers: { bench: [0, 2], unit: [1, 2] },
    });
  });
});
