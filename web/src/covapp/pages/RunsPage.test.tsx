// RunsPage (Task 6 brief). Fixtures come from ../testUtils (makeIndex/
// makeRun) plus a small local RUNS/CONTRIB table shaped like the binding
// mockup's fixture data (contexts-page.html) so tests read the same way a
// person eyeballing that page would.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { emptyStats } from "../stats";
import { ctxTree, makeIndex, makeRun, Providers } from "../testUtils";
import type { IndexPayload, RunJson } from "../types";
import { RunsPage } from "./RunsPage";

function renderPage(index: IndexPayload) {
  return render(<RunsPage index={index} />, { wrapper: Providers });
}

const RUNS: RunJson[] = [
  makeRun({
    id: 1,
    tier: "system",
    label: "nightly-full",
    board: "stm32h7-rev3",
    host: "router-a",
    labs: ["lab-1", "lab-2"],
    captured_at: "2026-07-21T09:00:00Z",
    captured_at_display: "2026-07-21 09:00 UTC",
    base_commit: "8f3c21a000ff",
    note: "full regression sweep",
  }),
  makeRun({
    id: 2,
    tier: "system",
    label: "nightly-full",
    board: "stm32h7-rev3",
    host: "router-b",
    labs: ["lab-1", "lab-2"],
    captured_at: "2026-07-21T09:00:00Z",
    captured_at_display: "2026-07-21 09:00 UTC",
    base_commit: "8f3c21a000ff",
    note: "full regression sweep",
  }),
  makeRun({
    id: 3,
    tier: "unit",
    label: "unit harvest",
    board: "host",
    host: "ci-01",
    labs: [],
    captured_at: "2026-07-22T09:00:00Z",
    captured_at_display: "2026-07-22 09:00 UTC",
    base_commit: "8f3c21a000ff",
  }),
  makeRun({
    id: 4,
    tier: "manual",
    label: "field bring-up",
    board: "stm32h7-rev2",
    host: "bench-3",
    labs: ["lab-3"],
    captured_at: "2026-06-02T09:00:00Z",
    captured_at_display: "2026-06-02 09:00 UTC",
    tester: { name: "M. Reyes" },
    ticket: "FW-1188",
    base_commit: "41d9e02aabbc",
    dirty_remap: true,
    aging: true,
  }),
  makeRun({
    id: 5,
    tier: "manual",
    label: "smoke-2025",
    board: "stm32f4-rev1",
    host: "bench-2",
    labs: ["lab-3"],
    captured_at: "2025-11-14T09:00:00Z",
    captured_at_display: "2025-11-14 09:00 UTC",
    ticket: "FW-0961",
    base_commit: "c07771fzzzzz",
  }),
];

const CONTRIB: IndexPayload["run_contrib"] = {
  "1": {
    lines: 875,
    revoked: 0,
    files: [
      ["src/net/tcp.c", 289],
      ["src/core/sched.c", 171],
    ],
  },
  "2": {
    lines: 799,
    revoked: 0,
    files: [
      ["src/net/tcp.c", 200],
      ["src/main.c", 80],
    ],
  },
  "3": { lines: 968, revoked: 0, files: [["lib/parse.c", 176]] },
  "4": { lines: 71, revoked: 0, files: [["src/net/tcp.c", 44]] },
  "5": { lines: 0, revoked: 118, files: [] },
};

// The per-context line counts the page shows: each label's DISTINCT hit lines
// per file (`Stats.ctx_lines`), as spa_data.py rolls them. `run_contrib`
// above stays per capture (the per-host rows); the context total is never
// its sum.
const TREE = ctxTree(
  {
    "src/net/tcp.c": { "nightly-full": 450, "field bring-up": 44 },
    "src/core/sched.c": { "nightly-full": 171 },
    "src/main.c": { "nightly-full": 80 },
    "lib/parse.c": { "unit harvest": 176 },
  },
  1836,
  // Each label's lines were hit by its own tier: system 0, unit 1, manual 2.
  { "nightly-full": 0, "unit harvest": 1, "field bring-up": 2 },
);

// The root's branch signatures per context, as the report rolls them: each
// branch once, whoever took it. Runs 1 and 2 are both `nightly-full` and took
// the same 100 branches between them; summing the runs would double that.
TREE.stats.branches = {
  ...TREE.stats.branches,
  total: 400,
  ctx_tier_sets: {
    "nightly-full": { "0": 100 },
    "unit harvest": { "1": 360 },
    "field bring-up": { "2": 5 },
  },
};

function buildIndex(overrides: Partial<IndexPayload> = {}): IndexPayload {
  return makeIndex({
    report_title: "acme-fw",
    tier_order: ["system", "unit", "manual"],
    tier_labels: { system: "System (e2e)", unit: "Unit", manual: "Manual" },
    tier_colors: { system: "green", unit: "blue", manual: "orange" },
    state_colors: { uncovered: "#f4a9a8", excluded: "grey", stale: "violet", aging: "tan" },
    total_lines: 1836,
    generated_at: "2026-07-23 14:02 UTC",
    runs: RUNS,
    run_contrib: CONTRIB,
    tree: TREE,
    ...overrides,
  });
}

