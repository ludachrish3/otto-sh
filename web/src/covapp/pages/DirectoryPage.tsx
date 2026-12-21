// The covapp directory page. DOM/anatomy reference:
// docs/superpowers/specs/assets/2026-07-24-coverage-ui/directory-page.html —
// recreated with React + Tailwind semantic tokens + ui/TreeView, not the
// mockup's literal CSS. One deliberate divergence from that mockup: its
// floating coverage-key panel is gone from this page — the key lives in
// AppShell's ⋮ menu instead.

import { File02, Folder } from "@untitledui/icons";
import { type ReactNode, useEffect, useState } from "react";

import { Disclosure } from "@/ui/Disclosure";
import { type TreeColumn, TreeView } from "@/ui/TreeView";
import { cx } from "@/utils/cx";

import { AppShell } from "../chrome/AppShell";
import { PctCell } from "../chrome/PctCell";
import { TierChip } from "../chrome/TierChip";
import { TintedPill } from "../chrome/TintedPill";
import { resolveScope } from "../contexts";
import { loadTicketChunk, StampMismatchError } from "../data";
import { useFocus, useHashLocation } from "../focus";
import {
  crumbsFor,
  encodePath,
  fmtCount,
  focusedTreeRow,
  keyColumnLabel,
  pctOf,
  type RowFilter,
  rowCounts,
  scopeLine,
  tierRows,
} from "../format";
import { EXCLUDED_TIER_CLASS, EXCLUDED_TIER_TITLE, findNode, fmtPct } from "../stats";
import { scopeTreeToTicket, ticketChunkScope, ticketTreeRow } from "../tickets";
import { tierLabel, tierLabels } from "../tiers";
import type { DirNode, FileNode, IndexPayload, Stats, TicketChunk } from "../types";
import { GuardScreen } from "./GuardScreen";

const NAME_COLUMN: TreeColumn = {
  id: "name",
  label: "Name",
  width: "minmax(210px,1fr)",
  align: "left",
};

// A `Row` wraps a DirNode/FileNode with the path segments accumulated from
// the tree root — DirNode alone carries no path, unlike FileNode (which
// already has a full display-relative `path`), so TreeView's `getRowId`/
// `onNavigate` (called with only the item, no ancestor context) need
// somewhere to read a dir's full path from.
type Row = { kind: "dir"; node: DirNode; path: string } | { kind: "file"; node: FileNode };

function dirRow(node: DirNode, path: string): Row {
  return { kind: "dir", node, path };
}

function fileRow(node: FileNode): Row {
  return { kind: "file", node };
}

function rowId(row: Row): string {
  return row.kind === "dir" ? `dir:${row.path}` : `file:${row.node.path}`;
}

function rowChildren(row: Row): Row[] | null {
  if (row.kind === "file") return null;
  const base = row.path;
  return [
    ...row.node.dirs.map((d) => dirRow(d, base ? `${base}/${d.name}` : d.name)),
    ...row.node.files.map((f) => fileRow(f)),
  ];
}

function rowStats(row: Row): Stats {
  return row.node.stats;
}

function countFiles(node: DirNode): number {
  return node.files.length + node.dirs.reduce((sum, d) => sum + countFiles(d), 0);
}

function buildColumns(index: IndexPayload): TreeColumn[] {
  return [
    NAME_COLUMN,
    { id: "lines", label: "Lines", width: "92px" },
    { id: "line", label: "Line %", width: "74px" },
    { id: "branch", label: "Branch %", width: "74px" },
    ...index.tier_order.map(
      (tier): TreeColumn => ({
        id: `tier:${tier}`,
        label: tierLabel(index, tier),
        width: "64px",
      }),
    ),
    { id: "flags", label: "Flags", width: "200px" },
  ];
}

/** A cell's sort key: a declined cell ("—") sorts below every real number,
 * and "no lines" (`null`) sorts as 0, as before. */
