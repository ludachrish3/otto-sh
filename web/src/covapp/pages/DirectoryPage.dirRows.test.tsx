// A directory row in the source tree answers under the same filter as the
// stats card above it: a pinned ticket, a focused context, a pinned product
// and "hide asserted" each narrow every DIRECTORY row, at every depth, not
// only the file rows. The fixture nests two levels (src/ -> src/net/) and
// gives every directory the rollup spa_data._add_stats would build, so a row
// that reads the unfiltered whole-subtree numbers cannot pass by accident:
// each filtered value differs from the directory's unfiltered one.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as dataModule from "../data";
import { _resetForTests } from "../data";
import { emptyStats, fmtPct, pct } from "../stats";
import { makeIndex, Providers, tierSetsFor } from "../testUtils";
import type { DirNode, IndexPayload, RunJson, Stats, TicketChunk } from "../types";
import { DirectoryPage } from "./DirectoryPage";

const CTX_A = "bench-a (system)";
const CTX_B = "harvest-b (unit)";

function run(id: number, label: string, tier: string, product: string): RunJson {
  return {
    id,
    tier,
    label,
    source: "run",
    run_dir: "",
    board: "board",
    host: `host-${id}`,
    product,
    labs: [],
    captured_at: "2026-07-21T09:00:00Z",
    captured_at_display: "2026-07-21 09:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "abc123",
    dirty_remap: false,
    aging: false,
  };
}

const RUNS: RunJson[] = [run(1, CTX_A, "system", "app"), run(2, CTX_B, "unit", "")];

/** A file's stats. `asserted` lines are system-only lines whose sole evidence
 * is an assertion (signature `0*`); the rest of the signatures follow from
 * `hit`, `system` and `unit`. CTX_A's captures are system (`0`), CTX_B's unit
 * (`1`). The `app` count is set independently of CTX_A's (a store would make
 * them equal, CTX_A being the only `app` context) so a row reading the wrong
 * map cannot coincidentally pass; a context ∧ product pin reads CTX_A's own
 * count, a label determining its product. */
function fileStats(s: {
  total: number;
  hit: number;
  system: number;
  unit: number;
  asserted?: number;
  ctx: Record<string, number>;
  app: number;
  /** Of the file's 4 branches: how many CTX_A's captures took, and how many
   * the `app` product took (set independently, as `app` is for lines). */
  branchCtx?: number;
  branchApp?: number;
}): Stats {
  const both = s.system + s.unit - s.hit;
  const asserted = s.asserted ?? 0;
  const lineSets: Record<string, number> = {
    "0*": asserted,
    "0": s.system - both - asserted,
    "1": s.unit - both,
    "0+1": both,
  };
  const ctxA = s.ctx[CTX_A] ?? 0;
  const ctxB = s.ctx[CTX_B] ?? 0;
  return emptyStats({
    lines: {
      tier_sets: Object.fromEntries(Object.entries(lineSets).filter(([, n]) => n > 0)),
      total: s.total,
      hit: s.hit,
      per_tier: { system: s.system, unit: s.unit },
      asserted_per_tier: s.asserted ? { system: s.asserted } : {},
      asserted_only: asserted,
      ctx_tier_sets: { ...tierSetsFor({ [CTX_A]: ctxA }, 0), ...tierSetsFor({ [CTX_B]: ctxB }, 1) },
      product_tier_sets: tierSetsFor({ app: s.app }),
    },
    branches: {
      tier_sets: { "0": 1, "0+1": 1 },
      total: 4,
      hit: 2,
      per_tier: { system: 2, unit: 1 },
      ctx_tier_sets: tierSetsFor({ [CTX_A]: s.branchCtx ?? 0 }, 0),
      product_tier_sets: tierSetsFor({ app: s.branchApp ?? 0 }),
    },
    ctx_lines: s.ctx,
    product_lines: s.app ? { app: s.app } : {},
  });
}

