import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";
import { makeIndex } from "./testUtils";
import {
  branchTaken,
  coalesceRanges,
  coveringTier,
  isTierSelected,
  lineAssertedIn,
  lineCovered,
  lineSignature,
  selectedHits,
  selectionFor,
  signatureCounts,
  type TierSelection,
  tierHits,
  tierLabel,
} from "./tiers";
import type { BranchJson, LineJson } from "./types";

const FIXTURES = join(dirname(fileURLToPath(import.meta.url)), "../../../tests/_fixtures");

const sel = (indices: number[] | null, hideAsserted = false): TierSelection => ({
  indices: indices === null ? null : new Set(indices),
  hideAsserted,
});

const MAP = { "0+1": 3, "1": 2, "2*": 1 };

describe("signatureCounts", () => {
  it("counts a signature holding a selected tier", () => {
    expect(signatureCounts("0+1", sel([1]))).toBe(true);
    expect(signatureCounts("0+1", sel([2]))).toBe(false);
  });
  it("skips an asserted tier under hide-asserted", () => {
    expect(signatureCounts("0*+1", sel([0], true))).toBe(false);
    expect(signatureCounts("0*+1", sel([0, 1], true))).toBe(true);
    expect(signatureCounts("0*+1", sel(null, true))).toBe(true);
    expect(signatureCounts("0*", sel(null, true))).toBe(false);
    expect(signatureCounts("0*", sel(null, false))).toBe(true);
  });
});

describe("selectedHits and tierHits", () => {
  it("counts an overlapping signature once", () => {
    expect(selectedHits(MAP, sel([0, 1]))).toBe(5);
  });
  it("drops asserted-only signatures under hide-asserted", () => {
    expect(selectedHits(MAP, sel([2], true))).toBe(0);
    expect(selectedHits(MAP, sel([2]))).toBe(1);
  });
  it("is 0 for an absent map", () => {
    expect(selectedHits(undefined, sel(null))).toBe(0);
  });
  it("derives one tier's count", () => {
    expect(tierHits(MAP, 1, false)).toBe(5);
    expect(tierHits(MAP, 2, true)).toBe(0);
  });
});

describe("lineSignature", () => {
  const order = ["system", "unit", "manual"];
  const line = (hits: Record<string, number>, asserted?: Record<string, number[]>): LineJson => ({
    hits,
    branches: [],
    state: null,
    ...(asserted ? { asserted } : {}),
  });
  it("spells indices ascending with an asserted star", () => {
    expect(lineSignature(line({ system: 2, manual: 1 }, { manual: [7] }), order)).toBe("0+2*");
    expect(lineSignature(line({ unit: 1, system: 1 }), order)).toBe("0+1");
  });
  it("is null for an unhit or absent line", () => {
    expect(lineSignature(line({ system: 0 }), order)).toBeNull();
    expect(lineSignature(undefined, order)).toBeNull();
  });
  it("leaves out a tier that is asserted but has no hits", () => {
    expect(lineSignature(line({ system: 1, manual: 0 }, { manual: [7] }), order)).toBe("0");
    expect(lineSignature(line({ manual: 0 }, { manual: [7] }), order)).toBeNull();
  });
});

describe("lineSignature over the shared fixture", () => {
  // `tier_signature` (spa_data.py) reads the same cases: one signature, two builders.
  const cases = JSON.parse(readFileSync(join(FIXTURES, "tier_signatures.json"), "utf-8")) as {
    tier_order: string[];
    hits: Record<string, number>;
    asserted: Record<string, number[]>;
    signature: string | null;
  }[];
  it.each(cases.map((c) => [JSON.stringify(c), c] as const))("matches %s", (_name, c) => {
    const line: LineJson = { hits: c.hits, branches: [], state: null, asserted: c.asserted };
    expect(lineSignature(line, c.tier_order)).toBe(c.signature);
  });
});