function sortKey(value: number | null | "na"): number {
  return value === "na" ? -1 : (value ?? 0);
}

/** Sorts each column by the same filtered figure the row shows
 * (`rowCounts`); column ids that aren't a fixed name (`"tier:<tier>"`)
 * carry the tier in the id itself. */
function rowSortValueFor(index: IndexPayload, filter: RowFilter) {
  return (row: Row, columnId: string): string | number => {
    const stats = rowStats(row);
    if (columnId === "name") return row.node.name.toLowerCase();
    if (columnId === "flags") return stats.flags.stale + stats.flags.aging + stats.flags.excluded;
    const counts = rowCounts(index, stats, filter);
    switch (columnId) {
      case "lines":
        return counts.line === "na" ? -1 : counts.line[1];
      case "line":
        return sortKey(pctOf(counts.line));
      case "branch":
        return sortKey(pctOf(counts.branch));
      default: {
        const tier = columnId.startsWith("tier:") ? columnId.slice("tier:".length) : null;
        return tier === null ? 0 : sortKey(pctOf(counts.tiers[tier]?.line ?? "na"));
      }
    }
  };
}

function renderName(row: Row): ReactNode {
  const Icon = row.kind === "dir" ? Folder : File02;
  const label = row.kind === "dir" ? `${row.node.name}/` : row.node.name;
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <Icon aria-hidden className="size-4 shrink-0 text-quaternary" />
      <span className="truncate">{label}</span>
    </span>
  );
}

/** A flag pill: its colour comes from `state_colors` (data, never hard-coded)
 * and, like every data colour, only tints and dots (see `TintedPill`). */
function FlagPill({ label, color }: { label: string; color: string }) {
  return <TintedPill testId="flag-pill" size="sm" color={color} label={label} />;
}

function FlagsCell({
  flags,
  stateColors,
}: {
  flags: Stats["flags"];
  stateColors: IndexPayload["state_colors"];
}) {
  if (flags.stale === 0 && flags.aging === 0 && flags.excluded === 0) return null;
  return (
    <div className="flex flex-wrap items-center justify-end gap-1">
      {flags.stale > 0 && <FlagPill label={`${flags.stale} stale`} color={stateColors.stale} />}
      {flags.aging > 0 && <FlagPill label={`${flags.aging} aging`} color={stateColors.aging} />}
      {flags.excluded > 0 && (
        <FlagPill label={`${flags.excluded} excl`} color={stateColors.excluded} />
      )}
    </div>
  );
}

/** Branch %'s under-focus replacement (spec §4): "—", no minibar —
 * v4 doesn't store per-run branch contribution (Global Constraints'
 * documented data limitation), so there's nothing to recompute here. Same
 * "na" text color `PCT_TEXT`/`PctCell` already use for a real no-data
 * percentage, just without the bar underneath. */
function NaCell() {
  return <span className="text-quaternary">—</span>;
}

/** The tree row's cells under `filter`, drawn from `rowCounts` (format.ts;
 * see it for what each filter does to each column). Flags stay node-wide. */
function renderCellsFor(index: IndexPayload, filter: RowFilter) {
  return (row: Row): ReactNode[] => {
    const stats = rowStats(row);
    const counts = rowCounts(index, stats, filter);
    const line = pctOf(counts.line);
    const branch = pctOf(counts.branch);
    const cells: ReactNode[] = [
      counts.line === "na" ? (
        <NaCell key="lines" />
      ) : (
        <span key="lines" className="tabular-nums">
          {counts.line[0]}/{counts.line[1]}
        </span>
      ),
      line === "na" ? (
        <NaCell key="line" />
      ) : (
        <PctCell key="line" p={line} thresholds={index.thresholds} />
      ),
      branch === "na" ? (
        <NaCell key="branch" />
      ) : (
        <PctCell key="branch" p={branch} thresholds={index.thresholds} />
      ),
    ];
    for (const tier of index.tier_order) {
      const figure = counts.tiers[tier];
      const value = pctOf(figure?.line ?? "na");
      // A tier the pin leaves out shows its real value, dimmed; "—" stays
      // "cannot be computed".
      const excluded = figure?.excluded === true;
      cells.push(
        value === "na" ? (
          <NaCell key={`tier:${tier}`} />
        ) : (
          <span
            key={`tier:${tier}`}
            title={excluded ? EXCLUDED_TIER_TITLE : undefined}
            className={cx("tabular-nums", excluded && EXCLUDED_TIER_CLASS)}
          >
            {fmtPct(value)}
          </span>
        ),
      );
    }
    cells.push(<FlagsCell key="flags" flags={stats.flags} stateColors={index.state_colors} />);
    return cells;
  };
}

