// FilePage's contract (Task 5 brief). `loadFileChunk` is spied per test via
// `import * as dataModule` (not `vi.mock` at module scope) so the LAST test
// in this file can exercise the real script-injection/callback wiring
// (same technique data.test.ts uses) without fighting a module-level mock.
// Shiki highlighting is NEVER mocked here — createJavaScriptRegexEngine is
// pure JS, so real highlighting runs under vitest; every rendering
// assertion below `await`s past the chunk-load + highlight promises via
// `findBy*` queries.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { deferred } from "../../__tests__/_deferred";
import { type FocusScope, resolveScope } from "../contexts";
import * as dataModule from "../data";
import { _resetForTests, StampMismatchError } from "../data";
import { MATCH_HIGHLIGHT_NAME } from "../matchHighlight";
import { useSourceColumns } from "../sourceColumns";
import { EXCLUDED_BRANCH_TITLE, EXCLUDED_TIER_TITLE, emptyStats } from "../stats";
import { makeIndex, makeRun, Providers } from "../testUtils";
import { EVERY_TIER, type TierSelection } from "../tiers";
import type { BranchJson, FileChunk, FileNode, IndexPayload, RunJson } from "../types";
import {
  FilePage,
  parseLinesRange,
  rowClassFor,
  rowClassForFocus,
  tierEntries,
  tierEntriesFocused,
  totalEntry,
} from "./FilePage";

function renderPage(props: { index: IndexPayload; segments: string[]; node: FileNode }) {
  return render(<FilePage {...props} />, { wrapper: Providers });
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  _resetForTests();
  delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
  window.location.hash = "";
  localStorage.clear();
});

const HIDE_ASSERTED: TierSelection = { indices: null, hideAsserted: true };

describe("rowClassFor", () => {
  const tierOrder = ["system", "unit"];

  it("tints by the highest-precedence SELECTED tier; a line only an unselected tier hit is uncovered", () => {
    const unit: TierSelection = { indices: new Set([1]), hideAsserted: false };
    const both = { hits: { system: 1, unit: 1 }, branches: [], state: null };
    expect(rowClassFor(both, false, tierOrder, unit)).toBe("t-unit");
    expect(
      rowClassFor({ hits: { system: 1 }, branches: [], state: null }, false, tierOrder, unit),
    ).toBe("s-unc");
  });

  it("excluded beats a tier hit", () => {
    expect(rowClassFor({ hits: { system: 4 }, branches: [], state: null }, true, tierOrder)).toBe(
      "s-excl",
    );
  });

  it("tier 0 (system) beats tier 1 (unit) when both have hits", () => {
    expect(
      rowClassFor({ hits: { system: 1, unit: 1 }, branches: [], state: null }, false, tierOrder),
    ).toBe("t-system");
  });

  it("falls through to tier 1 when only it has a hit", () => {
    expect(
      rowClassFor({ hits: { system: 0, unit: 1 }, branches: [], state: null }, false, tierOrder),
    ).toBe("t-unit");
  });

  it("a tier hit beats both aging and stale state flags", () => {
    expect(
      rowClassFor({ hits: { system: 1 }, branches: [], state: "aging" }, false, tierOrder),
    ).toBe("t-system");
    expect(
      rowClassFor({ hits: { system: 1 }, branches: [], state: "stale" }, false, tierOrder),
    ).toBe("t-system");
  });

  it("aging beats stale when neither has a hit", () => {
    expect(rowClassFor({ hits: {}, branches: [], state: "aging" }, false, tierOrder)).toBe(
      "s-aging",
    );
  });

  it("stale beats plain uncovered", () => {
    expect(rowClassFor({ hits: {}, branches: [], state: "stale" }, false, tierOrder)).toBe(
      "s-stale",
    );
  });

  it("a record with no hits and no state is plain uncovered (s-unc)", () => {
    expect(rowClassFor({ hits: {}, branches: [], state: null }, false, tierOrder)).toBe("s-unc");
  });

  it("no LineRecord at all is uncoverable — empty string, never a state class", () => {
    expect(rowClassFor(undefined, false, tierOrder)).toBe("");
  });

  it("excluded still wins even with no LineRecord", () => {
    expect(rowClassFor(undefined, true, tierOrder)).toBe("s-excl");
  });
});

describe("rowClassForFocus", () => {
  // A context scope whose one member run is id 1.
  const member = makeRun({ id: 1, label: "nightly-full", tier: "system" });
  const scope: FocusScope = {
    label: "nightly-full",
    tier: "system",
    runs: [member],
    memberRuns: [member],
    ctxLabel: "nightly-full",
    product: null,
    readsProductFold: false,
    emptiedBySelection: false,
  };

  it("excluded beats a member-run hit", () => {
    expect(
      rowClassForFocus({ hits: {}, branches: [], state: null, run: { "1": 4 } }, true, scope),
    ).toBe("s-excl");
  });

  it("a member run's hit tints by the focused context's tier", () => {
    expect(
      rowClassForFocus({ hits: {}, branches: [], state: null, run: { "1": 3 } }, false, scope),
    ).toBe("t-system");
  });

  it("a non-member run's hit is plain uncovered (s-unc), not tinted", () => {
    expect(
      rowClassForFocus({ hits: {}, branches: [], state: null, run: { "2": 9 } }, false, scope),
    ).toBe("s-unc");
  });

  it("no run data at all is plain uncovered (s-unc) regardless of aging/stale state", () => {
    expect(rowClassForFocus({ hits: {}, branches: [], state: "stale" }, false, scope)).toBe(
      "s-unc",
    );
  });

  it("no LineRecord at all is uncoverable — empty string, never a state class", () => {
    expect(rowClassForFocus(undefined, false, scope)).toBe("");
  });

  it("excluded still wins even with no LineRecord", () => {
    expect(rowClassForFocus(undefined, true, scope)).toBe("s-excl");
  });
});

describe("totalEntry", () => {
  it("every value null is a null total", () => {
    expect(
      totalEntry([
        { value: null, asserted: false, excluded: false },
        { value: null, asserted: false, excluded: false },
      ]),
    ).toEqual({ value: null, asserted: false, excluded: false });
  });

  it("counts null entries as 0 once any entry has a value", () => {
    expect(
      totalEntry([
        { value: null, asserted: false, excluded: false },
        { value: 3, asserted: false, excluded: false },
        { value: null, asserted: false, excluded: false },
      ]),
    ).toEqual({ value: 3, asserted: false, excluded: false });
  });

  it("all-zero entries total a real 0, not null", () => {
    expect(
      totalEntry([
        { value: 0, asserted: false, excluded: false },
        { value: 0, asserted: false, excluded: false },
      ]),
    ).toEqual({ value: 0, asserted: false, excluded: false });
  });

  it("is asserted when every entry with hits is asserted", () => {
    expect(
      totalEntry([
        { value: 5, asserted: true, excluded: false },
        { value: 0, asserted: false, excluded: false },
      ]),
    ).toEqual({ value: 5, asserted: true, excluded: false });
  });

  it("leaves out the entries the tier pin excludes", () => {
    expect(
      totalEntry([
        { value: 5, asserted: false, excluded: true },
        { value: 2, asserted: false, excluded: false },
      ]),
    ).toEqual({ value: 2, asserted: false, excluded: false });
  });

  it("a total that includes real hits is plain", () => {
    expect(
      totalEntry([
        { value: 5, asserted: true, excluded: false },
        { value: 2, asserted: false, excluded: false },
      ]),
    ).toEqual({ value: 7, asserted: false, excluded: false });
  });
});

describe("tierEntries", () => {
  const index = makeIndex({ tier_order: ["system", "unit"] });
  const line = {
    hits: { system: 4, unit: 2 },
    branches: [],
    state: null,
    asserted: { system: [0] },
  };

  it("hideAsserted zeroes an asserted tier and keeps its flag", () => {
    expect(tierEntries(line, index, HIDE_ASSERTED)).toEqual([
      { value: 0, asserted: true, excluded: false },
      { value: 2, asserted: false, excluded: false },
    ]);
  });

  it("without hideAsserted, the line's real counts and the asserted flag", () => {
    expect(tierEntries(line, index, EVERY_TIER)).toEqual([
      { value: 4, asserted: true, excluded: false },
      { value: 2, asserted: false, excluded: false },
    ]);
  });

  it("no line record is null in every tier", () => {
    expect(tierEntries(undefined, index, EVERY_TIER)).toEqual([
      { value: null, asserted: false, excluded: false },
      { value: null, asserted: false, excluded: false },
    ]);
  });
});