beforeEach(() => {
  window.location.hash = "";
});

afterEach(() => {
  cleanup();
  window.location.hash = "";
  localStorage.clear();
  delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
});

/** A CSS colour as the engine resolves it: set on an ATTACHED probe and read
 * back through `getComputedStyle`, so "yellow", "#ff0" and "rgb(255,255,0)"
 * compare equal and the comparison is against what is actually painted. */
function resolved(css: string): string {
  const probe = document.createElement("div");
  probe.style.color = css;
  document.body.appendChild(probe);
  const out = getComputedStyle(probe).color;
  probe.remove();
  return out;
}

describe("RunsPage", () => {
  it.each(["yellow", "rgb(255,255,0)", "#ff0"])(
    "tier chip text never takes the tier colour (%s)",
    (color) => {
      renderPage(
        makeIndex({
          tier_colors: { system: "green", unit: color },
          runs: RUNS,
          run_contrib: CONTRIB,
        }),
      );
      const chip = within(screen.getByTestId("run-row-unit harvest")).getByTestId("tier-chip");
      expect(chip.style.color).toBe("");
      expect(chip.textContent).toBe("Unit");
      const dot = chip.querySelector("span") as HTMLElement;
      expect(getComputedStyle(dot).backgroundColor).toBe(resolved(color));
      expect(chip.style.backgroundColor).toContain("color-mix");
    },
  );

  it("renders one row per context, with meta counting contexts and distinct hosts", () => {
    const index = buildIndex();
    renderPage(index);

    expect(screen.getByTestId("run-row-nightly-full")).toBeTruthy();
    expect(screen.getByTestId("run-row-unit harvest")).toBeTruthy();
    expect(screen.getByTestId("run-row-field bring-up")).toBeTruthy();
    expect(screen.getByTestId("run-row-smoke-2025")).toBeTruthy();

    const meta = screen.getByTestId("page-meta").textContent ?? "";
    // Labelled fragments, not bare digits: this meta line also renders the
    // generated_at timestamp, so `toContain("4")` was unconditionally true
    // ("14:02" contains a 4) — gate no-bare-digit-textcontent.
    expect(meta).toMatch(/^4 contexts/u); // 4 distinct labels; ^ closes the left edge (14 must fail)
    expect(meta).toContain("· 5 hosts"); // router-a, router-b, ci-01, bench-3, bench-2
    expect(meta).toContain("2026-07-23 14:02 UTC");
  });

  it("counts one host as one host when it reports two products", () => {
    // The host pills carry the PRODUCT too ("h1 · app"), so counting pill
    // strings made a single host with two products read as "2 hosts".
    const index = makeIndex({
      runs: [
        makeRun({ id: 1, label: "nightly", host: "h1", product: "app" }),
        makeRun({ id: 2, label: "nightly", host: "h1", product: "agent" }),
      ],
    });
    renderPage(index);

    const row = screen.getByTestId("run-row-nightly");
    expect(row.textContent).toContain("h1 · app");
    expect(row.textContent).toContain("h1 · agent");
    expect(screen.getByTestId("page-meta").textContent ?? "").toContain("· 1 hosts");
  });

  it("renders the whole-project stats card, same rows as the directory root", () => {
    const index = buildIndex();
    renderPage(index);
    const card = screen.getByTestId("stats-card");
    expect(card.textContent).toContain("Coverage — whole project");
    expect(card.textContent).toContain("all contexts");
    expect(screen.getByTestId("stats-row-all")).toBeTruthy();
  });

  it("multi-host grouping: nightly-full is one row with two host pills and per-run lines", () => {
    const index = buildIndex();
    renderPage(index);
    const row = screen.getByTestId("run-row-nightly-full");
    expect(row.textContent).toContain("router-a");
    expect(row.textContent).toContain("router-b");
    // lines contributed = the label's distinct lines (450 + 171 + 80), not
    // the per-host 875 + 799
    expect(row.textContent).toContain("701 / 1836");
  });

  it("renders 0 contexts, no rows, without crashing when payload.runs is empty", () => {
    const index = buildIndex({ runs: [], run_contrib: {} });
    renderPage(index);
    expect(screen.getByTestId("page-meta").textContent).toMatch(/^0 contexts/u);
    expect(screen.queryByTestId("run-row-nightly-full")).toBeNull();
  });

  it("tier chips narrow the visible rows; 'Any tier' restores them", () => {
    const index = buildIndex();
    renderPage(index);

    fireEvent.click(screen.getByTestId("tier-chip-manual"));
    expect(screen.queryByTestId("run-row-nightly-full")).toBeNull();
    expect(screen.queryByTestId("run-row-unit harvest")).toBeNull();
    expect(screen.getByTestId("run-row-field bring-up")).toBeTruthy();
    expect(screen.getByTestId("run-row-smoke-2025")).toBeTruthy();

    fireEvent.click(screen.getByTestId("tier-chip-all"));
    expect(screen.getByTestId("run-row-nightly-full")).toBeTruthy();
    expect(screen.getByTestId("run-row-unit harvest")).toBeTruthy();
  });

  it("search narrows rows by ticket substring, case-insensitively", () => {
    const index = buildIndex();
    renderPage(index);

    const input = screen.getByTestId("runs-search").querySelector("input") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "fw-1188" } });

    expect(screen.getByTestId("run-row-field bring-up")).toBeTruthy();
    expect(screen.queryByTestId("run-row-nightly-full")).toBeNull();
    expect(screen.queryByTestId("run-row-smoke-2025")).toBeNull();
  });

  it("search narrows rows by host substring", () => {
    const index = buildIndex();
    renderPage(index);
    const input = screen.getByTestId("runs-search").querySelector("input") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "ci-01" } });
    expect(screen.getByTestId("run-row-unit harvest")).toBeTruthy();
    expect(screen.queryByTestId("run-row-nightly-full")).toBeNull();
  });

  it("clicking a row toggles its expanded detail (with a testid keyed on label)", () => {
    const index = buildIndex();
    renderPage(index);
    expect(screen.queryByTestId("run-detail-nightly-full")).toBeNull();
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    expect(screen.getByTestId("run-detail-nightly-full")).toBeTruthy();
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    expect(screen.queryByTestId("run-detail-nightly-full")).toBeNull();
  });

  // #895: the narrow Captured column wrapped the raw ISO string mid-date
  // ("2026-07-" / "21T09:00:00Z"). The row and the capture detail render the
  // Python-formatted `captured_at_display`, never the raw `captured_at`.
  it("renders the formatted capture time in the row and the capture detail, never the raw ISO", () => {
    const index = buildIndex();
    renderPage(index);
    const row = screen.getByTestId("run-row-field bring-up");
    expect(row.textContent).toContain("2026-06-02 09:00 UTC");
    expect(row.textContent).not.toContain("2026-06-02T09:00:00Z");
    fireEvent.click(row);
    const meta = screen.getByTestId("capture-meta-4");
    expect(meta.textContent).toContain("2026-06-02 09:00 UTC");
    expect(meta.textContent).not.toContain("T09:00:00Z");
  });

  it("expanded detail shows the base commit with a remap suffix when remapped", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-field bring-up"));
    const detail = screen.getByTestId("run-detail-field bring-up");
    expect(detail.textContent).toContain("41d9e02aabb"); // first 12 chars
    expect(detail.textContent).toContain("→ HEAD (remapped)");
  });

  it("expanded detail shows the base commit with NO remap suffix when not remapped", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    const detail = screen.getByTestId("run-detail-nightly-full");
    expect(detail.textContent).toContain("8f3c21a000ff".slice(0, 12));
    expect(detail.textContent).not.toContain("remapped");
  });

  it("a stale context's contribution table replaces its body with a revoked spanning row", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-smoke-2025"));
    const detail = screen.getByTestId("run-detail-smoke-2025");
    expect(detail.textContent).toContain("118 credits revoked — anchor unverifiable");
    expect(screen.queryByTestId("contrib-branch")).toBeNull();
    expect(within(detail).queryByText("Branch")).toBeNull();
  });

  it("a stale context's row shows 'N revoked' and a zero-width bar", () => {
    const index = buildIndex();
    renderPage(index);
    const row = screen.getByTestId("run-row-smoke-2025");
    expect(row.textContent).toContain("118 revoked");
    const bar = row.querySelector('div[style*="background"]');
    expect(bar?.getAttribute("style")).toContain("width: 0%");
  });

  it("a stale context's top files show the empty-credits message", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-smoke-2025"));
    const detail = screen.getByTestId("run-detail-smoke-2025");
    expect(detail.textContent).toContain(
      "no live credits — every line this capture touched has changed",
    );
  });

  it("a non-stale context's Branch row reads taken / total and %, each branch counted once", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    const cells = screen.getByTestId("contrib-branch").children;
    // The root's signature map says 100 of 400; two runs took them, never 200.
    expect(cells[1]?.textContent).toBe("100/400");
    expect(cells[2]?.textContent).toBe("25.0%");
    expect(cells[2]?.className).toContain("text-error-primary");
  });

  it("the Branch % is coloured by its own value, as the Line row's is", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-unit harvest"));
    const cells = screen.getByTestId("contrib-branch").children;
    expect(cells[1]?.textContent).toBe("360/400");
    expect(cells[2]?.textContent).toBe("90.0%");
    expect(cells[2]?.className).toContain("text-success-primary");
  });

  it("a product pin narrows the project card's branches but not an expanded context's Branch row", () => {
    // One label, two runs: `h1` carries no product, `h2` is `app`. The label
    // took three distinct branches in all and `app` one of them. The pin keeps
    // the label listed (it has an `app` run); the card counts what `app` took,
    // and the context's own row still counts everything the label took. A
    // second label holds only a productless run, so the pin drops it.
    const tree = ctxTree({ "src/a.c": { mixed: 5, bare: 1 } }, 10);
    tree.stats.branches = {
      ...tree.stats.branches,
      total: 400,
      ctx_tier_sets: { mixed: { "0": 3 } },
      product_tier_sets: { app: { "0": 1 } },
      // The pair's own map: reading the detail through the composed scope would give 1.
      ctx_product_tier_sets: { mixed: { app: { "0": 1 } } },
    };
    const index = buildIndex({
      products: ["app"],
      total_lines: 10,
      runs: [
        makeRun({ id: 1, label: "mixed", tier: "system", host: "h1" }),
        makeRun({ id: 2, label: "mixed", tier: "system", host: "h2", product: "app" }),
        makeRun({ id: 3, label: "bare", tier: "system", host: "h3" }),
      ],
      run_contrib: {
        "1": { lines: 3, revoked: 0, files: [["src/a.c", 3]] },
        "2": { lines: 2, revoked: 0, files: [["src/a.c", 2]] },
        "3": { lines: 1, revoked: 0, files: [["src/a.c", 1]] },
      },
      tree,
    });
    window.__OTTO_COV__ = index;
    window.location.hash = "#/coverage/runs?product=app";
    renderPage(index);
    expect(screen.getByTestId("stats-row-ctx").children[2]?.textContent).toContain("1/400");
    expect(screen.queryByTestId("run-row-bare")).toBeNull();
    fireEvent.click(screen.getByTestId("run-row-mixed"));
    expect(screen.getByTestId("contrib-branch").children[1]?.textContent).toBe("3/400");
  });

  it("the Decision row still says not tracked per-run", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    expect(screen.getByTestId("run-detail-nightly-full").textContent).toContain(
      "not tracked per-run",
    );
  });

  it("top files render a link to #/coverage/<encoded path>", () => {
    const index = buildIndex();
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    const detail = screen.getByTestId("run-detail-nightly-full");
    const link = within(detail).getByText("src/net/tcp.c") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe("#/coverage/src/net/tcp.c");
  });

  it("encodes a top-file path segment containing a reserved character", () => {
    const index = buildIndex({
      runs: [makeRun({ id: 9, label: "weird-path", tier: "system" })],
      run_contrib: { "9": { lines: 5, revoked: 0, files: [["src/100%.c", 5]] } },
      tree: ctxTree({ "src/100%.c": { "weird-path": 5 } }, 1836),
    });
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-weird-path"));
    const detail = screen.getByTestId("run-detail-weird-path");
    const link = within(detail).getByText("src/100%.c") as HTMLAnchorElement;
    expect(link.getAttribute("href")).toBe("#/coverage/src/100%25.c");
  });

  describe("one product captured in two tiers (store v9 `<host>/<product>` labels)", () => {
    // h1/app captured once in `manual`, once in `bench`: one label, one row.
    const crossTier = () =>
      makeIndex({
        tier_order: ["system", "bench", "manual"],
        tier_labels: { system: "System", bench: "Bench", manual: "Manual" },
        tier_colors: { system: "green", bench: "purple", manual: "orange" },
        total_lines: 1,
        runs: [
          makeRun({
            id: 1,
            label: "h1/app",
            tier: "manual",
            host: "h1",
            product: "app",
            source: "manual",
            captured_at: "2026-11-01T09:00:00Z",
            captured_at_display: "2026-11-01 09:00 UTC",
            ticket: "FW-1",
            note: "manual sweep",
          }),
          makeRun({
            id: 2,
            label: "h1/app",
            tier: "bench",
            host: "h1",
            product: "app",
            captured_at: "2026-11-02T09:00:00Z",
            captured_at_display: "2026-11-02 09:00 UTC",
            ticket: "FW-2",
            note: "bench sweep",
          }),
        ],
        run_contrib: {
          "1": { lines: 1, revoked: 0, files: [["src/a.c", 1]] },
          "2": { lines: 1, revoked: 0, files: [["src/a.c", 1]] },
        },
        tree: ctxTree({ "src/a.c": { "h1/app": 1 } }, 1),
      });

    it("the row carries a tier chip per tier it has captures in", () => {
      renderPage(crossTier());
      const chips = within(screen.getByTestId("run-row-h1/app")).getAllByTestId("tier-chip");
      expect(chips.map((c) => c.textContent)).toEqual(["Bench", "Manual"]);
    });

    it.each(["bench", "manual"])("filtering by %s keeps the context", (tier) => {
      renderPage(crossTier());
      fireEvent.click(screen.getByTestId(`tier-chip-${tier}`));
      expect(screen.getByTestId("run-row-h1/app")).toBeTruthy();
    });

    it("filtering by a tier it has no capture in hides it", () => {
      renderPage(crossTier());
      fireEvent.click(screen.getByTestId("tier-chip-system"));
      expect(screen.queryByTestId("run-row-h1/app")).toBeNull();
    });

    it("the detail lists every capture's own metadata", () => {
      renderPage(crossTier());
      fireEvent.click(screen.getByTestId("run-row-h1/app"));
      const detail = screen.getByTestId("run-detail-h1/app");
      const manual = within(detail).getByTestId("capture-meta-1");
      const bench = within(detail).getByTestId("capture-meta-2");
      expect(manual.textContent).toContain("Manual");
      expect(manual.textContent).toContain("2026-11-01");
      expect(manual.textContent).toContain("FW-1");
      expect(manual.textContent).toContain("manual sweep");
      expect(bench.textContent).toContain("Bench");
      expect(bench.textContent).toContain("2026-11-02");
      expect(bench.textContent).toContain("FW-2");
      expect(bench.textContent).toContain("bench sweep");
    });

    it("one line both captures hit reads 1 of 1 (100%), the directory view's number, not 200%", () => {
      renderPage(crossTier());
      const row = screen.getByTestId("run-row-h1/app");
      expect(row.textContent).toContain("1 / 1");
      fireEvent.click(row);
      const detail = screen.getByTestId("run-detail-h1/app");
      expect(detail.textContent).toContain("1/1");
      expect(detail.textContent).toContain("100");
      expect(detail.textContent).not.toContain("200");
    });
  });

  describe("focus", () => {
    it("'Focus this context' pins focus: the app-bar chip appears and a toast fires", () => {
      const index = buildIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);
      fireEvent.click(screen.getByTestId("run-row-nightly-full"));
      const btn = screen.getByTestId("focus-context-btn");
      expect(btn.textContent).toContain("Focus this context");

      fireEvent.click(btn);

      expect(screen.getByTestId("focus-chip").textContent).toContain("nightly-full");
      expect(screen.getByTestId("toast").textContent).toBe("Focused nightly-full");
      // Detail stays open/unaffected — rows themselves are not touched by focus.
      expect(screen.getByTestId("run-detail-nightly-full")).toBeTruthy();
    });

    it("the stats card re-scopes to the focused context (single Context row, 'focused: <label>' scope)", () => {
      const index = buildIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);
      fireEvent.click(screen.getByTestId("run-row-nightly-full"));
      fireEvent.click(screen.getByTestId("focus-context-btn"));

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: nightly-full");
      expect(card.textContent).toContain("Context");
      expect(screen.getByTestId("stats-row-ctx")).toBeTruthy();
      expect(screen.queryByTestId("stats-row-all")).toBeNull();
    });

    it("the chip's ✕ clears focus, restoring the whole-project stats card and a 'Focus cleared' toast", () => {
      const index = buildIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);
      fireEvent.click(screen.getByTestId("run-row-nightly-full"));
      fireEvent.click(screen.getByTestId("focus-context-btn"));
      expect(screen.getByTestId("focus-chip")).toBeTruthy();

      fireEvent.click(screen.getByTestId("focus-clear"));

      expect(screen.queryByTestId("focus-chip")).toBeNull();
      expect(screen.getByTestId("toast").textContent).toBe("Focus cleared");
      expect(screen.getByTestId("stats-card").textContent).toContain("all contexts");
      expect(screen.getByTestId("stats-row-all")).toBeTruthy();
    });

    it("the ⋮ menu switcher can re-pin focus to a different context from this page", async () => {
      const user = userEvent.setup();
      const index = buildIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);
      fireEvent.click(screen.getByTestId("run-row-nightly-full"));
      fireEvent.click(screen.getByTestId("focus-context-btn"));

      await user.click(screen.getByTestId("appbar-menu"));
      await user.click(await screen.findByTestId("menu-focus-unit harvest"));

      expect(screen.getByTestId("focus-chip").textContent).toContain("unit harvest");
      expect(screen.getByTestId("stats-card").textContent).toContain("focused: unit harvest");
    });
  });

  // Per-product spec §10: this page owns the product chip row (the app bar's
  // ⋮ menu owns the same pin globally) — pinning narrows the ROWS as well as
  // the stats card, unlike run focus, which leaves every row on screen.
  describe("product chips", () => {
    function buildProductIndex(): IndexPayload {
      return buildIndex({
        products: ["agent", "app"],
        // nightly-full (ids 1+2) is the only `app` context; unit harvest,
        // field bring-up and smoke-2025 are all `agent`, so a pin can
        // actually be seen to drop rows.
        runs: RUNS.map((run) => ({ ...run, product: run.tier === "system" ? "app" : "agent" })),
      });
    }

    it("renders a chip per product plus 'All products'; a report with no products renders none", () => {
      // The chips list the products the report's pin can name, read off the
      // payload `FocusProvider` loads (the same one the page is handed).
      const withProducts = buildProductIndex();
      window.__OTTO_COV__ = withProducts;
      renderPage(withProducts);
      expect(screen.getByTestId("product-chip-all")).toBeTruthy();
      expect(screen.getByTestId("product-chip-app").textContent).toBe("app");
      expect(screen.getByTestId("product-chip-agent")).toBeTruthy();

      cleanup();
      const withoutProducts = buildIndex();
      window.__OTTO_COV__ = withoutProducts;
      renderPage(withoutProducts);
      expect(screen.queryByTestId("product-chip-all")).toBeNull();
      expect(screen.queryByTestId("product-chip-app")).toBeNull();
    });

    it("clicking a product chip pins ?product=, narrows the rows, and heads the key column 'Product'", () => {
      const index = buildProductIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);

      fireEvent.click(screen.getByTestId("product-chip-app"));

      expect(screen.getByTestId("run-row-nightly-full")).toBeTruthy();
      expect(screen.queryByTestId("run-row-unit harvest")).toBeNull();
      expect(screen.queryByTestId("run-row-field bring-up")).toBeNull();
      expect(window.location.hash).toContain("product=app");

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: app");
      expect(card.textContent).toContain("Product");
      expect(screen.getByTestId("stats-row-ctx")).toBeTruthy();
    });

    it("'All products' restores every row and clears the pin", () => {
      const index = buildProductIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);

      fireEvent.click(screen.getByTestId("product-chip-app"));
      fireEvent.click(screen.getByTestId("product-chip-all"));

      expect(screen.getByTestId("run-row-unit harvest")).toBeTruthy();
      expect(screen.getByTestId("stats-card").textContent).toContain("all contexts");
      expect(window.location.hash).not.toContain("product=");
    });

    it("a tier chip and a product pin compose as AND, not as either-or", () => {
      // smoke-2025 is made an `app` context here so the manual tier holds
      // BOTH products: the tier chip alone would keep it, the product pin
      // alone would keep unit harvest — only the conjunction drops both.
      const base = buildProductIndex();
      const index = {
        ...base,
        runs: base.runs.map((run) =>
          run.label === "smoke-2025" ? { ...run, product: "app" } : run,
        ),
      };
      window.__OTTO_COV__ = index;
      renderPage(index);

      fireEvent.click(screen.getByTestId("product-chip-agent"));
      fireEvent.click(screen.getByTestId("tier-chip-manual"));

      // manual ∧ agent
      expect(screen.getByTestId("run-row-field bring-up")).toBeTruthy();
      // manual but NOT agent
      expect(screen.queryByTestId("run-row-smoke-2025")).toBeNull();
      // agent but NOT manual
      expect(screen.queryByTestId("run-row-unit harvest")).toBeNull();
      // neither
      expect(screen.queryByTestId("run-row-nightly-full")).toBeNull();
    });

    it("an EMPTY ctx ∧ product intersection falls back to the unscoped card and rows", () => {
      // nightly-full is `app`-only, so pinning `agent` on top of it leaves
      // no member run at all. The honest answer is the unscoped report —
      // never a scoped card reading zeros, and never an emptied row list.
      const index = buildProductIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);

      fireEvent.click(screen.getByTestId("run-row-nightly-full"));
      fireEvent.click(screen.getByTestId("focus-context-btn"));
      fireEvent.click(screen.getByTestId("product-chip-agent"));

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("all contexts");
      expect(card.textContent).toContain("Tier");
      expect(screen.getByTestId("stats-row-all")).toBeTruthy();
      expect(screen.queryByTestId("stats-row-ctx")).toBeNull();

      // Rows: unfiltered, including the `app` context whose pin is inert.
      expect(screen.getByTestId("run-row-unit harvest")).toBeTruthy();
      expect(screen.getByTestId("run-row-nightly-full")).toBeTruthy();
    });

    it("a context ∧ product pin names both halves on the stats card", () => {
      const index = buildProductIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);

      fireEvent.click(screen.getByTestId("run-row-nightly-full"));
      fireEvent.click(screen.getByTestId("focus-context-btn"));
      fireEvent.click(screen.getByTestId("product-chip-app"));

      const card = screen.getByTestId("stats-card");
      expect(card.textContent).toContain("focused: nightly-full · app");
      expect(card.textContent).toContain("Context · Product");
      // A composed scope keeps its single summary row: no per-tier rows.
      expect(screen.queryByTestId("stats-row-system")).toBeNull();
      expect(screen.getByTestId("stats-row-ctx")).toBeTruthy();
    });

    it("a bare product pin leads the card with its tier rows, real where it has runs", () => {
      const index = buildProductIndex();
      window.__OTTO_COV__ = index;
      renderPage(index);

      fireEvent.click(screen.getByTestId("product-chip-app"));

      // `app` has runs in system only; the summary row stays after the tiers.
      // The fixture's `app` run hit no line: a real 0.0% of 1836, not "no data".
      expect(screen.getByTestId("stats-row-system").textContent).toContain("0.0%0/1836");
      expect(screen.getByTestId("stats-row-unit").textContent).toBe("Unitno datano datano data");
      expect(screen.getByTestId("stats-row-manual").textContent).toBe(
        "Manualno datano datano data",
      );
      expect(screen.getByTestId("stats-row-ctx")).toBeTruthy();
    });
  });
});

