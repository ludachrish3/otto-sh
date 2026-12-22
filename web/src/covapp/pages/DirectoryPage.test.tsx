// DirectoryPage (Task 4 brief) built on ui/TreeView + Task 3's AppShell/
// StatsCard. Fixtures come from ../testUtils (Task 4's testUtils migration).
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as dataModule from "../data";
import { _resetForTests, StampMismatchError } from "../data";
import { emptyStats } from "../stats";
import { makeIndex, Providers, tierSetsFor } from "../testUtils";
import type { DirNode, IndexPayload, RunJson, TicketChunk } from "../types";
import { DirectoryPage } from "./DirectoryPage";

function renderPage(props: { index: IndexPayload; segments: string[] }) {
  return render(<DirectoryPage {...props} />, { wrapper: Providers });
}

const RUNS: RunJson[] = [
  {
    id: 1,
    tier: "system",
    label: "router-a (system bed)",
    source: "run",
    run_dir: "",
    board: "stm32h7-rev3",
    host: "host-1",
    product: "",
    labs: ["lab-1", "lab-2"],
    captured_at: "2026-07-21T09:00:00Z",
    captured_at_display: "2026-07-21 09:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "abc123",
    dirty_remap: false,
    aging: false,
  },
  {
    id: 2,
    tier: "unit",
    label: "unit harvest",
    source: "run",
    run_dir: "",
    board: "host",
    host: "host-2",
    product: "",
    labs: [],
    captured_at: "2026-07-22T09:00:00Z",
    captured_at_display: "2026-07-22 09:00 UTC",
    tester: { name: "M. Reyes" },
    ticket: "FW-1188",
    note: null,
    base_commit: "def456",
    dirty_remap: true,
    aging: true,
  },
];

function buildTree(): DirNode {
  const mainStats = emptyStats({
    lines: {
      tier_sets: { "0": 3, "1": 5, "0+1": 7 },
      total: 20,
      hit: 15,
      per_tier: { system: 10, unit: 12 },
      asserted_per_tier: {},
      asserted_only: 0,
      ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 6 }),
      product_tier_sets: tierSetsFor({ app: 8 }),
    },
    branches: {
      tier_sets: { "0": 1, "1": 2, "0+1": 2 },
      total: 8,
      hit: 5,
      per_tier: { system: 3, unit: 4 },
      // Branches the context took (2) and the product took (3) differ too.
      ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 2 }),
      product_tier_sets: tierSetsFor({ app: 3 }),
    },
    flags: { stale: 2, aging: 1, excluded: 3 },
    // Deliberately DIFFERENT numbers (6 for the context, 8 for the product)
    // so a row reading the wrong map cannot coincidentally pass — the
    // product-scope cases below key on exactly that. A label determines its
    // product, so a context ∧ product pin reads the context's own count.
    ctx_lines: { "router-a (system bed)": 6 },
    product_lines: { app: 8 },
  });
  const utilStats = emptyStats({
    lines: {
      tier_sets: { "0+1": 5 },
      total: 5,
      hit: 5,
      per_tier: { system: 5, unit: 5 },
      asserted_per_tier: {},
      asserted_only: 0,
      ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 5 }),
    },
    branches: {
      tier_sets: { "0+1": 2 },
      total: 2,
      hit: 2,
      per_tier: { system: 2, unit: 2 },
      ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 1 }),
    },
    ctx_lines: { "router-a (system bed)": 5 },
  });
  const srcStats = emptyStats({
    lines: {
      tier_sets: { "0": 3, "1": 5, "0+1": 12 },
      total: 25,
      hit: 20,
      per_tier: { system: 15, unit: 17 },
      asserted_per_tier: {},
      asserted_only: 0,
      ctx_product_tier_sets: {},
      ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 11 }),
      product_tier_sets: tierSetsFor({ app: 15 }),
    },
    branches: {
      tier_sets: { "0": 1, "1": 2, "0+1": 4 },
      total: 10,
      hit: 7,
      per_tier: { system: 5, unit: 6 },
      ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 3 }),
      product_tier_sets: tierSetsFor({ app: 3 }),
    },
    flags: { stale: 2, aging: 1, excluded: 3 },
    ctx_lines: { "router-a (system bed)": 11 },
    product_lines: { app: 15 },
  });
  return {
    name: "acme-fw",
    dirs: [
      {
        name: "src",
        dirs: [],
        files: [
          { name: "main.c", path: "src/main.c", chunk: "src_main.c", stats: mainStats },
          { name: "util.c", path: "src/util.c", chunk: "src_util.c", stats: utilStats },
        ],
        stats: srcStats,
      },
    ],
    files: [],
    stats: srcStats,
  };
}

