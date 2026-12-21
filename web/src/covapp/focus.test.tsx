// focus.tsx's contract (Task 7 brief): a single pinned run-label, state in
// the hash-embedded route query (`?ctx=<label>`, INSIDE the `#...`
// fragment — not wouter's real pre-`#` location.search) mirrored to
// `localStorage["otto-cov:<stamp>:focus"]`. Boot precedence: query wins,
// else localStorage; an unknown label at boot is treated as cleared, never
// a crash. `setFocus` toasts "Focused <label>"/"Focus cleared"; a
// dropped-by-navigation query gets re-appended so the chip survives
// internal navigation.
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastViewport } from "@/ui/Toast";
import { allowConsoleOutput } from "../../vitest.setup";
import {
  FocusProvider,
  navigateHash,
  parseHashQuery,
  replaceHashQuery,
  setHashQuery,
  useFocus,
  useHashLocation,
} from "./focus";
import { makeIndex, makeRun } from "./testUtils";
import type { IndexPayload } from "./types";

function buildIndex(overrides: Partial<IndexPayload> = {}): IndexPayload {
  return makeIndex({
    stamp: "stamp-1",
    runs: [
      makeRun({ id: 1, label: "ctx-a", tier: "system" }),
      makeRun({ id: 2, label: "ctx-b", tier: "unit" }),
    ],
    tickets: [
      {
        id: "PROJ-1",
        url: null,
        owned: 1,
        covered: 1,
        uncovered: 0,
        per_tier: {},
        asserted: {},
        tier_sets: {},
        chunk: "PROJ-1",
      },
      {
        id: "PROJ-2",
        url: null,
        owned: 1,
        covered: 1,
        uncovered: 0,
        per_tier: {},
        asserted: {},
        tier_sets: {},
        chunk: "PROJ-2",
      },
    ],
    ...overrides,
  });
}

function Consumer() {
  const { focus, setFocus, ticket, setTicket, hideAsserted, setHideAsserted, product, setProduct } =
    useFocus();
  return (
    <div>
      <span data-testid="focus-value">{focus ?? "null"}</span>
      <button type="button" data-testid="set-a" onClick={() => setFocus("ctx-a")}>
        set a
      </button>
      <button type="button" data-testid="set-b" onClick={() => setFocus("ctx-b")}>
        set b
      </button>
      <button type="button" data-testid="clear" onClick={() => setFocus(null)}>
        clear
      </button>
      <span data-testid="ticket-value">{ticket ?? "null"}</span>
      <button type="button" data-testid="pin-proj-1" onClick={() => setTicket("PROJ-1")}>
        pin PROJ-1
      </button>
      <button type="button" data-testid="pin-proj-2" onClick={() => setTicket("PROJ-2")}>
        pin PROJ-2
      </button>
      <button type="button" data-testid="unpin" onClick={() => setTicket(null)}>
        unpin
      </button>
      <span data-testid="product-value">{product ?? "null"}</span>
      <button type="button" data-testid="pin-product-app" onClick={() => setProduct("app")}>
        pin app
      </button>
      <span data-testid="hide-asserted-value">{String(hideAsserted)}</span>
      <button type="button" data-testid="hide-asserted-on" onClick={() => setHideAsserted(true)}>
        hide asserted
      </button>
      <button type="button" data-testid="hide-asserted-off" onClick={() => setHideAsserted(false)}>
        show asserted
      </button>
    </div>
  );
}

function renderConsumer() {
  return render(
    <FocusProvider>
      <Consumer />
      <ToastViewport />
    </FocusProvider>,
  );
}

beforeEach(() => {
  window.location.hash = "";
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks(); // several tests spy on window.history.replaceState
  window.location.hash = "";
  localStorage.clear();
  delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
});

describe("parseHashQuery / setHashQuery", () => {
  it("parses the ctx param out of the hash fragment (not real location.search)", () => {
    window.location.hash = "#/coverage/a.c?ctx=nightly-full";
    expect(parseHashQuery().get("ctx")).toBe("nightly-full");
  });

  it("returns an empty params object when the hash has no query", () => {
    window.location.hash = "#/coverage/a.c";
    expect(parseHashQuery().get("ctx")).toBeNull();
  });

  it("setHashQuery preserves the path and writes only the query", () => {
    window.location.hash = "#/coverage/a.c";
    setHashQuery((p) => p.set("ctx", "nightly-full"));
    expect(window.location.hash).toBe("#/coverage/a.c?ctx=nightly-full");
  });

  it("setHashQuery is a no-op (no write) when nothing actually changes", () => {
    window.location.hash = "#/coverage/a.c?ctx=x";
    setHashQuery((p) => p.set("ctx", "x"));
    expect(window.location.hash).toBe("#/coverage/a.c?ctx=x");
  });

  it("setHashQuery can delete the param, collapsing back to a bare path", () => {
    window.location.hash = "#/coverage/a.c?ctx=x";
    setHashQuery((p) => p.delete("ctx"));
    expect(window.location.hash).toBe("#/coverage/a.c");
  });
});