// A breakdown the report did not record: the runs table still lists every
// run, and the per-run contributions it would show say they were not
// recorded instead of reading as zero lines or "every line changed".
describe("RunsPage: a breakdown switched off", () => {
  const NOT_RECORDED_TITLE =
    "Run contexts were turned off for this report ([coverage.report] contexts, or --no-contexts).";

  function contextsOff(): IndexPayload {
    const index = buildIndex({
      products: ["agent", "app"],
      runs: RUNS.map((run) => ({ ...run, product: run.tier === "system" ? "app" : "agent" })),
      run_contrib: {},
      tree: ctxTree({}, 1836),
      breakdown: { contexts: false, products: true },
    });
    window.__OTTO_COV__ = index;
    return index;
  }

  it("lists every run, and 'Lines contributed' reads 'not recorded' with the reason", () => {
    renderPage(contextsOff());
    for (const label of ["nightly-full", "unit harvest", "field bring-up", "smoke-2025"]) {
      const row = screen.getByTestId(`run-row-${label}`);
      const cell = within(row).getByTestId("lines-not-recorded");
      expect(cell.textContent).toBe("not recorded");
      expect(cell.getAttribute("title")).toBe(NOT_RECORDED_TITLE);
      expect(row.textContent).not.toContain("0 / 1836");
    }
    expect(screen.getByTestId("run-row-nightly-full").textContent).toContain("router-a");
  });

  it("keeps a run's own aging status", () => {
    renderPage(contextsOff());
    expect(screen.getByTestId("run-row-field bring-up").textContent).toContain("aging");
  });

  it("the validity badge reads 'not recorded', never an OK the missing rollup cannot back", () => {
    renderPage(contextsOff());
    for (const label of ["nightly-full", "unit harvest", "field bring-up", "smoke-2025"]) {
      const row = screen.getByTestId(`run-row-${label}`);
      const status = within(row).getByTestId("status-not-recorded");
      expect(status.textContent).toBe("not recorded");
      expect(status.getAttribute("title")).toBe(NOT_RECORDED_TITLE);
      expect(within(row).queryByText("OK")).toBeNull();
      expect(within(row).queryByText("stale")).toBeNull();
    }
    // A run's own aging flag is the runs table's, recorded per run: it still shows.
    expect(within(screen.getByTestId("run-row-field bring-up")).getByText("aging")).toBeTruthy();
    expect(within(screen.getByTestId("run-row-nightly-full")).queryByText("aging")).toBeNull();
  });

  it("the expanded details say 'not recorded', never that every line changed", () => {
    renderPage(contextsOff());
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    const detail = screen.getByTestId("run-detail-nightly-full");
    // Hosts, Line, Branch and Top files.
    expect(within(detail).getAllByText("not recorded").length).toBe(4);
    expect(detail.textContent).not.toContain("every line this capture touched has changed");
    expect(detail.textContent).not.toContain("0/1836");
    // Per-host lines: the hosts are still named, only their counts are gone.
    expect(detail.textContent).toContain("router-b");
    expect(within(detail).queryByTestId("host-lines-0")).toBeNull();
    // Capture metadata is the runs table, which every report keeps.
    expect(screen.getByTestId("capture-meta-2")).toBeTruthy();
  });

  it("offers no 'Focus this context' button, and keeps the product chips", () => {
    renderPage(contextsOff());
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    expect(screen.getByTestId("run-detail-nightly-full")).toBeTruthy();
    expect(screen.queryByTestId("focus-context-btn")).toBeNull();
    expect(screen.getByTestId("product-chip-app")).toBeTruthy();
  });

  it("products off: no product chips, the focus button stays", () => {
    const index = buildIndex({
      products: ["agent", "app"],
      runs: RUNS.map((run) => ({ ...run, product: run.tier === "system" ? "app" : "agent" })),
      breakdown: { contexts: true, products: false },
    });
    window.__OTTO_COV__ = index;
    renderPage(index);
    expect(screen.queryByTestId("product-chip-all")).toBeNull();
    expect(screen.queryByTestId("product-chip-app")).toBeNull();
    fireEvent.click(screen.getByTestId("run-row-nightly-full"));
    expect(screen.getByTestId("focus-context-btn")).toBeTruthy();
    expect(screen.getByTestId("run-row-nightly-full").textContent).toContain("/ 1836");
  });
});

