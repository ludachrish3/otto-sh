// Shared vitest fixtures for covapp tests. App.test.tsx and
// AppShell.test.tsx each hand-rolled their own
// emptyStats()/makeIndex()/CSS.escape polyfill — identical boilerplate,
// duplicated. This module is the one copy; every covapp test file that
// needs a fixture IndexPayload imports from here instead of
// re-declaring it.
import { act } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach } from "vitest";
import { ToastViewport } from "@/ui/Toast";
import { FocusProvider } from "./focus";
import { SourceColumnsProvider } from "./sourceColumns";
import type { DirNode, IndexPayload, RunJson, Stats } from "./types";
import { EXPECTED_DATA_FORMAT } from "./types";

// jsdom (pinned for this project) doesn't implement `CSS.escape`
// (https://github.com/jsdom/jsdom/issues/3363), which react-aria's
// selection utilities call unconditionally when a Menu autofocuses or
// scrolls a selected/focused item into view — same polyfill
// web/src/__tests__/shell.test.tsx installs for the vendored Dropdown.
// Side effect runs at import time, so importing this module is enough.
if (typeof globalThis.CSS === "undefined") {
  Object.defineProperty(globalThis, "CSS", {
    value: { escape: (value: string) => value.replace(/[^a-zA-Z0-9_-]/gu, (ch) => `\\${ch}`) },
    writable: true,
  });
}

/** All-zero `Stats`, the common case for a fixture node nobody's exercising
 * numbers on. Pass `overrides` for a scenario that needs specific counts —
 * `per_tier`/`ctx_lines` overrides replace the whole sub-object, matching
 * how callers already built ad hoc stats fixtures before this migration. */
export function emptyStats(overrides: Partial<Stats> = {}): Stats {
  return {
    lines: {
      total: 0,
      hit: 0,
      per_tier: {},
      tier_sets: {},
      asserted_per_tier: {},
      asserted_only: 0,
    },
    branches: { total: 0, hit: 0, per_tier: {}, tier_sets: {} },
    flags: { stale: 0, aging: 0, excluded: 0 },
    ctx_lines: {},
    product_lines: {},
    ctx_product_tier_sets: {},
    ctx_tier_sets: {},
    product_tier_sets: {},
    ...overrides,
  };
}

/** Single-tier signature maps for `Stats.ctx_tier_sets`/`product_tier_sets`:
 * every key's lines were hit by tier index `tier` alone (`"0"` by default, the
 * `system` tier of `makeIndex`, which is also `makeRun`'s default tier). A key
 * with no lines is in no map. Overlapping tiers are written out explicitly. */
export function tierSetsFor(
  perKey: Record<string, number>,
  tier = 0,
): Record<string, Record<string, number>> {
  const out: Record<string, Record<string, number>> = {};
  for (const [key, n] of Object.entries(perKey)) {
    if (n > 0) out[key] = { [String(tier)]: n };
  }
  return out;
}

/** A one-level tree whose file nodes carry the given per-label hit-line
 * counts (`stats.ctx_lines`, and the matching single-tier
 * `stats.ctx_tier_sets` of `tierSetsFor`), rolled up into the root the way
 * `spa_data._add_stats` rolls them: a line lives in one file, so the root's
 * per-label count is the sum of its files'. `files` maps a display path to
 * `{label: distinct lines that label's captures hit in that file}`.
 * `labelTiers` names a label's tier index (default 0). */
export function ctxTree(
  files: Record<string, Record<string, number>>,
  total = 0,
  labelTiers: Record<string, number> = {},
): DirNode {
  // A label's lines were hit by its own tier (index 0 when not named).
  const setsOf = (perLabel: Record<string, number>) => {
    const out: Record<string, Record<string, number>> = {};
    for (const [label, n] of Object.entries(perLabel)) {
      Object.assign(out, tierSetsFor({ [label]: n }, labelTiers[label] ?? 0));
    }
    return out;
  };
  const root: Record<string, number> = {};
  for (const perLabel of Object.values(files)) {
    for (const [label, n] of Object.entries(perLabel)) root[label] = (root[label] ?? 0) + n;
  }
  return {
    name: "acme-fw",
    dirs: [],
    files: Object.entries(files).map(([path, perLabel]) => ({
      name: path.split("/").pop() ?? path,
      path,
      chunk: path.replaceAll("/", "_"),
      stats: emptyStats({ ctx_lines: perLabel, ctx_tier_sets: setsOf(perLabel) }),
    })),
    stats: emptyStats({
      lines: {
        total,
        hit: 0,
        per_tier: {},
        tier_sets: {},
        asserted_per_tier: {},
        asserted_only: 0,
      },
      ctx_lines: root,
      ctx_tier_sets: setsOf(root),
    }),
  };
}

/** A minimal-but-valid `RunJson` — contexts.test.ts and RunsPage.test.tsx
 * both build several of these per test, and DirectoryPage.test.tsx
 * hand-rolled two before this existed. `id` defaults to 1 so a
 * single-call site doesn't need to think about it; give every run in a
 * multi-run fixture an explicit `id` (it's also the `run_contrib` lookup
 * key). Pass `overrides` to replace any field wholesale. */