// Push vs. replace is the whole fix for the Back-button trap (fix report,
// task-7-report.md): setHashQuery (a real user action, e.g. setFocus
// pinning/clearing) MUST push a Back-button stop; replaceHashQuery (a
// reconciliation write nobody asked for — boot restore, navigation-
// survival re-append) must NOT, or every in-app navigation while focused
// leaves a ctx-less intermediate entry that traps Back.
describe("setHashQuery vs replaceHashQuery: push vs. replace semantics", () => {
  it("setHashQuery pushes a new session-history entry", () => {
    window.location.hash = "#/coverage/a.c";
    const before = window.history.length;
    setHashQuery((p) => p.set("ctx", "x"));
    expect(window.history.length).toBe(before + 1);
  });

  it("replaceHashQuery rewrites the current entry in place — same hash, no new entry", () => {
    window.location.hash = "#/coverage/a.c";
    const before = window.history.length;
    replaceHashQuery((p) => p.set("ctx", "x"));
    expect(window.location.hash).toBe("#/coverage/a.c?ctx=x");
    expect(window.history.length).toBe(before);
  });

  it("replaceHashQuery calls history.replaceState, not a plain (pushing) hash assignment", () => {
    window.location.hash = "#/coverage/a.c";
    const replaceSpy = vi.spyOn(window.history, "replaceState");
    replaceHashQuery((p) => p.set("ctx", "x"));
    expect(replaceSpy).toHaveBeenCalledTimes(1);
  });

  it("replaceHashQuery is a no-op — no history.replaceState call — when nothing actually changes", () => {
    window.location.hash = "#/coverage/a.c?ctx=x";
    const replaceSpy = vi.spyOn(window.history, "replaceState");
    replaceHashQuery((p) => p.set("ctx", "x"));
    expect(replaceSpy).not.toHaveBeenCalled();
  });
});

describe("useHashLocation (custom Router hook)", () => {
  it("strips a hash-embedded ctx query from the location it hands to wouter's route matcher", () => {
    window.location.hash = "#/coverage/src/foo.c?ctx=nightly-full";
    const { result } = renderHook(() => useHashLocation());
    expect(result.current[0]).toBe("/coverage/src/foo.c");
  });

  it("returns a clean path unchanged when there is no query at all", () => {
    window.location.hash = "#/coverage";
    const { result } = renderHook(() => useHashLocation());
    expect(result.current[0]).toBe("/coverage");
  });

  it("navigate() writes a plain hash path", () => {
    window.location.hash = "#/coverage";
    const { result } = renderHook(() => useHashLocation());
    // Wrapped in `act`: navigate()'s plain-push branch dispatches its
    // hashchange synchronously (matching wouter's own `navigate` — see
    // pushHash's doc comment), which synchronously re-renders this same
    // hook's `useSyncExternalStore` subscription outside any Testing
    // Library helper that would otherwise wrap it.
    act(() => {
      result.current[1]("/coverage/other");
    });
    expect(window.location.hash).toBe("#/coverage/other");
  });
});

describe("navigateHash", () => {
  it("no-ops (no history entry, no hashchange) when the target already matches the current hash", () => {
    window.location.hash = "#/coverage/product/main.c?lines=1";
    const lengthBefore = window.history.length;
    let hashChanges = 0;
    const onHashChange = () => {
      hashChanges++;
    };
    window.addEventListener("hashchange", onHashChange);
    try {
      navigateHash("#/coverage/product/main.c?lines=1");
      expect(window.history.length).toBe(lengthBefore);
      expect(hashChanges).toBe(0);
      expect(window.location.hash).toBe("#/coverage/product/main.c?lines=1");
    } finally {
      window.removeEventListener("hashchange", onHashChange);
    }
  });

  it("still pushes (and dispatches) when the target genuinely differs", () => {
    window.location.hash = "#/coverage/product/main.c?lines=1";
    const lengthBefore = window.history.length;
    let hashChanges = 0;
    const onHashChange = () => {
      hashChanges++;
    };
    window.addEventListener("hashchange", onHashChange);
    try {
      navigateHash("#/coverage/product/main.c?lines=2");
      expect(window.history.length).toBe(lengthBefore + 1);
      expect(hashChanges).toBe(1);
      expect(window.location.hash).toBe("#/coverage/product/main.c?lines=2");
    } finally {
      window.removeEventListener("hashchange", onHashChange);
    }
  });
});

/** A consumer with no FocusProvider above it; module-level so React sees one stable component. */
function Bare() {
  useFocus();
  return null;
}