describe("RunsPage: tier pin", () => {
  function pinned(query: string) {
    const index = buildIndex();
    window.__OTTO_COV__ = index;
    window.location.hash = `#/coverage/runs?${query}`;
    renderPage(index);
    return index;
  }

  it("the chip row reads 'Captured in:' with a first chip 'Any tier'", () => {
    renderPage(buildIndex());
    expect(screen.getByText("Captured in:")).toBeTruthy();
    expect(screen.getByTestId("tier-chip-all").textContent).toBe("Any tier");
  });

  it("under tiers=unit a system context reads 0 lines, keeps its status, dims its member run", () => {
    pinned("tiers=unit");
    const row = screen.getByTestId("run-row-nightly-full");
    expect(row.textContent).toContain("0 / 1836");
    expect(row.textContent).toContain("OK");
    fireEvent.click(row);
    const member = screen.getByTestId("host-lines-0");
    expect(member.title).toBe("excluded by tier pin: not counted in Line %");
    expect(member.className).toContain("opacity-50");
    expect(member.textContent).toContain("875");
    const btn = screen.getByTestId("focus-context-btn") as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(btn.title).toBe("No selected tier hit this context");
    expect(btn.getAttribute("aria-description")).toBe("No selected tier hit this context");
  });

  it("a context the pin keeps is not dimmed and can be focused", () => {
    pinned("tiers=unit");
    fireEvent.click(screen.getByTestId("run-row-unit harvest"));
    expect(screen.getByTestId("host-lines-0").title).toBe("");
    expect((screen.getByTestId("focus-context-btn") as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByTestId("run-row-unit harvest").textContent).toContain("176 / 1836");
  });

  it("a context with a kept and a left-out member run dims only the left-out row", () => {
    const index = makeIndex({
      tier_order: ["system", "unit"],
      tier_labels: { system: "System", unit: "Unit" },
      runs: [
        makeRun({ id: 1, tier: "system", label: "h1/app", host: "h1" }),
        makeRun({ id: 2, tier: "unit", label: "h1/app", host: "h1" }),
      ],
      run_contrib: {
        "1": { lines: 5, revoked: 0, files: [] },
        "2": { lines: 7, revoked: 0, files: [] },
      },
      tree: ctxTree({ "src/a.c": { "h1/app": 7 } }, 10, { "h1/app": 1 }),
    });
    window.__OTTO_COV__ = index;
    window.location.hash = "#/coverage/runs?tiers=unit";
    renderPage(index);
    fireEvent.click(screen.getByTestId("run-row-h1/app"));
    expect(screen.getByTestId("host-lines-0").className).toContain("opacity-50");
    expect(screen.getByTestId("host-lines-1").className).not.toContain("opacity-50");
    expect((screen.getByTestId("focus-context-btn") as HTMLButtonElement).disabled).toBe(false);
  });

  it("the Captured-in chips and the pin both apply", () => {
    pinned("tiers=unit&tiers=manual");
    fireEvent.click(screen.getByTestId("tier-chip-manual"));
    expect(screen.queryByTestId("run-row-unit harvest")).toBeNull();
    expect(screen.getByTestId("run-row-field bring-up").textContent).toContain("44 / 1836");
    expect(screen.queryByTestId("run-row-nightly-full")).toBeNull();
  });

  it("a product chip the selection empties is disabled, as its ⋮ menu row is", () => {
    // nightly-full (system) is the only `app` capture; every other run is `agent`.
    const index = buildIndex({
      products: ["agent", "app"],
      runs: RUNS.map((run) => ({ ...run, product: run.tier === "system" ? "app" : "agent" })),
    });
    window.__OTTO_COV__ = index;
    window.location.hash = "#/coverage/runs?tiers=unit";
    renderPage(index);
    const app = screen.getByTestId("product-chip-app") as HTMLButtonElement;
    expect(app.disabled).toBe(true);
    expect(app.title).toBe("No selected tier hit this product");
    expect(app.getAttribute("aria-description")).toBe("No selected tier hit this product");
    fireEvent.click(app);
    expect(window.location.hash).not.toContain("product=");
    const agent = screen.getByTestId("product-chip-agent") as HTMLButtonElement;
    expect(agent.disabled).toBe(false);
    expect(agent.getAttribute("title")).toBeNull();
    expect((screen.getByTestId("product-chip-all") as HTMLButtonElement).disabled).toBe(false);
  });

  it("a pinned context the selection empties stays pinned and its card reads 0", () => {
    const index = buildIndex();
    window.__OTTO_COV__ = index;
    window.location.hash = "#/coverage/runs?ctx=nightly-full&tiers=unit";
    renderPage(index);
    expect(screen.getByTestId("stats-card").textContent).toContain("focused: nightly-full");
    expect(screen.getByTestId("stats-row-ctx").textContent).toContain("0/");
  });
});

// Task 11 fix round (review I1): the "Coverage — whole project" card is the
// SAME root rollup DirectoryPage's `segments: []` card reads (both from
// `index.tree.stats`) — it must narrow/suffix under `hideAsserted` exactly
// like that page does, or the two silently disagree while the toggle is on.
describe("RunsPage: hideAsserted (Task 11 fix round)", () => {
  function buildAssertedIndex(): IndexPayload {
    return buildIndex({
      tree: {
        name: "acme-fw",
        dirs: [],
        files: [],
        stats: emptyStats({
          lines: {
            tier_sets: { "0*": 3, "0": 3, "1": 2 },
            total: 10,
            hit: 8,
            per_tier: { system: 6, unit: 2, manual: 0 },
            asserted_per_tier: { system: 3 },
            asserted_only: 3,
          },
        }),
      },
    });
  }

  it("default: raw hit/per-tier counts, scope carries no suffix", () => {
    renderPage(buildAssertedIndex());
    expect(screen.getByTestId("stats-row-all").textContent).toContain("8/10");
    expect(screen.getByTestId("stats-row-system").textContent).toContain("6/10");
    expect(screen.getByTestId("stats-card").textContent).not.toContain("asserted hidden");
  });

  it("hideAsserted narrows the all-tiers and per-tier rows, and appends the scope suffix", () => {
    window.location.hash = "#/runs?asserted=1";
    renderPage(buildAssertedIndex());
    expect(screen.getByTestId("stats-row-all").textContent).toContain("5/10"); // 8 - asserted_only(3)
    expect(screen.getByTestId("stats-row-system").textContent).toContain("3/10"); // 6 - asserted_per_tier.system(3)
    expect(screen.getByTestId("stats-card").textContent).toContain("asserted hidden");
  });
});