export function makeRun(overrides: Partial<RunJson> = {}): RunJson {
  return {
    id: 1,
    tier: "system",
    label: "nightly-full",
    source: "run",
    board: "stm32h7-rev3",
    host: "router-a",
    product: "",
    run_dir: "",
    labs: [],
    captured_at: "2026-07-21",
    captured_at_display: "2026-07-21 00:00 UTC",
    tester: null,
    ticket: null,
    note: null,
    base_commit: "8f3c21abcdef",
    dirty_remap: false,
    aging: false,
    ...overrides,
  };
}

/** A minimal-but-valid `IndexPayload` (empty tree, no runs). Pass
 * `overrides` to replace any top-level key wholesale — the same pattern
 * AppShell.test.tsx used before this migration. */
export function makeIndex(overrides: Partial<IndexPayload> = {}): IndexPayload {
  return {
    format: EXPECTED_DATA_FORMAT,
    stamp: "stamp-1",
    generated_at: "2026-07-25 00:00 UTC",
    otto_version: "0.0.0",
    report_title: "acme-fw",
    tier_order: ["system", "unit"],
    tier_labels: { system: "System (e2e)", unit: "Unit" },
    tier_colors: { system: "green", unit: "blue" },
    state_colors: { uncovered: "#f4a9a8", excluded: "grey", stale: "violet", aging: "tan" },
    thresholds: { high: 80, medium: 70 },
    stat_types: ["line", "branch", "decision"],
    runs: [],
    products: [],
    breakdown: { contexts: true, products: true },
    overrides: [],
    run_contrib: {},
    total_lines: 0,
    tree: { name: "acme-fw", dirs: [], files: [], stats: emptyStats() },
    tickets: [],
    tickets_totals: {
      owned: 0,
      covered: 0,
      uncovered: 0,
      per_tier: {},
      asserted: {},
      tier_sets: {},
    },
    ...overrides,
  };
}

/** `useFocus()` requires a `FocusProvider` ancestor (same "throws without
 * a provider" contract `Toast.tsx`'s `useToast()` already has), and
 * `FocusProvider` itself calls `useToast()` — so every covapp test that
 * renders a component reachable from `AppShell` (i.e. all of them) needs
 * both providers mounted above it. Pass as RTL's `render` `wrapper` option
 * (`render(ui, { wrapper: Providers })`) rather than hand-wrapping JSX at
 * each call site. */
export function Providers({ children }: { children: ReactNode }) {
  return (
    <FocusProvider>
      <SourceColumnsProvider>{children}</SourceColumnsProvider>
      <ToastViewport />
    </FocusProvider>
  );
}

// jsdom has no `matchMedia`. One controllable stub, installed at import, is the
// only viewport model covapp tests use: it answers `not all and (min-width:
// Npx)` queries (width < N) from a settable width and fires `change` listeners (a bare `resize` event
// never reaches a media-query listener). Default width is wide.
type MediaListener = (e: MediaQueryListEvent) => void;
const DEFAULT_VIEWPORT_WIDTH = 1280;
let viewportWidth = DEFAULT_VIEWPORT_WIDTH;
const mediaListeners = new Set<{ query: string; listener: MediaListener }>();

const BELOW_WIDTH_QUERY = /^not all and \(min-width:\s*(?<px>\d+(?:\.\d+)?)px\)$/u;

function mediaMatches(query: string): boolean {
  const px = BELOW_WIDTH_QUERY.exec(query)?.groups?.["px"];
  return px === undefined ? false : viewportWidth < Number(px);
}

// The deprecated addListener/removeListener pair is never used by the module.
const unused = () => undefined;

window.matchMedia = ((query: string) => ({
  media: query,
  get matches() {
    return mediaMatches(query);
  },
  onchange: null,
  addEventListener: (_type: string, listener: MediaListener) => {
    mediaListeners.add({ query, listener });
  },
  removeEventListener: (_type: string, listener: MediaListener) => {
    for (const entry of mediaListeners) {
      if (entry.query === query && entry.listener === listener) mediaListeners.delete(entry);
    }
  },
  addListener: unused,
  removeListener: unused,
  dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

/** Set the viewport width and notify every media-query `change` listener
 * whose answer flipped. Wrap in `act()` when components are mounted. */
export function setViewportWidth(px: number): void {
  const before = new Map([...mediaListeners].map((e) => [e, mediaMatches(e.query)]));
  viewportWidth = px;
  Object.defineProperty(window, "innerWidth", { configurable: true, value: px });
  for (const entry of [...mediaListeners]) {
    const now = mediaMatches(entry.query);
    if (before.get(entry) !== now) {
      entry.listener({ matches: now, media: entry.query } as MediaQueryListEvent);
    }
  }
}

// The harness owns its own reset: every test file that imports this module
// gets the default width back, and no listener survives, after each test.
// Registered at import, so it runs after the importing file's own afterEach
// hooks (vitest runs after-hooks in stack order), i.e. after unmounting.
afterEach(() => {
  act(() => setViewportWidth(DEFAULT_VIEWPORT_WIDTH));
  mediaListeners.clear();
});