function RunsDisclosure({ index }: { index: IndexPayload }) {
  return (
    <Disclosure
      title={`Runs & captures (${index.runs.length})`}
      defaultExpanded={false}
      testId="runs-disclosure"
    >
      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr className="text-left text-xs font-medium tracking-wide text-quaternary uppercase">
              <th className="px-3.5 py-2 font-medium">Run</th>
              <th className="px-3.5 py-2 font-medium">Tier</th>
              <th className="px-3.5 py-2 font-medium">Board</th>
              <th className="px-3.5 py-2 font-medium">Labs</th>
              <th className="px-3.5 py-2 font-medium">Date</th>
              <th className="px-3.5 py-2 font-medium">Tester</th>
              <th className="px-3.5 py-2 font-medium">Ticket</th>
              <th className="px-3.5 py-2 font-medium">Remap</th>
            </tr>
          </thead>
          <tbody>
            {index.runs.map((run) => (
              <tr
                key={run.id}
                data-testid={`run-row-${run.id}`}
                className="border-t border-secondary text-tertiary"
              >
                <td className="px-3.5 py-2 font-medium text-primary">{run.label}</td>
                <td className="px-3.5 py-2">
                  <TierChip tier={run.tier} index={index} />
                </td>
                <td className="px-3.5 py-2">{run.board}</td>
                <td className="px-3.5 py-2">{run.labs.length > 0 ? run.labs.join(", ") : "—"}</td>
                <td className="px-3.5 py-2">{run.captured_at_display || "—"}</td>
                <td className="px-3.5 py-2">{run.tester?.name ?? "—"}</td>
                <td className="px-3.5 py-2">{run.ticket ?? "—"}</td>
                <td className="px-3.5 py-2">{run.dirty_remap ? "✎ remapped" : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Disclosure>
  );
}

export interface DirectoryPageProps {
  index: IndexPayload;
  segments: string[];
}

/** All-zero `Stats` for the "ticket touched nothing in this subtree" case
 * (`scopeTreeToTicket` returned `null`) — a real, render-safe `DirNode`
 * stand-in (0 dirs, 0 files) rather than special-casing `null` through every
 * downstream read (`roots`, `countFiles`, the StatsCard row). */
const EMPTY_SCOPE_STATS: Stats = {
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
};

type TicketChunkState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error"; reason: "stamp" | "other" }
  | { status: "ready"; chunk: TicketChunk };

export function DirectoryPage({ index, segments }: DirectoryPageProps) {
  const [, navigate] = useHashLocation();
  const { focus, ticket, hideAsserted, product, selection, tiers, breakdown } = useFocus();

  // Ticket context: resolved/loaded here, unconditionally, BEFORE
  // the `node === null` guard below — same reasoning as `useFocus()` itself
  // (Rules of Hooks: this component's own guard can return early on some
  // renders but not others, so every hook must run regardless of whether
  // `node` resolves this time).
  const ticketSummary = ticket ? index.tickets.find((t) => t.id === ticket) : undefined;
  const [ticketChunkState, setTicketChunkState] = useState<TicketChunkState>({ status: "idle" });

  // Keyed on the CHUNK NAME, not the `ticketSummary` object (a fresh
  // reference every render via `.find`) — re-fetches only when the pinned
  // ticket actually changes, and `loadTicketChunk`'s own cache (data.ts)
  // means re-mounting on a different directory route while the SAME ticket
  // stays pinned costs no extra request either.
  // biome-ignore lint/correctness/useExhaustiveDependencies: intentionally keyed on the chunk name alone (see comment above)
  useEffect(() => {
    if (!ticketSummary) {
      setTicketChunkState({ status: "idle" });
      return;
    }
    let cancelled = false;
    setTicketChunkState({ status: "loading" });
    loadTicketChunk(ticketSummary.chunk)
      .then((chunk) => {
        if (!cancelled) setTicketChunkState({ status: "ready", chunk });
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setTicketChunkState({
            status: "error",
            reason: err instanceof StampMismatchError ? "stamp" : "other",
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [ticketSummary?.chunk]);

  // A stamp mismatch means the report on disk changed since the index
  // loaded (design §5) — the WHOLE report is stale, not just the ticket
  // scope, so this guard-screens the entire page, mirroring FilePage.tsx/
  // TicketsPage.tsx's contract for the identical error.
  if (ticketChunkState.status === "error" && ticketChunkState.reason === "stamp") {
    return <GuardScreen reason="report changed on disk" />;
  }

  const node = findNode(index.tree, segments);
  // App.tsx only mounts DirectoryPage once findNode(...) already resolved a
  // DirNode for these segments — this guard is defensive, not a real route.
  if (node === null || !("dirs" in node)) return null;

  // Independently re-resolved against THIS page's own `index` prop (not
  // trusted blindly off `focus`/`product`, which are only ever strings) —
  // same defensive pattern AppShell.tsx uses, so a pin that doesn't resolve
  // here just renders unscoped instead of crashing.
  const scope = resolveScope(index, focus, product, selection, {
    contextsRecorded: breakdown.contexts,
  });

  const ticketLoading = ticketSummary !== undefined && ticketChunkState.status === "loading";
  const ticketOtherError =
    ticketSummary !== undefined &&
    ticketChunkState.status === "error" &&
    ticketChunkState.reason === "other";
  const ticketReady = ticketSummary !== undefined && ticketChunkState.status === "ready";

  // Denominator scoping (spec §6.3): keeps only the files/dirs the
  // pinned ticket touched, recomputing each one's line total/hit against the
  // ticket's OWN lines — never a passthrough of the whole-project numbers. A
  // `null` scopeTreeToTicket result (the ticket touched nothing in THIS
  // subtree) degrades to the all-zero empty node rather than falling back
  // to the unscoped tree — falling back would silently show "everything",
  // exactly the failure mode a denominator filter must never produce.
  let scopedNode: DirNode | null = null;
  if (ticketReady && ticketChunkState.status === "ready") {
    const { owned, tierSets } = ticketChunkScope(ticketChunkState.chunk);
    scopedNode = scopeTreeToTicket(node, owned, tierSets);
  }
  const effectiveNode: DirNode = ticketReady
    ? (scopedNode ?? { name: node.name, dirs: [], files: [], stats: EMPTY_SCOPE_STATS })
    : node;
  const hiddenCount = ticketReady ? countFiles(node) - countFiles(effectiveNode) : 0;

  const columns = buildColumns(index);
  const rowFilter: RowFilter = { scope, ticketActive: ticketReady, selection };
  const roots: Row[] = [
    ...effectiveNode.dirs.map((d) =>
      dirRow(d, segments.length > 0 ? `${segments.join("/")}/${d.name}` : d.name),
    ),
    ...effectiveNode.files.map((f) => fileRow(f)),
  ];

  function onNavigate(row: Row): void {
    if (row.kind === "dir") navigate(`/coverage/${encodePath(row.path)}`);
    else navigate(`/coverage/${encodePath(row.node.path)}`);
  }

  const isRoot = segments.length === 0;
  const title = isRoot ? index.report_title : `${node.name}/`;
  // The unpinned scope LINE (what the card says it is describing), distinct
  // from `scope` above (the numerator narrowing) — renamed when the latter
  // arrived so the two can't be confused.
  const pathScope = isRoot ? "whole project" : `${segments.join("/")}/`;
  const scopeWithTicket = ticketReady ? `ticket: ${ticketSummary?.id}` : pathScope;

  return (
    <AppShell
      crumbs={crumbsFor(index.report_title, segments)}
      title={title}
      meta={
        <>
          <b>{fmtCount(countFiles(node))}</b> covered files · report generated{" "}
          <b>{index.generated_at}</b> · otto {index.otto_version}
        </>
      }
      stats={{
        scope: scopeLine(
          scope
            ? ticketReady
              ? `focused: ${scope.label} · ticket: ${ticketSummary?.id}`
              : `focused: ${scope.label}`
            : scopeWithTicket,
          { hideAsserted, tierLabels: tierLabels(index, tiers) },
        ),
        title: "Coverage — this node and below",
        // When BOTH a scope and a ticket are active, `ticketTreeRow(...,
        // scope)` (not `focusedTreeRow`) — its `scope` argument
        // makes it decline the Line cell honestly (see its own doc
        // comment) instead of dividing a whole-file scoped numerator by the
        // ticket-scoped denominator.
        rows: scope
          ? ticketReady
            ? ticketTreeRow(index, effectiveNode, ticketSummary?.id ?? "", selection, scope)
            : focusedTreeRow(index, effectiveNode.stats, scope, selection)
          : ticketReady
            ? ticketTreeRow(index, effectiveNode, ticketSummary?.id ?? "", selection)
            : tierRows(index, node.stats, selection),
        thresholds: index.thresholds,
        // Read off the RESOLVED scope, never the raw pins — a pin that
        // resolves to nothing here leaves the unscoped rows on screen, and
        // the header must describe the rows actually rendered.
        keyColumnLabel: keyColumnLabel({
          ticket: ticketReady,
          context: scope?.ctxLabel != null,
          product: scope?.product != null,
        }),
      }}
    >
      <div
        data-testid="directory-tree"
        className="overflow-hidden rounded-xl border border-secondary shadow-xs"
      >
        {ticketLoading ? (
          <div data-testid="ticket-scope-loading" className="p-8 text-center text-sm text-tertiary">
            Loading ticket scope…
          </div>
        ) : ticketOtherError ? (
          <div
            data-testid="ticket-scope-error"
            className="p-8 text-center text-sm text-error-primary"
          >
            Failed to load this ticket's scope.
          </div>
        ) : (
          <TreeView
            roots={roots}
            getChildren={rowChildren}
            getRowId={rowId}
            columns={columns}
            renderName={renderName}
            renderCells={renderCellsFor(index, rowFilter)}
            sortValue={rowSortValueFor(index, rowFilter)}
            onNavigate={onNavigate}
            defaultExpanded
          />
        )}
      </div>
      {ticketReady && (
        // Never silent (spec's standing requirement): a denominator filter
        // that quietly removes files must always say so, in one plain row —
        // shown even when `hiddenCount` is 0, so "a ticket is pinned but
        // hid nothing here" is just as visible as "it hid 142 files".
        // Singular/plural "file"/"files": "1 files hidden" has no singular
        // form. "1 ticket pinned" needs no such handling — exactly one
        // ticket can ever be pinned at a time.
        <p data-testid="ticket-scope-banner" className="mt-2 text-xs text-quaternary">
          {fmtCount(hiddenCount)} file{hiddenCount === 1 ? "" : "s"} hidden · 1 ticket pinned
        </p>
      )}
      {isRoot && <RunsDisclosure index={index} />}
    </AppShell>
  );
}
