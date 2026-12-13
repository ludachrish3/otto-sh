// The tier pin (`?tiers=<name>&tiers=<name>`, repeated; storage
// `otto-cov:<stamp>:tiers` as a JSON array of names): the fifth `PinDescriptor`
// instance. Names are kept in `tier_order` order; an unknown name is dropped
// silently on load/adopt; selecting every tier is no pin; only the setters toast.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ToastViewport } from "@/ui/Toast";
import { FocusProvider, TIERS_PIN, useFocus } from "./focus";
import { makeIndex } from "./testUtils";
import { selectionFor } from "./tiers";
import type { IndexPayload } from "./types";

const CUSTOM = "hw lab+α&x=1*#";

function threeTiers(): IndexPayload {
  return makeIndex({
    tier_order: ["system", "unit", "manual"],
    tier_labels: { system: "System", unit: "Unit", manual: "Manual" },
  });
}

function Consumer() {
  const { tiers, addTier, removeTier, selection, focus, setFocus, ticket, product, hideAsserted } =
    useFocus();
  const names = ["system", "unit", "manual", CUSTOM];
  return (
    <div>
      <span data-testid="tiers">{JSON.stringify(tiers)}</span>
      <span data-testid="selection">
        {JSON.stringify(selection.indices && [...selection.indices])}
      </span>
      <span data-testid="others">{JSON.stringify([focus, ticket, product, hideAsserted])}</span>
      {names.map((n) => (
        <span key={n}>
          <button type="button" data-testid={`add-${n}`} onClick={() => addTier(n)}>
            add
          </button>
          <button type="button" data-testid={`remove-${n}`} onClick={() => removeTier(n)}>
            remove
          </button>
        </span>
      ))}
      <button type="button" data-testid="focus" onClick={() => setFocus("ctx-a")}>
        focus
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

const tiersShown = () => JSON.parse(screen.getByTestId("tiers").textContent ?? "null");
const toast = () => screen.getByTestId("toast").textContent;
const click = (id: string) => fireEvent.click(screen.getByTestId(id));
const hashTiers = () => new URLSearchParams(window.location.hash.split("?")[1]).getAll("tiers");
const stored = () => localStorage.getItem("otto-cov:stamp-1:tiers");

beforeEach(() => {
  window.location.hash = "";
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.location.hash = "";
  localStorage.clear();
  delete (window as { __OTTO_COV__?: IndexPayload }).__OTTO_COV__;
});

describe("TIERS_PIN descriptor", () => {
  const index = threeTiers();

  it("reads repeated params, none is no pin; writes replace only its own", () => {
    expect(TIERS_PIN.read(new URLSearchParams("a=1"))).toBeNull();
    expect(TIERS_PIN.read(new URLSearchParams("tiers=unit&tiers=system"))).toEqual([
      "unit",
      "system",
    ]);
    const p = new URLSearchParams("ctx=x&tiers=old");
    TIERS_PIN.write(p, ["system", CUSTOM]);
    expect(p.getAll("tiers")).toEqual(["system", CUSTOM]);
    expect(p.get("ctx")).toBe("x");
    TIERS_PIN.write(p, null);
    expect(p.has("tiers")).toBe(false);
    expect(p.get("ctx")).toBe("x");
  });

  it("stores a JSON array; a bad stored string is no pin", () => {
    expect(TIERS_PIN.serialise(["a", "b"])).toBe('["a","b"]');
    expect(TIERS_PIN.parse('["a","b"]')).toEqual(["a", "b"]);
    expect(TIERS_PIN.parse("{nope")).toBeNull();
    expect(TIERS_PIN.parse('{"a":1}')).toBeNull();
    expect(TIERS_PIN.parse("[1]")).toBeNull();
  });

  it("resolve drops unknowns, orders, dedupes; empty and every-tier are no pin", () => {
    expect(TIERS_PIN.resolve(["unit", "ghost", "system", "unit"], threeTiers())).toEqual([
      "system",
      "unit",
    ]);
    expect(TIERS_PIN.resolve(["ghost"], index)).toBeNull();
    expect(TIERS_PIN.resolve([], index)).toBeNull();
    expect(TIERS_PIN.resolve(null, index)).toBeNull();
    expect(TIERS_PIN.resolve(["unit"], null)).toBeNull();
    expect(TIERS_PIN.resolve(["manual", "unit", "system"], index)).toBeNull();
  });
});

describe("tier pin boot", () => {
  it("boots from the URL in tier_order order and mirrors storage", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=unit&tiers=system";
    renderConsumer();
    expect(tiersShown()).toEqual(["system", "unit"]);
    expect(screen.getByTestId("selection").textContent).toBe("[0,1]");
    expect(hashTiers()).toEqual(["system", "unit"]);
    expect(stored()).toBe('["system","unit"]');
    expect(screen.queryByTestId("toast")).toBeNull();
  });

  it("every tier at boot is no pin, silently, and the param is removed", () => {
    window.__OTTO_COV__ = makeIndex();
    window.location.hash = "#/coverage?tiers=system&tiers=unit";
    renderConsumer();
    expect(tiersShown()).toEqual([]);
    expect(screen.getByTestId("selection").textContent).toBe("null");
    expect(window.location.hash).toBe("#/coverage");
    expect(stored()).toBeNull();
    expect(screen.queryByTestId("toast")).toBeNull();
  });

  it("all names unknown is no pin and removes the param", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=ghost";
    renderConsumer();
    expect(tiersShown()).toEqual([]);
    expect(window.location.hash).toBe("#/coverage");
  });

  it("a stored name the report lacks is dropped silently", () => {
    window.__OTTO_COV__ = threeTiers();
    localStorage.setItem("otto-cov:stamp-1:tiers", '["ghost","unit"]');
    renderConsumer();
    expect(tiersShown()).toEqual(["unit"]);
    expect(hashTiers()).toEqual(["unit"]);
    expect(stored()).toBe('["unit"]');
    expect(screen.queryByTestId("toast")).toBeNull();
  });

  it("a custom tier name round-trips through the URL and storage", () => {
    const index = makeIndex({
      tier_order: ["system", "unit", CUSTOM],
      tier_labels: { system: "System", unit: "Unit", [CUSTOM]: "HW lab" },
    });
    window.__OTTO_COV__ = index;
    renderConsumer();
    click(`add-${CUSTOM}`);
    expect(tiersShown()).toEqual([CUSTOM]);
    expect(hashTiers()).toEqual([CUSTOM]);
    expect(stored()).toBe(JSON.stringify([CUSTOM]));
    cleanup();

    renderConsumer(); // boots from the URL the first run wrote
    expect(tiersShown()).toEqual([CUSTOM]);
    cleanup();
    window.location.hash = "#/coverage"; // and from storage alone
    renderConsumer();
    expect(tiersShown()).toEqual([CUSTOM]);
  });
});

