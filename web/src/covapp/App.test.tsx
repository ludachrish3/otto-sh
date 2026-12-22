// Task 3 wrapped the Task-2 route placeholders in AppShell; Task 4 swaps
// "/coverage" and "/coverage/*" over to the real dispatcher (CoverageRoute
// in App.tsx) — DirectoryPage for a resolved DirNode, the (still-a-
// placeholder-body) file route for a resolved FileNode. This proves the
// wiring survives — GuardScreen still wins when data is missing (Task 2's
// contract, unchanged by this task), and each route reaches the right
// component with real chrome (app bar, crumbs, stats card) derived from
// getIndex().
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import { _resetSessionQueryForTests } from "./chrome/SearchPalette";
import * as dataModule from "./data";
import { emptyStats } from "./stats";
import { makeIndex as makeIndexBase } from "./testUtils";
import type { FileChunk, IndexPayload } from "./types";

function makeIndex(): IndexPayload {
  return makeIndexBase({
    tier_order: ["unit"],
    tier_labels: { unit: "Unit" },
    tier_colors: { unit: "blue" },
    total_lines: 10,
    tree: {
      name: "acme-fw",
      dirs: [],
      files: [
        {
          name: "x.c",
          path: "x.c",
          chunk: "x.c",
          stats: emptyStats({
            lines: {
              tier_sets: { "0": 1 },
              total: 3,
              hit: 1,
              per_tier: { unit: 1 },
              asserted_per_tier: {},
              asserted_only: 0,
            },
          }),
        },
      ],
      stats: emptyStats({
        lines: {
          tier_sets: { "0": 7 },
          total: 10,
          hit: 7,
          per_tier: { unit: 7 },
          asserted_per_tier: {},
          asserted_only: 0,
        },
        branches: { tier_sets: { "0": 2 }, total: 4, hit: 2, per_tier: { unit: 2 } },
      }),
    },
  });
}

beforeEach(() => {
  window.__OTTO_COV__ = makeIndex();
  window.location.hash = "#/coverage";
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  dataModule._resetForTests();
  _resetSessionQueryForTests();
  delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
  window.location.hash = "";
  localStorage.clear();
  document.documentElement.classList.remove("dark-mode");
});

function makeFileChunk(overrides: Partial<FileChunk> = {}): FileChunk {
  return {
    stamp: "stamp-1",
    chunk: "x.c",
    path: "x.c",
    source: "int x;\n",
    lines: {},
    excluded: [],
    ...overrides,
  };
}