/** spa_data._add_stats: a directory's stats are the sum of its children's. */
function rollup(children: Stats[]): Stats {
  const out = emptyStats({
    lines: {
      tier_sets: {},
      total: 0,
      hit: 0,
      per_tier: {},
      asserted_per_tier: {},
      asserted_only: 0,
    },
    branches: {
      tier_sets: {},
      total: 0,
      hit: 0,
      per_tier: {},
      ctx_tier_sets: {},
      product_tier_sets: {},
    },
  });
  const add = (target: Record<string, number>, source: Record<string, number>) => {
    for (const [k, n] of Object.entries(source)) target[k] = (target[k] ?? 0) + n;
  };
  for (const c of children) {
    out.lines.total += c.lines.total;
    out.lines.hit += c.lines.hit;
    out.lines.asserted_only += c.lines.asserted_only;
    add(out.lines.per_tier, c.lines.per_tier);
    add(out.lines.asserted_per_tier, c.lines.asserted_per_tier);
    out.branches.total += c.branches.total;
    out.branches.hit += c.branches.hit;
    add(out.branches.per_tier, c.branches.per_tier);
    add(out.lines.tier_sets, c.lines.tier_sets);
    add(out.branches.tier_sets, c.branches.tier_sets);
    add(out.ctx_lines, c.ctx_lines);
    add(out.product_lines, c.product_lines);
    for (const [label, sets] of Object.entries(c.lines.ctx_tier_sets)) {
      out.lines.ctx_tier_sets[label] ??= {};
      add(out.lines.ctx_tier_sets[label], sets);
    }
    for (const [product, sets] of Object.entries(c.lines.product_tier_sets)) {
      out.lines.product_tier_sets[product] ??= {};
      add(out.lines.product_tier_sets[product], sets);
    }
    for (const [label, sets] of Object.entries(c.branches.ctx_tier_sets)) {
      out.branches.ctx_tier_sets[label] ??= {};
      add(out.branches.ctx_tier_sets[label], sets);
    }
    for (const [product, sets] of Object.entries(c.branches.product_tier_sets)) {
      out.branches.product_tier_sets[product] ??= {};
      add(out.branches.product_tier_sets[product], sets);
    }
  }
  return out;
}

// src/net/a.c 8/10, src/net/b.c 2/10, src/main.c 20/20.
// Unfiltered: src/net 10/20 (50.0%), src 30/40 (75.0%).
const A = fileStats({
  total: 10,
  hit: 8,
  system: 6,
  unit: 4,
  asserted: 2,
  ctx: { [CTX_A]: 3, [CTX_B]: 7 },
  app: 5,
  branchCtx: 2,
  branchApp: 3,
});
const B = fileStats({
  total: 10,
  hit: 2,
  system: 2,
  unit: 0,
  ctx: { [CTX_A]: 1 },
  app: 1,
  branchCtx: 1,
  branchApp: 1,
});
const MAIN = fileStats({
  total: 20,
  hit: 20,
  system: 20,
  unit: 10,
  ctx: { [CTX_A]: 20 },
  app: 0,
  branchCtx: 3,
  branchApp: 0,
});

function buildTree(): DirNode {
  const net: DirNode = {
    name: "net",
    dirs: [],
    files: [
      { name: "a.c", path: "src/net/a.c", chunk: "src_net_a.c", stats: A },
      { name: "b.c", path: "src/net/b.c", chunk: "src_net_b.c", stats: B },
    ],
    stats: rollup([A, B]),
  };
  const src: DirNode = {
    name: "src",
    dirs: [net],
    files: [{ name: "main.c", path: "src/main.c", chunk: "src_main.c", stats: MAIN }],
    stats: rollup([net.stats, MAIN]),
  };
  return { name: "fw", dirs: [src], files: [], stats: src.stats };
}

function buildIndex(): IndexPayload {
  return makeIndex({
    report_title: "fw",
    tier_order: ["system", "unit"],
    tier_labels: { system: "System", unit: "Unit" },
    tier_colors: { system: "green", unit: "blue" },
    total_lines: 40,
    runs: RUNS,
    products: ["app"],
    tree: buildTree(),
    tickets: [
      {
        id: "PROJ-7",
        url: null,
        owned: 7,
        covered: 3,
        uncovered: 4,
        per_tier: {},
        asserted: {},
        tier_sets: {},
        chunk: "PROJ-7",
      },
    ],
  });
}

/** The ticket owns 4 lines of a.c (3 covered) and 3 of main.c (0 covered):
 * src/net 3/4 (75.0%), src 3/7 (42.9%). */
const TICKET_A_FILE: TicketChunk["files"][number] = {
  path: "src/net/a.c",
  owned: 4,
  tier_sets: { "0": 3 },
  owned_by_signature: { "": [[9, 9]], "0": [[1, 4]] },
};
const TICKET_MAIN_FILE: TicketChunk["files"][number] = {
  path: "src/main.c",
  owned: 3,
  tier_sets: {},
  owned_by_signature: { "": [[1, 3]] },
};
const TICKET: TicketChunk = {
  stamp: "stamp-1",
  id: "PROJ-7",
  files: [TICKET_A_FILE, TICKET_MAIN_FILE],
};
/** Render the directory at `segments` (the root by default) under `query`.
 * Pass `index` to reuse one report across renders or to override its fields. */
