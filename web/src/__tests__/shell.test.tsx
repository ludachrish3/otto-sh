// New-shell behavior: empty state -> import -> loaded chrome; theme menu
// toggles the html class; import errors surface without losing data.

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { MonitorSourceState } from "../api/export.gen";
import { useReviewStore } from "../data/reviewStore";
import { useUiStore } from "../ui/uiStore";

// `new URL(relative, import.meta.url)` (the brief's original form) throws
// "The URL must be of scheme file" under this project's vitest/jsdom setup;
// reviewstore.test.ts's fileURLToPath+dirname+join pattern is what already
// works here, so shell.test.tsx follows it for consistency.
const __dir = dirname(fileURLToPath(import.meta.url));
const MINIMAL = readFileSync(join(__dir, "../../fixtures/minimal.json"), "utf-8");

// jsdom (pinned here) doesn't implement `CSS.escape`
// (https://github.com/jsdom/jsdom/issues/3363), which react-aria's
// selection utilities call unconditionally when a Menu autofocuses or
// scrolls a selected/focused item into view. Without this, the ⋯ menu
// (AppBar's vendored Dropdown, same polyfill reviewbar.test.tsx and
// events_panel.test.tsx need) throws on interaction here too. Polyfill per
// the CSSOM spec so real component behavior — not the test environment —
// is what's under test.
if (typeof globalThis.CSS === "undefined") {
  Object.defineProperty(globalThis, "CSS", {
    value: { escape: (value: string) => value.replace(/[^a-zA-Z0-9_-]/gu, (ch) => `\\${ch}`) },
    writable: true,
  });
}

function resetStore() {
  useReviewStore.setState({
    sessions: [],
    rawMonitorSessions: null,
    sourceName: null,
    warnings: [],
    importError: null,
    activeSessionId: null,
    range: null,
    mode: null,
    source: null,
    pendingSource: null,
    lastSourceStamp: null,
    sourceKindUnresolved: false,
    resyncUnresolved: false,
    covered: null,
  });
}

/** A server source the tab has installed, as /api/mode answers it. */
function serverSource(kind: "live" | "db" | "json", unsaved = 0): MonitorSourceState {
  return {
    mode: kind === "live" ? "live" : "review",
    kind,
    source: kind === "live" ? null : `a.${kind}`,
    token: "A",
    editable: true,
    unsaved,
    revision: 0,
    observed_at: "2026-07-18T12:00:00+00:00",
  };
}

/** Dispatches a window drop of `file`; returns whether it was prevented. */
function dropFile(file: File): boolean {
  const drop = new Event("drop", { cancelable: true });
  Object.defineProperty(drop, "dataTransfer", { value: { files: [file] } });
  window.dispatchEvent(drop);
  return drop.defaultPrevented;
}

beforeEach(() => {
  // Topology is the "/" landing now (route swap); none of this file's tests
  // are about topology (they exercise AppBar chrome/import/menus), and one
  // ("surfaces an import error and keeps prior data") explicitly asserts
  // grid content (overview-page, subject-link-solo) — start every test at
  // the grid's new home so importMinimal's "review-bar" wait doesn't hang
  // behind an unmounted TopologyPage (jsdom has no ResizeObserver, which
  // @xyflow/react needs on mount).
  window.location.hash = "#/hosts";
});
afterEach(() => {
  // vitest's config doesn't set `test.globals: true`, so
  // @testing-library/react's automatic afterEach(cleanup) registration
  // never kicks in — without this, a menu portal from one test's render()
  // lingers in the document for the next test's queries.
  cleanup();
  resetStore();
  useUiStore.setState({
    paletteOpen: false,
    theme: "light",
    switchPrompt: null,
    exportDialogOpen: false,
  });
  vi.unstubAllGlobals();
  localStorage.clear();
  document.documentElement.classList.remove("dark", "dark-mode");
});

