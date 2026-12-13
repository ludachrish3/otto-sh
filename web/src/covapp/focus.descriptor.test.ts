// The pin descriptor contract: each of focus.tsx's pins is ONE
// `PinDescriptor` instance, and the provider's boot read, boot reconcile,
// Back/Forward adopt and setter are shared code over it. These tests pin
// each instance's own pieces — the URL channel (`write`/`read`), the
// storage channel (`serialise`/`parse`) and `resolve`'s "an unknown value
// degrades to no pin" — independently of the provider.
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  ASSERTED_PIN,
  CTX_PIN,
  type PinDescriptor,
  PRODUCT_PIN,
  TICKET_PIN,
  usePin,
} from "./focus";
import { makeIndex, makeRun } from "./testUtils";
import type { IndexPayload } from "./types";

function buildIndex(): IndexPayload {
  return makeIndex({
    stamp: "stamp-1",
    runs: [makeRun({ id: 1, label: "ctx-a", tier: "system", product: "app" })],
    products: ["app"],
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
    ],
  });
}

function roundTrip<T>(desc: PinDescriptor<T>, value: T): void {
  const params = new URLSearchParams("other=1");
  desc.write(params, value);
  expect(desc.read(params)).toEqual(value);
  expect(params.get("other")).toBe("1");
  desc.write(params, null);
  expect(params.has(desc.param)).toBe(false);
  expect(desc.read(params)).toBeNull();
  expect(params.get("other")).toBe("1");
  expect(desc.parse(desc.serialise(value))).toEqual(value);
}

describe("pin descriptors", () => {
  const index = buildIndex();

  it.each([
    ["ctx", CTX_PIN, "ctx-a"],
    ["ticket", TICKET_PIN, "PROJ-1"],
    ["product", PRODUCT_PIN, "app"],
  ] as const)("%s round-trips through the URL and storage channels", (_name, desc, value) => {
    roundTrip<string>(desc, value);
    expect(desc.resolve(value, index)).toBe(value);
  });

  it("asserted round-trips through the URL and storage channels", () => {
    roundTrip(ASSERTED_PIN, true);
    const params = new URLSearchParams();
    ASSERTED_PIN.write(params, true);
    expect(params.toString()).toBe("asserted=1");
    expect(ASSERTED_PIN.read(new URLSearchParams("asserted=0"))).toBeNull();
    expect(ASSERTED_PIN.resolve(true, null)).toBe(true);
  });

  it("each pin owns its own parameter and storage key", () => {
    const pins = [CTX_PIN, TICKET_PIN, ASSERTED_PIN, PRODUCT_PIN];
    expect(pins.map((p) => p.param)).toEqual(["ctx", "ticket", "asserted", "product"]);
    expect(pins.map((p) => p.storageKey("s"))).toEqual([
      "otto-cov:s:focus",
      "otto-cov:s:ticket",
      "otto-cov:s:asserted",
      "otto-cov:s:product",
    ]);
  });

  it.each([
    ["ctx", CTX_PIN],
    ["ticket", TICKET_PIN],
    ["product", PRODUCT_PIN],
  ] as const)("%s resolve drops an unknown value, null and a missing index", (_name, desc) => {
    expect(desc.resolve("nope", index)).toBeNull();
    expect(desc.resolve(null, index)).toBeNull();
    expect(desc.resolve("ctx-a", null)).toBeNull();
  });

  it("product resolve drops the empty product", () => {
    expect(PRODUCT_PIN.resolve("", index)).toBeNull();
  });

  it("toasts are the pins' existing strings", () => {
    expect(CTX_PIN.toast("ctx-a", "ctx-a", index)).toBe("Focused ctx-a");
    expect(CTX_PIN.toast(null, null, index)).toBe("Focus cleared");
    expect(TICKET_PIN.toast("PROJ-1", "PROJ-1", index)).toBe("Pinned ticket PROJ-1");
    expect(TICKET_PIN.toast(null, null, index)).toBe("Ticket pin cleared");
    expect(ASSERTED_PIN.toast(true, true, index)).toBe("Asserted coverage hidden");
    expect(ASSERTED_PIN.toast(null, null, index)).toBe("Asserted coverage shown");
    expect(PRODUCT_PIN.toast("app", "app", index)).toBe("Pinned product app");
    expect(PRODUCT_PIN.toast(null, null, index)).toBe("Product pin cleared");
  });

  it("the setter's toast sees the requested value and the index", () => {
    // A pin whose `resolve` collapses one value to no pin (as selecting
    // every tier collapses to no tier pin): the toast must still tell that
    // apart from a plain clear.
    const toast = vi.fn((resolved: string | null, requested: string | null) =>
      resolved === null && requested === "all" ? "collapsed" : "other",
    );
    const desc: PinDescriptor<string> = {
      ...CTX_PIN,
      param: "collapse",
      storageKey: (stamp) => `otto-cov:${stamp}:collapse-test`,
      resolve: (v) => (v === "all" ? null : v),
      toast,
    };
    const show = vi.fn();
    const { result } = renderHook(() => usePin(desc, index, show));
    act(() => result.current.set("all"));
    expect(result.current.value).toBeNull();
    expect(toast).toHaveBeenCalledWith(null, "all", index);
    expect(show).toHaveBeenCalledWith("collapsed");
    act(() => result.current.set(null));
    expect(toast).toHaveBeenLastCalledWith(null, null, index);
    expect(show).toHaveBeenLastCalledWith("other");
  });
});