function renderAt(query: string, { segments = [], index = buildIndex() }: RenderOptions = {}) {
  window.__OTTO_COV__ = index;
  window.location.hash = `#/coverage${segments.map((s) => `/${s}`).join("")}${
    query ? `?${query}` : ""
  }`;
  return render(<DirectoryPage index={index} segments={segments} />, { wrapper: Providers });
}
interface RenderOptions {
  segments?: string[];
  index?: IndexPayload;
}

/** Lines and Line % of one tree row (cells[0] is the name wrapper). */
function linesOf(rowId: string): { lines: string; pct: string } {
  const cells = screen.getByTestId(`tree-row-${rowId}`).children;
  return { lines: cells[1]?.textContent ?? "", pct: cells[2]?.textContent ?? "" };
}

beforeEach(() => {
  window.location.hash = "";
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  _resetForTests();
  window.location.hash = "";
  localStorage.clear();
  delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
});

describe("DirectoryPage: directory rows follow the active filter", () => {
  it("unfiltered: a directory row reads its whole-subtree rollup", () => {
    renderAt("");
    expect(linesOf("dir:src")).toMatchObject({ lines: "30/40" });
    expect(linesOf("dir:src/net")).toMatchObject({ lines: "10/20" });
  });

  it("a pinned ticket: every directory row counts only the ticket's lines", async () => {
    vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(TICKET);
    renderAt("ticket=PROJ-7");
    await screen.findByTestId("ticket-scope-banner");
    expect(linesOf("dir:src").lines).toBe("3/7");
    expect(linesOf("dir:src").pct).toContain("42.9%");
    expect(linesOf("dir:src/net").lines).toBe("3/4");
    expect(linesOf("dir:src/net").pct).toContain("75.0%");
    // The stats card above the tree says the same as the tree's own root row.
    expect(screen.getByTestId("stats-card").textContent).toContain("3/7");
  });

  it("a focused context: every directory row counts only that context's hit lines", () => {
    renderAt(`ctx=${encodeURIComponent(CTX_A)}`);
    expect(linesOf("dir:src").lines).toBe("24/40");
    expect(linesOf("dir:src/net").lines).toBe("4/20");
    expect(linesOf("dir:src/net").pct).toContain("20.0%");
  });

  it("a pinned product: every directory row counts only that product's hit lines", () => {
    renderAt("product=app");
    expect(linesOf("dir:src").lines).toBe("6/40");
    expect(linesOf("dir:src/net").lines).toBe("6/20");
  });

  it("a context and a product together: every directory row reads the context's lines", () => {
    renderAt(`ctx=${encodeURIComponent(CTX_A)}&product=app`);
    expect(linesOf("dir:src").lines).toBe("24/40");
    expect(linesOf("dir:src/net").lines).toBe("4/20");
  });

  it("hide asserted: every directory row drops the asserted-only lines", () => {
    renderAt("asserted=1");
    expect(linesOf("dir:src").lines).toBe("28/40");
    expect(linesOf("dir:src/net").lines).toBe("8/20");
  });

  // Every file has 4 branches. CTX_A's captures took 2 in a.c, 1 in b.c and 3 in
  // main.c; `app` took 3, 1 and 0. A directory adds its files up.
  // [pin, query, [a.c, b.c, main.c] Branch %, src/net n/total, src n/total,
  //  the report fields that differ from the fixture's]
  const BRANCH_PINS: [
    string,
    string,
    [string, string, string],
    string,
    string,
    Partial<IndexPayload>,
    [string, string] | undefined,
  ][] = [
    [
      "context",
      `ctx=${encodeURIComponent(CTX_A)}`,
      ["50.0%", "25.0%", "75.0%"],
      "3/8",
      "6/12",
      {},
      // a.c's own system column reads CTX_A's 3 of 10 lines; unit reads 0 of 10.
      ["30.0%", "0.0%"],
    ],
    [
      // The same label captured in system and unit: a context spanning tiers.
      "context spanning two tiers",
      `ctx=${encodeURIComponent(CTX_A)}`,
      ["50.0%", "25.0%", "75.0%"],
      "3/8",
      "6/12",
      { runs: [run(1, CTX_A, "system", "app"), run(2, CTX_A, "unit", "app")] },
      // Spanning tiers, it has no one tier column to fill: both decline.
      ["—", "—"],
    ],
    ["product", "product=app", ["75.0%", "25.0%", "0.0%"], "4/8", "4/12", {}, undefined],
    [
      "product, contexts off",
      "product=app",
      ["75.0%", "25.0%", "0.0%"],
      "4/8",
      "4/12",
      { breakdown: { contexts: false, products: true } },
      undefined,
    ],
    [
      "context and product",
      `ctx=${encodeURIComponent(CTX_A)}&product=app`,
      ["50.0%", "25.0%", "75.0%"],
      "3/8",
      "6/12",
      {},
      undefined,
    ],
  ];
  const branchCell = (rowId: string) =>
    screen.getByTestId(`tree-row-${rowId}`).children[3]?.textContent;
  it.each(BRANCH_PINS)("%s: a directory's branches are its files' added up", (...row) => {
    const [, query, files, net, src, overrides] = row;
    const index = { ...buildIndex(), ...overrides };
    const netPage = renderAt(query, { index, segments: ["src", "net"] });
    expect(branchCell("file:src/net/a.c")).toBe(files[0]);
    expect(branchCell("file:src/net/b.c")).toBe(files[1]);
    expect(screen.getByTestId("stats-row-ctx").children[2]?.textContent).toContain(net);
    netPage.unmount();
    renderAt(query, { index, segments: ["src"] });
    expect(branchCell("file:src/main.c")).toBe(files[2]);
    // src/net's own row in its parent reads what its page's card counted.
    const [netHit, netTotal] = net.split("/").map(Number);
    expect(branchCell("dir:src/net")).toBe(fmtPct(pct(netHit ?? 0, netTotal ?? 0)));
    expect(screen.getByTestId("stats-row-ctx").children[2]?.textContent).toContain(src);
  });

  // The pins whose per-tier columns are asserted: a.c's system and unit cells.
  const TIER_PINS = BRANCH_PINS.flatMap(([name, query, , , , overrides, tierCells]) =>
    tierCells === undefined ? [] : [[name, query, overrides, tierCells] as const],
  );
  it.each(TIER_PINS)("%s: a file's per-tier columns", (_name, query, overrides, tierCells) => {
    renderAt(query, { index: { ...buildIndex(), ...overrides }, segments: ["src", "net"] });
    expect(tierCellsOf("file:src/net/a.c")).toEqual({ system: tierCells[0], unit: tierCells[1] });
  });

  it("sorting by Line % under a filter orders directory rows by the filtered value", () => {
    // Unfiltered, src/net (50%) sorts below src/main.c (100%). Under CTX_B,
    // src/net reads 7/20 (35%) and main.c 0/20 (0%), so ascending puts
    // main.c first: the sort must read the same filtered number the row shows.
    renderAt(`ctx=${encodeURIComponent(CTX_B)}`);
    fireEvent.click(screen.getByTestId("tree-col-line"));
    expect(childOrder("dir:src", 2)).toEqual(["tree-row-file:src/main.c", "tree-row-dir:src/net"]);
  });

  it("a pinned ticket: the tree's tier columns show the ticket's own per-tier counts, as the stats card does", async () => {
    vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(TICKET_WITH_TIERS);
    renderAt("ticket=PROJ-7");
    await screen.findByTestId("ticket-scope-banner");
    const cells = screen.getByTestId("tree-row-dir:src/net").children;
    expect(cells[3]?.textContent).toBe("—"); // Branch %: a ticket owns lines, not branches
    expect(cells[4]?.textContent).toContain("50.0%"); // system: 2 of the ticket's 4 lines
    expect(cells[5]?.textContent).toContain("75.0%"); // unit: 3 of 4
  });
});