function buildIndex(overrides: Partial<IndexPayload> = {}): IndexPayload {
  return makeIndex({
    report_title: "acme-fw",
    tier_order: ["system", "unit"],
    tier_labels: { system: "System (e2e)", unit: "Unit" },
    tier_colors: { system: "green", unit: "blue" },
    total_lines: 25,
    runs: RUNS,
    tree: buildTree(),
    ...overrides,
  });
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

describe("DirectoryPage", () => {
  it("renders rollup numbers, meta line, and title at the project root", () => {
    const index = buildIndex();
    renderPage({ index, segments: [] });

    expect(screen.getByText("acme-fw", { selector: "h1" })).toBeTruthy();
    const meta = screen.getByTestId("page-meta").textContent ?? "";
    // Labelled fragment, not a bare digit: this meta line also renders the
    // generated_at timestamp, whose "2026" satisfied the old `toContain("2")`
    // unconditionally — gate no-bare-digit-textcontent.
    expect(meta).toMatch(/^2 covered files/u); // main.c + util.c, recursive
    expect(meta).toContain(index.generated_at);
    expect(meta).toContain(index.otto_version);

    const allRow = screen.getByTestId("stats-row-all");
    expect(allRow.textContent).toContain("80.0%"); // 20/25 lines
    expect(allRow.textContent).toContain("20/25");
  });

  it("renders one tier column per tier_order entry, in tier_order's order", () => {
    const index = buildIndex({ tier_order: ["unit", "system"] });
    renderPage({ index, segments: [] });

    const tierCols = Array.from(document.querySelectorAll('[data-testid^="tree-col-tier:"]')).map(
      (el) => el.getAttribute("data-testid"),
    );
    expect(tierCols).toEqual(["tree-col-tier:unit", "tree-col-tier:system"]);
  });

  it("renders with no tier columns and no per-tier stats rows when tier_order is empty", () => {
    const index = buildIndex({ tier_order: [], tier_labels: {}, tier_colors: {} });
    renderPage({ index, segments: [] });

    expect(document.querySelectorAll('[data-testid^="tree-col-tier:"]').length).toBe(0);
    expect(screen.getByTestId("stats-row-all")).toBeTruthy();
    expect(screen.queryByTestId("stats-row-system")).toBeNull();
    expect(screen.getByTestId("tree-col-name")).toBeTruthy();
  });

  it("renders flag pills only for counts > 0, per row", () => {
    const index = buildIndex();
    renderPage({ index, segments: [] });

    const mainRow = screen.getByTestId("tree-row-file:src/main.c");
    expect(mainRow.textContent).toContain("2 stale");
    expect(mainRow.textContent).toContain("1 aging");
    expect(mainRow.textContent).toContain("3 excl");

    const utilRow = screen.getByTestId("tree-row-file:src/util.c");
    expect(utilRow.textContent).not.toContain("stale");
    expect(utilRow.textContent).not.toContain("aging");
    expect(utilRow.textContent).not.toContain("excl");
  });

  it("drills into segments ['src']: re-scoped crumbs, title, stats scope, and rows", () => {
    const index = buildIndex();
    renderPage({ index, segments: ["src"] });

    expect(screen.getByText("src/", { selector: "h1" })).toBeTruthy();

    const crumbs = screen.getByTestId("breadcrumbs");
    expect(within(crumbs).getByText("acme-fw").getAttribute("href")).toBe("#/coverage");
    expect(within(crumbs).getByText("src").getAttribute("aria-current")).toBe("page");

    expect(screen.getByTestId("stats-card").textContent).toContain("src/");

    // Files directly under src show as top-level rows; "src" itself is not
    // shown as a row (we're already viewing inside it).
    expect(screen.getByTestId("tree-row-file:src/main.c")).toBeTruthy();
    expect(screen.getByTestId("tree-row-file:src/util.c")).toBeTruthy();
    expect(screen.queryByTestId("tree-row-dir:src")).toBeNull();
  });

  it("shows the runs disclosure (collapsed) only at the project root", () => {
    const index = buildIndex();
    const { unmount } = renderPage({ index, segments: [] });
    const disclosure = screen.getByTestId("runs-disclosure");
    expect(disclosure.textContent).toContain("Runs & captures (2)"); // titled run count
    const toggle = within(disclosure).getByRole("button");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    unmount();

    renderPage({ index, segments: ["src"] });
    expect(screen.queryByTestId("runs-disclosure")).toBeNull();
  });

  // #895: the runs table renders the Python-formatted capture time, not the
  // raw ISO string that wrapped mid-date.
  it("the runs table shows each run's formatted capture time, never the raw ISO", () => {
    const index = buildIndex();
    renderPage({ index, segments: [] });
    fireEvent.click(within(screen.getByTestId("runs-disclosure")).getByRole("button"));
    const row = screen.getByTestId("run-row-1");
    expect(row.textContent).toContain("2026-07-21 09:00 UTC");
    expect(row.textContent).not.toContain("T09:00:00Z");
  });

  it("clicking a directory name navigates to #/coverage/<path>", () => {
    const index = buildIndex();
    renderPage({ index, segments: [] });
    fireEvent.click(screen.getByTestId("name-dir:src"));
    expect(window.location.hash).toBe("#/coverage/src");
  });

  it("clicking a file name navigates to #/coverage/<FileNode.path>", () => {
    const index = buildIndex();
    renderPage({ index, segments: ["src"] });
    fireEvent.click(screen.getByTestId("name-file:src/main.c"));
    expect(window.location.hash).toBe("#/coverage/src/main.c");
  });

  // Regression: a raw "%"/"#" in a display name is legal (real filenames
  // like "100%.c" exist) but "%"/"#" are reserved in a URI fragment.
  // onNavigate must `encodeURIComponent` each path segment before writing
  // the hash, symmetric with App.tsx's `segmentsFromWildcard`, which
  // `decodeURIComponent`s each segment on the way back in — otherwise the
  // next render throws `URIError` with no error boundary to catch it.
  it("encodes a file name containing '%' so the emitted hash round-trips via decodeURIComponent", () => {
    const index = buildIndex({
      tree: {
        name: "acme-fw",
        dirs: [],
        files: [{ name: "100%.c", path: "100%.c", chunk: "100_.c", stats: emptyStats() }],
        stats: emptyStats(),
      },
    });
    renderPage({ index, segments: [] });
    fireEvent.click(screen.getByTestId("name-file:100%.c"));

    const hash = window.location.hash;
    expect(hash).toBe("#/coverage/100%25.c");
    expect(decodeURIComponent(hash.slice("#/coverage/".length))).toBe("100%.c");
  });

  it("encodes a directory name containing '#' so the emitted hash round-trips via decodeURIComponent", () => {
    const index = buildIndex({
      tree: {
        name: "acme-fw",
        dirs: [{ name: "notes#1", dirs: [], files: [], stats: emptyStats() }],
        files: [],
        stats: emptyStats(),
      },
    });
    renderPage({ index, segments: [] });
    fireEvent.click(screen.getByTestId("name-dir:notes#1"));

    const hash = window.location.hash;
    expect(hash).toBe("#/coverage/notes%231");
    expect(decodeURIComponent(hash.slice("#/coverage/".length))).toBe("notes#1");
  });

  describe("under focus", () => {
    function renderFocused(ctxLabel: string, segments: string[] = []) {
      const index = buildIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage${
        segments.length > 0 ? `/${segments.join("/")}` : ""
      }?ctx=${encodeURIComponent(ctxLabel)}`;
      renderPage({ index, segments });
      return index;
    }

    // Column order (buildColumns): [name, lines, line%, branch%, tier:system,
    // tier:unit, flags] — `row.children[0]` is the name wrapper, so data
    // cells start at index 1 in that same order.
    it("Lines/Line % recompute from lines.ctx_tier_sets, the focused tier mirrors it, other tiers read 0.0%, Branch % is the context's branches over all 8", () => {
      renderFocused("router-a (system bed)");

      const mainRow = screen.getByTestId("tree-row-file:src/main.c");
      const cells = mainRow.children;
      expect(cells[1].textContent).toBe("6/20");
      expect(cells[2].textContent).toContain("30.0%");
      expect(cells[3].textContent).toContain("25.0%"); // 2 of main.c's 8 branches
      expect(cells[4].textContent).toContain("30.0%"); // tier:system (the focused context's tier)
      expect(cells[5].textContent).toContain("0.0%"); // tier:unit (not the focused context's tier)
    });

    it("recomputes per row, not just once (util.c differs from main.c)", () => {
      renderFocused("router-a (system bed)");
      const utilRow = screen.getByTestId("tree-row-file:src/util.c");
      const cells = utilRow.children;
      expect(cells[1].textContent).toBe("5/5");
      expect(cells[2].textContent).toContain("100.0%");
    });

    it("the stats card shows the single focused Context row (scope, header, fractions, branch, muted decision)", () => {
      renderFocused("router-a (system bed)", ["src"]);

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: router-a (system bed)");
      expect(card.textContent).toContain("Context");
      expect(card.textContent).not.toContain("Tier");

      const row = screen.getByTestId("stats-row-ctx");
      expect(row.textContent).toContain("router-a (system bed)");
      expect(row.textContent).toContain("11/25");
      expect(row.textContent).toContain("44.0%");
      expect(row.textContent).toContain("30.0%"); // 3 of src's 10 branches
      expect(row.textContent?.match(/no data/gu)?.length).toBe(1); // decision
    });

    it("shows the app-bar focus chip while focused", () => {
      renderFocused("router-a (system bed)");
      expect(screen.getByTestId("focus-chip").textContent).toContain("router-a (system bed)");
    });

    it("a context the tier pin empties stays focused and reads 0, never the unscoped tree", () => {
      // router-a's only capture is system; pinning unit leaves it no member run.
      const index = buildIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage/src?ctx=${encodeURIComponent("router-a (system bed)")}&tiers=unit`;
      renderPage({ index, segments: ["src"] });
      const cells = screen.getByTestId("tree-row-file:src/main.c").children;
      expect(cells[1].textContent).toBe("0/20");
      // The scope line names both pins: the context stays, and the tier
      // selection that empties it is never silent.
      expect(screen.getByTestId("stats-card").textContent).toContain(
        "focused: router-a (system bed) · tiers: Unit",
      );
      expect(screen.getByTestId("stats-row-ctx").textContent).toContain("0/25");
    });

    it("a row with no ctx_lines entry for the focused context reads 0, not a crash", () => {
      // "unit harvest" never appears in any node's ctx_lines fixture above.
      renderFocused("unit harvest");
      const mainRow = screen.getByTestId("tree-row-file:src/main.c");
      expect(mainRow.children[1].textContent).toBe("0/20");
      expect(mainRow.children[2].textContent).toContain("0.0%");
    });
  });

  // Per-product spec §10: a pinned product narrows the numerator exactly the
  // way a focused context does, and composes with one.
  describe("under a product pin", () => {
    function renderProductPinned(query: string, segments: string[] = []) {
      // Run 1 ("router-a (system bed)", tier system) is the only `app` run —
      // run 2 stays productless, so the pin is a strict narrowing.
      const index = buildIndex({
        products: ["app"],
        runs: RUNS.map((run) => (run.id === 1 ? { ...run, product: "app" } : run)),
      });
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage${
        segments.length > 0 ? `/${segments.join("/")}` : ""
      }?${query}`;
      renderPage({ index, segments });
      return index;
    }

    it('Lines/Line % come from product_lines; tier cells are the product\'s own, "—" where it has no runs', () => {
      renderProductPinned("product=app");
      const cells = screen.getByTestId("tree-row-file:src/main.c").children;
      expect(cells[1].textContent).toBe("8/20"); // product_lines.app, NOT ctx_lines (6)
      expect(cells[2].textContent).toContain("40.0%");
      expect(cells[3].textContent).toContain("37.5%"); // branch: the product's 3 of 8
      // `app`'s only run is in system: its own figure there (product_tier_sets
      // reads 8 of 20 hits in tier 0), "—" in unit where it has no run —
      // never a fabricated "0.0%".
      expect(cells[4].textContent).toContain("40.0%"); // tier:system
      expect(cells[5].textContent).toBe("—"); // tier:unit
    });

    it("a context ∧ product scope still mirrors its own tier column (0.0% elsewhere)", () => {
      // The single-tier case is unchanged by the tier-spanning decline
      // above: this scope belongs to exactly one tier, so that column has a
      // real number to mirror.
      renderProductPinned(`ctx=${encodeURIComponent("router-a (system bed)")}&product=app`);
      const cells = screen.getByTestId("tree-row-file:src/main.c").children;
      expect(cells[4].textContent).toContain("30.0%"); // tier:system — 6/20
      expect(cells[5].textContent).toContain("0.0%"); // tier:unit
      expect(cells[3].textContent).toContain("25.0%"); // the context's 2 of 8 branches
    });

    it("a context ∧ product pin reads the context's own count and names both halves", () => {
      renderProductPinned(`ctx=${encodeURIComponent("router-a (system bed)")}&product=app`, [
        "src",
      ]);
      const cells = screen.getByTestId("tree-row-file:src/main.c").children;
      expect(cells[1].textContent).toBe("6/20"); // the context's count, not the product's 8

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: router-a (system bed) · app");
      expect(card.textContent).toContain("Context · Product");
      expect(screen.getByTestId("stats-row-ctx").textContent).toContain("11/25"); // src's context count
    });

    it("the stats card heads its key column 'Product' and reads the node's product rollup", () => {
      renderProductPinned("product=app", ["src"]);
      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: app");
      expect(card.textContent).toContain("Product");
      expect(screen.getByTestId("stats-row-ctx").textContent).toContain("15/25");
      // The product's own tier rows lead the summary: system real, unit "—".
      expect(screen.getByTestId("stats-row-system").textContent).toContain("15/25");
      expect(screen.getByTestId("stats-row-unit").textContent).not.toContain("/25");
    });
  });

  // Task 12: `?ticket=<id>` — the denominator filter. Fixture deliberately
  // gives the ticket a STRICT SUBSET of lines (3 of main.c's 20) in a
  // STRICT SUBSET of files (main.c only — util.c and vendor/z.c are never
  // touched at all) so hiding/recompute assertions can actually fail
  // against a broken (e.g. no-op) implementation — a fixture where the
  // ticket owned everything couldn't distinguish "scoped" from "unscoped".
  describe("under ticket scope", () => {
    function buildTicketTree(): DirNode {
      const mainStats = emptyStats({
        lines: {
          tier_sets: { "0": 3, "1": 5, "0+1": 7 },
          total: 20,
          hit: 15,
          per_tier: { system: 10, unit: 12 },
          asserted_per_tier: {},
          asserted_only: 0,
          ctx_tier_sets: tierSetsFor({ "router-a (system bed)": 10 }),
        },
        // Deliberately LARGER than the ticket's scoped total (3, per
        // `makeTicketChunk` below) — the fix-round-1 review's exact probe:
        // a naive composed row divides this whole-file ctx count (10) by
        // the ticket-scoped total (3), producing a visibly-impossible
        // "333.3%" instead of an honest decline.
        ctx_lines: { "router-a (system bed)": 10 },
      });
      const utilStats = emptyStats({
        lines: {
          tier_sets: { "0+1": 5 },
          total: 5,
          hit: 5,
          per_tier: { system: 5, unit: 5 },
          asserted_per_tier: {},
          asserted_only: 0,
        },
      });
      const zStats = emptyStats({
        lines: {
          tier_sets: { "0+1": 4 },
          total: 8,
          hit: 4,
          per_tier: { system: 4, unit: 4 },
          asserted_per_tier: {},
          asserted_only: 0,
        },
      });
      return {
        name: "acme-fw",
        dirs: [
          {
            name: "src",
            dirs: [],
            files: [
              { name: "main.c", path: "src/main.c", chunk: "src_main.c", stats: mainStats },
              { name: "util.c", path: "src/util.c", chunk: "src_util.c", stats: utilStats },
            ],
            stats: emptyStats({
              lines: {
                tier_sets: { "0": 3, "1": 5, "0+1": 12 },
                total: 25,
                hit: 20,
                per_tier: { system: 15, unit: 17 },
                asserted_per_tier: {},
                asserted_only: 0,
              },
            }),
          },
          {
            name: "vendor",
            dirs: [],
            files: [{ name: "z.c", path: "vendor/z.c", chunk: "vendor_z.c", stats: zStats }],
            stats: emptyStats({
              lines: {
                tier_sets: { "0+1": 4 },
                total: 8,
                hit: 4,
                per_tier: { system: 4, unit: 4 },
                asserted_per_tier: {},
                asserted_only: 0,
              },
            }),
          },
        ],
        files: [],
        stats: emptyStats({
          lines: {
            tier_sets: { "0": 3, "1": 5, "0+1": 16 },
            total: 33,
            hit: 24,
            per_tier: { system: 19, unit: 21 },
            asserted_per_tier: {},
            asserted_only: 0,
          },
        }),
      };
    }

    function buildTicketIndex(overrides: Partial<IndexPayload> = {}): IndexPayload {
      return buildIndex({
        tree: buildTicketTree(),
        tickets: [
          {
            id: "PROJ-1",
            url: null,
            owned: 3,
            covered: 2,
            uncovered: 1,
            per_tier: {},
            asserted: {},
            tier_sets: {},
            chunk: "PROJ-1",
          },
        ],
        ...overrides,
      });
    }

    function makeTicketChunk(overrides: Partial<TicketChunk> = {}): TicketChunk {
      return {
        stamp: "stamp-1",
        id: "PROJ-1",
        files: [
          {
            path: "src/main.c",
            owned: 3,
            tier_sets: { "0": 2 },
            owned_by_signature: { "": [[3, 3]], "0": [[1, 2]] },
          },
        ],
        ...overrides,
      };
    }

    function renderPinned(index: IndexPayload, segments: string[] = []) {
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage${
        segments.length > 0 ? `/${segments.join("/")}` : ""
      }?ticket=PROJ-1`;
      return renderPage({ index, segments });
    }

    // Regression: the shared keyColumnLabel helper was wired up with
    // `focusedContext !== null`, but every page derives focusedContext from
    // `Array.prototype.find`, which yields UNDEFINED — so the check was
    // always true and a ticket-only view claimed a context was focused too.
    // The helper's own unit test could not catch this; it lives in the
    // wiring, so it has to be asserted through a rendered page.
    it("heads the key column 'Ticket' when a ticket is pinned and NO context is focused", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      renderPinned(buildTicketIndex());
      await screen.findByTestId("ticket-scope-banner");

      const header = document.querySelector("thead th");
      expect(header?.textContent).toBe("Ticket");
    });

    it("shows a loading state before the ticket chunk resolves", () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockReturnValue(new Promise(() => {}));
      renderPinned(buildTicketIndex());
      expect(screen.getByTestId("ticket-scope-loading")).toBeTruthy();
    });

    it("hides files/dirs the ticket never touched, keeping only the participating file", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      renderPinned(buildTicketIndex());

      expect(await screen.findByTestId("tree-row-file:src/main.c")).toBeTruthy();
      expect(screen.queryByTestId("tree-row-file:src/util.c")).toBeNull();
      expect(screen.queryByTestId("tree-row-dir:vendor")).toBeNull();
    });

    it("recomputes the row's line count/percent against the ticket's own lines, never the file's whole total", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      renderPinned(buildTicketIndex());

      const mainRow = await screen.findByTestId("tree-row-file:src/main.c");
      const cells = mainRow.children;
      expect(cells[1].textContent).toBe("2/3"); // NOT "15/20"
      expect(cells[2].textContent).toContain("66.7%"); // 2/3, not 75.0% (15/20)
    });

    it("Branch % reads 'no data' (not tracked per ticket); per-tier columns read the ticket's own per-tier lines, never the whole file's", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(
        makeTicketChunk({
          files: [
            {
              path: "src/main.c",
              owned: 3,
              tier_sets: { "0+1": 1, "1": 1 },
              owned_by_signature: { "0+1": [[1, 1]], "1": [[2, 2]], "": [[3, 3]] },
            },
          ],
        }),
      );
      renderPinned(buildTicketIndex());

      const mainRow = await screen.findByTestId("tree-row-file:src/main.c");
      const cells = mainRow.children;
      expect(cells[3].textContent).toBe("—"); // branch
      expect(cells[4].textContent).toContain("33.3%"); // tier:system, 1 of the ticket's 3 lines (whole file: 50.0%)
      expect(cells[5].textContent).toContain("66.7%"); // tier:unit, 2 of 3 (whole file: 60.0%)
    });

    it("shows a hidden-count banner naming how many files were hidden and that a ticket is pinned — never silent", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      renderPinned(buildTicketIndex());

      const banner = await screen.findByTestId("ticket-scope-banner");
      expect(banner.textContent).toContain("2 files hidden"); // util.c + vendor/z.c
      expect(banner.textContent).toContain("1 ticket pinned");
    });

    // Fix round 1 (Minor): "1 files hidden" has no singular form.
    it("pluralizes the hidden-count banner correctly for exactly one hidden file", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(
        makeTicketChunk({
          files: [
            {
              path: "src/main.c",
              owned: 3,
              tier_sets: { "0": 2 },
              owned_by_signature: { "": [[3, 3]], "0": [[1, 2]] },
            },
            {
              path: "src/util.c",
              owned: 5,
              tier_sets: { "0": 5 },
              owned_by_signature: { "0": [[1, 5]] },
            },
          ],
        }),
      );
      renderPinned(buildTicketIndex());

      // Only vendor/z.c is hidden now (main.c and util.c are both owned).
      const banner = await screen.findByTestId("ticket-scope-banner");
      expect(banner.textContent).toContain("1 file hidden");
      expect(banner.textContent).not.toContain("1 files hidden");
    });

    it("the stats card shows a single ticket-scoped row using the recomputed (not whole-project) total", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      renderPinned(buildTicketIndex());

      await screen.findByTestId("tree-row-file:src/main.c");
      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("ticket: PROJ-1");

      const row = screen.getByTestId("stats-row-ticket");
      expect(row.textContent).toContain("PROJ-1");
      expect(row.textContent).toContain("2/3");
      expect(row.textContent?.match(/no data/gu)?.length).toBe(2); // branch + decision
    });

    it("shows the app-bar ticket chip while pinned", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      renderPinned(buildTicketIndex());
      await screen.findByTestId("tree-row-file:src/main.c");
      expect(screen.getByTestId("ticket-chip").textContent).toContain("PROJ-1");
    });

    // Fix round 1 (task-12-report.md, IMPORTANT): a reviewer probe found
    // this composed case rendering "10/3" / "333.3%" — the ctx numerator
    // (10, whole-file `ctx_lines`) divided by the ticket-scoped denominator
    // (3) — a plausible-looking but impossible-to-be-true number. There is
    // no per-line ticket+run cross-tab at tree granularity to compute this
    // correctly, so it must decline honestly (NaCell, "—") instead, exactly
    // like Branch % already does for the identical "not tracked at this
    // granularity" reason. Contrast FilePage's OWN composed row (unchanged
    // by this fix), which recomputes exactly because it has full per-line
    // data for the one file it's showing.
    it("composes with ctx: declines Lines/Line%/per-tier honestly (NaCell) rather than showing a wrong percentage", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      const index = buildTicketIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage?ticket=PROJ-1&ctx=${encodeURIComponent("router-a (system bed)")}`;
      renderPage({ index, segments: [] });

      const mainRow = await screen.findByTestId("tree-row-file:src/main.c");
      const cells = mainRow.children;
      // ctx_lines["router-a (system bed)"] = 10 (fixture) over the
      // ticket-scoped total of 3 — the exact case that used to read
      // "10/3" / "333.3%".
      expect(cells[1].textContent).toBe("—"); // lines
      expect(cells[2].textContent).toBe("—"); // line %
      expect(cells[3].textContent).toBe("—"); // branch % (already declined pre-fix)
      expect(cells[4].textContent).toBe("—"); // tier:system
      expect(cells[5].textContent).toBe("—"); // tier:unit
      expect(mainRow.textContent).not.toContain("333.3");
      expect(mainRow.textContent).not.toContain("10/3");
      expect(screen.getByTestId("focus-chip")).toBeTruthy();
      expect(screen.getByTestId("ticket-chip")).toBeTruthy();
    });

    it("composes with ctx: the StatsCard's composed row also declines the Line cell honestly, not a wrong percentage", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      const index = buildTicketIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = `#/coverage?ticket=PROJ-1&ctx=${encodeURIComponent("router-a (system bed)")}`;
      renderPage({ index, segments: [] });

      await screen.findByTestId("tree-row-file:src/main.c");
      const row = screen.getByTestId("stats-row-ticket");
      expect(row.textContent).toContain("PROJ-1");
      expect(row.textContent).toContain("router-a (system bed)");
      expect(row.textContent).not.toContain("333.3");
      // Line + Branch + Decision all decline — none of the three has a
      // commensurable numerator/denominator pair at this granularity.
      expect(row.textContent?.match(/no data/gu)?.length).toBe(3);
    });

    it("returns null from scopeTreeToTicket cleanly: a ticket that touches nothing in view hides every file", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(
        makeTicketChunk({
          files: [
            {
              path: "somewhere/else.c",
              owned: 4,
              tier_sets: { "0": 1 },
              owned_by_signature: { "": [[2, 4]], "0": [[1, 1]] },
            },
          ],
        }),
      );
      renderPinned(
        buildTicketIndex({
          tickets: [
            {
              id: "PROJ-1",
              url: null,
              owned: 4,
              covered: 1,
              uncovered: 3,
              per_tier: {},
              asserted: {},
              tier_sets: {},
              chunk: "PROJ-1",
            },
          ],
        }),
      );

      const banner = await screen.findByTestId("ticket-scope-banner");
      expect(banner.textContent).toContain("3 files hidden"); // main.c, util.c, z.c — all of them
      expect(screen.queryByTestId("tree-row-file:src/main.c")).toBeNull();
      expect(screen.queryByTestId("tree-row-dir:src")).toBeNull();
    });

    it("guard-screens the whole page on a stamp mismatch (report changed on disk)", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockRejectedValue(new StampMismatchError("PROJ-1"));
      renderPinned(buildTicketIndex());

      const guard = await screen.findByTestId("guard-screen");
      expect(guard.textContent).toContain("report changed on disk");
    });

    it("shows an inline error (not a whole-page guard screen) for a plain chunk-load failure, without silently falling back to the unscoped tree", async () => {
      vi.spyOn(dataModule, "loadTicketChunk").mockRejectedValue(new Error("network broke"));
      renderPinned(buildTicketIndex());

      const error = await screen.findByTestId("ticket-scope-error");
      expect(error).toBeTruthy();
      // Must not silently render the FULL unscoped tree in place of the
      // failed scope — that would look identical to "no ticket pinned".
      expect(screen.queryByTestId("tree-row-file:src/util.c")).toBeNull();
      // The chip must still be present/dismissable so the user can recover.
      expect(screen.getByTestId("ticket-chip")).toBeTruthy();
    });

    // Task 12: AppShell now always mounts SearchPalette alongside
    // DirectoryPage, and the palette runs its own ticket-scoping load of
    // the same chunk (spec §3.3, independent of whether the palette is ever
    // opened) — so a single mount now costs two calls (DirectoryPage's own
    // effect + the palette's), not one. What this test actually guards —
    // DirectoryPage's own effect, keyed on the chunk name, doesn't re-fetch
    // when only the directory segments change while the same ticket stays
    // pinned — still holds: the count after the rerender must equal the
    // count right after mount.
    it("loads the chunk exactly once even as segments change while the same ticket stays pinned", async () => {
      const spy = vi.spyOn(dataModule, "loadTicketChunk").mockResolvedValue(makeTicketChunk());
      const index = buildTicketIndex();
      window.__OTTO_COV__ = index;
      window.location.hash = "#/coverage?ticket=PROJ-1";
      const { rerender } = renderPage({ index, segments: [] });
      await screen.findByTestId("tree-row-file:src/main.c");
      expect(spy).toHaveBeenCalledTimes(2); // DirectoryPage + AppShell's SearchPalette

      window.location.hash = "#/coverage/src?ticket=PROJ-1";
      rerender(<DirectoryPage index={index} segments={["src"]} />);
      await waitFor(() => expect(screen.getByTestId("tree-row-file:src/main.c")).toBeTruthy());

      expect(spy).toHaveBeenCalledTimes(2);
    });
  });
});