describe("tierEntriesFocused", () => {
  const index = makeIndex({ tier_order: ["system", "unit", "bench"] });
  const line = {
    hits: { system: 7, unit: 9, bench: 0 },
    branches: [],
    state: null,
    run: { "11": 4, "12": 3, "21": 9 },
  };
  const members: RunJson[] = [
    makeRun({ id: 11, tier: "system", label: "h1/app" }),
    makeRun({ id: 12, tier: "unit", label: "h1/app" }),
  ];

  it("sums member runs per tier, excludes non-members, never asserted", () => {
    const scope: FocusScope = {
      label: "h1/app",
      tier: "",
      runs: members,
      memberRuns: members,
      ctxLabel: "h1/app",
      product: null,
      readsProductFold: false,
      emptiedBySelection: false,
    };
    // system: run 11 (4); unit: run 12 (3) — run 21's 9 is not a member;
    // bench: no member capture, so null.
    expect(tierEntriesFocused(line, index, scope, EVERY_TIER)).toEqual([
      { value: 4, asserted: false, excluded: false },
      { value: 3, asserted: false, excluded: false },
      { value: null, asserted: false, excluded: false },
    ]);
  });

  it("a tier the pin leaves out keeps its member-run hits, excluded", () => {
    const scope: FocusScope = {
      label: "h1/app",
      tier: "",
      runs: members,
      memberRuns: members,
      ctxLabel: "h1/app",
      product: null,
      readsProductFold: false,
      emptiedBySelection: false,
    };
    const unit: TierSelection = { indices: new Set([1]), hideAsserted: false };
    expect(tierEntriesFocused(line, index, scope, unit)).toEqual([
      { value: 4, asserted: false, excluded: true },
      { value: 3, asserted: false, excluded: false },
      { value: null, asserted: false, excluded: true },
    ]);
  });

  // A bare product, resolved the way the page resolves it. `app` has an e2e
  // run (#1), a unit run (#2) and a second unit run (#4); run #3 is
  // productless and run #5 is another product's.
  const productRuns: RunJson[] = [
    makeRun({ id: 1, tier: "e2e", label: "h1/app", product: "app" }),
    makeRun({ id: 2, tier: "unit", label: "h2/app", product: "app" }),
    makeRun({ id: 3, tier: "e2e", label: "h3/x", product: "" }),
    makeRun({ id: 4, tier: "unit", label: "h4/app", product: "app" }),
    makeRun({ id: 5, tier: "manual", label: "h5/other", product: "other" }),
  ];
  const productIndex = makeIndex({
    tier_order: ["e2e", "unit", "manual"],
    products: ["app", "other"],
    runs: productRuns,
  });
  const bare = (selection: TierSelection = EVERY_TIER, contextsRecorded = true): FocusScope =>
    resolveScope(productIndex, null, "app", selection, { contextsRecorded }) as FocusScope;
  const values = (entries: { value: number | null }[]) => entries.map((e) => e.value);

  it("a bare product shows its hits in the tiers it has runs in, null elsewhere", () => {
    const hit = {
      hits: {},
      branches: [],
      state: null,
      run: { "1": 3, "2": 0, "3": 8, "5": 6 },
    };
    // e2e: run 1 (3); unit: runs 2 and 4 (0); manual: no `app` run, so null
    // however hard the other product hit it; productless run 3 never counts.
    expect(values(tierEntriesFocused(hit, productIndex, bare(), EVERY_TIER))).toEqual([3, 0, null]);
  });

  it("two same-tier runs of a product sum, and equal the product fold with contexts off", () => {
    const onLine = { hits: {}, branches: [], state: null, run: { "2": 2, "4": 5 } };
    const foldLine = { hits: {}, branches: [], state: null, product: { app: { unit: 7 } } };
    expect(values(tierEntriesFocused(onLine, productIndex, bare(), EVERY_TIER))).toEqual([
      0,
      7,
      null,
    ]);
    expect(
      values(tierEntriesFocused(foldLine, productIndex, bare(EVERY_TIER, false), EVERY_TIER)),
    ).toEqual([0, 7, null]);
  });

  it("contexts off reads the product fold; a productless run's fold hit is not the product's", () => {
    const scope = bare(EVERY_TIER, false);
    expect(scope.readsProductFold).toBe(true);
    const foldedLine = {
      hits: { e2e: 9 },
      branches: [],
      state: null,
      product: { app: { e2e: 3 }, other: { manual: 6 } },
      run: { "3": 8 },
    };
    expect(values(tierEntriesFocused(foldedLine, productIndex, scope, EVERY_TIER))).toEqual([
      3,
      0,
      null,
    ]);
  });

  it("a bare product with no line record is null in every tier", () => {
    expect(values(tierEntriesFocused(undefined, productIndex, bare(), EVERY_TIER))).toEqual([
      null,
      null,
      null,
    ]);
  });

  it("a tier pin keeps the product's hits in a tier it leaves out, excluded", () => {
    const unit: TierSelection = { indices: new Set([1]), hideAsserted: false };
    const hit = { hits: {}, branches: [], state: null, run: { "1": 3, "2": 1 } };
    expect(tierEntriesFocused(hit, productIndex, bare(unit), unit)).toEqual([
      { value: 3, asserted: false, excluded: true },
      { value: 1, asserted: false, excluded: false },
      { value: null, asserted: false, excluded: true },
    ]);
  });

  it("a pin that empties the product keeps its real hits, excluded; the row tints uncovered", () => {
    const manual: TierSelection = { indices: new Set([2]), hideAsserted: false };
    const scope = bare(manual);
    expect(scope.emptiedBySelection).toBe(true);
    expect(scope.runs).toEqual([]);
    const hit = { hits: {}, branches: [], state: null, run: { "1": 3, "2": 1 } };
    expect(tierEntriesFocused(hit, productIndex, scope, manual)).toEqual([
      { value: 3, asserted: false, excluded: true },
      { value: 1, asserted: false, excluded: true },
      { value: null, asserted: false, excluded: false },
    ]);
    expect(rowClassForFocus(hit, false, scope)).toBe("s-unc");
  });

  it("a context with runs in two tiers reads as before, alone and composed with a product", () => {
    const twoTier = makeIndex({
      tier_order: ["e2e", "unit", "manual"],
      products: ["app"],
      runs: [
        makeRun({ id: 1, tier: "e2e", label: "h1/app", product: "app" }),
        makeRun({ id: 2, tier: "unit", label: "h1/app", product: "app" }),
        makeRun({ id: 3, tier: "unit", label: "h1/app", product: "" }),
      ],
    });
    const hit = { hits: {}, branches: [], state: null, run: { "1": 4, "2": 3, "3": 1 } };
    const alone = resolveScope(twoTier, "h1/app", null, EVERY_TIER, {
      contextsRecorded: true,
    }) as FocusScope;
    const composed = resolveScope(twoTier, "h1/app", "app", EVERY_TIER, {
      contextsRecorded: true,
    }) as FocusScope;
    expect(alone.tier).toBe("");
    expect(composed.tier).toBe("");
    expect(values(tierEntriesFocused(hit, twoTier, alone, EVERY_TIER))).toEqual([4, 4, null]);
    expect(values(tierEntriesFocused(hit, twoTier, composed, EVERY_TIER))).toEqual([4, 3, null]);
  });
});

// `parseLinesRange` (Task 11) reads `window.location.hash` directly via
// `parseHashQuery()` — the top-level `afterEach` above already resets the
// hash after every test in this file, so these need no describe-local
// cleanup of their own.
describe("parseLinesRange", () => {
  it("returns null when there is no ?lines= param at all", () => {
    window.location.hash = "#/coverage/a.c";
    expect(parseLinesRange(100)).toBeNull();
  });

  it("returns null when there is no hash at all", () => {
    expect(parseLinesRange(100)).toBeNull();
  });

  it("parses a bare single line as a 1-line range", () => {
    window.location.hash = "#/coverage/a.c?lines=4";
    expect(parseLinesRange(100)).toEqual({ start: 4, end: 4 });
  });

  it("parses an inclusive A-B range", () => {
    window.location.hash = "#/coverage/a.c?lines=2-3";
    expect(parseLinesRange(100)).toEqual({ start: 2, end: 3 });
  });

  it("ignores non-numeric input instead of throwing", () => {
    window.location.hash = "#/coverage/a.c?lines=banana";
    expect(parseLinesRange(100)).toBeNull();
  });

  it("ignores a reversed range instead of throwing", () => {
    window.location.hash = "#/coverage/a.c?lines=5-2";
    expect(parseLinesRange(100)).toBeNull();
  });

  it("ignores a range starting below line 1", () => {
    window.location.hash = "#/coverage/a.c?lines=0-2";
    expect(parseLinesRange(100)).toBeNull();
  });

  it("ignores a range whose end exceeds the file's total line count", () => {
    window.location.hash = "#/coverage/a.c?lines=1-101";
    expect(parseLinesRange(100)).toBeNull();
  });
});

const RUNS: RunJson[] = [
  {
    id: 1,
    tier: "system",
    label: "nightly-full",
    source: "run",
    run_dir: "",
    board: "",
    host: "router-a",
    product: "",
    labs: [],
    captured_at: "2026-07-20",
    captured_at_display: "2026-07-20 00:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "abc",
    dirty_remap: false,
    aging: false,
  },
  {
    id: 2,
    tier: "system",
    label: "legacy checksum",
    source: "run",
    run_dir: "",
    board: "bench-3",
    host: "",
    product: "",
    labs: [],
    captured_at: "2026-06-01",
    captured_at_display: "2026-06-01 00:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "def",
    dirty_remap: false,
    aging: false,
  },
  {
    id: 3,
    tier: "unit",
    label: "field bring-up",
    source: "run",
    run_dir: "",
    board: "",
    host: "bench-2",
    product: "",
    labs: [],
    captured_at: "2026-07-22",
    captured_at_display: "2026-07-22 00:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "ghi",
    dirty_remap: false,
    aging: true,
  },
];

const SOURCE = [
  "int main(void) {",
  "    return 0;",
  "    /* excluded */",
  "}",
  "static void legacy(void)",
  "    do_thing();",
  "}",
].join("\n");

function makeChunk(overrides: Partial<FileChunk> = {}): FileChunk {
  return {
    stamp: "stamp-1",
    chunk: "src_net_tcp.c",
    path: "src/net/tcp.c",
    source: SOURCE,
    lines: {
      "1": { hits: { system: 5, unit: 0 }, branches: [], state: null, run: { "1": 5 } },
      "2": {
        hits: { system: 0, unit: 0 },
        branches: [
          {
            block: 0,
            branch: 0,
            hits: { system: 0, unit: 0 },
            reachable: { system: true, unit: true },
          },
          {
            block: 0,
            branch: 1,
            hits: { system: 0, unit: 0 },
            reachable: { system: false, unit: false },
          },
        ],
        state: null,
      },
      "5": {
        hits: { system: 0, unit: 0 },
        branches: [],
        state: "stale",
        run: { "2": 41 },
        stale_run: [2],
      },
      "6": { hits: { system: 0, unit: 0 }, branches: [], state: null, run: { "3": 9 } },
      // Past-EOF: no source line 999 exists (only 7 lines) — must count in
      // stats without ever becoming a rendered row.
      "999": { hits: { system: 2, unit: 0 }, branches: [], state: null },
    },
    excluded: [3],
    ...overrides,
  };
}

/** `makeChunk()` plus per-line `.ticket` ids overlaid onto whichever lines
 * `tickets` names (task-11 brief's snippet, adapted: keys stay strings —
 * `chunk.lines` is a `Record<string, LineJson>`, and `Object.entries`
 * already stringifies numeric object keys, so no `Number()` round-trip is
 * needed to index back in). Every OTHER field on the touched line (hits,
 * branches, run, state) is preserved from `makeChunk()` untouched. */
function chunkWithTickets(tickets: Record<number, string[]>): FileChunk {
  const chunk = makeChunk();
  for (const [lineno, ids] of Object.entries(tickets)) {
    const line = chunk.lines[lineno];
    if (line) line.ticket = ids;
  }
  return chunk;
}

/** `makeChunk()` plus an asserted-only line 7 (Task 10: SOURCE's trailing
 * `}` — no other test line uses it) — `hits.system: 1` with
 * `asserted.system: [0]` so the tier's sole hit is override-sourced, no
 * `run`/`stale_run` at all (the "asserted-only, still expandable" case). */
function chunkWithAsserted(): FileChunk {
  const chunk = makeChunk();
  chunk.lines["7"] = {
    hits: { system: 1, unit: 0 },
    branches: [],
    state: null,
    asserted: { system: [0] },
  };
  return chunk;
}

function makeFileIndex(overrides: Partial<IndexPayload> = {}): IndexPayload {
  return makeIndex({
    report_title: "acme-fw",
    generated_at: "2026-07-25 14:02 UTC",
    otto_version: "0.7.5",
    tier_order: ["system", "unit"],
    tier_labels: { system: "System (e2e)", unit: "Unit" },
    tier_colors: { system: "#2f9e6e", unit: "#eab308" },
    state_colors: { uncovered: "#f4a9a8", excluded: "grey", stale: "violet", aging: "tan" },
    thresholds: { high: 80, medium: 70 },
    runs: RUNS,
    ...overrides,
  });
}

const NODE: FileNode = {
  name: "tcp.c",
  path: "src/net/tcp.c",
  chunk: "src_net_tcp.c",
  stats: emptyStats(),
};

/** A second, distinct node — `node.chunk` differs from `NODE`'s, so
 * rerendering `FilePage` with this one re-fires the load effect
 * (`useEffect(..., [node.chunk])`), the same way navigating from one file
 * to another does. */
const NODE2: FileNode = {
  name: "udp.c",
  path: "src/net/udp.c",
  chunk: "src_net_udp.c",
  stats: emptyStats(),
};

/** A `loadFileChunk` result the test controls the timing of, instead of
 * `mockChunkLoad`'s immediately-settled resolve/reject — lets a test hold
 * the page in `status: "loading"` for as long as it needs before deciding
 * the chunk arrives. */
const deferredChunk = () => deferred<FileChunk>();

/** Spies on the real `loadFileChunk` export (not a module-level `vi.mock`,
 * so the last test in this file can leave it un-spied and exercise the
 * genuine script-injection path). */
function mockChunkLoad(result: { resolve: FileChunk } | { reject: Error }) {
  const spy = vi.spyOn(dataModule, "loadFileChunk");
  if ("resolve" in result) spy.mockResolvedValue(result.resolve);
  else spy.mockRejectedValue(result.reject);
  return spy;
}