/** TICKET with a per-tier breakdown of each file's covered lines; one of
 * a.c's covered lines is asserted only (both tiers), so hiding asserted
 * coverage reads src/net 2/4. */
const TICKET_WITH_TIERS: TicketChunk = {
  ...TICKET,
  files: [
    {
      ...TICKET_A_FILE,
      tier_sets: { "0*+1*": 1, "0+1": 1, "1": 1 },
      owned_by_signature: { "0*+1*": [[1, 1]], "0+1": [[2, 2]], "1": [[3, 3]], "": [[9, 9]] },
    },
    TICKET_MAIN_FILE,
  ],
};

// The same directory, seen from two entry points: its row in its parent's
// tree, and the stats card on its own page. Under every pin they must say
// the same thing (one decision, two renderings).
// [pin, query, src/net's Lines under it ("—" where the pin declines it),
//  the card's summary row, whether the card lists per-tier rows]
const PINS: [string, string, string, string, boolean][] = [
  ["no pin", "", "10/20", "all", true],
  ["ticket", "ticket=PROJ-7", "3/4", "ticket", true],
  ["ticket, hide asserted", "ticket=PROJ-7&asserted=1", "2/4", "ticket", true],
  ["ticket and context", `ticket=PROJ-7&ctx=${encodeURIComponent(CTX_A)}`, "—", "ticket", false],
  ["ticket and product", "ticket=PROJ-7&product=app", "—", "ticket", false],
  ["context", `ctx=${encodeURIComponent(CTX_A)}`, "4/20", "ctx", false],
  ["context, hide asserted", `ctx=${encodeURIComponent(CTX_A)}&asserted=1`, "4/20", "ctx", false],
  // A bare product also leads the card with its own per-tier rows.
  ["product", "product=app", "6/20", "ctx", true],
  ["context and product", `ctx=${encodeURIComponent(CTX_A)}&product=app`, "4/20", "ctx", false],
  ["hide asserted", "asserted=1", "8/20", "all", true],
  // a.c: unit hit 4 of its lines, b.c none.
  ["tier unit", "tiers=unit", "4/20", "all", true],
  // CTX_A is a system context: the unit pin empties it, so it reads 0.
  ["tier unit, context A", `tiers=unit&ctx=${encodeURIComponent(CTX_A)}`, "0/20", "ctx", false],
  // Every one of the ticket's covered a.c lines has a unit hit.
  ["tier unit, ticket", "tiers=unit&ticket=PROJ-7", "3/4", "ticket", true],
  // A ticket with a context stays declined on both sides under a tier pin.
  [
    "tier unit, ticket and context",
    `tiers=unit&ticket=PROJ-7&ctx=${encodeURIComponent(CTX_A)}`,
    "—",
    "ticket",
    false,
  ],
];