// Task 11: "hide asserted coverage" narrows the tree's Lines/Line %/per-tier
// cells by `Stats.lines.asserted_per_tier`/`asserted_only` — booted from
// `?asserted=1` (FocusProvider's boot precedence, exercised directly in
// focus.test.tsx; here it's the SIGNAL these page-level tests set to drive
// the real render).
describe("DirectoryPage: hideAsserted (Task 11)", () => {
  function buildAssertedIndex(): IndexPayload {
    const rootStats = emptyStats({
      lines: {
        tier_sets: { "0*": 3, "0": 3, "1": 2 },
        total: 10,
        hit: 8,
        per_tier: { system: 6, unit: 2 },
        asserted_per_tier: { system: 3 },
        asserted_only: 3,
      },
      branches: {
        tier_sets: { "0": 2, "1": 1 },
        total: 4,
        hit: 3,
        per_tier: { system: 2, unit: 1 },
      },
    });
    return makeIndex({
      report_title: "acme-fw",
      tier_order: ["system", "unit"],
      tier_labels: { system: "System (e2e)", unit: "Unit" },
      tier_colors: { system: "green", unit: "blue" },
      tree: { name: "acme-fw", dirs: [], files: [], stats: rootStats },
    });
  }

  it("default: raw hit/per-tier counts, scope carries no suffix", () => {
    renderPage({ index: buildAssertedIndex(), segments: [] });
    const allRow = screen.getByTestId("stats-row-all");
    expect(allRow.textContent).toContain("8/10");
    const systemRow = screen.getByTestId("stats-row-system");
    expect(systemRow.textContent).toContain("6/10");
    expect(screen.getByTestId("stats-card").textContent).not.toContain("asserted hidden");
  });

  it("hideAsserted: subtracts asserted_only from the all-tiers row and asserted_per_tier from each tier row, denominator unchanged", () => {
    window.location.hash = "#/coverage?asserted=1";
    renderPage({ index: buildAssertedIndex(), segments: [] });
    const allRow = screen.getByTestId("stats-row-all");
    expect(allRow.textContent).toContain("5/10"); // 8 - 3 asserted_only
    const systemRow = screen.getByTestId("stats-row-system");
    expect(systemRow.textContent).toContain("3/10"); // 6 - 3 asserted_per_tier.system
    const unitRow = screen.getByTestId("stats-row-unit");
    expect(unitRow.textContent).toContain("2/10"); // unaffected (no unit assertions)
  });

  it("hideAsserted appends ' · asserted hidden' to the scope line, never silently", () => {
    window.location.hash = "#/coverage?asserted=1";
    renderPage({ index: buildAssertedIndex(), segments: [] });
    expect(screen.getByTestId("stats-card").textContent).toContain("asserted hidden");
  });

  it("hideAsserted also narrows the tree row's own Lines/Line % cell (non-ticket, non-focused path)", () => {
    const rootStats = emptyStats({
      lines: {
        tier_sets: { "0*": 1, "0": 3 },
        total: 4,
        hit: 4,
        per_tier: { system: 4 },
        asserted_per_tier: { system: 1 },
        asserted_only: 1,
      },
    });
    const index = makeIndex({
      report_title: "acme-fw",
      tier_order: ["system"],
      tier_labels: { system: "System (e2e)" },
      tier_colors: { system: "green" },
      tree: {
        name: "acme-fw",
        dirs: [],
        files: [{ name: "a.c", path: "a.c", chunk: "a.c", stats: rootStats }],
        stats: rootStats,
      },
    });
    window.location.hash = "#/coverage?asserted=1";
    renderPage({ index, segments: [] });
    const row = screen.getByTestId("tree-row-file:a.c");
    expect(row.textContent).toContain("3/4");
  });
});