describe("addTier / removeTier", () => {
  it("addTier pins, writes both channels and toasts the resulting selection", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage";
    renderConsumer();
    click("add-unit");
    expect(tiersShown()).toEqual(["unit"]);
    expect(hashTiers()).toEqual(["unit"]);
    expect(stored()).toBe('["unit"]');
    expect(toast()).toBe("Tier pin: Unit");
    click("add-system");
    expect(tiersShown()).toEqual(["system", "unit"]);
    expect(toast()).toBe("Tier pin: System, Unit");
  });

  it("adding the last unselected tier collapses to no pin with the copy", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=system&tiers=unit";
    renderConsumer();
    click("add-manual");
    expect(tiersShown()).toEqual([]);
    expect(window.location.hash).toBe("#/coverage");
    expect(stored()).toBeNull();
    expect(toast()).toBe("All tiers selected: tier pin cleared");
  });

  it("removeTier narrows; removing the last clears and toasts", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=system&tiers=unit";
    renderConsumer();
    click("remove-system");
    expect(tiersShown()).toEqual(["unit"]);
    expect(toast()).toBe("Tier pin: Unit");
    click("remove-unit");
    expect(tiersShown()).toEqual([]);
    expect(window.location.hash).toBe("#/coverage");
    expect(stored()).toBeNull();
    expect(toast()).toBe("Tier pin cleared");
  });

  it("selection is selectionFor over the pin", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=manual";
    renderConsumer();
    expect(screen.getByTestId("selection").textContent).toBe(
      JSON.stringify([...(selectionFor(threeTiers(), ["manual"], false).indices ?? [])]),
    );
  });

  it("changing tiers never touches ctx, ticket, product or asserted", () => {
    window.__OTTO_COV__ = makeIndex({
      tier_order: ["system", "unit", "manual"],
      tier_labels: { system: "System", unit: "Unit", manual: "Manual" },
      runs: [],
    });
    window.location.hash = "#/coverage?asserted=1";
    renderConsumer();
    const before = screen.getByTestId("others").textContent;
    click("add-unit");
    click("remove-unit");
    expect(screen.getByTestId("others").textContent).toBe(before);
    expect(new URLSearchParams(window.location.hash.split("?")[1]).get("asserted")).toBe("1");
  });
});