const TIERS = ["system", "unit"] as const;

/** Each tier column's text in one tree row (cells 4.. follow Lines, Line %, Branch %). */
function tierCellsOf(rowId: string): Record<string, string> {
  const cells = screen.getByTestId(`tree-row-${rowId}`).children;
  return Object.fromEntries(
    TIERS.map((t, i) => {
      const cell = cells[4 + i];
      if (!cell) throw new Error(`tree row ${rowId} has no tier cell for ${t}`);
      return [t, cell.textContent ?? ""];
    }),
  );
}

describe("DirectoryPage: a directory's tree row agrees with its own page's stats card", () => {
  it.each(PINS)("%s", async (_name, query, expected, summaryKey, hasTierRows) => {
    vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(TICKET_WITH_TIERS);
    const index = buildIndex();
    const ticketPinned = query.includes("ticket=");

    const parent = renderAt(query, { index, segments: ["src"] });
    if (ticketPinned) await screen.findByTestId("ticket-scope-banner");
    const row = linesOf("dir:src/net");
    const tierCells = tierCellsOf("dir:src/net");
    parent.unmount();

    renderAt(query, { index, segments: ["src", "net"] });
    if (ticketPinned) await screen.findByTestId("ticket-scope-banner");
    // The card's Line column (cells: label, Line, Branch, Decision).
    const cardLine = (key: string): string | null =>
      screen.queryByTestId(`stats-row-${key}`)?.children[1]?.textContent ?? null;

    expect(row.lines).toBe(expected);
    // A declined figure is "—" in the tree and "no data" on the card.
    const summary = cardLine(summaryKey) ?? "";
    expect(summary).toContain(expected === "—" ? "no data" : expected);
    expect(summary.startsWith(row.pct === "—" ? "no data" : row.pct)).toBe(true);
    // Per-tier rows: present exactly where expected, each Line equal to the tree's tier column.
    const tierLines = TIERS.map((tier) => cardLine(tier));
    expect(tierLines.map((l) => l !== null)).toEqual(TIERS.map(() => hasTierRows));
    const disagreeing = TIERS.filter((tier, i) => {
      const line = tierLines[i];
      const text = tierCells[tier];
      if (text === undefined) throw new Error(`no tree cell for tier ${tier}`);
      const cell = text === "—" ? "no data" : text;
      return line !== null && line !== undefined && !line.startsWith(cell);
    });
    expect(disagreeing).toEqual([]);
  });
});