describe("FilePage", () => {
  it("shows a minimal loading state before the chunk resolves", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    expect(screen.getByTestId("file-loading").textContent).toContain("tcp.c");
    // The chunk promise resolves after this body returns. Awaiting the loaded
    // render keeps that state update inside this test's act() scope; without
    // it React applies the update outside act and the console guard fails the
    // test with a bare "not wrapped in act(...)" that says nothing about the
    // loading state this test is actually about.
    //
    // NB: `expect.requireAssertions` counts `expect()` calls ONLY — a bare
    // `findBy*` throws when the element never appears but does NOT count as an
    // assertion. This test is fine because the `expect` above it counts; do not
    // copy the trailing-findBy pattern into a test that has no other assertion,
    // or the failure will talk about assertion counts rather than what broke.
    await screen.findByTestId("code-row-1");
  });

  // Pins the property the WebKit e2e test depends on: opening the palette
  // while the file is still loading, then waiting out the chunk load, must
  // not lose that open palette — the AppShell instance (and its state)
  // has to be the SAME one before and after the loading->ready transition,
  // not a fresh remount that happens to render identically.
  it("an open palette survives the loading->ready transition", async () => {
    vi.spyOn(dataModule, "loadSearchChunk").mockResolvedValue({ stamp: "stamp-1", files: [] });
    vi.spyOn(dataModule, "loadSymbolsChunk").mockResolvedValue({ stamp: "stamp-1", functions: [] });
    window.__OTTO_COV__ = makeFileIndex();
    const chunk = deferredChunk();
    vi.spyOn(dataModule, "loadFileChunk").mockReturnValue(chunk.promise);
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });

    expect(screen.getByTestId("file-loading")).toBeTruthy();
    expect(screen.getByTestId("app-bar")).toBeTruthy();

    fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    expect(await screen.findByTestId("search-palette")).toBeTruthy();

    chunk.resolve(makeChunk());
    await screen.findByTestId("code-row-1");
    expect(screen.getByTestId("search-palette")).toBeTruthy();
  });

  // Same property, exercised the way the app actually triggers it: an
  // already-loaded file navigates to a different one (`node` changes,
  // which re-fires the load effect and drops the page back into
  // `loading`), and the palette — opened before that navigation — has to
  // stay open through the second loading window too.
  it("an open palette survives a file->file navigation (loaded -> loading -> loaded)", async () => {
    vi.spyOn(dataModule, "loadSearchChunk").mockResolvedValue({ stamp: "stamp-1", files: [] });
    vi.spyOn(dataModule, "loadSymbolsChunk").mockResolvedValue({ stamp: "stamp-1", functions: [] });
    window.__OTTO_COV__ = makeFileIndex();
    const spy = vi.spyOn(dataModule, "loadFileChunk").mockResolvedValueOnce(makeChunk());
    const index = makeFileIndex();
    const { rerender } = renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    await screen.findByTestId("code-row-1");

    fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    expect(await screen.findByTestId("search-palette")).toBeTruthy();

    const nextChunk = deferredChunk();
    spy.mockReturnValueOnce(nextChunk.promise);
    rerender(<FilePage index={index} segments={["src", "net", "udp.c"]} node={NODE2} />);

    expect(await screen.findByTestId("file-loading")).toBeTruthy();
    expect(screen.getByTestId("search-palette")).toBeTruthy();

    nextChunk.resolve(makeChunk({ chunk: "src_net_udp.c", path: "src/net/udp.c" }));
    await screen.findByTestId("code-row-1");
    expect(screen.getByTestId("search-palette")).toBeTruthy();
  });

  it("routes a StampMismatchError to the guard screen with the stamp-mismatch reason", async () => {
    mockChunkLoad({ reject: new StampMismatchError("src_net_tcp.c") });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const guard = await screen.findByTestId("guard-screen");
    expect(guard.textContent).toContain("report changed on disk");
  });

  it("routes any other load error to the guard screen with the missing-data reason", async () => {
    mockChunkLoad({ reject: new Error("network broke") });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const guard = await screen.findByTestId("guard-screen");
    expect(guard.textContent).toContain("missing data");
  });

  it("renders one row per SOURCE line (not per chunk.lines key) — past-EOF '999' never becomes a row", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    await screen.findByTestId("code-row-1");

    for (let n = 1; n <= 7; n++) {
      expect(screen.getByTestId(`code-row-${n}`)).toBeTruthy();
    }
    expect(screen.queryByTestId("code-row-999")).toBeNull();
    expect(screen.queryByTestId("code-row-8")).toBeNull();
  });

  it("shows the C lang badge for a .c file", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const badge = await screen.findByTestId("lang-badge");
    expect(badge.textContent).toBe("C");
  });

  it("shows a muted '·' for a zero-hit cell, and the raw count for a hit cell", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row1 = await screen.findByTestId("code-row-1");
    // Positional, exact cells — whole-row toContain("5") was satisfiable by
    // the line number or source text too (gate no-bare-digit-textcontent).
    // Row DOM: [0] ticket gutter, [1] num, [2] tier:system, [3] tier:unit,
    // [4] branches, [5] source, [6] expander.
    expect(row1.children[2]?.textContent).toBe("5"); // system hit count
    expect(row1.children[3]?.textContent).toBe("·"); // unit column, zero

    const row2 = screen.getByTestId("code-row-2");
    // both tier columns zero on row 2
    expect((row2.textContent?.match(/·/gu) ?? []).length).toBeGreaterThanOrEqual(2);
  });

  it("gives an excluded line 's-excl' even though it has no chunk.lines record", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row3 = await screen.findByTestId("code-row-3");
    expect(row3.className).toContain("s-excl");
  });

  it("gives a blank/uncoverable line the empty rowClass (no tint class)", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row4 = await screen.findByTestId("code-row-4");
    expect(row4.className).not.toMatch(/\bt-|\bs-/u);
  });

  it("renders branch pills: not-taken and unreachable (struck) on row 2", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row2 = await screen.findByTestId("code-row-2");
    const pills = within(row2).getAllByTestId("branch-pill");
    expect(pills).toHaveLength(2);
    expect(pills[0].textContent).toBe("B0");
    expect(pills[0].className).toContain("text-error-primary"); // not-taken
    expect(pills[1].textContent).toBe("B1");
    expect(pills[1].className).toContain("line-through"); // unreachable
  });

  it("expander opens the revoked run as a struck 'revoked' chip", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const expander = await screen.findByTestId("code-expander-5");
    fireEvent.click(expander);
    const panel = screen.getByTestId("ctx-panel-5");
    const chip = within(panel).getByTestId("run-chip");
    expect(chip.textContent).toContain("legacy checksum");
    expect(chip.textContent).toContain("revoked");
    const host = within(chip).getByTestId("host-pill");
    expect(host.textContent).toBe("bench-3"); // falls back to board (no host)
  });

  it("expander opens an aging run with the '· aging' suffix on its count", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const expander = await screen.findByTestId("code-expander-6");
    fireEvent.click(expander);
    const panel = screen.getByTestId("ctx-panel-6");
    const chip = within(panel).getByTestId("run-chip");
    expect(chip.textContent).toContain("× 9");
    expect(chip.textContent).toContain("aging");
  });

  it("'Expand contexts' opens every expandable line's panel at once", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    await screen.findByTestId("code-row-1");
    expect(screen.queryByTestId("ctx-panel-5")).toBeNull();
    expect(screen.queryByTestId("ctx-panel-6")).toBeNull();

    fireEvent.click(screen.getByTestId("expand-contexts"));
    expect(screen.getByTestId("ctx-panel-5")).toBeTruthy();
    expect(screen.getByTestId("ctx-panel-6")).toBeTruthy();

    fireEvent.click(screen.getByTestId("expand-contexts"));
    expect(screen.queryByTestId("ctx-panel-5")).toBeNull();
    expect(screen.queryByTestId("ctx-panel-6")).toBeNull();
  });

  it("asserted line renders the hollow marker, proven line the solid count", async () => {
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row7 = await screen.findByTestId("code-row-7");
    const asserted = within(row7).getByTestId("hit-asserted");
    expect(asserted.textContent).toBe("1");

    const row1 = await screen.findByTestId("code-row-1");
    expect(within(row1).queryByTestId("hit-asserted")).toBeNull();
    expect(row1.children[2]?.textContent).toBe("5"); // plain system count, no pill
  });

  it("expanding an asserted line shows the override reason", async () => {
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({
      index: makeFileIndex({
        overrides: [
          { id: 0, tier: "system", key: "ticket:#1", reason: "legacy bench pass", as_of: null },
        ],
      }),
      segments: ["src", "net", "tcp.c"],
      node: NODE,
    });
    const expander = await screen.findByTestId("code-expander-7");
    fireEvent.click(expander);
    const panel = screen.getByTestId("ctx-panel-7");
    const chip = within(panel).getByTestId("asserted-chip");
    expect(chip.textContent).toContain("ticket:#1");
    expect(chip.textContent).toContain("legacy bench pass");
  });

  // Task 11: "hide asserted coverage" — boots from `?asserted=1` (the same
  // FocusProvider boot precedence focus.test.tsx exercises directly), so
  // these tests set the hash before rendering rather than clicking the
  // AppShell ⋮ menu toggle themselves (that round-trip is AppShell.test.
  // tsx's job).
  it("hideAsserted renders an asserted-only cell as a plain zero, not the dashed pill", async () => {
    window.location.hash = "#/coverage/src/net/tcp.c?asserted=1";
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row7 = await screen.findByTestId("code-row-7");
    expect(within(row7).queryByTestId("hit-asserted")).toBeNull();
  });

  it("hideAsserted suppresses the tier row-tint on a line whose only hits are asserted", async () => {
    window.location.hash = "#/coverage/src/net/tcp.c?asserted=1";
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row7 = await screen.findByTestId("code-row-7");
    // Falls through rowClassFor's precedence to uncovered, not `t-system`.
    expect(row7.className).not.toContain("t-system");
  });

  it("hideAsserted subtracts the asserted-only line from the tier and all-tiers stats rows", async () => {
    // Shown (hideAsserted omitted): system hits lines 1, 999, AND 7 (its
    // override-sourced hit still counts) => 3/6; all-tiers the same 3
    // lines => 3/6.
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    expect((await screen.findByTestId("stats-row-system")).textContent).toContain("3/6");
    expect((await screen.findByTestId("stats-row-all")).textContent).toContain("3/6");
  });

  it("hideAsserted (query-boot) subtracts line 7's asserted-only hit from system and all-tiers", async () => {
    // Hidden: line 7's system hit is override-sourced only, so it drops out
    // of BOTH the system row and the all-tiers row, leaving lines 1 and 999
    // => 2/6 for each. The denominator (6 chunk.lines keys) never changes.
    window.location.hash = "#/coverage/src/net/tcp.c?asserted=1";
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    expect((await screen.findByTestId("stats-row-system")).textContent).toContain("2/6");
    expect((await screen.findByTestId("stats-row-all")).textContent).toContain("2/6");
  });

  it("hideAsserted appends ' · asserted hidden' to the StatsCard scope line, never silently", async () => {
    window.location.hash = "#/coverage/src/net/tcp.c?asserted=1";
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    await screen.findByTestId("stats-row-all");
    expect(screen.getByTestId("stats-card").textContent).toContain("asserted hidden");
  });

  it("hideAsserted=false (default) is byte-identical to before this feature", async () => {
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const row7 = await screen.findByTestId("code-row-7");
    expect(within(row7).getByTestId("hit-asserted")).toBeTruthy();
    expect(screen.getByTestId("stats-card").textContent).not.toContain("asserted hidden");
  });

  it("asserted-only line is expandable", async () => {
    mockChunkLoad({ resolve: chunkWithAsserted() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    await screen.findByTestId("code-row-7");
    expect(screen.getByTestId("code-expander-7")).toBeTruthy();
  });

  it("computes the stats card + meta line from the chunk, including past-EOF records", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const allRow = await screen.findByTestId("stats-row-all");
    // chunk.lines has 5 keys (1,2,5,6,999); hits>0 on 2 of them (1 and 999).
    expect(allRow.textContent).toContain("2/5");
    expect(allRow.textContent).toContain("40.0%");

    const meta = screen.getByTestId("page-meta");
    // Labelled fragments — the same line renders the timestamp and version,
    // which contain every bare digit (gate no-bare-digit-textcontent).
    expect(meta.textContent).toMatch(/^5 lines/u);
    expect(meta.textContent).toContain("· 2 covered");
    expect(meta.textContent).toContain("2026-07-25 14:02 UTC");
    expect(meta.textContent).toContain("0.7.5");
  });

  it("renders crumbs and the monospace file-name title", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    await screen.findByTestId("code-row-1");
    // Title is wrapped in a monospace <span> inside the <h1> (mockup's
    // font-mono h1 styling), so match on the heading role rather than
    // getByText's exact-node text matching.
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading.textContent).toBe("tcp.c");
    expect(heading.querySelector("span")?.className).toContain("font-mono");
    // The crumb is AWAITED, not read synchronously: react-aria builds a
    // Breadcrumbs collection in a hidden render pass and fills the <ol> on a
    // FOLLOW-UP commit. FilePage gates AppShell behind the async chunk load, so
    // both commits land outside act() — and `findByTestId("code-row-1")` above
    // is satisfied by the FIRST of them, which mounts an empty <ol>. The
    // observed DOM timeline is exactly three commits:
    //   row=0 ol=-   (loading state, no AppShell)
    //   row=1 ol=0   (rows up, breadcrumbs mounted but EMPTY)
    //   row=1 ol=4   (react-aria's follow-up commit fills the collection)
    // Microtask ordering usually lands the third before the assertion runs;
    // CI run 30700606751 (issue #191) lost that race and reported
    // `<ol data-testid="breadcrumbs" />` with no children. "Code rows are up"
    // is not a proxy for "the collection is built". DirectoryPage's identical
    // assertion needs no await only because that page renders synchronously,
    // inside render()'s own act(). Re-querying the <ol> each poll rather than
    // holding the node from before the await keeps this independent of whether
    // react-aria reconciles that element in place.
    await waitFor(() => {
      const crumbs = screen.getByTestId("breadcrumbs");
      expect(within(crumbs).getByText("acme-fw").getAttribute("href")).toBe("#/coverage");
    });
  });

  // Regression: `overflow-hidden` on the code-card container establishes a
  // scroll container, which would make CodeView's `sticky top-0`
  // column-header row stick to THIS card instead of the page (it'd scroll
  // off with everything else) — the exact CSS bug the file-page.html mockup
  // has. `overflow-clip` still clips content to the rounded corners without
  // creating a scroll container, so `position: sticky` keeps chaining up to
  // the page. jsdom doesn't lay out/scroll, so this can only pin the class
  // choice, not the actual sticky behavior — that's verified in a real
  // browser by the Task 9 browser lane.
  it("code-card uses overflow-clip, not overflow-hidden, so the sticky header isn't trapped in a scroll container", async () => {
    mockChunkLoad({ resolve: makeChunk() });
    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    const card = await screen.findByTestId("code-card");
    expect(card.className).toContain("overflow-clip");
    expect(card.className).not.toContain("overflow-hidden");
  });

  // Integration-style, no spy: exercises the REAL loadFileChunk (script
  // injection + window.__OTTO_COV_FILE__ callback), same technique
  // data.test.ts uses, proving FilePage's async wiring works against the
  // production data.ts path, not just a mock.
  it("loads via the real loadFileChunk script-injection/callback path", async () => {
    window.__OTTO_COV__ = makeFileIndex();
    const appendSpy = vi.spyOn(document.head, "appendChild");

    renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
    expect(screen.getByTestId("file-loading")).toBeTruthy();

    await waitFor(() => expect(appendSpy).toHaveBeenCalledTimes(1));
    window.__OTTO_COV_FILE__?.(makeChunk());

    const row1 = await screen.findByTestId("code-row-1");
    expect(row1.children[2]?.textContent).toBe("5"); // system hit count
  });

  describe("under focus", () => {
    // "nightly-full" = run id 1 (tier system) — the only member run on this
    // fixture's label. Line 1 is its hit (run: {"1": 5}); line 6 is hit by
    // run 3 ("field bring-up", NOT a member); line 5 carries run id 2 in
    // `stale_run` (a different context's revoked evidence, irrelevant here).
    function renderFocused(ctxLabel: string) {
      const index = makeFileIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage/src/net/tcp.c?ctx=${encodeURIComponent(ctxLabel)}`;
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    }

    it("tints a member-run-hit line by the context's tier", async () => {
      renderFocused("nightly-full");
      const row1 = await screen.findByTestId("code-row-1");
      expect(row1.className).toContain("t-system");
    });

    it("a hit line NOT covered by a member run renders neutral (s-unc), not tinted", async () => {
      renderFocused("nightly-full");
      const row6 = await screen.findByTestId("code-row-6"); // hit by run 3, not a member
      expect(row6.className).toContain("s-unc");
      expect(row6.className).not.toMatch(/\bt-/u);
    });

    it("excluded still wins over a member-run hit", async () => {
      renderFocused("nightly-full");
      const row3 = await screen.findByTestId("code-row-3");
      expect(row3.className).toContain("s-excl");
    });

    it("an uncoverable line stays blank under focus", async () => {
      renderFocused("nightly-full");
      const row4 = await screen.findByTestId("code-row-4");
      expect(row4.className).not.toMatch(/\bt-|\bs-/u);
    });

    it("hit-count cells: the focused context's tier column sums member-run hits", async () => {
      renderFocused("nightly-full");
      const row1 = await screen.findByTestId("code-row-1");
      expect(row1.children[2]?.textContent).toBe("5"); // focused tier (system) member-run sum
    });

    it("hit-count cells: a non-member-run hit line shows '·' in every tier column", async () => {
      renderFocused("nightly-full");
      const row6 = await screen.findByTestId("code-row-6");
      expect((row6.textContent?.match(/·/gu) ?? []).length).toBe(2); // system AND unit columns
    });

    it("branch pills follow the context: no member run took B0, so it reads not taken", async () => {
      renderFocused("nightly-full");
      const row2 = await screen.findByTestId("code-row-2");
      const pills = within(row2).getAllByTestId("branch-pill");
      expect(pills).toHaveLength(2);
      expect(pills[0]?.className).toContain("text-error-primary");
      expect(pills[0]?.getAttribute("title")).toBe(
        "block 0 · B0 — not taken by nightly-full — System (e2e)×0",
      );
      expect(pills[1]?.className).toContain("line-through");
      expect(pills[1]?.getAttribute("title")).toBe("block 0 · B1 — unreachable — System (e2e)×0");
    });

    it("the stats card shows the single focused Context row over the chunk's coverable lines", async () => {
      renderFocused("nightly-full");
      const row = await screen.findByTestId("stats-row-ctx");
      expect(row.textContent).toContain("nightly-full");
      expect(row.textContent).toContain("1/5"); // only line 1 is a member-run hit, of 5 chunk.lines keys
      expect(row.textContent).toContain("20.0%");
      expect(row.textContent).toContain("0/2"); // no member run took either of the 2 branches
      expect(row.textContent?.match(/no data/gu)?.length).toBe(1); // decision

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: nightly-full");
      expect(card.textContent).toContain("Context");
    });

    it("the meta line keeps reporting the file's OVERALL coverage, unaffected by focus", async () => {
      renderFocused("nightly-full");
      await screen.findByTestId("code-row-1");
      const meta = screen.getByTestId("page-meta");
      expect(meta.textContent).toContain("· 2 covered"); // unfocused "all tiers" count (2/5)
    });

    it("shows the app-bar focus chip while focused", async () => {
      renderFocused("nightly-full");
      await screen.findByTestId("code-row-1");
      expect(screen.getByTestId("focus-chip").textContent).toContain("nightly-full");
    });
  });

  // Store v9: one `<host>/<product>` label can hold captures from several
  // tiers. Focused, each tier column shows that tier's member-run hits.
  describe("under focus on a context spanning two tiers", () => {
    function renderCrossTier() {
      const index = makeFileIndex({
        runs: [
          { ...RUNS[0], id: 11, label: "h1/app", tier: "system" } as RunJson,
          { ...RUNS[0], id: 12, label: "h1/app", tier: "unit" } as RunJson,
          { ...RUNS[0], id: 13, label: "other", tier: "unit" } as RunJson,
        ],
      });
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/src/net/tcp.c?ctx=h1%2Fapp";
      mockChunkLoad({
        resolve: makeChunk({
          lines: {
            "1": {
              hits: { system: 4, unit: 3 },
              branches: [],
              state: null,
              run: { "11": 4, "12": 3 },
            },
            "2": { hits: { system: 0, unit: 9 }, branches: [], state: null, run: { "13": 9 } },
          },
        }),
      });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    }

    it("each tier column shows that tier's member-run hits", async () => {
      renderCrossTier();
      const row1 = await screen.findByTestId("code-row-1");
      expect(row1.children[2]?.textContent).toBe("4"); // system: run 11
      expect(row1.children[3]?.textContent).toBe("3"); // unit: run 12
    });

    it("a line only a non-member hit reads zero in the context's tier columns", async () => {
      renderCrossTier();
      const row2 = await screen.findByTestId("code-row-2");
      expect((row2.textContent?.match(/·/gu) ?? []).length).toBe(2);
      expect(row2.textContent).not.toContain("9");
    });
  });

  // Per-product spec §10: a pinned product is the same per-run numerator
  // narrowing as a focused context, over a different run set.
  describe("under a product pin", () => {
    // Run 3 ("field bring-up", tier unit) is the fixture's only `app` run —
    // it hit line 6 and nothing else, while run 1 (productless, hit line 1)
    // must NOT be credited: a run with no product never matches a pin.
    function renderProductPinned() {
      const index = makeFileIndex({
        products: ["app"],
        runs: RUNS.map((run) => (run.id === 3 ? { ...run, product: "app" } : run)),
      });
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/src/net/tcp.c?product=app";
      // As a report that recorded run contexts emits it: line 6 carries its
      // run-3 hit in its `run` map and no per-line product map.
      const chunk = makeChunk();
      expect(Object.values(chunk.lines).some((line) => line.product !== undefined)).toBe(false);
      mockChunkLoad({ resolve: chunk });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    }

    it("the stats card credits only lines an `app` run hit", async () => {
      renderProductPinned();
      const row = await screen.findByTestId("stats-row-ctx");
      expect(row.textContent).toContain("app");
      expect(row.textContent).toContain("1/5"); // line 6 (run 3) only, of 5 chunk.lines keys
      expect(row.textContent).toContain("20.0%");

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: app");
      expect(card.textContent).toContain("Product");
    });

    it("a line hit only by a productless run is NOT credited to the pin", async () => {
      renderProductPinned();
      const row1 = await screen.findByTestId("code-row-1"); // run 1, product ""
      expect(row1.className).toContain("s-unc");
      expect(screen.getByTestId("code-row-6").className).not.toContain("s-unc");
    });

    it("a bare product shows its hits per tier: · where it has no run, the count where it has", async () => {
      renderProductPinned();
      const row6 = await screen.findByTestId("code-row-6"); // run 3 (unit, app) hit it
      // Row DOM: [2] tier:system, [3] tier:unit. System is a tier `app` has
      // no run in, so a dot; unit carries run 3's count.
      expect(row6.children[2]?.textContent).toBe("·");
      expect(row6.children[3]?.textContent).toBe("9");
    });

    it("a product and a ticket pinned: a line the ticket doesn't own is dimmed, its cells keep the product's hits", async () => {
      const index = makeFileIndex({
        products: ["app"],
        runs: RUNS.map((run) => (run.id === 3 ? { ...run, product: "app" } : run)),
        tickets: [
          {
            id: "PROJ-1",
            url: null,
            owned: 0,
            covered: 0,
            uncovered: 0,
            per_tier: {},
            asserted: {},
            tier_sets: {},
            chunk: "PROJ-1",
          },
        ],
      });
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/src/net/tcp.c?ticket=PROJ-1&product=app";
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"] }) });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
      const row6 = await screen.findByTestId("code-row-6"); // not owned by PROJ-1
      expect(row6.style.opacity).toBe("0.4");
      expect(row6.children[2]?.textContent).toBe("·");
      expect(row6.children[3]?.textContent).toBe("9");
    });
  });

  // Run contexts switched off: the live per-run drilldown is hidden, the
  // revoked and asserted chips stay reachable through the same expander, and
  // the product pin keeps working off each line's product fold.
  describe("with run contexts off", () => {
    // Run 3 (tier unit) is the only `app` run; run 1 (system) is productless.
    const PRODUCT_RUNS = RUNS.map((run) => (run.id === 3 ? { ...run, product: "app" } : run));

    /** `makeChunk()`'s lines as a contexts-off report emits them: no `run`
     * map (`stale_run` is always kept), line 6 folded into its product, and
     * an asserted-only line 7. Line 1 keeps a `run` map anyway, so the page
     * is seen to hide the drilldown on the breakdown flag, not because the
     * map happens to be missing. */
    function contextsOffChunk(): FileChunk {
      const chunk = makeChunk();
      for (const key of ["5", "6"]) {
        const line = chunk.lines[key];
        if (line) delete line.run;
      }
      const line6 = chunk.lines["6"];
      if (line6) {
        line6.hits = { system: 0, unit: 9 };
        line6.product = { app: { unit: 9 } };
      }
      chunk.lines["7"] = {
        hits: { system: 1, unit: 0 },
        branches: [],
        state: null,
        asserted: { system: [0] },
      };
      return chunk;
    }

    function renderContextsOff(hash = "#/coverage/src/net/tcp.c") {
      const index = makeFileIndex({
        products: ["app"],
        runs: PRODUCT_RUNS,
        overrides: [
          { id: 0, tier: "system", key: "ticket:#1", reason: "legacy bench pass", as_of: null },
        ],
        breakdown: { contexts: false, products: true },
      });
      window.__OTTO_COV__ = index;
      window.location.hash = hash;
      mockChunkLoad({ resolve: contextsOffChunk() });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    }

    it("hides the live run drilldown: a line no run revoked has no expander", async () => {
      renderContextsOff();
      await screen.findByTestId("code-row-1");
      expect(screen.queryByTestId("code-expander-1")).toBeNull();
      expect(screen.queryByTestId("code-expander-6")).toBeNull();
      expect(screen.queryByTestId("code-expander-2")).toBeNull();
    });

    it("a stale_run line still opens run 2's struck 'revoked' chip, labelled from the runs table", async () => {
      renderContextsOff();
      fireEvent.click(await screen.findByTestId("code-expander-5"));
      const chips = within(screen.getByTestId("ctx-panel-5")).getAllByTestId("run-chip");
      expect(chips).toHaveLength(1);
      expect(chips[0]?.textContent).toContain("legacy checksum");
      expect(chips[0]?.textContent).toContain("revoked");
    });

    it("'Expand contexts' still reaches the revoked and asserted chips", async () => {
      renderContextsOff();
      await screen.findByTestId("code-row-1");
      fireEvent.click(screen.getByTestId("expand-contexts"));
      expect(within(screen.getByTestId("ctx-panel-5")).getByTestId("run-chip")).toBeTruthy();
      const asserted = within(screen.getByTestId("ctx-panel-7")).getByTestId("asserted-chip");
      expect(asserted.textContent).toContain("legacy bench pass");
      expect(screen.queryByTestId("ctx-panel-1")).toBeNull();
    });

    it("the product pin still credits and tints the lines its runs hit", async () => {
      renderContextsOff("#/coverage/src/net/tcp.c?product=app");
      const row = await screen.findByTestId("stats-row-ctx");
      // Line 6 (folded into `app`) of the 6 chunk.lines keys.
      expect(row.textContent).toContain("1/6");
      expect(screen.getByTestId("code-row-6").className).toContain("t-");
      expect(screen.getByTestId("code-row-6").className).not.toContain("s-unc");
      // Line 1: hit by the productless run only.
      expect(screen.getByTestId("code-row-1").className).toContain("s-unc");
    });

    it("each tier cell is the product's own fold: a dot where it has no run, the folded count where it has", async () => {
      renderContextsOff("#/coverage/src/net/tcp.c?product=app");
      const row6 = await screen.findByTestId("code-row-6");
      // Row DOM: [2] tier:system, [3] tier:unit. Line 6 folded `unit: 9`.
      expect(row6.children[2]?.textContent).toBe("·");
      expect(row6.children[3]?.textContent).toBe("9");
      // Line 1: the productless run's system hit is no `app` hit.
      const row1 = screen.getByTestId("code-row-1");
      expect(row1.children[2]?.textContent).toBe("·");
      expect(row1.children[3]?.textContent).toBe("·");
    });
  });

  // The tier pin (`?tiers=`): a line or branch counts only when a SELECTED
  // tier hit it; an unselected tier's own numbers stay on screen, dimmed.
  describe("under a tier pin", () => {
    const EXCLUDED = "excluded by tier pin: not counted in Line %";
    const EXCLUDED_BRANCH = "excluded by tier pin: not counted in Branch %";

    /** Line 1: system only. Line 2: system and unit. Line 4: both, with one
     * branch only system took and one only unit took. */
    function pinChunk(): FileChunk {
      return makeChunk({
        lines: {
          "1": { hits: { system: 5, unit: 0 }, branches: [], state: null, run: { "1": 5 } },
          "2": {
            hits: { system: 2, unit: 3 },
            branches: [],
            state: null,
            run: { "1": 2, "3": 3 },
          },
          "4": {
            hits: { system: 1, unit: 1 },
            branches: [
              {
                block: 0,
                branch: 0,
                hits: { system: 1, unit: 0 },
                reachable: { system: true, unit: true },
              },
              {
                block: 0,
                branch: 1,
                hits: { system: 0, unit: 2 },
                reachable: { system: true, unit: true },
              },
            ],
            state: null,
            run: { "1": 1, "3": 1 },
          },
        },
        excluded: [],
      });
    }

    function renderPinned(query: string) {
      const index = makeFileIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage/src/net/tcp.c${query ? `?${query}` : ""}`;
      mockChunkLoad({ resolve: pinChunk() });
      return render(
        <>
          <FilePage index={index} segments={["src", "net", "tcp.c"]} node={NODE} />
          <ColumnsProbe />
        </>,
        { wrapper: Providers },
      );
    }

    it("a line only an unselected tier hit renders uncovered, its hit cell dimmed", async () => {
      renderPinned("tiers=unit");
      const row1 = await screen.findByTestId("code-row-1");
      expect(row1.className).toContain("s-unc");
      expect(row1.className).not.toMatch(/\bt-/u);
      const system = row1.children[2]?.querySelector(`[title="${EXCLUDED}"]`);
      expect(system?.textContent).toBe("5");
    });

    it("a line two tiers hit tints by the selected one", async () => {
      renderPinned("tiers=unit");
      const row2 = await screen.findByTestId("code-row-2");
      expect(row2.className).toContain("t-unit");
      // The selected tier's cell is plain.
      expect(row2.children[3]?.querySelector("[title]")).toBeNull();
      expect(row2.children[3]?.textContent).toBe("3");
    });

    it("a branch only an unselected tier took reads not-taken, its title marking the tier", async () => {
      renderPinned("tiers=unit");
      const row4 = await screen.findByTestId("code-row-4");
      const [b0, b1] = within(row4).getAllByTestId("branch-pill");
      expect(b0?.getAttribute("title")).toBe(
        `block 0 · B0 — not-taken — System (e2e)×1 (${EXCLUDED_BRANCH}), Unit×0`,
      );
      expect(b0?.className).toContain("text-error-primary");
      expect(b1?.getAttribute("title")).toBe(
        `block 0 · B1 — taken — System (e2e)×0 (${EXCLUDED_BRANCH}), Unit×2`,
      );
    });

    it("the card counts the selected tiers, keeping the unselected tier's real figures dimmed", async () => {
      renderPinned("tiers=unit");
      await screen.findByTestId("code-row-1");
      const all = screen.getByTestId("stats-row-all");
      expect(all.textContent).toContain("Selected tiers");
      expect(all.textContent).toContain("2/3"); // lines 2 and 4
      expect(all.textContent).toContain("1/2"); // B1 only; the denominator keeps B0
      const system = screen.getByTestId("stats-row-system");
      expect(system.getAttribute("title")).toBe(EXCLUDED);
      expect(system.textContent).toContain("3/3");
      expect(screen.getByTestId("stats-row-unit").getAttribute("title")).toBeNull();
    });

    it("the Total column counts only the selected tiers", async () => {
      renderPinned("tiers=unit");
      await screen.findByTestId("code-row-2");
      act(() => columnsApi?.choose({ hitMode: "total" }));
      expect(screen.getByTestId("code-row-2").children[2]?.textContent).toBe("3");
      // Line 1: no selected tier hit it (a zero total draws the muted "·").
      expect(screen.getByTestId("code-row-1").children[2]?.textContent).toBe("·");
    });

    it("the meta line is identical with and without the pin", async () => {
      const unpinned = renderPinned("");
      await screen.findByTestId("code-row-1");
      const before = screen.getByTestId("page-meta").textContent;
      unpinned.unmount();
      renderPinned("tiers=unit");
      await screen.findByTestId("code-row-1");
      expect(screen.getByTestId("page-meta").textContent).toBe(before);
      expect(before).toContain("3 lines · 3 covered");
    });

    it("a context the selection empties reads 0, tints nothing and stays pinned", async () => {
      // nightly-full is run 1, a system run: the unit pin leaves it no member.
      renderPinned("ctx=nightly-full&tiers=unit");
      const row1 = await screen.findByTestId("code-row-1");
      const card = screen.getByTestId("stats-row-ctx");
      expect(card.textContent).toContain("0/3");
      for (const n of [1, 2, 4]) {
        expect(screen.getByTestId(`code-row-${n}`).className).not.toMatch(/\bt-/u);
      }
      expect(screen.getByTestId("focus-chip").textContent).toContain("nightly-full");
      // The context's own system hits stay on screen, dimmed.
      const system = row1.children[2]?.querySelector(`[title="${EXCLUDED}"]`);
      expect(system?.textContent).toBe("5");
    });
  });

  describe("ticket gutter (Task 11)", () => {
    it("keeps the code-columns grid template byte-identical to before ticket gutters existed, when no line carries a ticket", async () => {
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const cols = await screen.findByTestId("code-columns");
      // num(46px) + tier:system(40px) + tier:unit(40px) + branches(96px),
      // led by the collapsed "0px" ticket gutter — same string this grid
      // template produced before Task 11 touched CodeView.tsx at all.
      expect(cols.style.gridTemplateColumns).toBe("0px 46px 40px 40px 96px 1fr 66px");
    });

    it("widens the leading grid column once some line in the file carries a ticket", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"] }) });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const cols = await screen.findByTestId("code-columns");
      expect(cols.style.gridTemplateColumns).toBe("72px 46px 40px 40px 96px 1fr 66px");
    });

    it("renders a ticket chip in the gutter for a line that carries one", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"] }) });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const gutter = await screen.findByTestId("ticket-gutter-1");
      expect(gutter.textContent).toContain("PROJ-1");
    });

    it("collapses multiple tickets on one line to the first id plus an overflow count", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1", "PROJ-2", "PROJ-3"] }) });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const gutter = await screen.findByTestId("ticket-gutter-1");
      expect(gutter.textContent).toContain("PROJ-1");
      expect(gutter.textContent).toContain("+2");
      expect(gutter.textContent).not.toContain("PROJ-2");
      expect(gutter.textContent).not.toContain("PROJ-3");
    });

    it("renders no gutter column at all when no line in the file carries a ticket", async () => {
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      await screen.findByTestId("code-row-1");
      expect(screen.queryByTestId(/^ticket-gutter-/u)).toBeNull();
    });

    // Fixture built specifically so a gutter rendering the WRONG line's ids
    // is detectable (lines genuinely differ in ownership) — collapsing this
    // to one shared id across every assertion would let a bug like "always
    // show the first ticket found anywhere in the chunk" pass silently.
    it("renders each line's OWN ticket ids — never another line's", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"], 6: ["PROJ-9"] }) });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const gutter1 = await screen.findByTestId("ticket-gutter-1");
      const gutter6 = await screen.findByTestId("ticket-gutter-6");
      expect(gutter1.textContent).toContain("PROJ-1");
      expect(gutter1.textContent).not.toContain("PROJ-9");
      expect(gutter6.textContent).toContain("PROJ-9");
      expect(gutter6.textContent).not.toContain("PROJ-1");
      // line 2 carries no ticket even though the file overall does.
      expect(screen.queryByTestId("ticket-gutter-2")).toBeNull();
    });

    it("links the visible id to the tracker when the matching ticket summary has a url", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"] }) });
      const index = makeFileIndex({
        tickets: [
          {
            id: "PROJ-1",
            url: "https://tracker.example/PROJ-1",
            owned: 1,
            covered: 1,
            uncovered: 0,
            per_tier: {},
            asserted: {},
            tier_sets: {},
            chunk: "PROJ-1",
          },
        ],
      });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
      const gutter = await screen.findByTestId("ticket-gutter-1");
      const link = within(gutter).getByRole("link");
      expect(link.getAttribute("href")).toBe("https://tracker.example/PROJ-1");
      expect(link.textContent).toBe("PROJ-1");
    });

    it("renders plain text, no link, when no matching ticket summary has a url", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"] }) });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const gutter = await screen.findByTestId("ticket-gutter-1");
      expect(within(gutter).queryByRole("link")).toBeNull();
    });
  });

  describe("?lines= deep link (Task 11)", () => {
    it("highlights the range named by ?lines=A-B and leaves lines outside it unmarked", async () => {
      window.location.hash = "#/coverage/a.c?lines=2-3";
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      await screen.findByTestId("code-row-1");
      expect(screen.getByTestId("code-row-2").getAttribute("data-highlighted")).toBe("true");
      expect(screen.getByTestId("code-row-3").getAttribute("data-highlighted")).toBe("true");
      expect(screen.getByTestId("code-row-1").getAttribute("data-highlighted")).not.toBe("true");
      expect(screen.getByTestId("code-row-4").getAttribute("data-highlighted")).not.toBe("true");
    });

    it("highlights a single line for a bare ?lines=N", async () => {
      window.location.hash = "#/coverage/a.c?lines=2";
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      await screen.findByTestId("code-row-1");
      expect(screen.getByTestId("code-row-2").getAttribute("data-highlighted")).toBe("true");
      expect(screen.getByTestId("code-row-1").getAttribute("data-highlighted")).not.toBe("true");
    });

    it("ignores a non-numeric ?lines= value instead of throwing", async () => {
      window.location.hash = "#/coverage/a.c?lines=banana";
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      await screen.findByTestId("code-row-1");
      for (let n = 1; n <= 7; n++) {
        expect(screen.getByTestId(`code-row-${n}`).getAttribute("data-highlighted")).not.toBe(
          "true",
        );
      }
    });

    it("ignores a reversed ?lines= range instead of throwing", async () => {
      window.location.hash = "#/coverage/a.c?lines=5-2";
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      await screen.findByTestId("code-row-1");
      for (let n = 1; n <= 7; n++) {
        expect(screen.getByTestId(`code-row-${n}`).getAttribute("data-highlighted")).not.toBe(
          "true",
        );
      }
    });

    it("ignores an out-of-bounds ?lines= range instead of throwing", async () => {
      // SOURCE (this file's fixture) has exactly 7 lines.
      window.location.hash = "#/coverage/a.c?lines=1-999";
      mockChunkLoad({ resolve: makeChunk() });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      await screen.findByTestId("code-row-1");
      for (let n = 1; n <= 7; n++) {
        expect(screen.getByTestId(`code-row-${n}`).getAttribute("data-highlighted")).not.toBe(
          "true",
        );
      }
    });

    it("scrolls the first highlighted row into view once the chunk is ready", async () => {
      // jsdom (pinned this project) has no `scrollIntoView` at all — see
      // FilePage.tsx's scroll-effect doc comment. Assigned directly (not
      // `vi.spyOn`, which requires the method to already exist) and removed
      // again below so it doesn't leak into later tests in this file.
      const scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy;
      try {
        window.location.hash = "#/coverage/a.c?lines=2-3";
        mockChunkLoad({ resolve: makeChunk() });
        renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
        const row2 = await screen.findByTestId("code-row-2");
        await waitFor(() => expect(scrollSpy).toHaveBeenCalledTimes(1));
        expect(scrollSpy.mock.instances[0]).toBe(row2);
        expect(scrollSpy).toHaveBeenCalledWith({ block: "center" });
      } finally {
        delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
      }
    });
  });

  // Task 12: ticket context on the file page — the ONE place that dims
  // rather than hides (spec §6.3: you can't read code with lines removed
  // from the middle of it). Unlike DirectoryPage (which only has per-file
  // owned/covered COUNTS from a loaded TicketChunk), FilePage already has
  // this file's full per-line data (`LineJson.ticket`), so its ticket-scoped
  // stats row is an EXACT recompute, not a placeholder-sized approximation.
  describe("ticket context (Task 12)", () => {
    function renderPinned(
      ticketId: string,
      chunk: FileChunk,
      opts: { ctxLabel?: string; index?: IndexPayload } = {},
    ) {
      const index =
        opts.index ??
        makeFileIndex({
          tickets: [
            {
              id: ticketId,
              url: null,
              owned: 0,
              covered: 0,
              uncovered: 0,
              per_tier: {},
              asserted: {},
              tier_sets: {},
              chunk: ticketId,
            },
          ],
        });
      window.__OTTO_COV__ = index;
      window.location.hash = opts.ctxLabel
        ? `#/coverage/src/net/tcp.c?ticket=${ticketId}&ctx=${encodeURIComponent(opts.ctxLabel)}`
        : `#/coverage/src/net/tcp.c?ticket=${ticketId}`;
      mockChunkLoad({ resolve: chunk });
      renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
      return index;
    }

    it("leaves an owned line at full opacity", async () => {
      renderPinned("PROJ-1", chunkWithTickets({ 1: ["PROJ-1"] }));
      const row1 = await screen.findByTestId("code-row-1");
      expect(row1.style.opacity).toBe("");
    });

    it("dims a hit line the pinned ticket doesn't own, without removing it from the DOM", async () => {
      renderPinned("PROJ-1", chunkWithTickets({ 1: ["PROJ-1"] }));
      // `findByTestId` succeeding at all is the "still rendered" half of
      // this assertion — a HIDDEN line (DirectoryPage's own treatment,
      // deliberately NOT this page's) would make this query fail outright.
      const row2 = await screen.findByTestId("code-row-2");
      expect(row2.style.opacity).toBe("0.4");
    });

    it("dims regardless of coverage state — excluded and blank/uncoverable lines dim too when not owned", async () => {
      renderPinned("PROJ-1", chunkWithTickets({ 1: ["PROJ-1"] }));
      const row3 = await screen.findByTestId("code-row-3"); // excluded
      const row4 = screen.getByTestId("code-row-4"); // blank/uncoverable
      expect(row3.style.opacity).toBe("0.4");
      expect(row4.style.opacity).toBe("0.4");
    });

    it("no line is dimmed at all when no ticket is pinned", async () => {
      mockChunkLoad({ resolve: chunkWithTickets({ 1: ["PROJ-1"] }) });
      renderPage({ index: makeFileIndex(), segments: ["src", "net", "tcp.c"], node: NODE });
      const row1 = await screen.findByTestId("code-row-1");
      const row2 = screen.getByTestId("code-row-2");
      expect(row1.style.opacity).toBe("");
      expect(row2.style.opacity).toBe("");
    });

    it("the stats card shows a single ticket-scoped row recomputed from owned/hit lines, never the file's whole totals", async () => {
      // Strict subset: 2 owned lines (1 and 4) out of the chunk's 3 keys —
      // line 2 is hit but NOT owned, proving it must be excluded from both
      // the numerator and denominator. Only line 1 (of the 2 owned) is
      // hit — the answer is 1/2, never the chunk's overall 2/3 (which
      // would include line 2's hit) or 1/3 (which would count line 2 in
      // the denominator without its hit).
      const chunk = makeChunk({
        lines: {
          "1": { hits: { system: 1, unit: 0 }, branches: [], state: null, ticket: ["PROJ-1"] },
          "2": { hits: { system: 1, unit: 0 }, branches: [], state: null }, // hit, NOT owned
          "4": { hits: { system: 0, unit: 0 }, branches: [], state: null, ticket: ["PROJ-1"] },
        },
      });
      renderPinned("PROJ-1", chunk);

      await screen.findByTestId("code-row-1");
      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("ticket: PROJ-1");
      const row = screen.getByTestId("stats-row-ticket");
      expect(row.textContent).toContain("PROJ-1");
      expect(row.textContent).toContain("1/2");
      expect(row.textContent?.match(/no data/gu)?.length).toBe(2); // branch + decision
    });

    it("shows the app-bar ticket chip while pinned", async () => {
      renderPinned("PROJ-1", chunkWithTickets({ 1: ["PROJ-1"] }));
      await screen.findByTestId("code-row-1");
      expect(screen.getByTestId("ticket-chip").textContent).toContain("PROJ-1");
    });

    // The headline compose scenario (spec): "PROJ-412's lines, as proven by
    // the manual run" — the composed row's numerator is member-run hits
    // WITHIN the ticket's owned lines, never the ticket-only answer.
    it("composes with a focused context: numerator becomes member-run hits within the ticket's owned lines", async () => {
      const chunk = makeChunk({
        lines: {
          "1": {
            hits: { system: 1, unit: 0 },
            branches: [],
            state: null,
            ticket: ["PROJ-1"],
            run: { "1": 1 }, // member run (nightly-full = run id 1)
          },
          "2": {
            hits: { system: 1, unit: 0 },
            branches: [],
            state: null,
            ticket: ["PROJ-1"],
            run: { "3": 1 }, // owned, but hit by a NON-member run
          },
          "4": { hits: {}, branches: [], state: null, ticket: ["PROJ-1"] }, // owned, not hit
        },
      });
      renderPinned("PROJ-1", chunk, { ctxLabel: "nightly-full" });

      await screen.findByTestId("code-row-1");
      const row = screen.getByTestId("stats-row-ticket");
      // Ticket-only would read 2/3 (lines 1 and 2 both have a truthy
      // hits.system) — the composed answer is 1/3, proving the member-run
      // filter actually applied.
      expect(row.textContent).toContain("1/3");
      expect(screen.getByTestId("focus-chip")).toBeTruthy();
      expect(screen.getByTestId("ticket-chip")).toBeTruthy();
    });
  });

  describe("?lines= follows hash changes on the same file", () => {
    it("moves the highlighted row when only the query changes", async () => {
      const chunk: FileChunk = {
        stamp: "stamp-1",
        chunk: "a_b.c",
        path: "a/b.c",
        source: "one\ntwo\nthree\n",
        lines: {},
        excluded: [],
      };
      vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(chunk);
      const index = makeIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/a/b.c?lines=1";
      const node: FileNode = { name: "b.c", path: "a/b.c", chunk: "a_b.c", stats: emptyStats() };
      renderPage({ index, segments: ["a", "b.c"], node });
      expect((await screen.findByTestId("code-row-1")).getAttribute("data-highlighted")).toBe(
        "true",
      );

      window.location.hash = "#/coverage/a/b.c?lines=3";
      fireEvent(window, new HashChangeEvent("hashchange"));
      await waitFor(() => {
        expect(screen.getByTestId("code-row-3").getAttribute("data-highlighted")).toBe("true");
        expect(screen.getByTestId("code-row-1").getAttribute("data-highlighted")).toBeNull();
      });
    });

    it("keeps the highlight identity (no re-scroll) when a hash change doesn't touch ?lines=", async () => {
      const chunk: FileChunk = {
        stamp: "stamp-1",
        chunk: "a_b.c",
        path: "a/b.c",
        source: "one\ntwo\nthree\n",
        lines: {},
        excluded: [],
      };
      vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(chunk);
      const index = makeIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/a/b.c?lines=1";
      const node: FileNode = { name: "b.c", path: "a/b.c", chunk: "a_b.c", stats: emptyStats() };
      // jsdom (pinned this project) has no `scrollIntoView` at all — see
      // FilePage.tsx's scroll-effect doc comment; assigned directly (not
      // `vi.spyOn`, which requires the method to already exist).
      const scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy;
      try {
        renderPage({ index, segments: ["a", "b.c"], node });
        expect((await screen.findByTestId("code-row-1")).getAttribute("data-highlighted")).toBe(
          "true",
        );
        await waitFor(() => expect(scrollSpy).toHaveBeenCalledTimes(1));

        window.location.hash = "#/coverage/a/b.c?lines=1&ctx=1";
        fireEvent(window, new HashChangeEvent("hashchange"));
        await waitFor(() => {
          expect(screen.getByTestId("code-row-1").getAttribute("data-highlighted")).toBe("true");
        });
        expect(scrollSpy).toHaveBeenCalledTimes(1);
      } finally {
        delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
      }
    });
  });

  describe("?q= match marking", () => {
    const chunk: FileChunk = {
      stamp: "stamp-1",
      chunk: "a_b.c",
      path: "a/b.c",
      source: "mutex_lock(a);\nother();\nmutex_lock(b);\n",
      lines: {
        "1": { hits: { system: 1 }, branches: [], state: null },
        "3": { hits: {}, branches: [], state: null },
      },
      excluded: [],
    };
    const node: FileNode = { name: "b.c", path: "a/b.c", chunk: "a_b.c", stats: emptyStats() };

    it("marks every matched row and reports the count to the app bar pill", async () => {
      vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(chunk);
      const index = makeIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/a/b.c?lines=1&q=mutex";
      renderPage({ index, segments: ["a", "b.c"], node });
      expect((await screen.findByTestId("code-row-1")).getAttribute("data-match")).toBe("true");
      expect(screen.getByTestId("code-row-2").getAttribute("data-match")).toBeNull();
      expect(screen.getByTestId("code-row-3").getAttribute("data-match")).toBe("true");
      expect(screen.getByTestId("search-pill").textContent).toContain("mutex");
      expect(screen.getByTestId("search-pill").textContent).toContain("2 matches");
    });

    it("unc=1 keeps only uncovered rows; the pill's clear removes q/re/unc and keeps lines", async () => {
      vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(chunk);
      const index = makeIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/a/b.c?lines=3&q=mutex&re=1&unc=1";
      renderPage({ index, segments: ["a", "b.c"], node });
      expect((await screen.findByTestId("code-row-3")).getAttribute("data-match")).toBe("true");
      expect(screen.getByTestId("code-row-1").getAttribute("data-match")).toBeNull();

      fireEvent.click(screen.getByTestId("search-pill-clear"));
      await waitFor(() => {
        expect(window.location.hash).toBe("#/coverage/a/b.c?lines=3");
        expect(screen.queryByTestId("search-pill")).toBeNull();
      });
    });

    it("registers the paint effect's highlight and clears it when the pill is cleared", async () => {
      vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(chunk);
      const index = makeIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage/a/b.c?lines=1&q=mutex";

      class FakeHighlight {
        ranges: Range[] = [];
        add(range: Range): void {
          this.ranges.push(range);
        }
      }
      const registry = new Map<string, unknown>();
      vi.stubGlobal("Highlight", FakeHighlight);
      vi.stubGlobal("CSS", { escape: (s: string) => s, highlights: registry });

      renderPage({ index, segments: ["a", "b.c"], node });
      expect((await screen.findByTestId("code-row-1")).getAttribute("data-match")).toBe("true");
      await waitFor(() => expect(registry.has(MATCH_HIGHLIGHT_NAME)).toBe(true));
      const painted = registry.get(MATCH_HIGHLIGHT_NAME) as FakeHighlight;
      expect(painted.ranges).toHaveLength(2);

      fireEvent.click(screen.getByTestId("search-pill-clear"));
      await waitFor(() => expect(registry.has(MATCH_HIGHLIGHT_NAME)).toBe(false));
    });
  });
});

