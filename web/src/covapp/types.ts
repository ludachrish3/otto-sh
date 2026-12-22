// TypeScript mirrors of the data contract spa_data.py emits.
// Field names are verbatim Python dict keys (snake_case), NOT camelCased —
// these types describe the wire payload exactly as JSON.parse hands it
// back, with no renaming layer in between. The rest of covapp imports these
// names, so treat them as a frozen interface, not house style.

/** `IndexPayload["format"]` / `FileChunk["stamp"]`-adjacent format marker.
 * Mirrors `OTTO_COV_DATA_FORMAT` in spa_data.py — bump both together or
 * never (Global Constraints). */
export const EXPECTED_DATA_FORMAT = 6;

export interface Thresholds {
  high: number;
  medium: number;
}

/** The per-line states that carry their own tint, mirroring `STATE_COLORS`
 * in `src/otto/coverage/colors.py` — a fixed set, unlike tiers. */
export type CoverageState = "uncovered" | "excluded" | "stale" | "aging";

/** Who took a manual capture (`_resolve_tester` in `src/otto/cli/cov.py`).
 * `name` is always resolved (CLI option, else the OS username); `email` only
 * when `git config user.email` is set or `--tester-email` was passed. A bare
 * `Record<string, string>` hid both facts. */
export interface Tester {
  name: string;
  email?: string;
}

/** One run row (`RunRecord.to_dict()` verbatim). */
export interface RunJson {
  id: number;
  tier: string;
  /** The run's context: `<host>/<product>`, `<tier>/<product>` for a unit
   * view, the tier alone for a `--tier` tracefile run. Opaque here: the SPA
   * groups by it and never parses it. */
  label: string;
  /** Which report input the run was folded from. */
  source: "run" | "manual" | "unit" | "tracefile";
  board: string;
  host: string;
  /** The <product> segment of cov/<host>/<product>/; "" for a `--tier` tracefile run. */
  product: string;
  /** The run directory an e2e (`source: "run"`) capture came from; "" otherwise. */
  run_dir: string;
  labs: string[];
  /** The capture instant as written (ISO-8601), or "". Not for display. */
  captured_at: string;
  /** `captured_at` formatted by Python's report formatter ("2026-07-21 09:00 UTC",
   * the same style as `generated_at`); "" when there is no capture time. The
   * pages render this, never `captured_at`. */
  captured_at_display: string;
  tester: Tester | null;
  ticket: string | null;
  note: string | null;
  base_commit: string;
  dirty_remap: boolean;
  aging: boolean;
}

/** One run's contribution summary (`IndexPayload["run_contrib"]` values). */
export interface RunContrib {
  lines: number;
  revoked: number;
  /** `[display_path, count]` pairs, sorted desc by count. */
  files: [string, number][];
}

/** Total/hit counts for one stat type (line or branch), per-tier broken out. */
export interface StatBucket {
  total: number;
  hit: number;
  per_tier: Record<string, number>;
  /** Per tier-signature count of the hit lines (branches, for `Stats.branches`):
   * `{"0+1": n}` — `tier_order` indices ascending, `+`-joined, an asserted tier
   * suffixed `*` (lines only). The signatures partition the hit lines, so the
   * values sum to `hit`. */
  tier_sets: Record<string, number>;
  /** Per run label: tier-signature counts built from THAT label's runs' hits only. */
  ctx_tier_sets: Record<string, Record<string, number>>;
  /** Per product: tier-signature counts built from that product's runs' hits only. */
  product_tier_sets: Record<string, Record<string, number>>;
  /** Per run label whose runs carry more than one product (a free-form `--tier` name
   * can share a `<host>/<product>` label), per product: the signature counts of that
   * (label, product) pair's runs alone. Present (possibly empty) wherever such a label
   * took a line (a branch, in `Stats.branches`); absent for every other label, whose
   * `ctx_tier_sets` map IS the pair's. Read by `scopeTreeSets` alone. */
  ctx_product_tier_sets: Record<string, Record<string, Record<string, number>>>;
}

/** `Stats["lines"]` — a `StatBucket` plus manual-override provenance
 * (format 2, manual-overrides spec §3/§5/§9). */
export interface LineStatBucket extends StatBucket {
  /** Per-tier count of lines whose hits in that tier are override-sourced
   * (`lr.asserted` carries that tier), rolled up like `per_tier`. */
  asserted_per_tier: Record<string, number>;
  /** Count of lines whose EVERY hitting tier is asserted — i.e. the line
   * has no real (non-override) coverage evidence at all. Powers the
   * all-tiers "hide asserted" row. */
  asserted_only: number;
}