describe("DirectoryPage: a tier the pin leaves out is dimmed, never hidden", () => {
  const EXCLUDED = "excluded by tier pin: not counted in Line %";

  it("an unselected tier's cell and card row keep their real value under the excluded title", () => {
    renderAt("tiers=unit");
    const cells = screen.getByTestId("tree-row-dir:src/net").children;
    // System is not selected: its column still reads its own 8 of 20 lines.
    const system = cells[4]?.querySelector(`[title="${EXCLUDED}"]`);
    expect(system?.textContent).toContain("40.0%");
    expect(cells[5]?.querySelector("[title]")).toBeNull();
    const card = screen.getByTestId("stats-row-system");
    expect(card.getAttribute("title")).toBe(EXCLUDED);
    expect(screen.getByTestId("stats-row-unit").getAttribute("title")).toBeNull();
    expect(screen.getByTestId("stats-row-all").textContent).toContain("Selected tiers");
  });

  it("an excluded column still sorts by its real value", () => {
    // Under {unit}, System % reads main.c 100% and src/net 40%: ascending
    // puts src/net first, as it would unpinned.
    renderAt("tiers=unit");
    fireEvent.click(screen.getByTestId("tree-col-tier:system"));
    expect(childOrder("dir:src", 2)).toEqual(["tree-row-dir:src/net", "tree-row-file:src/main.c"]);
    fireEvent.click(screen.getByTestId("tree-col-tier:system"));
    expect(childOrder("dir:src", 2)).toEqual(["tree-row-file:src/main.c", "tree-row-dir:src/net"]);
  });
});

/** The aria-level-`level` rows under `parentRowId`, in display order. */
function childOrder(parentRowId: string, level: number): (string | null)[] {
  const group = screen
    .getByTestId(`tree-row-${parentRowId}`)
    .parentElement?.querySelector('[role="group"]');
  if (!group) throw new Error(`${parentRowId} is not expanded`);
  return within(group as HTMLElement)
    .getAllByRole("treeitem")
    .filter((el) => el.getAttribute("aria-level") === String(level))
    .map((el) => el.getAttribute("data-testid"));
}

describe("DirectoryPage: every column sorts by the value its cells show", () => {
  it("hide asserted: Line % sorts by the coverage left once asserted lines are hidden", () => {
    // a.c 8/10 (80%) with 6 asserted-only lines reads 2/10 (20%) under hide
    // asserted; b.c 5/10 (50%) has none. Unfiltered ascending puts b.c first;
    // the filtered sort must put a.c first.
    const index = buildIndex();
    const net = index.tree.dirs[0]?.dirs[0];
    const [a, b] = net?.files ?? [];
    if (!a || !b) throw new Error("fixture lost src/net's files");
    a.stats = fileStats({
      total: 10,
      hit: 8,
      system: 8,
      unit: 0,
      asserted: 6,
      ctx: {},
      app: 0,
    });
    b.stats = fileStats({ total: 10, hit: 5, system: 5, unit: 0, ctx: {}, app: 0 });
    window.__OTTO_COV__ = index;
    window.location.hash = "#/coverage?asserted=1";
    render(<DirectoryPage index={index} segments={[]} />, { wrapper: Providers });
    fireEvent.click(screen.getByTestId("tree-col-line"));
    expect(childOrder("dir:src/net", 3)).toEqual([
      "tree-row-file:src/net/a.c",
      "tree-row-file:src/net/b.c",
    ]);
  });

  it("a declined Lines column (ticket and context) does not reorder rows by hidden totals", async () => {
    vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(TICKET);
    renderAt(`ticket=PROJ-7&ctx=${encodeURIComponent(CTX_A)}`);
    await screen.findByTestId("ticket-scope-banner");
    // Hidden ticket totals: src/net 4, main.c 3. Ascending by those would put
    // main.c first; declined cells must keep the unsorted order both ways.
    const before = childOrder("dir:src", 2);
    expect(before).toEqual(["tree-row-dir:src/net", "tree-row-file:src/main.c"]);
    fireEvent.click(screen.getByTestId("tree-col-lines"));
    expect(childOrder("dir:src", 2)).toEqual(before);
    fireEvent.click(screen.getByTestId("tree-col-lines"));
    expect(childOrder("dir:src", 2)).toEqual(before);
  });
});