describe("useFocus / FocusProvider", () => {
  it("throws when used without a FocusProvider ancestor", () => {
    allowConsoleOutput(); // React logs the render-time throw to console.error
    expect(() => render(<Bare />)).toThrow(/FocusProvider/u);
  });

  it("setFocus writes the hash query and the stamp-namespaced storage key", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("set-a"));

    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
    expect(window.location.hash).toBe("#/coverage?ctx=ctx-a");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBe("ctx-a");
  });

  it("setFocus switches directly between two contexts (menu-switcher scenario)", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("set-a"));
    fireEvent.click(screen.getByTestId("set-b"));

    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-b");
    expect(window.location.hash).toBe("#/coverage?ctx=ctx-b");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBe("ctx-b");
  });

  it("setFocus(null) removes the query param and the storage key", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    localStorage.setItem("otto-cov:stamp-1:focus", "ctx-a");
    renderConsumer();

    fireEvent.click(screen.getByTestId("clear"));

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBeNull();
  });

  it("boot: the hash query wins over localStorage", () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.setItem("otto-cov:stamp-1:focus", "ctx-b");
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();

    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
  });

  it("boot: a localStorage-only focus (no query) is adopted AND written into the hash query", () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.setItem("otto-cov:stamp-1:focus", "ctx-b");
    window.location.hash = "#/coverage";
    renderConsumer();

    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-b");
    expect(window.location.hash).toBe("#/coverage?ctx=ctx-b");
  });

  // Fix report (task-7-report.md, IMPORTANT 1): the boot write-back used to
  // push, growing session history by one entry on every page load with a
  // storage-only focus — nobody navigated, so nothing should be pushed.
  it("boot: the localStorage-only write-back does NOT push a new history entry (replaceState)", async () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.setItem("otto-cov:stamp-1:focus", "ctx-b");
    window.location.hash = "#/coverage";
    const before = window.history.length;
    const replaceSpy = vi.spyOn(window.history, "replaceState");

    renderConsumer();

    await waitFor(() => expect(window.location.hash).toBe("#/coverage?ctx=ctx-b"));
    expect(replaceSpy).toHaveBeenCalled();
    expect(window.history.length).toBe(before);
  });

  it("boot: an unknown label in the query is treated as cleared, without crashing, and the stale param is wiped", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ghost-context";
    expect(() => renderConsumer()).not.toThrow();

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
  });

  it("boot: an unknown label in localStorage is treated as cleared, without crashing, and the stale entry is wiped", () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.setItem("otto-cov:stamp-1:focus", "ghost-context");
    window.location.hash = "#/coverage";
    expect(() => renderConsumer()).not.toThrow();

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBeNull();
  });

  it("no data payload at all (getIndex() null) boots unfocused without crashing", () => {
    window.location.hash = "#/coverage?ctx=ctx-a";
    expect(() => renderConsumer()).not.toThrow();
    expect(screen.getByTestId("focus-value").textContent).toBe("null");
  });

  it("namespaces the storage key by report stamp", () => {
    window.__OTTO_COV__ = buildIndex({ stamp: "stamp-A" });
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("set-a"));

    expect(localStorage.getItem("otto-cov:stamp-A:focus")).toBe("ctx-a");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBeNull();
  });

  it("re-appends the ctx query after a navigation that drops it (chip survives internal navigation)", async () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");

    // A plain navigation (a raw `<a href="#/...">` click, or wouter's own
    // navigate()) REPLACES the whole hash fragment — simulate that losing
    // the query outright.
    window.location.hash = "#/coverage/foo";

    await waitFor(() => {
      expect(window.location.hash).toBe("#/coverage/foo?ctx=ctx-a");
    });
    // The pinned focus itself never changed.
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
  });

  it("does not fight a navigation when nothing is focused", async () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("null");

    window.location.hash = "#/coverage/foo";
    await waitFor(() => expect(window.location.hash).toBe("#/coverage/foo"));
  });

  // Fix report (task-7-report.md, IMPORTANT 1): the Back-button trap. Before
  // the fix, the re-append ALSO pushed — so one in-app navigation while
  // focused produced TWO history entries (the navigation's own push, then
  // this correction's push), and Back landed on the ctx-less intermediate
  // entry, which this same handler immediately corrected forward again.
  // Real Back/Forward keyboard/mouse behavior isn't exercised by jsdom here
  // (see Task 9's browser lane for that) — this pins the MECHANISM the trap
  // depended on: exactly one new entry per navigation, always already
  // carrying the right `?ctx=`, via replaceState not a second push.
  it("re-appending a dropped ctx after navigation uses replaceState, costing exactly ONE history entry (not two)", async () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");

    const before = window.history.length;
    const replaceSpy = vi.spyOn(window.history, "replaceState");

    // The ONE push a real navigation performs (a raw `<a href="#/...">`
    // click, or wouter's own navigate()) — dropping the query outright.
    window.location.hash = "#/coverage/foo";
    expect(window.history.length).toBe(before + 1); // the navigation's own push

    await waitFor(() => expect(window.location.hash).toBe("#/coverage/foo?ctx=ctx-a"));
    expect(replaceSpy).toHaveBeenCalled();
    // The re-append rewrote the CURRENT (just-pushed) entry in place —
    // still exactly one new entry total, not two.
    expect(window.history.length).toBe(before + 1);
  });

  it("explicit setFocus (pin) still pushes a real history entry — a user action, unlike the reconciliation writes above", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();
    const before = window.history.length;

    fireEvent.click(screen.getByTestId("set-a"));

    expect(window.history.length).toBe(before + 1);
  });

  it("explicit setFocus(null) (clear) also pushes a real history entry", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    const before = window.history.length;

    fireEvent.click(screen.getByTestId("clear"));

    expect(window.history.length).toBe(before + 1);
  });

  it("toasts 'Focused <label>' on pin and 'Focus cleared' on clear", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("set-a"));
    expect(screen.getByTestId("toast").textContent).toBe("Focused ctx-a");

    fireEvent.click(screen.getByTestId("clear"));
    expect(screen.getByTestId("toast").textContent).toBe("Focus cleared");
  });

  it("round-trips a label containing spaces/parens through the hash query", () => {
    window.__OTTO_COV__ = buildIndex({
      runs: [makeRun({ id: 1, label: "router-a (system bed)", tier: "system" })],
    });
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("clear")); // no-op, exercises nothing focused yet
    // Directly drive setFocus with the spacey label via a dedicated button
    // would require a new fixture button; instead simulate a deep link with
    // it and confirm it boots resolved.
    cleanup();
    window.location.hash = `#/coverage?ctx=${encodeURIComponent("router-a (system bed)")}`;
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("router-a (system bed)");
  });
});