describe("tier pin boot order", () => {
  it("a reversed stored order boots in tier_order order", () => {
    window.__OTTO_COV__ = threeTiers();
    localStorage.setItem("otto-cov:stamp-1:tiers", '["unit","system"]');
    renderConsumer();
    expect(tiersShown()).toEqual(["system", "unit"]);
    expect(hashTiers()).toEqual(["system", "unit"]);
    expect(stored()).toBe('["system","unit"]');
  });
});

describe("addTier / removeTier no-op guards", () => {
  it("addTier of a name the report lacks does nothing: no push, no toast", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage";
    renderConsumer();
    const before = window.history.length;
    click("add-hw lab+α&x=1*#");
    expect(window.history.length).toBe(before);
    expect(screen.queryByTestId("toast")).toBeNull();
    expect(tiersShown()).toEqual([]);
  });

  it("addTier of an already pinned tier and removeTier of an unpinned one do nothing", () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=unit";
    renderConsumer();
    const before = window.history.length;
    click("add-unit");
    click("remove-system");
    expect(window.history.length).toBe(before);
    expect(screen.queryByTestId("toast")).toBeNull();
    expect(tiersShown()).toEqual(["unit"]);
  });
});

describe("tier pin history", () => {
  it("Forward onto an entry whose URL is reordered or names a vanished tier keeps the tiers, silently", async () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage";
    renderConsumer();
    const settled = () =>
      waitFor(() =>
        expect((window.history.state as { ottoCov?: true } | null)?.ottoCov).toBe(true),
      );
    click("add-system");
    await settled();
    click("add-unit"); // entry C: system + unit
    await settled();
    window.location.hash = "#/coverage/foo"; // plain navigation: entry D, tiers re-appended
    await waitFor(() =>
      expect(window.location.hash).toBe("#/coverage/foo?tiers=system&tiers=unit"),
    );
    await settled();
    const reordered = "#/coverage/foo?tiers=unit&tiers=ghost&tiers=system";
    window.history.replaceState(window.history.state, "", reordered);

    act(() => window.history.back()); // C
    await waitFor(() => expect(window.location.hash).toBe("#/coverage?tiers=system&tiers=unit"));
    const shown = toast();
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    act(() => window.history.forward()); // D, as rewritten
    await waitFor(() => expect(window.location.hash).toBe(reordered));
    expect(tiersShown()).toEqual(["system", "unit"]);
    expect(setItem).not.toHaveBeenCalled();
    expect(stored()).toBe('["system","unit"]');
    expect(toast()).toBe(shown);
  });

  it("a navigation that drops the query gets the tiers re-appended", async () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage?tiers=unit&tiers=system";
    renderConsumer();
    window.location.hash = "#/coverage/foo";
    await waitFor(() =>
      expect(window.location.hash).toBe("#/coverage/foo?tiers=system&tiers=unit"),
    );
  });

  it("Back adopts the landed entry's tiers silently", async () => {
    window.__OTTO_COV__ = threeTiers();
    window.location.hash = "#/coverage";
    renderConsumer();
    // Each push's own hashchange (async) stamps its entry as settled; Back
    // only counts as a traversal on a stamped entry.
    const settled = () =>
      waitFor(() =>
        expect((window.history.state as { ottoCov?: true } | null)?.ottoCov).toBe(true),
      );
    click("add-unit"); // entry B carries tiers=unit
    await settled();
    click("add-system"); // entry C carries both
    await settled();
    expect(tiersShown()).toEqual(["system", "unit"]);
    const shown = toast();

    act(() => window.history.back());
    await waitFor(() => expect(tiersShown()).toEqual(["unit"]));
    expect(hashTiers()).toEqual(["unit"]);
    expect(stored()).toBe('["unit"]');
    expect(toast()).toBe(shown); // no new toast
  });
});