/** Reaches the page's column settings from a sibling under the same
 * provider, the way the Columns menu will. */
let columnsApi: ReturnType<typeof useSourceColumns> | undefined;
function ColumnsProbe() {
  columnsApi = useSourceColumns(2);
  return null;
}

describe("source columns", () => {
  function renderWithColumns(chunk: FileChunk) {
    mockChunkLoad({ resolve: chunk });
    return render(
      <>
        <FilePage index={makeFileIndex()} segments={["src", "net", "tcp.c"]} node={NODE} />
        <ColumnsProbe />
      </>,
      { wrapper: Providers },
    );
  }
  function headerIds(): string[] {
    return [...screen.getByTestId("code-columns").querySelectorAll("[data-testid^=code-col-]")].map(
      (el) => el.getAttribute("data-testid") ?? "",
    );
  }

  it("wide defaults keep today's headers: a dot per tier, then Branches", async () => {
    renderWithColumns(makeChunk());
    await screen.findByTestId("code-row-1");
    expect(headerIds()).toEqual([
      "code-col-num",
      "code-col-tier:system",
      "code-col-tier:unit",
      "code-col-branches",
    ]);
    expect(screen.getByTestId("code-col-branches").textContent).toBe("Branches");
  });

  it("Total shows one Hits column holding the sum of the line's tier hits", async () => {
    const chunk = makeChunk();
    const line1 = chunk.lines["1"];
    if (line1) line1.hits = { system: 5, unit: 3 };
    renderWithColumns(chunk);
    await screen.findByTestId("code-row-1");
    act(() => columnsApi?.choose({ hitMode: "total" }));
    expect(headerIds()).toEqual(["code-col-num", "code-col-hits", "code-col-branches"]);
    expect(screen.getByTestId("code-col-hits").textContent).toBe("Hits");
    // Row DOM: [0] ticket gutter, [1] num, [2] hits, [3] branches.
    // Line 1's tier hits as set above: system 5 + unit 3.
    const row1 = screen.getByTestId("code-row-1");
    expect(row1.children[2]?.textContent).toBe(String(5 + 3));
  });

  it("hiding Tickets drops every chip and collapses the gutter to 0px", async () => {
    renderWithColumns(chunkWithTickets({ 1: ["PROJ-1"] }));
    await screen.findByTestId("ticket-gutter-1");
    act(() => columnsApi?.choose({ tickets: false }));
    expect(screen.queryByTestId(/^ticket-gutter-/u)).toBeNull();
    expect(screen.getByTestId("code-columns").style.gridTemplateColumns).toBe(
      "0px 46px 40px 40px 96px 1fr 66px",
    );
  });

  it("a ticket only on a past-EOF record never opens the gutter", async () => {
    renderWithColumns(chunkWithTickets({ 999: ["PROJ-9"] }));
    const cols = await screen.findByTestId("code-columns");
    await screen.findByTestId("code-row-1");
    expect(cols.style.gridTemplateColumns).toBe("0px 46px 40px 40px 96px 1fr 66px");
  });

  it("the header's Columns menu sits before Expand contexts and drives the table", async () => {
    const user = userEvent.setup();
    renderWithColumns(chunkWithTickets({ 1: ["PROJ-1"] }));
    await screen.findByTestId("code-row-1");
    const trigger = screen.getByTestId("columns-menu");
    expect(trigger.compareDocumentPosition(screen.getByTestId("expand-contexts"))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    await user.click(trigger);
    await user.click(await screen.findByRole("menuitemcheckbox", { name: "Branches" }));
    expect(headerIds()).toEqual(["code-col-num", "code-col-tier:system", "code-col-tier:unit"]);
  });

  it("the Columns menu offers Tickets only when the file has tickets", async () => {
    const user = userEvent.setup();
    renderWithColumns(chunkWithTickets({ 999: ["PROJ-9"] }));
    await screen.findByTestId("code-row-1");
    await user.click(screen.getByTestId("columns-menu"));
    await screen.findByRole("menu");
    expect(screen.queryByRole("menuitemcheckbox", { name: "Tickets" })).toBeNull();
  });

  it("everything hidden leaves only source and expander, and rows still expand", async () => {
    renderWithColumns(chunkWithTickets({ 1: ["PROJ-1"] }));
    await screen.findByTestId("code-row-1");
    act(() =>
      columnsApi?.choose({
        lineNumbers: false,
        hitCounts: false,
        branches: false,
        tickets: false,
      }),
    );
    expect(screen.getByTestId("code-columns").style.gridTemplateColumns).toBe("0px 1fr 66px");
    expect(headerIds()).toEqual([]);
    fireEvent.click(screen.getByTestId("code-expander-5"));
    expect(screen.getByTestId("ctx-panel-5")).toBeTruthy();
  });
});

// Branch pills and the card's branch figure follow a pinned context or product
// as the line cells do. One file, five branches on its line 1:
//   B0 (block 0): taken by run 1 (nightly, system, agent) and run 2 (nightly, unit, agent)
//   B1 (block 0): taken by nobody
//   B2 (block 1): unreachable in every tier
//   B3 (block 2): reachable only in unit, taken by run 3 (other, unit, no product)
//   B4 (block 3): taken by run 2 alone
describe("branch pills and figures under a pin", () => {
  const TIERS = ["system", "unit", "manual"];
  const branchRuns = [
    makeRun({ id: 1, label: "nightly", tier: "system", product: "agent", host: "h1" }),
    makeRun({ id: 2, label: "nightly", tier: "unit", product: "agent", host: "h2" }),
    makeRun({ id: 3, label: "other", tier: "unit", product: "", host: "h3" }),
  ];
  const branchIndex = (contexts: boolean, overrides: Partial<IndexPayload> = {}) =>
    makeFileIndex({
      tier_order: TIERS,
      tier_labels: { system: "System", unit: "Unit", manual: "Manual" },
      tier_colors: { system: "#2f9e6e", unit: "#eab308", manual: "#999999" },
      products: ["agent"],
      runs: branchRuns,
      breakdown: { contexts, products: true },
      ...overrides,
    });
  /** Credit as the report emits it: a run map with contexts on, the product fold without. */
  const credit = (
    contexts: boolean,
    run: Record<string, number>,
    fold: Record<string, Record<string, number>>,
  ): Pick<BranchJson, "run" | "product"> => (contexts ? { run } : { product: fold });
  const branchChunk = (contexts: boolean): FileChunk => {
    const none = {};
    const b = (
      block: number,
      branch: number,
      hits: Record<string, number>,
      reachable: Record<string, boolean>,
      extra: Partial<BranchJson> = {},
    ): BranchJson => ({ block, branch, hits, reachable, ...extra });
    const both = { system: true, unit: true };
    return {
      stamp: "stamp-1",
      chunk: "src_net_tcp.c",
      path: "src/net/tcp.c",
      source: SOURCE,
      lines: {
        "1": {
          hits: { system: 3 },
          state: null,
          branches: [
            b(0, 0, { system: 2, unit: 1 }, both, {
              ...credit(contexts, { "1": 2, "2": 1 }, { agent: { system: 2, unit: 1 } }),
            }),
            b(0, 1, none, both),
            b(1, 0, none, { system: false, unit: false }),
            b(2, 0, { unit: 4 }, { system: false, unit: true }, credit(contexts, { "3": 4 }, {})),
            b(3, 0, { unit: 3 }, both, credit(contexts, { "2": 3 }, { agent: { unit: 3 } })),
          ],
        },
      },
      excluded: [],
    };
  };

  async function renderAt(query: string, contexts = true) {
    const index = branchIndex(contexts);
    window.__OTTO_COV__ = index;
    window.location.hash = `#/coverage/src/net/tcp.c${query ? `?${query}` : ""}`;
    mockChunkLoad({ resolve: branchChunk(contexts) });
    renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    const row = await screen.findByTestId("code-row-1");
    return within(row).getAllByTestId("branch-pill");
  }
  const titles = (pills: HTMLElement[]) => pills.map((p) => p.getAttribute("title"));
  const stateOf = (pill: HTMLElement) =>
    pill.className.includes("line-through")
      ? "unreachable"
      : pill.className.includes("text-success-primary")
        ? "taken"
        : "not taken";

  /** The Branch cell (the third) of a stats card row. */
  const branchCell = (key: string) =>
    screen.getByTestId(`stats-row-${key}`).children[2]?.textContent ?? "";

  it("unpinned: today's titles, every tier's own count", async () => {
    const pills = await renderAt("");
    expect(titles(pills)).toEqual([
      "block 0 · B0 — taken — System×2, Unit×1, Manual×0",
      "block 0 · B1 — not-taken — System×0, Unit×0, Manual×0",
      "block 1 · B2 — unreachable — System×0, Unit×0, Manual×0",
      "block 2 · B3 — taken — System×0, Unit×4, Manual×0",
      "block 3 · B4 — taken — System×0, Unit×3, Manual×0",
    ]);
  });

  for (const contexts of [true, false]) {
    it(`a product pin, contexts ${contexts ? "on" : "off"}: states and titles follow the product`, async () => {
      const pills = await renderAt("product=agent", contexts);
      expect(titles(pills)).toEqual([
        "block 0 · B0 — taken by agent — System×2, Unit×1",
        "block 0 · B1 — not taken by agent — System×0, Unit×0",
        "block 1 · B2 — unreachable — System×0, Unit×0",
        // Reachable only in unit, and unit's hit was a productless run's.
        "block 2 · B3 — not taken by agent — System×0, Unit×0",
        "block 3 · B4 — taken by agent — System×0, Unit×3",
      ]);
      expect(pills.map(stateOf)).toEqual([
        "taken",
        "not taken",
        "unreachable",
        "not taken",
        "taken",
      ]);
    });
  }

  it("a tier pin that leaves Unit out marks it in the title and ignores it for the state", async () => {
    const pills = await renderAt("product=agent&tiers=system");
    expect(pills[0]?.getAttribute("title")).toBe(
      `block 0 · B0 — taken by agent — System×2, Unit×1 (${EXCLUDED_BRANCH_TITLE})`,
    );
    // B4's only hit is in Unit: the pin leaves it out, so it is not taken.
    expect(pills[4]?.getAttribute("title")).toBe(
      `block 3 · B4 — not taken by agent — System×0, Unit×3 (${EXCLUDED_BRANCH_TITLE})`,
    );
    expect(stateOf(pills[4] as HTMLElement)).toBe("not taken");
  });

  it("a pin that leaves the product no runs reads every reachable pill not taken", async () => {
    const pills = await renderAt("product=agent&tiers=manual");
    expect(pills.map(stateOf)).toEqual([
      "not taken",
      "not taken",
      "unreachable",
      "not taken",
      "not taken",
    ]);
    expect(pills[0]?.getAttribute("title")).toBe(
      `block 0 · B0 — not taken by agent — System×2 (${EXCLUDED_BRANCH_TITLE}), Unit×1 (${EXCLUDED_BRANCH_TITLE})`,
    );
  });

  it("a single-tier context lists only its own tier", async () => {
    const pills = await renderAt("ctx=other");
    expect(titles(pills)).toEqual([
      "block 0 · B0 — not taken by other — Unit×0",
      "block 0 · B1 — not taken by other — Unit×0",
      "block 1 · B2 — unreachable — Unit×0",
      "block 2 · B3 — taken by other — Unit×4",
      "block 3 · B4 — not taken by other — Unit×0",
    ]);
  });

  it("a context with a product names both halves", async () => {
    const pills = await renderAt("ctx=nightly&product=agent");
    expect(pills[0]?.getAttribute("title")).toBe(
      "block 0 · B0 — taken by nightly · agent — System×2, Unit×1",
    );
  });

  it("a ticket pinned with a product: the pills follow the product, the card's branch cell stays blank", async () => {
    const index = branchIndex(true, {
      tickets: [
        {
          id: "PROJ-1",
          url: null,
          owned: 0,
          covered: 0,
          uncovered: 0,
          per_tier: {},
          asserted: {},
          tier_sets: {},
          chunk: "PROJ-1",
        },
      ],
    });
    window.__OTTO_COV__ = index;
    window.location.hash = "#/coverage/src/net/tcp.c?ticket=PROJ-1&product=agent";
    const chunk = branchChunk(true);
    const line = chunk.lines["1"];
    if (line) line.ticket = ["PROJ-1"];
    mockChunkLoad({ resolve: chunk });
    renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    const row = await screen.findByTestId("code-row-1");
    const pills = within(row).getAllByTestId("branch-pill");
    expect(pills[0]?.getAttribute("title")).toBe(
      "block 0 · B0 — taken by agent — System×2, Unit×1",
    );
    expect(pills.map(stateOf)).toEqual(["taken", "not taken", "unreachable", "not taken", "taken"]);
    const card = screen.getByTestId("stats-row-ticket");
    expect(card.textContent?.match(/no data/gu)?.length).toBe(2); // branch + decision
  });

  it("a tier named like an Object.prototype member shows a number, never a function", async () => {
    const index = makeFileIndex({
      tier_order: ["toString"],
      tier_labels: {},
      tier_colors: { toString: "#2f9e6e" },
      products: ["agent"],
      runs: [makeRun({ id: 1, label: "nightly", tier: "toString", product: "agent" })],
      breakdown: { contexts: false, products: true },
    });
    const chunk: FileChunk = {
      ...branchChunk(false),
      lines: {
        "1": {
          hits: { toString: 3 },
          state: null,
          branches: [
            {
              block: 0,
              branch: 0,
              hits: { toString: 5 },
              reachable: { toString: true },
              product: { agent: { toString: 3 } },
            },
            { block: 0, branch: 1, hits: {}, reachable: { toString: true } },
          ],
        },
      },
    };
    window.__OTTO_COV__ = index;
    mockChunkLoad({ resolve: chunk });
    window.location.hash = "#/coverage/src/net/tcp.c";
    const first = renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    const unpinned = within(await screen.findByTestId("code-row-1")).getAllByTestId("branch-pill");
    expect(titles(unpinned)).toEqual([
      "block 0 · B0 — taken — toString×5",
      "block 0 · B1 — not-taken — toString×0",
    ]);
    first.unmount();
    window.location.hash = "#/coverage/src/net/tcp.c?product=agent";
    renderPage({ index, segments: ["src", "net", "tcp.c"], node: NODE });
    const pinned = within(await screen.findByTestId("code-row-1")).getAllByTestId("branch-pill");
    expect(titles(pinned)).toEqual([
      "block 0 · B0 — taken by agent — toString×3",
      "block 0 · B1 — not taken by agent — toString×0",
    ]);
  });

  // The pills and the card count one thing: taken pills are the card's
  // numerator, every pill (unreachable ones included) its denominator.
  const AGREE: [string, string, boolean, string, string, string[]][] = [
    [
      "a bare product",
      "product=agent",
      true,
      "ctx",
      "2/5",
      ["taken", "not taken", "unreachable", "not taken", "taken"],
    ],
    [
      "a bare product, contexts off",
      "product=agent",
      false,
      "ctx",
      "2/5",
      ["taken", "not taken", "unreachable", "not taken", "taken"],
    ],
    [
      "a single-tier context",
      "ctx=other",
      true,
      "ctx",
      "1/5",
      ["not taken", "not taken", "unreachable", "taken", "not taken"],
    ],
    [
      "a multi-tier context",
      "ctx=nightly",
      true,
      "ctx",
      "2/5",
      ["taken", "not taken", "unreachable", "not taken", "taken"],
    ],
    [
      "a context with a product",
      "ctx=nightly&product=agent",
      true,
      "ctx",
      "2/5",
      ["taken", "not taken", "unreachable", "not taken", "taken"],
    ],
    // Contexts are off, so the context pin resolves to no scope: unpinned figures.
    [
      "a context pin that resolves to no scope",
      "ctx=nightly",
      false,
      "all",
      "3/5",
      ["taken", "not taken", "unreachable", "taken", "taken"],
    ],
  ];
  it.each(AGREE)("%s: the card's branch figure is the pills' count", async (...row) => {
    const [, query, contexts, key, fraction, states] = row;
    const pills = await renderAt(query, contexts);
    expect(pills.map(stateOf)).toEqual(states);
    const taken = states.filter((st) => st === "taken").length;
    expect(`${taken}/${pills.length}`).toBe(fraction);
    expect(branchCell(key)).toContain(fraction);
  });

  // The same shared evidence under three tier pins: one that keeps every tier
  // the scope has runs in, one that leaves a tier out, and one that leaves the
  // scope no run. The summary and the pills follow the selected runs.
  const TIER_PINS: [string, string, string, string[]][] = [
    [
      "keeps both of its tiers",
      "tiers=system&tiers=unit",
      "2/5",
      ["taken", "not taken", "unreachable", "not taken", "taken"],
    ],
    [
      "leaves one of its tiers out",
      "tiers=system",
      "1/5",
      ["taken", "not taken", "unreachable", "not taken", "not taken"],
    ],
    [
      "leaves it no run",
      "tiers=manual",
      "0/5",
      ["not taken", "not taken", "unreachable", "not taken", "not taken"],
    ],
  ];

  // A bare product: each tier's cell keeps its real count under every pin, and
  // an unselected tier's row is marked excluded.
  const PRODUCT_TIER_CELLS = { system: "1/5", unit: "2/5", manual: "no data" };
  for (const contexts of [true, false]) {
    it.each(TIER_PINS)(
      `a bare product, contexts ${contexts ? "on" : "off"}, a tier pin that %s`,
      async (_name, pin, summary, states) => {
        const pills = await renderAt(`product=agent&${pin}`, contexts);
        expect(pills.map(stateOf)).toEqual(states);
        expect(branchCell("ctx")).toContain(summary);
        const kept = new Set(new URLSearchParams(pin).getAll("tiers"));
        for (const [tier, cell] of Object.entries(PRODUCT_TIER_CELLS)) {
          expect(branchCell(tier)).toContain(cell);
          const title = screen.getByTestId(`stats-row-${tier}`).getAttribute("title");
          expect(title).toBe(kept.has(tier) ? null : EXCLUDED_TIER_TITLE);
        }
      },
    );
  }

  // A context with runs in two tiers (nightly: system and unit). Its card is
  // the one summary row, and a tier the pin leaves out keeps its count in the
  // pill's title, marked excluded.
  const EXC = `(${EXCLUDED_BRANCH_TITLE})`;
  const CONTEXT_FIRST_TITLE: Record<string, string> = {
    "tiers=system&tiers=unit": "block 0 · B0 — taken by nightly — System×2, Unit×1",
    "tiers=system": `block 0 · B0 — taken by nightly — System×2, Unit×1 ${EXC}`,
    "tiers=manual": `block 0 · B0 — not taken by nightly — System×2 ${EXC}, Unit×1 ${EXC}`,
  };
  it.each(TIER_PINS)(
    "a multi-tier context under a tier pin that %s",
    async (_name, pin, summary, states) => {
      const pills = await renderAt(`ctx=nightly&${pin}`);
      expect(pills.map(stateOf)).toEqual(states);
      expect(branchCell("ctx")).toContain(summary);
      expect(screen.queryByTestId("stats-row-system")).toBeNull();
      expect(pills[0]?.getAttribute("title")).toBe(CONTEXT_FIRST_TITLE[pin]);
    },
  );

  it("a bare product's card fills each tier's branch cell where it has runs", async () => {
    await renderAt("product=agent");
    // System: B0 only. Unit: B0 and B4. Manual: no agent run, so no data.
    expect(branchCell("system")).toContain("1/5");
    expect(branchCell("unit")).toContain("2/5");
    expect(branchCell("manual")).toContain("no data");
  });
});