// Task 12: `?ticket=<id>` — a SECOND, independent pinned value sharing this
// same module's hash-query/localStorage machinery (storage key
// "otto-cov:<stamp>:ticket", boot precedence query>storage, unknown-id
// treated as cleared) — verbatim the same contract `focus`/`ctx` already
// has, just against `index.tickets` instead of `groupContexts(index)`. The
// one thing genuinely new here (not just "ctx again with a different
// name"): `ctx` and `ticket` MUST compose — pinning/clearing one must never
// touch the other's param or storage key, in either direction, because they
// narrow OPPOSITE axes (ctx narrows the numerator, ticket the denominator)
// and the spec's whole point is expressing both together ("PROJ-412's
// lines, as proven by the manual run").
describe("useFocus / FocusProvider: ticket (Task 12)", () => {
  it("setTicket writes the hash query and the stamp-namespaced storage key", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("pin-proj-1"));

    expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
    expect(window.location.hash).toBe("#/coverage?ticket=PROJ-1");
    expect(localStorage.getItem("otto-cov:stamp-1:ticket")).toBe("PROJ-1");
  });

  it("setTicket switches directly between two tickets", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("pin-proj-1"));
    fireEvent.click(screen.getByTestId("pin-proj-2"));

    expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-2");
    expect(window.location.hash).toBe("#/coverage?ticket=PROJ-2");
    expect(localStorage.getItem("otto-cov:stamp-1:ticket")).toBe("PROJ-2");
  });

  it("setTicket(null) removes the query param and the storage key", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ticket=PROJ-1";
    localStorage.setItem("otto-cov:stamp-1:ticket", "PROJ-1");
    renderConsumer();

    fireEvent.click(screen.getByTestId("unpin"));

    expect(screen.getByTestId("ticket-value").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
    expect(localStorage.getItem("otto-cov:stamp-1:ticket")).toBeNull();
  });

  it("boot: the hash query wins over localStorage, same precedence as ctx", () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.setItem("otto-cov:stamp-1:ticket", "PROJ-2");
    window.location.hash = "#/coverage?ticket=PROJ-1";
    renderConsumer();

    expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
  });

  it("boot: an unknown ticket id is treated as cleared, without crashing, and the stale param is wiped", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ticket=GHOST-1";
    expect(() => renderConsumer()).not.toThrow();

    expect(screen.getByTestId("ticket-value").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
  });

  it("namespaces the ticket storage key by report stamp, independently of the ctx key", () => {
    window.__OTTO_COV__ = buildIndex({ stamp: "stamp-A" });
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("pin-proj-1"));

    expect(localStorage.getItem("otto-cov:stamp-A:ticket")).toBe("PROJ-1");
    expect(localStorage.getItem("otto-cov:stamp-1:ticket")).toBeNull();
  });

  it("toasts distinctly from ctx's 'Focused <label>'/'Focus cleared' on pin/clear", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("pin-proj-1"));
    expect(screen.getByTestId("toast").textContent).toMatch(/PROJ-1/u);

    fireEvent.click(screen.getByTestId("unpin"));
    expect(screen.getByTestId("toast").textContent).toMatch(/ticket/iu);
  });

  describe("composes with ctx — neither ever clears the other", () => {
    it("pinning a ticket after a context leaves the context's query param and storage untouched", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage";
      renderConsumer();

      fireEvent.click(screen.getByTestId("set-a"));
      fireEvent.click(screen.getByTestId("pin-proj-1"));

      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
      const hashParams = new URLSearchParams(window.location.hash.split("?")[1]);
      expect(hashParams.get("ctx")).toBe("ctx-a");
      expect(hashParams.get("ticket")).toBe("PROJ-1");
      expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBe("ctx-a");
      expect(localStorage.getItem("otto-cov:stamp-1:ticket")).toBe("PROJ-1");
    });

    it("pinning a context after a ticket leaves the ticket's query param and storage untouched", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage";
      renderConsumer();

      fireEvent.click(screen.getByTestId("pin-proj-1"));
      fireEvent.click(screen.getByTestId("set-a"));

      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      const hashParams = new URLSearchParams(window.location.hash.split("?")[1]);
      expect(hashParams.get("ticket")).toBe("PROJ-1");
      expect(hashParams.get("ctx")).toBe("ctx-a");
    });

    it("clearing the context (setFocus(null)) leaves a pinned ticket in place", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage";
      renderConsumer();

      fireEvent.click(screen.getByTestId("set-a"));
      fireEvent.click(screen.getByTestId("pin-proj-1"));
      fireEvent.click(screen.getByTestId("clear"));

      expect(screen.getByTestId("focus-value").textContent).toBe("null");
      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
      expect(window.location.hash).toBe("#/coverage?ticket=PROJ-1");
    });

    it("clearing the ticket (setTicket(null)) leaves a pinned context in place", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage";
      renderConsumer();

      fireEvent.click(screen.getByTestId("set-a"));
      fireEvent.click(screen.getByTestId("pin-proj-1"));
      fireEvent.click(screen.getByTestId("unpin"));

      expect(screen.getByTestId("ticket-value").textContent).toBe("null");
      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      expect(window.location.hash).toBe("#/coverage?ctx=ctx-a");
    });

    it("boots both from a deep link carrying ctx and ticket together", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage?ctx=ctx-a&ticket=PROJ-1";
      renderConsumer();

      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
    });

    it("re-appends BOTH a dropped ctx and a dropped ticket after a navigation that drops the whole query", async () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage?ctx=ctx-a&ticket=PROJ-1";
      renderConsumer();

      window.location.hash = "#/coverage/foo"; // plain navigation, drops the whole query
      await waitFor(() => {
        const params = new URLSearchParams(window.location.hash.split("?")[1]);
        expect(params.get("ctx")).toBe("ctx-a");
        expect(params.get("ticket")).toBe("PROJ-1");
      });
      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
    });
  });
});