describe("App (Task 3 chrome wiring)", () => {
  it("renders GuardScreen instead of chrome when data is missing", () => {
    delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
    render(<App />);
    expect(screen.getByTestId("guard-screen")).toBeTruthy();
    expect(screen.queryByTestId("app-bar")).toBeNull();
  });

  it("#/coverage renders DirectoryPage (the real directory tree) inside AppShell chrome", () => {
    window.location.hash = "#/coverage";
    render(<App />);
    expect(screen.getByTestId("app-bar")).toBeTruthy();
    expect(screen.getByTestId("stats-card")).toBeTruthy();
    expect(screen.getByTestId("stats-row-all")).toBeTruthy();
    expect(screen.getByTestId("directory-tree")).toBeTruthy();
    expect(screen.getByTestId("tree-row-file:x.c")).toBeTruthy();
  });

  it("refuses a format-4 payload (no breakdown) with the unsupported-format guard", () => {
    window.__OTTO_COV__ = { ...makeIndex(), format: 4 };
    render(<App />);
    expect(screen.getByTestId("guard-screen").textContent).toContain("unsupported data format");
    expect(screen.queryByTestId("app-bar")).toBeNull();
  });

  it("with both breakdowns off, the tree still renders its totals", () => {
    window.__OTTO_COV__ = { ...makeIndex(), breakdown: { contexts: false, products: false } };
    render(<App />);
    // The root's line count, hit over total, exactly as the both-on report shows it.
    expect(screen.getByTestId("stats-row-all").textContent).toContain("7/10");
    expect(screen.getByTestId("tree-row-file:x.c")).toBeTruthy();
  });

  it("#/coverage/x.c renders the real FilePage with crumbs + stats resolved via findNode", async () => {
    vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(makeFileChunk());
    window.location.hash = "#/coverage/x.c";
    render(<App />);

    const heading = await screen.findByRole("heading", { level: 1 });
    expect(heading.textContent).toBe("x.c");
    expect(screen.getByTestId("app-bar")).toBeTruthy();
    expect(screen.getByTestId("stats-card")).toBeTruthy();
    expect(await screen.findByTestId("code-row-1")).toBeTruthy();
  });

  it("#/runs renders the real RunsPage (contexts grouped from runs) inside AppShell chrome", () => {
    window.location.hash = "#/runs";
    render(<App />);
    expect(screen.getByTestId("app-bar")).toBeTruthy();
    expect(screen.getByTestId("stats-card")).toBeTruthy();
    expect(screen.getByTestId("stats-row-all")).toBeTruthy();
    expect(screen.getByTestId("runs-card")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Runs & contexts");
  });

  it("#/tickets renders the real TicketsPage inside AppShell chrome", () => {
    window.__OTTO_COV__ = makeIndexBase({
      tier_order: ["unit"],
      tier_labels: { unit: "Unit" },
      tier_colors: { unit: "blue" },
      tickets: [
        {
          id: "PROJ-1",
          url: null,
          owned: 10,
          covered: 4,
          uncovered: 6,
          per_tier: { unit: 4 },
          asserted: { unit: 0 },
          tier_sets: {},
          chunk: "PROJ-1",
        },
      ],
    });
    window.location.hash = "#/tickets";
    render(<App />);
    expect(screen.getByTestId("app-bar")).toBeTruthy();
    expect(screen.getByTestId("stats-card")).toBeTruthy();
    expect(screen.getByTestId("tickets-card")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Tickets");
  });

  // #1838: opening the report's index.html from a file browser gives an empty
  // fragment, which useHashLocation reads as "/". It used to fall through to
  // NotFoundPlaceholder; it lands on the coverage root, rewriting the entry in
  // place so Back does not return to an empty page.
  it("an empty hash lands on the coverage root, replacing the history entry", () => {
    window.location.hash = "";
    const entries = window.history.length;
    render(<App />);
    expect(screen.getByTestId("directory-tree")).toBeTruthy();
    expect(screen.queryByTestId("not-found")).toBeNull();
    expect(window.location.hash).toBe("#/coverage");
    expect(window.history.length).toBe(entries);
  });

  it("a hash holding only a query lands on the coverage root and keeps the query", () => {
    window.location.hash = "#?x=1";
    render(<App />);
    expect(screen.getByTestId("directory-tree")).toBeTruthy();
    expect(window.location.hash).toBe("#/coverage?x=1");
  });

  it("an unknown route renders NotFoundPlaceholder without chrome", () => {
    window.location.hash = "#/nope";
    render(<App />);
    expect(screen.getByTestId("not-found")).toBeTruthy();
    expect(screen.queryByTestId("app-bar")).toBeNull();
  });

  // Regression: a file named "100%.c" is a legal display name but "%" is a
  // reserved URI character. Before this fix, DirectoryPage's onNavigate
  // wrote the raw name into the hash while App.tsx's segmentsFromWildcard
  // decodeURIComponent'd it back out on read — a real filename containing
  // "%" (not followed by two hex digits) threw URIError on the very next
  // render, uncaught by any error boundary, white-screening the whole app.
  // This exercises the FULL round trip through the real production wiring:
  // click (encode) -> hashchange -> route match -> decode -> findNode.
  it("clicking a file whose name contains '%' round-trips through encode/decode without throwing", async () => {
    vi.spyOn(dataModule, "loadFileChunk").mockResolvedValue(
      makeFileChunk({ chunk: "100_.c", path: "100%.c" }),
    );
    window.__OTTO_COV__ = makeIndexBase({
      tier_order: ["unit"],
      tier_labels: { unit: "Unit" },
      tier_colors: { unit: "blue" },
      total_lines: 3,
      tree: {
        name: "acme-fw",
        dirs: [],
        files: [
          {
            name: "100%.c",
            path: "100%.c",
            chunk: "100_.c",
            stats: emptyStats({
              lines: {
                tier_sets: { "0": 1 },
                total: 3,
                hit: 1,
                per_tier: { unit: 1 },
                asserted_per_tier: {},
                asserted_only: 0,
              },
            }),
          },
        ],
        stats: emptyStats({
          lines: {
            tier_sets: { "0": 1 },
            total: 3,
            hit: 1,
            per_tier: { unit: 1 },
            asserted_per_tier: {},
            asserted_only: 0,
          },
        }),
      },
    });
    window.location.hash = "#/coverage";
    render(<App />);

    expect(() => fireEvent.click(screen.getByTestId("name-file:100%.c"))).not.toThrow();

    expect(window.location.hash).toBe("#/coverage/100%25.c");
    const heading = await screen.findByRole("heading", { level: 1 });
    expect(heading.textContent).toBe("100%.c");
  });

  // Regression, exercised through the FULL production wiring (App's real
  // Router + AppShell + SearchPalette — the same shape as the "%" test
  // above): SearchPalette's Enter navigation used to write `location.hash`
  // directly, whose `hashchange` fires as a queued task, so a Ctrl+K
  // pressed right after Enter landed on the OUTGOING page's still-mounted
  // AppShell instead of the incoming one. No `await` between the
  // navigating Enter and the following Ctrl+K — that gap is the whole
  // point of the test.
  it("Ctrl+K pressed immediately after Enter-navigating to a file opens the palette on the NEW page", async () => {
    const user = userEvent.setup();
    vi.spyOn(dataModule, "loadSearchChunk").mockResolvedValue({
      stamp: "stamp-1",
      files: [{ chunk: "x.c", path: "x.c", text: "int x;\n", states: "c" }],
    });
    vi.spyOn(dataModule, "loadSymbolsChunk").mockResolvedValue({ stamp: "stamp-1", functions: [] });
    // Never resolves — keeps FilePage in `loading`, so `file-loading`'s
    // presence alone proves the route actually changed underneath.
    vi.spyOn(dataModule, "loadFileChunk").mockReturnValue(new Promise<FileChunk>(() => {}));
    window.location.hash = "#/coverage";
    render(<App />);
    expect(screen.getByTestId("directory-tree")).toBeTruthy();

    fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    const input = await screen.findByRole("searchbox", { name: "Search code, or @ for functions" });
    await user.type(input, "int x");
    const row = await screen.findByTestId("search-result-0");
    expect(row.getAttribute("data-target")).toContain("/coverage/x.c");

    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.keyDown(document, { key: "k", ctrlKey: true });

    expect(screen.getByTestId("file-loading")).toBeTruthy();
    expect(await screen.findByTestId("search-palette")).toBeTruthy();
  });
});