describe("lineAssertedIn", () => {
  const line = (asserted?: Record<string, number[]>): LineJson => ({
    hits: {},
    branches: [],
    state: null,
    ...(asserted ? { asserted } : {}),
  });
  it("is true for a tier `asserted` carries", () => {
    expect(lineAssertedIn(line({ system: [0] }), "system")).toBe(true);
  });
  it("is false for a tier it does not carry, no `asserted` at all, or no line", () => {
    expect(lineAssertedIn(line({ system: [0] }), "unit")).toBe(false);
    expect(lineAssertedIn(line(), "system")).toBe(false);
    expect(lineAssertedIn(undefined, "system")).toBe(false);
  });
  it("is an own-key test: a tier named after an Object.prototype member is not asserted", () => {
    expect(lineAssertedIn(line({ manual: [0] }), "toString")).toBe(false);
    expect(lineAssertedIn(line({ manual: [0] }), "hasOwnProperty")).toBe(false);
    expect(lineAssertedIn(line({ toString: [0] }), "toString")).toBe(true);
  });
});

describe("lineCovered, coveringTier and branchTaken", () => {
  const index = makeIndex({ tier_order: ["system", "unit", "manual"] });
  const line = (hits: Record<string, number>, asserted?: Record<string, number[]>): LineJson => ({
    hits,
    branches: [],
    state: null,
    ...(asserted ? { asserted } : {}),
  });
  it("covers a line a selected tier hit, and only then", () => {
    expect(lineCovered(line({ system: 3 }), index, sel([1]))).toBe(false);
    expect(lineCovered(line({ system: 3, unit: 1 }), index, sel([1]))).toBe(true);
    expect(lineCovered(line({ system: 3 }), index, sel(null))).toBe(true);
    expect(lineCovered(undefined, index, sel(null))).toBe(false);
  });
  it("leaves an asserted-only tier out under hide-asserted", () => {
    expect(lineCovered(line({ manual: 1 }, { manual: [0] }), index, sel(null, true))).toBe(false);
    expect(lineCovered(line({ manual: 1 }, { manual: [0] }), index, sel(null))).toBe(true);
  });
  it("tints by the highest-precedence counted tier", () => {
    expect(coveringTier(line({ system: 1, unit: 1 }), index.tier_order, sel(null))).toBe("system");
    expect(coveringTier(line({ system: 1, unit: 1 }), index.tier_order, sel([1]))).toBe("unit");
    expect(coveringTier(line({ system: 1 }), index.tier_order, sel([1]))).toBeNull();
  });
  it("takes a branch only when a selected tier took it", () => {
    const branch: BranchJson = { block: 0, branch: 0, hits: { system: 2, unit: 0 }, reachable: {} };
    expect(branchTaken(branch, index, sel(null))).toBe(true);
    expect(branchTaken(branch, index, sel([1]))).toBe(false);
    expect(branchTaken(branch, index, sel([0], true))).toBe(true);
  });
});

describe("selectionFor", () => {
  const index = makeIndex({ tier_order: ["system", "unit", "manual"] });
  it("maps names to indices and ignores unknown ones", () => {
    expect(selectionFor(index, ["unit"], false).indices).toEqual(new Set([1]));
    expect(selectionFor(index, ["unit", "nope"], true)).toEqual({
      indices: new Set([1]),
      hideAsserted: true,
    });
  });
  it("is no pin for an empty list, only unknown names, or no index", () => {
    expect(selectionFor(index, [], false).indices).toBeNull();
    expect(selectionFor(index, ["nope"], false).indices).toBeNull();
    expect(selectionFor(null, ["unit"], false).indices).toBeNull();
  });
});

describe("isTierSelected", () => {
  it("is true for every tier without a pin", () => {
    expect(isTierSelected(sel(null), 5)).toBe(true);
    expect(isTierSelected(sel([1]), 0)).toBe(false);
  });
});

describe("coalesceRanges", () => {
  const cases = JSON.parse(readFileSync(join(FIXTURES, "range_groups.json"), "utf-8")) as {
    lines: number[];
    ranges: [number, number][];
  }[];
  it.each(cases.map((c) => [JSON.stringify(c.lines), c] as const))("matches %s", (_name, c) => {
    expect(coalesceRanges(c.lines)).toEqual(c.ranges);
  });
});

describe("tierLabel", () => {
  it("reads a label by its own key: a tier named toString shows its name", () => {
    const index = makeIndex({ tier_labels: { system: "System" } });
    expect(tierLabel(index, "system")).toBe("System");
    expect(tierLabel(index, "toString")).toBe("toString");
    expect(tierLabel(null, "unit")).toBe("unit");
  });
});