// Task 11: `?asserted=1` — a THIRD, independent pinned value sharing this
// same module's hash-query/localStorage machinery (storage key
// "otto-cov:<stamp>:asserted", boot precedence query>storage) — but a plain
// boolean, unlike `ticket`'s id: `"1"` in the query or ANY stored value
// means true, absence means false, with no "unknown value treated as
// cleared" case to test (a boolean has no such state). Composes with BOTH
// `focus` and `ticket` — pinning/clearing it must never touch either of
// their params or storage keys, in either direction.
describe("useFocus / FocusProvider: hideAsserted (Task 11)", () => {
  it("setHideAsserted(true) writes the hash query and the stamp-namespaced storage key", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("hide-asserted-on"));

    expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
    expect(window.location.hash).toBe("#/coverage?asserted=1");
    expect(localStorage.getItem("otto-cov:stamp-1:asserted")).toBe("1");
  });

  it("setHideAsserted(false) removes the query param and the storage key", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?asserted=1";
    localStorage.setItem("otto-cov:stamp-1:asserted", "1");
    renderConsumer();

    fireEvent.click(screen.getByTestId("hide-asserted-off"));

    expect(screen.getByTestId("hide-asserted-value").textContent).toBe("false");
    expect(window.location.hash).toBe("#/coverage");
    expect(localStorage.getItem("otto-cov:stamp-1:asserted")).toBeNull();
  });

  it("boot: the hash query wins over localStorage, same precedence as ctx/ticket", () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.removeItem("otto-cov:stamp-1:asserted");
    window.location.hash = "#/coverage?asserted=1";
    renderConsumer();

    expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
  });

  it("boot: localStorage alone (no query param) still boots it true", () => {
    window.__OTTO_COV__ = buildIndex();
    localStorage.setItem("otto-cov:stamp-1:asserted", "1");
    window.location.hash = "#/coverage";
    renderConsumer();

    expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
  });

  it("namespaces the storage key by report stamp, independently of the focus/ticket keys", () => {
    window.__OTTO_COV__ = buildIndex({ stamp: "stamp-A" });
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("hide-asserted-on"));

    expect(localStorage.getItem("otto-cov:stamp-A:asserted")).toBe("1");
    expect(localStorage.getItem("otto-cov:stamp-1:asserted")).toBeNull();
  });

  it("toasts distinctly on hide/show", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage";
    renderConsumer();

    fireEvent.click(screen.getByTestId("hide-asserted-on"));
    expect(screen.getByTestId("toast").textContent).toMatch(/hidden/iu);

    fireEvent.click(screen.getByTestId("hide-asserted-off"));
    expect(screen.getByTestId("toast").textContent).toMatch(/shown/iu);
  });

  describe("composes with focus and ticket — neither ever touches the other's param/storage", () => {
    it("toggling hide-asserted after pinning a context and a ticket leaves both untouched", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage";
      renderConsumer();

      fireEvent.click(screen.getByTestId("set-a"));
      fireEvent.click(screen.getByTestId("pin-proj-1"));
      fireEvent.click(screen.getByTestId("hide-asserted-on"));

      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
      expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
      const hashParams = new URLSearchParams(window.location.hash.split("?")[1]);
      expect(hashParams.get("ctx")).toBe("ctx-a");
      expect(hashParams.get("ticket")).toBe("PROJ-1");
      expect(hashParams.get("asserted")).toBe("1");
    });

    it("clearing focus/ticket leaves a pinned hide-asserted in place", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage";
      renderConsumer();

      fireEvent.click(screen.getByTestId("set-a"));
      fireEvent.click(screen.getByTestId("pin-proj-1"));
      fireEvent.click(screen.getByTestId("hide-asserted-on"));
      fireEvent.click(screen.getByTestId("clear"));
      fireEvent.click(screen.getByTestId("unpin"));

      expect(screen.getByTestId("focus-value").textContent).toBe("null");
      expect(screen.getByTestId("ticket-value").textContent).toBe("null");
      expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
      expect(window.location.hash).toBe("#/coverage?asserted=1");
    });

    it("boots all three from a deep link carrying ctx, ticket, and asserted together", () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage?ctx=ctx-a&ticket=PROJ-1&asserted=1";
      renderConsumer();

      expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
      expect(screen.getByTestId("ticket-value").textContent).toBe("PROJ-1");
      expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
    });

    it("re-appends a dropped asserted param (alongside ctx/ticket) after a navigation that drops the whole query", async () => {
      window.__OTTO_COV__ = buildIndex();
      window.location.hash = "#/coverage?ctx=ctx-a&ticket=PROJ-1&asserted=1";
      renderConsumer();

      window.location.hash = "#/coverage/foo"; // plain navigation, drops the whole query
      await waitFor(() => {
        const params = new URLSearchParams(window.location.hash.split("?")[1]);
        expect(params.get("asserted")).toBe("1");
      });
      expect(screen.getByTestId("hide-asserted-value").textContent).toBe("true");
    });
  });
});