/** Rollup stats carried by every tree node (dir or file) — Global
 * Constraints' `tier_order` can be `[]` for a data-less store, so
 * `per_tier`/`ctx_lines` must be read as possibly-empty objects, never
 * assumed to contain a particular key. */
export interface Stats {
  lines: LineStatBucket;
  branches: StatBucket;
  flags: {
    stale: number;
    aging: number;
    excluded: number;
  };
  /** Hit-line counts per run label, within this node. Emitted, but nothing in
   * the app reads it: the signature maps carry the figures. */
  ctx_lines: Record<string, number>;
  /** Hit-line counts per product, within this node. Emitted and unread, like
   * `ctx_lines`. */
  product_lines: Record<string, number>;
}

export interface FileNode {
  name: string;
  /** Display-relative path, e.g. "display/rel/path.c". */
  path: string;
  /** Mangled chunk id — key into `cov_data/files/<chunk>.js`. */
  chunk: string;
  stats: Stats;
}

export interface DirNode {
  name: string;
  dirs: DirNode[];
  files: FileNode[];
  stats: Stats;
}

/** `cov_data/index.js` payload shape (`window.__OTTO_COV__`). */
export interface IndexPayload {
  format: number;
  /** UTC time + `uuid4().hex[:8]`; carried verbatim onto every file chunk. */
  stamp: string;
  generated_at: string;
  otto_version: string;
  report_title: string;
  /** Precedence order, index 0 = highest. Can be `[]` for a data-less store —
   * no phantom "system" fallback; tolerate an empty list without crashing. */
  tier_order: string[];
  tier_labels: Record<string, string>;
  tier_colors: Record<string, string>;
  /** Always all four keys — `spa_data.py` emits `dict(STATE_COLORS)`, a
   * module constant, not a per-report computation. Unlike `tier_*` above
   * (whose keys are the report's own tier names) this is a CLOSED set, so it
   * is typed as one: `state_colors.stlae` is now a compile error. */
  state_colors: Record<CoverageState, string>;
  thresholds: Thresholds;
  stat_types: string[];
  runs: RunJson[];
  /** Sorted, distinct, non-empty run products. */
  products: string[];
  /** Which breakdowns the report recorded (format 5). A breakdown that is off
   * leaves its maps empty: `contexts` off empties every `ctx_*` map and
   * `run_contrib`; `products` off empties `product_*` and `ctx_product_*`. */
  breakdown: { contexts: boolean; products: boolean };
  /** Asserted manual-override entries (`store.overrides`, v6), sorted by
   * `id` — `LineJson.asserted` values are indexes into this table. */
  overrides: OverrideJson[];
  run_contrib: Record<string, RunContrib>;
  /** Project-wide coverable line count. */
  total_lines: number;
  /** Root dir node; `name` == `report_title`. */
  tree: DirNode;
  /** Per-ticket rollups (commit-message attribution). Missing-line detail
   * is deferred to each ticket's `chunk` (`cov_data/tickets/<chunk>.js`). */
  tickets: TicketSummary[];
  /** DEDUPED project-truth behind the tickets page's aggregate StatsCard
   * (design §6.1: "the overall card is repo-truth; the rows sum to
   * more"). A line named by several tickets (§2 — the normal case, not an
   * edge case) counts ONCE here, unlike `tickets[].owned`/`covered`, which
   * deliberately attribute it to every ticket that names it — summing
   * `tickets[]` is therefore NOT a substitute for this field. */
  tickets_totals: TicketTotals;
}

/** One ticket's index-level rollup (`IndexPayload["tickets"]`). */
export interface TicketSummary {
  id: string;
  url: string | null;
  owned: number;
  covered: number;
  uncovered: number;
  per_tier: Record<string, number>;
  /** Per-tier count of this ticket's lines whose hits in that tier are
   * override-sourced (format 2). */
  asserted: Record<string, number>;
  /** The ticket's covered lines as signature counts (see `Stats.lines.tier_sets`). */
  tier_sets: Record<string, number>;
  /** Chunk id — key into `cov_data/tickets/<chunk>.js`. */
  chunk: string;
}

/** `IndexPayload["tickets_totals"]` — see its doc comment for why this is
 * NOT the same as summing `TicketSummary[]`. */
export interface TicketTotals {
  owned: number;
  covered: number;
  uncovered: number;
  per_tier: Record<string, number>;
  /** DEDUPED per-tier count of asserted lines, mirroring `per_tier` (format 2). */
  asserted: Record<string, number>;
  /** DEDUPED covered lines as signature counts, each line once. */
  tier_sets: Record<string, number>;
}

