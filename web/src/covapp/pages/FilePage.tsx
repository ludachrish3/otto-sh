// The covapp file page. DOM/anatomy reference:
// docs/superpowers/specs/assets/2026-07-24-coverage-ui/file-page.html —
// recreated with React + Tailwind semantic tokens + ui/CodeView, not the
// mockup's literal CSS. Loads its own FileChunk (`loadFileChunk`, data.ts)
// on mount — the tree's rolled-up `Stats` (what DirectoryPage reads) has no
// per-line granularity, only the chunk does.
import { ChevronDown, File02 } from "@untitledui/icons";
import { type CSSProperties, type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import { type CodeLine, CodeView, type GutterCol } from "@/ui/CodeView";
import { cx } from "@/utils/cx";

import { AppShell } from "../chrome/AppShell";
import { HitCell } from "../chrome/HitCell";
import { TintDot, tintStyle } from "../chrome/TintedPill";
import { type FocusScope, resolveScope } from "../contexts";
import { loadFileChunk, StampMismatchError } from "../data";
import { parseHashQuery, useFocus } from "../focus";
import {
  chunkTierRows,
  crumbsFor,
  focusedFileRow,
  hitInScope,
  keyColumnLabel,
  scopeLine,
  scopeTierHits,
} from "../format";
import { hashQueryOf, useHash } from "../hashState";
import { highlightLines, langForPath } from "../highlight";
import { clearMatches, paintMatches } from "../matchHighlight";
import { ownEntry } from "../ownEntry";
import { compileQuery, matchesInLines, statesFromChunk } from "../search";
import { type EffectiveColumns, useSourceColumns } from "../sourceColumns";
import { EXCLUDED_BRANCH_TITLE } from "../stats";
import { ticketFileRow } from "../tickets";
import {
  branchTaken,
  coveringTier,
  EVERY_TIER,
  isTierSelected,
  lineAssertedIn,
  lineParts,
  type TierSelection,
  tierCounts,
  tierLabel,
  tierLabels,
} from "../tiers";
import type { BranchJson, FileChunk, FileNode, IndexPayload, LineJson } from "../types";
import { CARD_HEADER_BUTTON_CLASS, ColumnsMenu } from "./ColumnsMenu";
import { GuardScreen } from "./GuardScreen";

/** Row precedence (Global Constraints, verbatim): excluded beats the
 * highest-precedence tier with a hit (`tierOrder[0]` first) beats aging
 * beats stale beats uncovered; a line with no `LineJson` at all is
 * "uncoverable" — muted, never red, never any of the other states.
 * Exported standalone (not folded into a component) so this precedence can
 * be unit-tested directly against a precedence table, independent of
 * rendering.
 *
 * "A tier with a hit" is a tier whose hit COUNTS under `selection` (the tier
 * pin, which carries hide-asserted): `coveringTier`, `lineCovered`'s own
 * answer. A line only an unselected (or, hidden, asserted-only) tier hit
 * falls through to the uncovered/stale/aging branches. */
export function rowClassFor(
  line: LineJson | undefined,
  excluded: boolean,
  tierOrder: string[],
  selection: TierSelection = EVERY_TIER,
): string {
  if (excluded) return "s-excl";
  if (!line) return "";
  const tier = coveringTier(line, tierOrder, selection);
  if (tier !== null) return `t-${tier}`;
  if (line.state === "aging") return "s-aging";
  if (line.state === "stale") return "s-stale";
  return "s-unc";
}

/** `rowClassFor`'s under-focus counterpart (spec §4): excluded still
 * wins; otherwise a line tints by the FOCUSED SCOPE's tier iff it is in the
 * scope (`hitInScope`, shared with `focusedFileRow` in format.ts and
 * `ticketFileRow` in tickets.ts) — no aging/stale distinction here (those
 * are report-wide staleness flags, not per-context; the spec collapses
 * everything that isn't a member-run hit into plain "uncovered/neutral").
 * `""` (uncoverable) only when there's no `LineJson` at all, same as
 * `rowClassFor`.
 *
 * A tier-SPANNING scope (a bare product) passes `tier: ""`, so a member hit
 * reads `t-` — still a hit row, tinted by `tierStyleFor`'s `currentColor`
 * fallback rather than a tier colour, matching the neutral-dotted product
 * chip in the app bar: a product has no tier colour of its own. */
export function rowClassForFocus(
  line: LineJson | undefined,
  excluded: boolean,
  scope: FocusScope,
): string {
  if (excluded) return "s-excl";
  if (!line) return "";
  return hitInScope(line, scope) ? `t-${scope.tier}` : "s-unc";
}

/** Inline tint/accent for a `t-<tier>` row — tier names are data-driven and
 * unbounded, so there's no fixed `t-<tier>` CSS rule to predeclare the way
 * `covapp.css` does for the 4 fixed `s-*` states (see `CodeLine.style`'s
 * doc comment in ui/CodeView.tsx). `null` for every other rowClass — those
 * rely on `covapp.css` rules reading the `--state-*` custom properties
 * `FilePage` sets once on the code-card container below. */
function tierStyleFor(rowClass: string, index: IndexPayload): CSSProperties | undefined {
  if (!rowClass.startsWith("t-")) return;
  const color = index.tier_colors[rowClass.slice(2)] ?? "currentColor";
  return { ...tintStyle(color), borderLeftColor: color };
}

/** The file page's own divergence from DirectoryPage's tree (spec §6.3,
 * verbatim): a pinned ticket DIMS lines it doesn't own here, rather
 * than hiding them — you cannot read code with lines removed from the
 * middle of it. Applied via `style.opacity`, layered on top of
 * `tierStyleFor`'s own inline style (never via `rowClass` itself — that
 * string is also parsed by `tierStyleFor` above via `.slice(2)` to look up
 * a tier color, so appending anything to it would corrupt that lookup).
 * Dims regardless of coverage state (hit/uncovered/excluded/blank) —
 * "owned by the ticket" is orthogonal to a line's coverage state. */
function dimStyleFor(
  rowClass: string,
  index: IndexPayload,
  dimmed: boolean,
): CSSProperties | undefined {
  const tierStyle = tierStyleFor(rowClass, index);
  if (!dimmed) return tierStyle;
  return { ...tierStyle, opacity: 0.4 };
}

/** Whether `line` is owned by the pinned `ticketId` — `undefined`/no
 * `ticket` field at all (a line with no `[coverage.tickets]` attribution)
 * reads as "not owned", same as an explicit list that doesn't include this
 * id. */
function ownedByTicket(line: LineJson | undefined, ticketId: string): boolean {
  return line?.ticket?.includes(ticketId) ?? false;
}

/** The run ids a line's drilldown lists: the runs that hit it (`line.run`),
 * only when the report recorded run contexts, then its revoked runs
 * (`stale_run`), which every report keeps. */
function collectRunIds(line: LineJson | undefined, contexts: boolean): Set<number> {
  if (!line) return new Set();
  const fromRun = contexts && line.run ? Object.keys(line.run).map(Number) : [];
  const fromStale = line.stale_run ?? [];
  return new Set([...fromRun, ...fromStale]);
}

/** `color?: string | undefined` explicitly — see TierStatRow.dotColor. The
 * `?? "currentColor"` below is this component already saying it accepts one. */
function TierHeaderDot({ color, label }: { color?: string | undefined; label: string }) {
  return (
    <span title={`${label} hits`} className="flex items-center justify-center">
      <span
        aria-hidden
        className="inline-block size-2 rounded-sm"
        style={{ backgroundColor: color ?? "currentColor" }}
      />
    </span>
  );
}

/** The gutter columns, read from the same `EffectiveColumns` as
 * `buildCells` and in the same order, so `columns[i]` ↔ `cells[i]` holds by
 * construction. A hidden column is not emitted at all. */
function buildColumns(index: IndexPayload, cols: EffectiveColumns): GutterCol[] {
  const columns: GutterCol[] = [];
  if (cols.lineNumbers) columns.push({ id: "num", width: "46px", header: "#" });
  if (cols.hitCounts) {
    if (cols.hitMode === "total") {
      columns.push({ id: "hits", width: "40px", header: "Hits" });
    } else {
      for (const tier of index.tier_order) {
        columns.push({
          id: `tier:${tier}`,
          width: "40px",
          header: <TierHeaderDot color={index.tier_colors[tier]} label={tierLabel(index, tier)} />,
        });
      }
    }
  }
  if (cols.branches) columns.push({ id: "branches", width: "96px", header: "Branches" });
  return columns;
}

/** Every tier `reachable` false -> unreachable (struck, muted); otherwise
 * taken (green) or not-taken (red). Unpinned, a selected tier took it
 * (`branchTaken`, the card's own branch count). Under a scope, one of its
 * selected runs took it (`hitInScope`, the rule the card's branch figure
 * counts by), and a scope the pin left no run reads not-taken. Reachability
 * reads whatever tier keys `branch.reachable` actually carries — a branch's
 * own recorded tiers are the ground truth for "was this ever reachable" — and
 * neither the tier pin nor the scope ever touches it: a branch only an
 * unselected tier or another run took is not-taken, never unreachable. */
function branchState(
  branch: BranchJson,
  index: IndexPayload,
  selection: TierSelection,
  scope?: FocusScope,
): "taken" | "not-taken" | "unreachable" {
  const reachableValues = Object.values(branch.reachable);
  const unreachable = reachableValues.length > 0 && reachableValues.every((v) => v === false);
  if (unreachable) return "unreachable";
  const taken = scope ? hitInScope(branch, scope) : branchTaken(branch, index, selection);
  return taken ? "taken" : "not-taken";
}

/** The pill's title: its *state* (from `branchState`), then each tier's
 * count, a tier the pin leaves out marked with `EXCLUDED_BRANCH_TITLE`.
 * Unpinned, every tier's own count.
 * Under a scope the state names it ("not taken by agent", so it cannot read
 * as "nobody took it") and only the tiers the scope has runs in are listed,
 * with the scope's counts (`scopeTierHits` over `scope.memberRuns`, before the
 * tier cut). */
function branchTitle(
  { branch, idx, index, selection, scope }: BranchPillProps,
  state: ReturnType<typeof branchState>,
): string {
  const named =
    scope && state !== "unreachable" ? `${state.replace("-", " ")} by ${scope.label}` : state;
  const perTier = scope ? scopeTierHits(branch, scope, scope.memberRuns) : undefined;
  const summary = index.tier_order
    .flatMap((tier, i) => {
      const hits = perTier ? perTier.get(tier) : (ownEntry(branch.hits, tier) ?? 0);
      if (hits === undefined) return [];
      const count = `${tierLabel(index, tier)}×${hits}`;
      return [isTierSelected(selection, i) ? count : `${count} (${EXCLUDED_BRANCH_TITLE})`];
    })
    .join(", ");
  return `block ${branch.block} · B${idx} — ${named}${summary ? ` — ${summary}` : ""}`;
}

const BRANCH_PILL_CLASS: Record<ReturnType<typeof branchState>, string> = {
  taken: "text-success-primary bg-success-secondary",
  "not-taken": "text-error-primary bg-error-secondary",
  unreachable: "text-quaternary bg-secondary line-through",
};

interface BranchPillProps {
  branch: BranchJson;
  idx: number;
  index: IndexPayload;
  selection: TierSelection;
  scope?: FocusScope | undefined;
}

function BranchPill(props: BranchPillProps) {
  const { branch, index, selection, scope } = props;
  const state = branchState(branch, index, selection, scope);
  return (
    <span
      data-testid="branch-pill"
      title={branchTitle(props, state)}
      className={cx(
        "rounded px-1 font-mono text-[10px] font-semibold whitespace-nowrap",
        BRANCH_PILL_CLASS[state],
      )}
    >
      B{props.idx}
    </span>
  );
}

/** `buildCells`' branches cell — one pill per branch, following the pinned
 * context or product (`scope`) as the line cells do, and otherwise the tier
 * pin alone. A pinned ticket changes nothing here: the pills follow the scope
 * whether or not a ticket is also pinned. */
function branchesCell(
  line: LineJson | undefined,
  index: IndexPayload,
  selection: TierSelection,
  scope?: FocusScope,
): ReactNode {
  return (
    <span key="branches" className="flex flex-wrap items-center justify-center gap-0.5">
      {(line?.branches ?? []).map((branch, i) => (
        // A line's branches are a fixed, order-stable array from the report
        // data, not a reorderable/filterable list — index IS the branch's
        // identity within this line (it's what "B<n>" itself means).
        <BranchPill
          // biome-ignore lint/suspicious/noArrayIndexKey: see above
          key={i}
          branch={branch}
          idx={i}
          index={index}
          selection={selection}
          scope={scope}
        />
      ))}
    </span>
  );
}

/** One tier's hit number for one line, resolved before rendering.
 * `value: null` means "no data" (`HitCell` draws it as the muted "·", the
 * same glyph as 0). `excluded`: the tier pin leaves this tier out — the
 * value is still the real one, drawn dimmed, and the Total leaves it out. */
export interface TierEntry {
  value: number | null;
  asserted: boolean;
  excluded: boolean;
}

/** One entry per `index.tier_order` tier, unfocused; `null` in every tier
 * when there is no `LineJson` at all. A tier's value is its hit count when
 * its hit counts for that tier alone (`tierCounts` over the line's parts,
 * built once: `lineCovered`'s predicate), else
 * 0: under hide-asserted a tier whose SOLE hits are override-sourced reads
 * as a plain zero, so hiding asserted coverage genuinely hides it from the
 * grid, not just its dashed styling. The entry keeps `asserted: true`; a
 * zero value never draws the pill. A tier with BOTH real and override
 * evidence can't occur (`LineJson.asserted`'s doc comment: the marker exists
 * only while a tier's hits are ENTIRELY override-sourced), so zeroing is
 * never lossy for a tier that also has real hits. A tier the pin leaves out
 * keeps its value, `excluded`. */
export function tierEntries(
  line: LineJson | undefined,
  index: IndexPayload,
  selection: TierSelection,
): TierEntry[] {
  const parts = lineParts(line, index.tier_order);
  return index.tier_order.map((tier, i) => {
    const asserted = lineAssertedIn(line, tier);
    const excluded = !isTierSelected(selection, i);
    if (!line) return { value: null, asserted, excluded };
    const counts = tierCounts(parts, i, selection.hideAsserted);
    return { value: counts ? (line.hits[tier] ?? 0) : 0, asserted, excluded };
  });
}

/** `tierEntries`' under-focus counterpart. Each tier gets the summed hits of
 * the focused CONTEXT's member runs IN THAT TIER on this line: one
 * `<host>/<product>` label can hold captures from several tiers (store v9),
 * so a context with a `manual` and a `bench` capture fills both. A tier the
 * context has no capture in reads `null`, as does every tier when there's
 * no `LineJson` at all — a spec-pinned "other tiers ·", distinct from
 * `DirectoryPage`'s tree columns, which show a real 0.0% instead. A bare
 * PRODUCT scope reads the same way over its member runs (or, with run
 * contexts off, the line's product fold): a tier the product has runs in
 * shows its hits, any other tier `null`. Never asserted: member-run hits are
 * recorded evidence.
 *
 * The hits are read off `scope.memberRuns` (the members BEFORE the tier
 * narrowing): a tier the pin leaves out keeps the context's real hits in
 * it, marked `excluded` from `selection`, never a `null` because its runs
 * were cut. */
export function tierEntriesFocused(
  line: LineJson | undefined,
  index: IndexPayload,
  scope: FocusScope,
  selection: TierSelection,
): TierEntry[] {
  const perTier = scopeTierHits(line, scope, scope.memberRuns);
  return index.tier_order.map((tier, i) => ({
    value: perTier.get(tier) ?? null,
    asserted: false,
    excluded: !isTierSelected(selection, i),
  }));
}

/** The Total column's entry: `null` when every entry is null, otherwise the
 * sum of the entries the tier pin keeps (`excluded` ones left out), nulls as
 * 0. Asserted only when every kept entry with hits is asserted (and one
 * exists), so a total that includes any real hit shows plain. */
export function totalEntry(entries: TierEntry[]): TierEntry {
  if (entries.every((e) => e.value === null)) {
    return { value: null, asserted: false, excluded: false };
  }
  const kept = entries.filter((e) => !e.excluded);
  const hit = kept.filter((e) => (e.value ?? 0) > 0);
  return {
    value: kept.reduce((sum, e) => sum + (e.value ?? 0), 0),
    asserted: hit.length > 0 && hit.every((e) => e.asserted),
    excluded: false,
  };
}

/** What every row's cells are drawn against: the report, the visible
 * columns, the tier pin and the pinned context or product, when one resolves
 * (the branch pills follow it). */
interface CellView {
  index: IndexPayload;
  cols: EffectiveColumns;
  selection: TierSelection;
  scope?: FocusScope | undefined;
}

/** The ONE cell renderer: `entries` (from `tierEntries` or
 * `tierEntriesFocused`) plus `view.cols`, in `buildColumns`' order. */
function buildCells(
  lineNo: number,
  line: LineJson | undefined,
  entries: TierEntry[],
  { index, cols, selection, scope }: CellView,
): ReactNode[] {
  const cells: ReactNode[] = [];
  if (cols.lineNumbers) {
    cells.push(
      <span key="num" className="text-quaternary tabular-nums">
        {lineNo}
      </span>,
    );
  }
  if (cols.hitCounts) {
    if (cols.hitMode === "total") {
      const total = totalEntry(entries);
      cells.push(<HitCell key="hits" value={total.value} asserted={total.asserted} />);
    } else {
      index.tier_order.forEach((tier, i) => {
        const entry = entries[i];
        cells.push(
          <HitCell
            key={tier}
            value={entry?.value ?? null}
            asserted={entry?.asserted ?? false}
            excluded={entry?.excluded ?? false}
          />,
        );
      });
    }
  }
  if (cols.branches) cells.push(branchesCell(line, index, selection, scope));
  return cells;
}

/** Leading gutter cell for one row's ticket chip(s) (design §6.2) —
 * `undefined` when this line carries none, which `CodeView`
 * renders as its historical bare placeholder (see `CodeLine.ticketGutter`'s
 * doc comment there), so a report with no `[coverage.tickets]` attribution
 * anywhere stays byte-identical to before this feature existed. Multiple
 * ids collapse to the first id plus a "+N" overflow count (design's
 * explicit contract, verbatim); the visible id links to the tracker via
 * the matching `IndexPayload.tickets` summary's `url` when one is
 * configured — `LineJson.ticket` itself carries only bare ids, never a
 * url, so this is the one place that has to cross-reference the two. */
function buildTicketGutter(
  lineNo: number,
  line: LineJson | undefined,
  index: IndexPayload,
): ReactNode | undefined {
  const ids = line?.ticket;
  if (!ids || ids.length === 0) return;
  const [first, ...rest] = ids;
  const url = index.tickets.find((t) => t.id === first)?.url ?? null;
  const chipClass = "truncate font-mono text-[10px] font-medium text-tertiary";
  return (
    <div
      data-testid={`ticket-gutter-${lineNo}`}
      title={ids.join(", ")}
      className="flex items-center justify-center gap-0.5 overflow-hidden px-0.5"
    >
      {url ? (
        <a href={url} className={cx(chipClass, "hover:text-brand-secondary hover:underline")}>
          {first}
        </a>
      ) : (
        <span className={chipClass}>{first}</span>
      )}
      {rest.length > 0 && (
        <span className="shrink-0 text-[9px] text-quaternary">+{rest.length}</span>
      )}
    </div>
  );
}

/** Struck "revoked" chip (id in `stale_run`) or a live chip: tier dot +
 * label + host pill (`host || board || "—"`) + "× N" (aging appends
 * " · aging"). Ids with no matching `RunJson` (shouldn't happen — every id
 * on a chunk should resolve against `index.runs` — but the data contract
 * doesn't guarantee it) are silently skipped rather than rendering a
 * broken chip. */
function RunChip({ id, line, index }: { id: number; line: LineJson; index: IndexPayload }) {
  const run = index.runs.find((r) => r.id === id);
  if (!run) return null;
  const revoked = (line.stale_run ?? []).includes(id);
  const count = line.run?.[String(id)] ?? 0;
  const countText = revoked ? "revoked" : `× ${count}${run.aging ? " · aging" : ""}`;
  return (
    <span
      data-testid="run-chip"
      style={revoked ? tintStyle(index.state_colors.stale) : undefined}
      className={cx(
        "inline-flex items-center gap-1.5 rounded-full border border-secondary px-2.5 py-1 text-xs font-medium text-secondary shadow-xs",
        !revoked && "bg-primary",
      )}
    >
      <TintDot color={index.tier_colors[run.tier] ?? "currentColor"} />
      {revoked && <TintDot color={index.state_colors.stale} testId="state-dot" />}
      {run.label}
      <span
        data-testid="host-pill"
        className="rounded border border-secondary bg-tertiary px-1.5 font-mono text-[10.5px] text-tertiary"
      >
        {run.host || run.board || "—"}
      </span>
      <span className={cx("tabular-nums text-quaternary", revoked && "line-through")}>
        {countText}
      </span>
    </span>
  );
}

/** Expander chip for one asserted override ref: dashed-border variant of
 * `RunChip` so provenance reads as "declared", never "recorded". */
function AssertedChip({ entryId, index }: { entryId: number; index: IndexPayload }) {
  const entry = index.overrides.find((o) => o.id === entryId);
  if (!entry) return null;
  return (
    <span
      data-testid="asserted-chip"
      className="inline-flex items-center gap-1.5 rounded-full border border-dashed
        border-secondary bg-primary px-2.5 py-1 text-xs font-medium text-secondary"
    >
      <span
        aria-hidden
        className="size-2 shrink-0 rounded-sm border border-current"
        style={{ borderColor: index.tier_colors[entry.tier] ?? "currentColor" }}
      />
      {entry.key}
      <span className="text-quaternary">{entry.reason}</span>
    </span>
  );
}

/** The expander's chips: one per run `collectRunIds` lists, then one per
 * asserted override. With run contexts off only the revoked and asserted
 * chips remain, through the same expander. */
function renderExpansionFor(chunk: FileChunk, index: IndexPayload, contexts: boolean) {
  return (codeLine: CodeLine): ReactNode => {
    const line = chunk.lines[String(codeLine.number)];
    if (!line) return null;
    const runIds = collectRunIds(line, contexts);
    const assertedIds = [...new Set(Object.values(line.asserted ?? {}).flat())];
    if (runIds.size === 0 && assertedIds.length === 0) return null;
    return (
      <>
        {[...runIds].map((id) => (
          <RunChip key={id} id={id} line={line} index={index} />
        ))}
        {assertedIds.map((id) => (
          <AssertedChip key={`a${id}`} entryId={id} index={index} />
        ))}
      </>
    );
  };
}

export interface LineRange {
  start: number;
  end: number;
}

/** The whole accepted grammar of `?lines=`: `A` or `A-B`, digits only. */
const LINES_PARAM = /^(?<from>\d+)(?:-(?<to>\d+))?$/u;

/** Parses the `?lines=A-B` (or bare `?lines=A`) deep link (design §6.2) via
 * `parseHashQuery()` (`focus.tsx`) — never wouter's own
 * `useSearch()`/`location.search`, per that module's header comment on why
 * `?ctx=` (and now `?lines=`) must live inside the hash fragment. The
 * Tickets page's missing-line ranges, and anyone hand-editing the URL, are
 * the two sources; both get the SAME forgiving contract: a non-numeric
 * value, a reversed range, or either bound outside `[1, totalLines]` is
 * ignored (returns `null`) rather than thrown — these links arrive from
 * outside this component, not from data this app itself validated. Exported
 * for direct unit testing, same pattern as `rowClassFor` above. */
export function parseLinesRange(
  totalLines: number,
  params: URLSearchParams = parseHashQuery(),
): LineRange | null {
  const raw = params.get("lines");
  if (raw === null) return null;
  const match = LINES_PARAM.exec(raw)?.groups;
  if (!match) return null;
  const start = Number(match["from"]);
  const end = match["to"] === undefined ? start : Number(match["to"]);
  if (start > end) return null;
  if (start < 1 || end > totalLines) return null;
  return { start, end };
}

type LoadState =
  | { status: "loading" }
  | { status: "error"; reason: "stamp" | "other" }
  | { status: "ready"; chunk: FileChunk; htmlLines: string[] };

export interface FilePageProps {
  index: IndexPayload;
  segments: string[];
  node: FileNode;
}

export function FilePage({ index, segments, node }: FilePageProps) {
  const [state, setState] = useState<LoadState>({ status: "loading" });
  const [openLines, setOpenLines] = useState<Set<number>>(new Set());
  const { focus, ticket, hideAsserted, product, selection, tiers, breakdown } = useFocus();
  const { columns: cols } = useSourceColumns(index.tier_order.length);
  // Independently re-resolved against THIS page's own `index` prop, same
  // defensive pattern AppShell.tsx/DirectoryPage.tsx use — a pin
  // that doesn't resolve here just renders unscoped instead of crashing.
  const scope = resolveScope(index, focus, product, selection, {
    contextsRecorded: breakdown.contexts,
  });
  // `ticket` is already validated against `index.tickets` by
  // `FocusProvider` (`TICKET_PIN.resolve`) before it ever reaches here — no second
  // lookup needed, unlike `scope` above (which derives display fields that
  // `focus`/`product`, bare strings, don't carry).

  const hash = useHash();
  // Derived, not stored: re-parsed on every hash change (a same-file
  // `?lines=` navigation never remounts this page) and bounds-checked
  // against the loaded chunk's real line count. `parseLinesRange` returns a
  // fresh object every call, so a hash change that never touched `?lines=`
  // (e.g. toggling the search pill) still produces a new `highlight`
  // identity here — the scroll effect below sidesteps that by keying on the
  // resolved bounds (`highlight?.start`/`.end`, both primitives) instead of
  // on `highlight` itself, rather than this memo trying to preserve
  // reference equality (which would mean writing a ref during render).
  const highlight = useMemo(
    () =>
      state.status === "ready"
        ? parseLinesRange(state.chunk.source.split("\n").length, hashQueryOf(hash))
        : null,
    [hash, state],
  );

  // `?q=` (+ `re=1`, `unc=1`) — the palette's link state. Recomputed with
  // the same engine the palette ran, over this chunk alone.
  const searchQuery = hashQueryOf(hash).get("q");
  const matchSpans = useMemo(() => {
    if (state.status !== "ready" || searchQuery === null || searchQuery.length === 0) return null;
    const params = hashQueryOf(hash);
    const compiled = compileQuery(searchQuery, params.get("re") === "1");
    if (compiled.re === undefined) return new Map<number, [number, number][]>();
    const rows = matchesInLines(
      state.chunk.source.split("\n"),
      compiled.re,
      statesFromChunk(state.chunk, index),
      params.get("unc") === "1",
    );
    return new Map(rows.map((r) => [r.line, r.spans]));
  }, [hash, state, searchQuery, index]);

  const cardRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (matchSpans === null || cardRef.current === null) return;
    paintMatches(cardRef.current, matchSpans);
    return () => clearMatches();
  }, [matchSpans]);

  useEffect(() => {
    let cancelled = false;
    setState({ status: "loading" });
    setOpenLines(new Set());
    loadFileChunk(node.chunk)
      // `loadedChunk`, not `chunk`: the render body below destructures its own
      // `chunk` out of `state`, and these two are a lifecycle apart — this one
      // is the value that just resolved, that one is whatever is committed.
      .then(async (loadedChunk) => {
        const htmlLines = await highlightLines(loadedChunk.source, langForPath(loadedChunk.path));
        if (cancelled) return;
        setState({ status: "ready", chunk: loadedChunk, htmlLines });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setState({
          status: "error",
          reason: err instanceof StampMismatchError ? "stamp" : "other",
        });
      });
    return () => {
      cancelled = true;
    };
  }, [node.chunk]);

  // Scrolls the FIRST highlighted row into view, once per resolved
  // `?lines=` target (design §6.2) — runs whenever the highlight's START
  // LINE changes, not on every hash write. `highlight` is a fresh object on
  // every hash change (`parseLinesRange` always allocates), including one
  // that leaves `?lines=` untouched (e.g. clearing the search pill), so
  // keying this effect on `highlight` itself would re-fire — and re-scroll
  // the user — on those too. Destructured into a `highlightStart` local
  // (rather than reading `highlight.start` inside the effect body while
  // depending on the split-out primitive) so the effect depends on exactly
  // what it reads — the primitive bound, not the object's identity; a
  // `highlightEnd` counterpart was dropped from the dependency list per
  // Biome's `lint/correctness/useExhaustiveDependencies` ("This hook
  // specifies more dependencies than necessary: highlightEnd") — the body
  // never reads the range's end, only its start row, so depending on end
  // too would be dishonest. `?.` guards jsdom, which has no `scrollIntoView`
  // implementation at all under this project's pinned version (throws "is
  // not a function") rather than a harmless no-op — every other DOM method
  // this codebase calls under test tolerates jsdom's gaps; this is the
  // first real caller of this particular one. Queries the DOM directly by
  // testid rather than threading a ref through `CodeView` (which renders
  // the actual row divs) — `CodeView` has no other reason to expose row
  // nodes to its caller.
  const highlightStart = highlight?.start;
  useEffect(() => {
    if (highlightStart === undefined) return;
    const row = document.querySelector<HTMLElement>(`[data-testid="code-row-${highlightStart}"]`);
    row?.scrollIntoView?.({ block: "center" });
  }, [highlightStart]);

  function onToggleLine(lineNo: number): void {
    setOpenLines((prev) => {
      const next = new Set(prev);
      if (next.has(lineNo)) next.delete(lineNo);
      else next.add(lineNo);
      return next;
    });
  }

  if (state.status === "loading") {
    // AppShell, not a bare placeholder: it owns the Ctrl+K/"?" listeners and
    // the palette, so a keypress during the chunk load/highlight must still
    // land. Same root element type as the ready branch below, so React keeps
    // one AppShell instance (and an open palette) across the transition.
    // No chunk yet, so no stats and no line counts in `meta`.
    return (
      <AppShell
        crumbs={crumbsFor(index.report_title, segments)}
        title={<span className="font-mono">{node.name}</span>}
        meta={
          <>
            report generated <b>{index.generated_at}</b> · otto {index.otto_version}
          </>
        }
        stats={null}
        searchHit={null}
      >
        <div data-testid="file-loading" className="p-8 text-center text-sm text-tertiary">
          Loading {node.name}…
        </div>
      </AppShell>
    );
  }
  if (state.status === "error") {
    return (
      <GuardScreen reason={state.reason === "stamp" ? "report changed on disk" : "missing data"} />
    );
  }

  const { chunk, htmlLines } = state;
  const excludedSet = new Set(chunk.excluded);
  const sourceLines = chunk.source.split("\n");
  const lang = langForPath(chunk.path);
  const columns = buildColumns(index, cols);

  // Built over the rendered source lines BEFORE visibility: whether the file
  // has tickets is a fact about the file, which hiding the column must not
  // change. Only RENDERED rows count — a past-EOF `chunk.lines` record (see
  // FilePage.test.tsx's "past-EOF" regressions) can carry ticket data with
  // nowhere to render it, and must not by itself turn the column on. Keeps
  // a report with no `[coverage.tickets]` attribution anywhere
  // byte-identical to before this feature (design §6.2, Global Constraints).
  const ticketGutters = sourceLines.map((_line, i) =>
    buildTicketGutter(i + 1, chunk.lines[String(i + 1)], index),
  );
  const fileHasTickets = ticketGutters.some((g) => g !== undefined);
  // Hidden by the reader's choice, the gutter collapses to its existing
  // "0px" width and its chips are not passed (`ticketGutter` below).
  const ticketGutterWidth = fileHasTickets && cols.tickets ? "72px" : "0px";

  const cellView: CellView = { index, cols, selection, scope };
  const codeLines: CodeLine[] = sourceLines.map((_line, i) => {
    const lineNo = i + 1;
    const line = chunk.lines[String(lineNo)];
    const excluded = excludedSet.has(lineNo);
    const rowClass = scope
      ? rowClassForFocus(line, excluded, scope)
      : rowClassFor(line, excluded, index.tier_order, selection);
    // Dim (never hide) a line the pinned ticket doesn't own — orthogonal
    // to `rowClass`'s coverage-state tinting above, so an
    // excluded/stale/aging/blank line dims exactly the same as a hit one.
    const dimmed = ticket !== null && !ownedByTicket(line, ticket);
    const entries = scope
      ? tierEntriesFocused(line, index, scope, selection)
      : tierEntries(line, index, selection);
    return {
      number: lineNo,
      html: htmlLines[i] ?? "",
      rowClass,
      cells: buildCells(lineNo, line, entries, cellView),
      expandable:
        collectRunIds(line, breakdown.contexts).size > 0 ||
        Object.keys(line?.asserted ?? {}).length > 0,
      style: dimStyleFor(rowClass, index, dimmed),
      ticketGutter: cols.tickets ? ticketGutters[i] : undefined,
      highlighted: highlight !== null && lineNo >= highlight.start && lineNo <= highlight.end,
      matched: matchSpans?.has(lineNo) ?? false,
    };
  });

  // Meta line ("N lines · M covered") always reflects the file's OVERALL
  // coverage, unaffected by focus, the tier pin or hide-asserted (spec Goal
  // 1's one exception): `chunkTierRows` under its `EVERY_TIER` default —
  // only the stats card below rescopes.
  const rows = chunkTierRows(index, chunk);
  const allRow = rows.at(-1);
  // `chunkTierRows`' own "all tiers" row always carries a real tuple here
  // (never `null` — that's only ever produced by DirectoryPage's composed
  // ctx+ticket row); `?.` narrows the TYPE (TierStatRow.
  // line is now nullable for that other caller), not an actual runtime case
  // this line needs to handle.
  const totalLines = allRow?.line?.[1] ?? 0;
  const coveredLines = allRow?.line?.[0] ?? 0;
  // Ticket scoping composes with run focus: `ticketFileRow`
  // computes an exact owned/hit count directly from this file's own
  // per-line data (unlike DirectoryPage's tree, no placeholder counts are
  // involved) — passing `scope` when both are active makes the
  // numerator "member-run hits WITHIN the ticket's owned lines" (the
  // spec's headline example: "PROJ-412's lines, as proven by the manual
  // run"), never the ticket-only answer. A product pin composes for free:
  // `resolveScope` already reduced it to member runs.
  const statsRows =
    ticket !== null
      ? ticketFileRow(index, chunk, ticket, selection, scope)
      : scope
        ? focusedFileRow(index, chunk, scope, selection)
        : chunkTierRows(index, chunk, selection);

  const expandableNumbers = codeLines.filter((l) => l.expandable).map((l) => l.number);
  const allOpen = expandableNumbers.length > 0 && expandableNumbers.every((n) => openLines.has(n));

  const header = (
    <div className="flex items-center justify-between gap-2.5 border-b border-secondary bg-secondary px-3.5 py-2.5">
      <div className="flex min-w-0 items-center gap-2 font-mono text-sm font-semibold text-primary">
        <File02 aria-hidden className="size-4 shrink-0 text-quaternary" />
        <span className="truncate">{node.name}</span>
        <span
          data-testid="lang-badge"
          className="rounded-full border border-secondary bg-tertiary px-2 py-0.5 font-sans text-[10.5px]
            font-semibold text-tertiary uppercase"
        >
          {lang.toUpperCase()}
        </span>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <ColumnsMenu tierCount={index.tier_order.length} fileHasTickets={fileHasTickets} />
        <button
          type="button"
          data-testid="expand-contexts"
          aria-pressed={allOpen}
          onClick={() => setOpenLines(allOpen ? new Set() : new Set(expandableNumbers))}
          className={CARD_HEADER_BUTTON_CLASS}
        >
          <ChevronDown
            aria-hidden
            className={cx("size-3 transition-transform", allOpen && "rotate-180")}
          />
          Expand contexts
        </button>
      </div>
    </div>
  );

  // Fixed-cardinality row states (s-unc/s-excl/s-stale/s-aging) read their
  // tint colors from these custom properties (covapp.css) rather than from
  // hard-coded values — set once here from IndexPayload.state_colors
  // (Global Constraints: thresholds/colors always come from report data).
  const stateVars = {
    "--state-unc": index.state_colors.uncovered,
    "--state-excl": index.state_colors.excluded,
    "--state-stale": index.state_colors.stale,
    "--state-aging": index.state_colors.aging,
  } as CSSProperties;

  return (
    <AppShell
      crumbs={crumbsFor(index.report_title, segments)}
      title={<span className="font-mono">{node.name}</span>}
      meta={
        <>
          <b>{totalLines}</b> lines · <b>{coveredLines}</b> covered · report generated{" "}
          <b>{index.generated_at}</b> · otto {index.otto_version}
        </>
      }
      stats={{
        scope: scopeLine(
          scope
            ? ticket !== null
              ? `focused: ${scope.label} · ticket: ${ticket}`
              : `focused: ${scope.label}`
            : ticket !== null
              ? `ticket: ${ticket}`
              : node.path,
          { hideAsserted, tierLabels: tierLabels(index, tiers) },
        ),
        title: "Coverage — this file",
        rows: statsRows,
        thresholds: index.thresholds,
        // Read off the RESOLVED scope, never the raw pins — a pin that
        // resolves to nothing here leaves the unscoped rows on screen, and
        // the header must describe the rows actually rendered.
        keyColumnLabel: keyColumnLabel({
          ticket: ticket !== null,
          context: scope?.ctxLabel != null,
          product: scope?.product != null,
        }),
      }}
      searchHit={
        searchQuery !== null && matchSpans !== null
          ? { query: searchQuery, count: matchSpans.size }
          : null
      }
    >
      <div
        ref={cardRef}
        data-testid="code-card"
        // `overflow-clip`, not `overflow-hidden`: `overflow-hidden` creates a
        // scroll container (a "scrollport"), and CodeView's `sticky top-0`
        // column-header row sticks to the NEAREST scroll container, not the
        // page — with `overflow-hidden` here it would stick to this
        // never-scrolling card instead of the viewport and scroll off with
        // the rest of the page (the file-page.html mockup has this exact
        // bug; the spec text pins a *working* sticky header, so the mockup's
        // CSS isn't authoritative here). `overflow-clip` still clips content
        // to the rounded corners but does NOT establish a scroll container,
        // so `position: sticky` keeps chaining up to the page's own scroll.
        className="overflow-clip rounded-xl border border-secondary shadow-xs"
        style={stateVars}
      >
        <CodeView
          lines={codeLines}
          header={header}
          columns={columns}
          renderExpansion={renderExpansionFor(chunk, index, breakdown.contexts)}
          openLines={openLines}
          onToggleLine={onToggleLine}
          ticketGutterWidth={ticketGutterWidth}
        />
      </div>
    </AppShell>
  );
}