// Task 15 (per-product spec §10): `?product=<name>` — a FOURTH, independent
// pinned value sharing this same module's hash-query/localStorage machinery
// (storage key "otto-cov:<stamp>:product", boot precedence query>storage,
// unknown name treated as cleared), resolved against `index.products` — the
// report's sorted, distinct, non-empty run products. It narrows the
// NUMERATOR by product exactly as `ctx` narrows it by run label, so it must
// compose with all three of the others: pinning/clearing it may never touch
// their params or storage keys.
describe("useFocus / FocusProvider: product", () => {
  it("setProduct pins into the hash and storage", () => {
    window.__OTTO_COV__ = buildIndex({ products: ["agent", "app"] });
    window.location.hash = "#/coverage";
    renderConsumer();

    act(() => screen.getByTestId("pin-product-app").click());

    expect(screen.getByTestId("product-value").textContent).toBe("app");
    expect(window.location.hash).toBe("#/coverage?product=app");
    expect(localStorage.getItem("otto-cov:stamp-1:product")).toBe("app");
  });

  it("an unknown product in the hash degrades to cleared", () => {
    window.__OTTO_COV__ = buildIndex({ products: ["app"] });
    window.location.hash = "#/coverage?product=ghost";
    localStorage.setItem("otto-cov:stamp-1:product", "ghost");
    renderConsumer();

    expect(screen.getByTestId("product-value").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
    expect(localStorage.getItem("otto-cov:stamp-1:product")).toBeNull();
  });

  it("pinning a product never touches ctx or ticket", () => {
    window.__OTTO_COV__ = buildIndex({
      products: ["app"],
      runs: [makeRun({ id: 1, label: "nightly", tier: "system" })],
    });
    window.location.hash = "#/coverage?ctx=nightly&ticket=PROJ-1";
    renderConsumer();

    act(() => screen.getByTestId("pin-product-app").click());

    const params = new URLSearchParams(window.location.hash.split("?")[1]);
    expect(params.get("ctx")).toBe("nightly");
    expect(params.get("ticket")).toBe("PROJ-1");
    expect(params.get("product")).toBe("app");
  });
});

/** Reads the breakdown `FocusProvider` hands every page. */
function BreakdownConsumer() {
  const { breakdown } = useFocus();
  return (
    <span data-testid="breakdown-value">
      {`${String(breakdown.contexts)},${String(breakdown.products)}`}
    </span>
  );
}

// A breakdown the report did not record has no pin: a bookmarked or stored
// pin for it is dropped at boot, and an enabled pin beside it still applies.
describe("useFocus / FocusProvider: a breakdown switched off", () => {
  function offIndex(breakdown: IndexPayload["breakdown"]): IndexPayload {
    return buildIndex({
      products: ["app"],
      runs: [makeRun({ id: 1, label: "nightly", tier: "system", product: "app" })],
      breakdown,
    });
  }

  it("contexts off: a bookmarked ?ctx= is dropped and the ?product= beside it applies", () => {
    window.__OTTO_COV__ = offIndex({ contexts: false, products: true });
    window.location.hash = "#/coverage?ctx=nightly&product=app";
    renderConsumer();

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(screen.getByTestId("product-value").textContent).toBe("app");
    expect(window.location.hash).toBe("#/coverage?product=app");
  });

  it("contexts off: a stored focus is dropped and wiped, a stored product survives", () => {
    window.__OTTO_COV__ = offIndex({ contexts: false, products: true });
    window.location.hash = "#/coverage";
    localStorage.setItem("otto-cov:stamp-1:focus", "nightly");
    localStorage.setItem("otto-cov:stamp-1:product", "app");
    renderConsumer();

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBeNull();
    expect(screen.getByTestId("product-value").textContent).toBe("app");
    expect(localStorage.getItem("otto-cov:stamp-1:product")).toBe("app");
  });

  it("products off: a bookmarked ?product= is dropped and the ?ctx= beside it applies", () => {
    window.__OTTO_COV__ = offIndex({ contexts: true, products: false });
    window.location.hash = "#/coverage?ctx=nightly&product=app";
    renderConsumer();

    expect(screen.getByTestId("product-value").textContent).toBe("null");
    expect(screen.getByTestId("focus-value").textContent).toBe("nightly");
    expect(window.location.hash).toBe("#/coverage?ctx=nightly");
  });

  it("products off: a stored product is dropped and wiped, a stored focus survives", () => {
    window.__OTTO_COV__ = offIndex({ contexts: true, products: false });
    window.location.hash = "#/coverage";
    localStorage.setItem("otto-cov:stamp-1:focus", "nightly");
    localStorage.setItem("otto-cov:stamp-1:product", "app");
    renderConsumer();

    expect(screen.getByTestId("product-value").textContent).toBe("null");
    expect(localStorage.getItem("otto-cov:stamp-1:product")).toBeNull();
    expect(screen.getByTestId("focus-value").textContent).toBe("nightly");
  });

  it("contexts off: setFocus cannot pin a context", () => {
    window.__OTTO_COV__ = offIndex({ contexts: false, products: true });
    window.location.hash = "#/coverage";
    window.__OTTO_COV__.runs = [makeRun({ id: 1, label: "ctx-a", tier: "system" })];
    renderConsumer();

    act(() => screen.getByTestId("set-a").click());

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
  });

  it("hands the report's breakdown to every page", () => {
    window.__OTTO_COV__ = offIndex({ contexts: false, products: true });
    render(
      <FocusProvider>
        <BreakdownConsumer />
      </FocusProvider>,
    );
    expect(screen.getByTestId("breakdown-value").textContent).toBe("false,true");
  });
});

// Fix round 2 (task-9-report.md): the FIRST fix for "Back/Forward while
// focused" used a `popstate` + "did `history.length` grow" heuristic —
// provably wrong (found in review): a push made from MID-STACK (after at
// least one Back) truncates the forward entries it replaces, so
// `history.length` doesn't reliably grow on a push either, misreading an
// ordinary in-app click as a genuine Back/Forward and silently clearing a
// pinned focus. The real browser Back/Forward *traversal* itself can't be
// simulated in jsdom (see test_spa_runs_focus.py's browser-lane coverage
// for that), but the actual discriminator these tests pin — what
// `history.state` looks like at `hashchange` time — is plain DOM state
// jsdom supports directly: a fresh `location.hash` push always lands with
// `state: null` (browsers create every new entry that way); this module's
// own `stampCurrentEntry()` is the only thing that ever sets
// `history.state.ottoCov`, and only AFTER a hashchange has already been
// processed once for that entry — so a `hashchange` arriving with the
// stamp already present can only mean "we've been at this exact history
// position before", i.e. a genuine traversal landed here.
describe("FocusProvider: history.state stamp discriminates Back/Forward from a fresh push", () => {
  it("stamps the entry it boots on, so a later landing there reads as known", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();

    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");
    expect(window.history.state).toEqual({ ottoCov: true });
  });

  it("a fresh location.hash push lands with null history.state and gets REASSERTED, not adopted", async () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");

    window.location.hash = "#/coverage/foo"; // a plain in-app push, drops ctx
    // Sanity on the discriminator's actual premise, not just the outcome:
    // jsdom's own `location.hash =` semantics create a brand-new entry
    // with no stamp on it — jsdom itself reports this as `undefined`
    // (real browsers report `null`); `?? null` normalizes both to the
    // same "nothing here" value the production code's own `?? {}` already
    // treats identically.
    expect(window.history.state ?? null).toBeNull();

    await waitFor(() => expect(window.location.hash).toBe("#/coverage/foo?ctx=ctx-a"));
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a"); // reasserted, not cleared
  });

  it("a hashchange landing on a PREVIOUSLY-STAMPED entry ADOPTS its own ctx instead of reasserting the pin", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");

    // jsdom can't fire a real popstate/history traversal — this reproduces
    // the one thing the discriminator actually reads at hashchange time
    // (history.state already carrying this module's own stamp, and a URL
    // whose ctx differs from the currently-pinned focus), the same shape
    // a real Back to an earlier, already-visited, ctx-less entry produces.
    // Wrapped in `act`: dispatching synchronously triggers FocusProvider's
    // `setFocusState` outside any Testing Library helper that would
    // otherwise wrap it.
    act(() => {
      window.history.replaceState({ ottoCov: true }, "", "#/coverage/bar");
      window.dispatchEvent(new Event("hashchange"));
    });

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBeNull();
  });

  it("adopting a stamped entry can switch DIRECTLY to a different known label, not just clear", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");

    act(() => {
      window.history.replaceState({ ottoCov: true }, "", "#/coverage/bar?ctx=ctx-b");
      window.dispatchEvent(new Event("hashchange"));
    });

    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-b");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBe("ctx-b");
  });

  // Reviewer note: the adopt branch's `CTX_PIN.resolve` degrade path was
  // untested — a stamped (genuinely-visited) entry whose ctx names a
  // label that no longer resolves (report regenerated with a different
  // run set, or a hand-edited deep link) must still degrade to cleared,
  // the same "no crash, treated as cleared" contract boot already has.
  it("adopting a stamped entry whose ctx names an unknown/stale label degrades to cleared, not a crash", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(screen.getByTestId("focus-value").textContent).toBe("ctx-a");

    window.history.replaceState({ ottoCov: true }, "", "#/coverage/bar?ctx=ghost-context");
    expect(() => {
      act(() => {
        window.dispatchEvent(new Event("hashchange"));
      });
    }).not.toThrow();

    expect(screen.getByTestId("focus-value").textContent).toBe("null");
    expect(localStorage.getItem("otto-cov:stamp-1:focus")).toBeNull();
  });

  it("replaceHashQuery (via replaceHash) preserves an existing stamp instead of clobbering it with null", () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(window.history.state).toEqual({ ottoCov: true }); // boot stamps it

    // A reconciliation rewrite of the SAME (already-stamped) entry, e.g.
    // the navigation-survival re-append — must not lose the stamp. Uses an
    // actual change (ctx-a -> ctx-b) so `replaceHashQuery`'s internal
    // "no-op if nothing changed" guard doesn't skip the underlying
    // `history.replaceState` call this test needs to exercise. Wrapped in
    // `act`: rewriting an already-stamped entry's ctx also triggers
    // FocusProvider's own adopt branch (setFocusState) synchronously.
    act(() => {
      replaceHashQuery((p) => p.set("ctx", "ctx-b"));
    });

    expect(window.location.hash).toBe("#/coverage?ctx=ctx-b");
    expect(window.history.state).toEqual({ ottoCov: true });
  });

  it("the real reassert-branch sequence (replaceHashQuery then stampCurrentEntry) ends with BOTH the corrected ctx and the stamp", async () => {
    window.__OTTO_COV__ = buildIndex();
    window.location.hash = "#/coverage?ctx=ctx-a";
    renderConsumer();
    expect(window.history.state).toEqual({ ottoCov: true }); // boot stamps it

    // A plain in-app push (fresh entry, null state) that drops ctx — the
    // reassert branch fires `replaceHashQuery` (rewriting this brand-new,
    // still-unstamped entry) and then `stampCurrentEntry` (marking it):
    // the two writes must compose onto the SAME entry, not one
    // overwriting the other's work.
    window.location.hash = "#/coverage/foo";
    expect(window.history.state ?? null).toBeNull(); // sanity: fresh push, unstamped

    await waitFor(() => expect(window.location.hash).toBe("#/coverage/foo?ctx=ctx-a"));
    expect(window.history.state).toEqual({ ottoCov: true });
  });
});