/** One ticket's deferred detail chunk. */
export interface TicketChunk {
  /** Same value as the index payload's `stamp` at emit time — a mismatch
   * means the report changed on disk since the index was loaded (design
   * §5: every data chunk carries the stamp). */
  stamp: string;
  id: string;
  files: {
    path: string;
    owned: number;
    /** The ticket's covered lines in this file as signature counts (see
     * `Stats.lines.tier_sets`); the scoped `Stats` and every figure under a
     * tier pin derive from it. */
    tier_sets: Record<string, number>;
    /** The ticket's OWNED lines in this file grouped by signature as inclusive
     * `[first, last]` ranges; the key `""` holds the owned lines no tier hit. */
    owned_by_signature: Record<string, [number, number][]>;
  }[];
}

/** The runs and products that took a line or a branch: the credit both carry. */
export interface CreditJson {
  /** Run id (as a string) -> hits. Present only when at least one run recorded
   * hits here. */
  run?: Record<string, number>;
  /** product -> tier -> hits: the run hits folded per product. Present only when
   * the report records the product breakdown but not run contexts (with run
   * contexts, `run` already names every product's hits) and a run naming a
   * product hit here. */
  product?: Record<string, Record<string, number>>;
}

export interface BranchJson extends CreditJson {
  block: number;
  branch: number;
  hits: Record<string, number>;
  reachable: Record<string, boolean>;
}

export interface LineJson extends CreditJson {
  hits: Record<string, number>;
  branches: BranchJson[];
  state: "stale" | "aging" | null;
  /** Present only when at least one run's evidence for this line was revoked. */
  stale_run?: number[];
  /** Ticket ids owning this line (commit-message attribution); omitted
   * when the line has none. */
  ticket?: string[];
  /** tier -> override-entry ids into `IndexPayload.overrides`; present only
   * while the tier's sole hits are override-sourced. */
  asserted?: Record<string, number[]>;
}

/** One asserted manual-override entry (`store.overrides`, v6). */
export interface OverrideJson {
  id: number;
  tier: string;
  key: string;
  reason: string;
  as_of: string | null;
}

/** `cov_data/files/<chunk>.js` payload shape (`window.__OTTO_COV_FILE__` argument). */
export interface FileChunk {
  /** Same value as the index payload's `stamp` at emit time — a mismatch
   * means the report changed on disk since the index was loaded. */
  stamp: string;
  chunk: string;
  path: string;
  /** Full source text, read with `errors="replace"`. */
  source: string;
  /** Keyed by line number (as a string) — may contain linenos past EOF. */
  lines: Record<string, LineJson>;
  /** Sorted line numbers excluded via a source marker (e.g. LCOV_EXCL_LINE). */
  excluded: number[];
}

/** One file inside `cov_data/search.js` (`window.__OTTO_COV_SEARCH__`). */
export interface SearchFile {
  chunk: string;
  path: string;
  /** Full source text, identical to the file chunk's `source`. */
  text: string;
  /** One char per line (`STATE_CHARS` in search.ts); char i describes line i+1. */
  states: string;
}

export interface SearchChunk {
  stamp: string;
  /** Tree order: each directory's subdirectories (sorted) before its files (sorted). */
  files: SearchFile[];
}

/** One compiler-reported function (`cov_data/symbols.js`, `window.__OTTO_COV_SYMBOLS__`). */
export interface FunctionEntry {
  name: string;
  chunk: string;
  path: string;
  /** `FN:` start line; 0 for an `FNDA`-only orphan. */
  line: number;
  /** `FN:` end line from lcov ≥ 2.0, else null. */
  end: number | null;
  hits: Record<string, number>;
}

export interface SymbolsChunk {
  stamp: string;
  /** Sorted by name, then path, then line. */
  functions: FunctionEntry[];
}

// The classic-script globals the emitted JS assigns/calls (index, per-file
// chunks, per-ticket chunks, and singleton search/symbols chunks). Declared
// here (not in data.ts) so every consumer of these wire types picks up the
// same ambient `Window` augmentation without a second import.
declare global {
  interface Window {
    __OTTO_COV__?: IndexPayload;
    __OTTO_COV_FILE__?: (chunk: FileChunk) => void;
    __OTTO_COV_TICKET__?: (id: string, chunk: TicketChunk) => void;
    __OTTO_COV_SEARCH__?: (chunk: SearchChunk) => void;
    __OTTO_COV_SYMBOLS__?: (chunk: SymbolsChunk) => void;
  }
}