async function importMinimal() {
  const file = new File([MINIMAL], "minimal.json", { type: "application/json" });
  fireEvent.change(screen.getByTestId("import-input"), { target: { files: [file] } });
  // status-text is gone (spec decision 9) — loaded-historical chrome is the
  // ReviewBar, which renders only once a session with bounds exists.
  await waitFor(() => expect(screen.getByTestId("review-bar")).toBeTruthy());
}

describe("App shell", () => {
  // Not "with no backend fetches": App unconditionally issues the one-shot
  // boot fetch on mount (App.tsx's bootstrapFromServer -> GET /api/mode —
  // bootstrap.ts documents it as the shell's ONLY boot fetch), soft-failing
  // in jsdom. The old title claimed otherwise and nothing asserted it.
  it("boots to the empty review state", () => {
    render(<App />);
    expect(screen.getByTestId("empty-review")).toBeTruthy();
  });

  // The app-bar mark and the tab favicon are one file: index.html's <link
  // rel="icon"> and AppBar's import both name it, and Vite emits it once.
  it("app-bar brand mark is the same image as the tab favicon", () => {
    render(<App />);
    const mark = screen.getByTestId("brand-mark");
    const html = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "../../index.html"),
      "utf8",
    );
    const favicon = /<link rel="icon"[^>]*href="(?<href>[^"]+)"/u.exec(html)?.groups?.["href"];
    expect(favicon).toBe("/src/assets/otto-mark.png");
    // jsdom serializes the CSS url() with quotes.
    expect(mark.style.backgroundImage).toBe(`url("${favicon}")`);
  });

  // There is deliberately no "renders no status text or dot" test here. Those
  // testids (spec decision 9) have never existed in this codebase — absence
  // assertions on ids nothing renders are green against every possible
  // product, which is exactly the shape testid_integrity.test.ts now rejects.
  // The decision's real pins: ReconnectingBanner is the connection state's
  // ONE render site (reconnectingbanner.test.tsx, all three connection arms),
  // and loaded-historical chrome is the ReviewBar (importMinimal above).

  it("imports a fixture through the hidden input", async () => {
    render(<App />);
    await importMinimal();
    expect(screen.queryByTestId("empty-review")).toBeNull();
  });

  it("surfaces an import error and keeps prior data", async () => {
    render(<App />);
    await importMinimal();
    const bad = new File(["{}"], "bad.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("import-input"), { target: { files: [bad] } });
    const banner = await screen.findByTestId("import-error");
    expect(banner.textContent).toContain(useReviewStore.getState().importError);
    expect(screen.getByTestId("review-bar")).toBeTruthy();
    // Prior data is still rendered underneath the banner, not replaced by it.
    expect(screen.getByTestId("overview-page")).toBeTruthy();
    expect(screen.getByTestId("subject-link-solo")).toBeTruthy();

    fireEvent.click(screen.getByTestId("import-error-dismiss"));
    expect(screen.queryByTestId("import-error")).toBeNull();
    expect(useReviewStore.getState().importError).toBeNull();
  });

  it("a subsequent successful import clears a prior import error", async () => {
    render(<App />);
    await importMinimal();
    const bad = new File(["{}"], "bad.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("import-input"), { target: { files: [bad] } });
    await screen.findByTestId("import-error");

    // Re-importing good data (no dismiss click) must clear the stale banner
    // itself — a fresh import is a stronger signal than the dismiss button.
    await importMinimal();
    expect(screen.queryByTestId("import-error")).toBeNull();
    expect(useReviewStore.getState().importError).toBeNull();
  });

  // Plan 5b final-review Finding [1]: `state.warnings` (dropped bad-timestamp
  // rows — see data/exportDoc.ts's dropInvalidTimestamps) had no render
  // site — "drop and warn" was, in practice, "drop silently." This proves
  // the real end-to-end wiring: a document with one dropped row, imported
  // through the real Import front door (not a direct store poke), surfaces
  // the warning in the shell; dismissing it hides it; a fresh warning after
  // dismissal shows again.
  it("a document with a dropped row surfaces the data-warnings banner; dismiss hides it; a fresh warning re-shows it", async () => {
    const withBadRow = JSON.stringify({
      format: 1,
      sessions: [
        {
          id: "warn-fixture",
          start: "2026-07-01T08:00:00Z",
          lab: { hosts: [{ id: "solo", element: "solo" }] },
          metrics: [
            { timestamp: "2026-07-01T08:00:00Z", host: "solo", label: "CPU %", value: 1 },
            { timestamp: "not-a-timestamp", host: "solo", label: "CPU %", value: 2 },
          ],
        },
      ],
    });
    render(<App />);
    const file = new File([withBadRow], "warn-fixture.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("import-input"), { target: { files: [file] } });
    await waitFor(() => expect(screen.getByTestId("review-bar")).toBeTruthy());

    const banner = await screen.findByTestId("data-warnings-banner");
    expect(banner.textContent).toContain("dropped 1 metric with invalid timestamp");

    fireEvent.click(screen.getByTestId("data-warnings-dismiss"));
    expect(screen.queryByTestId("data-warnings-banner")).toBeNull();

    // A fresh warning (a second bad-row import) re-shows the banner rather
    // than staying suppressed by the earlier dismissal.
    const secondBadRow = JSON.stringify({
      format: 1,
      sessions: [
        {
          id: "warn-fixture-2",
          start: "2026-07-01T09:00:00Z",
          lab: { hosts: [{ id: "solo", element: "solo" }] },
          metrics: [{ timestamp: "still-not-a-timestamp", host: "solo", label: "CPU %", value: 3 }],
        },
      ],
    });
    const file2 = new File([secondBadRow], "warn-fixture-2.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("import-input"), { target: { files: [file2] } });
    const reshown = await screen.findByTestId("data-warnings-banner");
    expect(reshown.textContent).toContain("dropped 1 metric with invalid timestamp");
  });

  it("theme menu item toggles the html dark-mode class and persists", async () => {
    render(<App />);
    const before = document.documentElement.classList.contains("dark-mode");
    fireEvent.click(screen.getByTestId("overflow-menu"));
    fireEvent.click(await screen.findByTestId("menu-theme"));
    expect(document.documentElement.classList.contains("dark-mode")).toBe(!before);
    expect(localStorage.getItem("otto-theme")).toBe(before ? "light" : "dark");
  });

  // react-aria's usePress listens for the pointer-event sequence a real
  // interaction produces, not the single synthetic `click` event
  // fireEvent.click dispatches (see reviewbar.test.tsx's openSessionPicker
  // comment) — userEvent synthesizes that sequence.
  it("Import overflow item opens the file picker (menu-import -> openImportPicker)", async () => {
    const user = userEvent.setup();
    render(<App />);
    // ImportProvider mounts this hidden input and wires openImportPicker's
    // module-level `picker` callback to its .click(); spying on the real
    // instance (rather than the prototype) pins the assertion to this
    // exact input, not just "some input somewhere got clicked".
    const input = screen.getByTestId("import-input") as HTMLInputElement;
    const clickSpy = vi.spyOn(input, "click");
    await user.click(screen.getByTestId("overflow-menu"));
    await user.click(await screen.findByTestId("menu-import"));
    expect(clickSpy).toHaveBeenCalledOnce();
  });

  // AppBar's `Dropdown.Item` for export sets `isDisabled={!hasData}` — no
  // data has been imported yet at boot, so the item must render disabled.
  // (Task 7 decision 8: the overflow's Export entry is now ALWAYS present,
  // regardless of mode — the old live-only <ExportButton /> is gone, and
  // live mode's own dedicated export glyph is a separate `export-button`
  // control, not this menu item — so this assertion holds in every mode.)
  it("Export overflow item is disabled with no data loaded (menu-export -> isDisabled)", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByTestId("overflow-menu"));
    const exportItem = await screen.findByTestId("menu-export");
    expect(exportItem.getAttribute("aria-disabled")).toBe("true");
  });

  it("overflow menu is icon-advanced: chord addons on action rows, none on the chord-less theme row", async () => {
    const user = userEvent.setup();
    render(<App />);
    // menu-palette only renders once data is loaded (Finding [1]).
    await importMinimal();
    await user.click(screen.getByTestId("overflow-menu"));
    // jsdom is non-mac -> Ctrl-form labels (shortcuts.ts formatBinding).
    expect((await screen.findByTestId("menu-import")).textContent).toContain("Ctrl I");
    expect(screen.getByTestId("menu-export").textContent).toContain("Ctrl S");
    // Theme is now chord-less (⌘L removed — macOS captures it): no keycap addon.
    expect(screen.getByTestId("menu-theme").textContent).not.toContain("Ctrl");
    expect(screen.getByTestId("menu-palette").textContent).toContain("Ctrl K");
  });

  // #884: the row opens the palette, so it is named for the palette — not
  // "Keyboard shortcuts…", which in the coverage report opens a real
  // shortcuts sheet (covapp/chrome/ShortcutsDialog.tsx).
  it("Command palette… menu item is named for and opens the command palette", async () => {
    const user = userEvent.setup();
    render(<App />);
    await importMinimal();
    await user.click(screen.getByTestId("overflow-menu"));
    const item = await screen.findByTestId("menu-palette");
    expect(item.textContent).toContain("Command palette…");
    expect(item.textContent).not.toContain("Keyboard shortcuts");
    await user.click(item);
    expect(useUiStore.getState().paletteOpen).toBe(true);
  });

  // Finding [1]: CommandLayer mounts only inside App's hasData Router
  // branch (no shortcuts on the EmptyState screen, per spec) — the
  // AppBar's palette triggers (SearchTrigger, the overflow menu's
  // "Command palette…" row) must not render before data exists, or an
  // openPalette() call queues against nothing and the palette springs
  // open the instant data loads.
  it("palette triggers are absent on the empty state and appear once data loads", async () => {
    render(<App />);
    expect(screen.queryByTestId("search-trigger")).toBeNull();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("overflow-menu"));
    expect(screen.queryByTestId("menu-palette")).toBeNull();
    await user.keyboard("{Escape}");
    await importMinimal();
    expect(screen.getByTestId("search-trigger")).toBeTruthy();
  });

  it("a drop on a live source is ignored", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.reject(new Error("offline"))),
    );
    useReviewStore.setState({ source: serverSource("live"), mode: "live" });
    render(<App />);
    const file = new File([MINIMAL], "minimal.json", { type: "application/json" });
    const read = vi.spyOn(file, "text");

    expect(dropFile(file)).toBe(true);
    // The drop is refused before the file is read: nothing is left to settle.
    expect(read).not.toHaveBeenCalled();

    expect(useReviewStore.getState().sourceName).toBeNull();
    expect(useReviewStore.getState().sessions).toHaveLength(0);
    expect(useUiStore.getState().switchPrompt).toBeNull();
    expect(useReviewStore.getState().source?.kind).toBe("live");
    // Nor does the overflow menu offer Import there.
    const user = userEvent.setup();
    await user.click(screen.getByTestId("overflow-menu"));
    await screen.findByTestId("menu-theme");
    expect(screen.queryByTestId("menu-import")).toBeNull();
  });

  it("a drop on a .json source opens the switch prompt; Cancel closes it", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.reject(new Error("offline"))),
    );
    useReviewStore.setState({ source: serverSource("json", 1), mode: "review" });
    render(<App />);

    dropFile(new File([MINIMAL], "b.json", { type: "application/json" }));

    const dialog = await screen.findByTestId("confirm-switch");
    expect(dialog.textContent).toContain(
      "Opening b.json discards 1 unsaved change to a.json. Export first to keep them.",
    );
    // Cancel holds focus: Enter never discards the unsaved change.
    expect(document.activeElement).toBe(screen.getByTestId("confirm-switch-cancel"));
    fireEvent.click(screen.getByTestId("confirm-switch-cancel"));
    await waitFor(() => expect(screen.queryByTestId("confirm-switch")).toBeNull());
    expect(useUiStore.getState().switchPrompt).toBeNull();
    expect(useReviewStore.getState().source?.token).toBe("A");
  });
});
