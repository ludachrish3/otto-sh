// The covapp runs & contexts page. DOM/anatomy reference:
// docs/superpowers/specs/assets/2026-07-24-coverage-ui/contexts-page.html —
// recreated with React + Tailwind semantic tokens, not the mockup's literal
// CSS. Groups `payload.runs` into `Context`s (contexts.ts) — the common case
// is a multi-host run (one label, several hosts) sharing one row.
//
// "Focus this context" (per-context detail) dispatches the real
// `setFocus(label)` from `focus.ts` — pins the app-bar chip
// (AppShell.tsx), fires a toast, and re-scopes every page's stats card,
// including this one's (below): focused, it shows the same single Context
// row DirectoryPage.tsx/FilePage.tsx do instead of the per-tier matrix.
// Rows themselves (the context list) are unaffected by focus — only the
// stats card up top rescopes, matching `contexts-page.html`'s own
// `renderStats()`/`setFocus()`.
//
// A context is one `<host>/<product>` label, which may hold captures from
// several tiers (contexts.ts): the row shows a chip per tier, a tier filter
// keeps any context with a capture in that tier, and the expanded detail
// lists every capture's own metadata (board/labs/captured/tester/ticket/
// note/base commit). The row's board/labs/date columns summarize from the
// first capture; the detail is where each capture is told apart.
import { ChevronRight, Target02 } from "@untitledui/icons";
import type { ReactNode } from "react";
import { useState } from "react";

import { Badge } from "@/components/base/badges/badges";
import { Input } from "@/components/base/input/input";
import { SearchIcon } from "@/ui/icons";
import { cx } from "@/utils/cx";

import { AppShell } from "../chrome/AppShell";
import { TierChip } from "../chrome/TierChip";
import { TintDot } from "../chrome/TintedPill";
import {
  type Context,
  groupContexts,
  NO_SELECTED_TIER_HIT_CONTEXT,
  NO_SELECTED_TIER_HIT_PRODUCT,
  productEmptiedBySelection,
  resolveScope,
  searchHaystack,
} from "../contexts";
import { useFocus } from "../focus";
import {
  encodePath,
  fmtCount,
  focusedTreeRow,
  keyColumnLabel,
  scopeLine,
  tierRows,
} from "../format";
import {
  EXCLUDED_TIER_CLASS,
  EXCLUDED_TIER_TITLE,
  fmtPct,
  PCT_TEXT,
  pct,
  pctClass,
} from "../stats";
import { tierLabel, tierLabels } from "../tiers";
import type { IndexPayload, RunJson } from "../types";

// Pinned column widths (contexts-page.html's `.rhead`/`.rrow` grid). The
// grid string, the table's minimum width and the row spacing all derive from
// this one list, so a column added or resized here can never leave the
// scrollable inner width (RUNS_MIN_WIDTH_PX) disagreeing with the grid.
// `fr` makes a column flexible (`minmax(<minPx>px, <fr>fr)`); without it the
// column is pinned at `minPx`. Applied as inline styles, not Tailwind
// arbitrary classes — same technique ui/TreeView.tsx and ui/CodeView.tsx
// already use for their own pinned-width grids.
const RUN_COLUMNS: { key: string; minPx: number; fr?: number }[] = [
  { key: "run", minPx: 190, fr: 1.2 },
  { key: "tier", minPx: 92 },
  { key: "host", minPx: 144, fr: 1 },
  { key: "board", minPx: 96 },
  { key: "labs", minPx: 82 },
  { key: "date", minPx: 110 },
  { key: "lines", minPx: 150 },
  { key: "status", minPx: 90 },
];
const GAP_PX = 10;
const PAD_PX = 16;
const ROW_GRID = RUN_COLUMNS.map((c) =>
  c.fr === undefined ? `${c.minPx}px` : `minmax(${c.minPx}px,${c.fr}fr)`,
).join(" ");
const RUNS_MIN_WIDTH_PX =
  RUN_COLUMNS.reduce((sum, c) => sum + c.minPx, 0) + GAP_PX * (RUN_COLUMNS.length - 1) + 2 * PAD_PX;
// Header row and run rows share one grid AND one spacing: both come through
// this style, so the columns line up and the min-width above stays true.
const ROW_STYLE = {
  gridTemplateColumns: ROW_GRID,
  columnGap: GAP_PX,
  paddingLeft: PAD_PX,
  paddingRight: PAD_PX,
};
const DETAIL_GRID = "250px 215px 230px 1fr";

const STATUS_BADGE: Record<
  Context["status"],
  { label: string; color: "success" | "warning" | "error" }
> = {
  ok: { label: "OK", color: "success" },
  aging: { label: "aging", color: "warning" },
  stale: { label: "stale", color: "error" },
};

/** Why a per-run figure reads "not recorded": the report was built with run
 * contexts off, so it carries no per-run contributions to show. */
const CONTEXTS_OFF_TITLE =
  "Run contexts were turned off for this report ([coverage.report] contexts, or --no-contexts).";

/** Stands in for a per-run figure the report did not record — never a zero,
 * which would claim the run contributed nothing. */
function NotRecorded({ testId }: { testId?: string }) {
  return (
    <span data-testid={testId} title={CONTEXTS_OFF_TITLE} className="text-xs text-quaternary">
      not recorded
    </span>
  );
}

function FilterChip({
  active,
  onClick,
  testId,
  dotColor,
  disabled = false,
  reason,
  children,
}: {
  active: boolean;
  onClick: () => void;
  testId: string;
  /** `| undefined` explicitly — see TierStatRow.dotColor. */
  dotColor?: string | undefined;
  /** The chip cannot be chosen (a product the tier selection empties). */
  disabled?: boolean;
  /** Why the chip is disabled; its title and description only while it is. */
  reason?: string | undefined;
  children: ReactNode;
}) {
  // No vendored pill-toggle fits this shape (a single-select chip row) — a
  // hand-rolled button on tokens, matching contexts-page.html's `.chipbtn`
  // anatomy.
  return (
    <button
      type="button"
      data-testid={testId}
      onClick={onClick}
      disabled={disabled}
      title={disabled ? reason : undefined}
      aria-description={disabled ? reason : undefined}
      className={cx(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-3.5 py-1 text-xs font-medium",
        active
          ? "border-fg-brand-primary_alt bg-brand-primary_alt text-brand-secondary"
          : "border-secondary text-tertiary hover:bg-secondary hover:text-primary",
        "disabled:cursor-not-allowed disabled:opacity-50",
      )}
    >
      {dotColor && (
        <span
          aria-hidden
          className="size-2 shrink-0 rounded-sm"
          style={{ backgroundColor: dotColor }}
        />
      )}
      {children}
    </button>
  );
}

function HostPills({ hosts }: { hosts: [string, number, boolean][] }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-1">
      {hosts.map(([host], i) => (
        <span
          // `hosts` is a fixed, order-stable per-run array that may legally
          // repeat the same host display twice (two runs on one physical
          // host) — index IS this pill's identity, same rationale
          // FilePage.tsx uses for its branch-pill list.
          // biome-ignore lint/suspicious/noArrayIndexKey: see above
          key={i}
          className="max-w-full break-words rounded border border-secondary bg-tertiary px-1.5 font-mono text-[10.5px] text-tertiary"
        >
          {host}
        </span>
      ))}
    </div>
  );
}

function ContribCell({
  ctx,
  totalLines,
  tierColor,
  recorded,
}: {
  ctx: Context;
  totalLines: number;
  tierColor: string;
  /** The report recorded run contexts (`useFocus().breakdown.contexts`). */
  recorded: boolean;
}) {
  if (!recorded) return <NotRecorded testId="lines-not-recorded" />;
  const isStale = ctx.status === "stale";
  const width = isStale ? 0 : (pct(ctx.lines, totalLines) ?? 0);
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[11.5px] tabular-nums text-tertiary">
        {isStale ? `${ctx.revoked} revoked` : `${ctx.lines} / ${totalLines}`}
      </span>
      <div className="h-1 overflow-hidden rounded-full bg-tertiary">
        <div
          className="h-full rounded-full"
          style={{ width: `${width}%`, backgroundColor: tierColor }}
        />
      </div>
    </div>
  );
}

/** A context's validity badge. With run contexts off (`recorded` false) the
 * rollup it is read from was not recorded, so the badge reads "not recorded"
 * rather than an ok (or a stale) nothing backs; a member run's own `aging`
 * flag is the runs table's, recorded per run, so it still shows. */
function StatusCell({ ctx, recorded }: { ctx: Context; recorded: boolean }) {
  const remapped = ctx.remapped && (
    <div className="mt-1 text-[10.5px] text-quaternary">✎ remapped</div>
  );
  if (!recorded) {
    const { label, color } = STATUS_BADGE.aging;
    return (
      <div className="flex flex-col items-start gap-1">
        <NotRecorded testId="status-not-recorded" />
        {ctx.aging && (
          <Badge size="sm" color={color}>
            {label}
          </Badge>
        )}
        {remapped}
      </div>
    );
  }
  const { label, color } = STATUS_BADGE[ctx.status];
  return (
    <div>
      <Badge size="sm" color={color}>
        {label}
      </Badge>
      {remapped}
    </div>
  );
}

/** One capture's own metadata. A context lists one of these per member run:
 * captures of one label can come from different tiers, boards, testers and
 * commits, so no single run speaks for the context. */
function CaptureMeta({ run, index }: { run: RunJson; index: IndexPayload }) {
  return (
    <div
      data-testid={`capture-meta-${run.id}`}
      className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 border-t border-secondary pt-2 text-xs"
    >
      <span className="text-quaternary">Tier</span>
      <TierChip tier={run.tier} index={index} />
      <span className="text-quaternary">Board</span>
      <span className="break-words font-mono font-normal text-secondary">{run.board || "—"}</span>
      <span className="text-quaternary">Labs</span>
      <span className="break-words font-medium text-secondary">
        {run.labs.length > 0 ? run.labs.join(", ") : "—"}
      </span>
      <span className="text-quaternary">Captured</span>
      <span className="break-words font-medium text-secondary">
        {run.captured_at_display || "—"}
      </span>
      <span className="text-quaternary">Tester</span>
      <span className="break-words font-medium text-secondary">{run.tester?.name ?? "—"}</span>
      <span className="text-quaternary">Ticket</span>
      <span className="break-words font-medium text-secondary">{run.ticket ?? "—"}</span>
      <span className="text-quaternary">Base commit</span>
      <span className="break-words font-mono font-normal text-secondary">
        {run.base_commit.slice(0, 12)}
        {run.dirty_remap ? " → HEAD (remapped)" : ""}
      </span>
      <span className="text-quaternary">Note</span>
      <span className="break-words font-medium text-secondary">{run.note ?? "—"}</span>
    </div>
  );
}

/** One row of a context's contribution table: hit over total, then the percentage
 * coloured by its own value. */
function ContribRow({
  type,
  hit,
  total,
  figure,
  thresholds,
  testId,
}: {
  type: string;
  hit: number;
  total: number;
  figure: number | null;
  thresholds: IndexPayload["thresholds"];
  testId?: string;
}) {
  return (
    <tr data-testid={testId}>
      <td className="px-3 py-1.5 text-left font-medium text-secondary">{type}</td>
      <td className="px-3 py-1.5 text-right tabular-nums text-tertiary">
        {hit}/{total}
      </td>
      <td
        className={cx(
          "px-3 py-1.5 text-right font-semibold tabular-nums",
          PCT_TEXT[pctClass(figure, thresholds)],
        )}
      >
        {fmtPct(figure)}
      </td>
    </tr>
  );
}

/** One context's expanded detail. With run contexts off (`recorded`
 * false) the per-run figures (per-host lines, the line contribution, top
 * files) read "not recorded" and no focus button is offered: the report can
 * resolve no context pin. The capture metadata is the runs table, which
 * every report keeps. */
function ContextDetail({
  ctx,
  index,
  onFocus,
  recorded,
}: {
  ctx: Context;
  index: IndexPayload;
  onFocus: (label: string) => void;
  recorded: boolean;
}) {
  const tierColor = index.tier_colors[ctx.tier] ?? "currentColor";
  const maxHost = Math.max(1, ...ctx.hosts.map(([, n]) => n));
  const topFiles = ctx.files.slice(0, 5);
  const maxFile = Math.max(1, ...topFiles.map(([, n]) => n));
  const linePct = pct(ctx.lines, index.total_lines);
  const totalBranches = index.tree.stats.branches.total;
  const branchPct = pct(ctx.branches, totalBranches);

  return (
    <div
      data-testid={`run-detail-${ctx.label}`}
      className="grid gap-4.5 border-t border-dashed border-secondary bg-secondary px-4 py-3.5"
      style={{ gridTemplateColumns: DETAIL_GRID }}
    >
      <div className="min-w-0">
        <h5 className="mb-1.5 text-[10.5px] font-semibold tracking-wide text-quaternary uppercase">
          Capture metadata
        </h5>
        <div className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-xs">
          <span className="text-quaternary">Run label</span>
          <span className="break-words font-medium text-secondary">{ctx.label}</span>
          <span className="text-quaternary">Hosts</span>
          <HostPills hosts={ctx.hosts} />
        </div>
        {ctx.runs.map((run) => (
          <CaptureMeta key={run.id} run={run} index={index} />
        ))}
      </div>

      <div className="min-w-0">
        <h5 className="mb-1.5 text-[10.5px] font-semibold tracking-wide text-quaternary uppercase">
          Per-host lines
        </h5>
        {!recorded ? (
          <NotRecorded />
        ) : (
          <div className="flex flex-col gap-1">
            {ctx.hosts.map(([host, lines, excluded], i) => (
              // A run in a tier the pin leaves out keeps its value, dimmed
              // (`groupContexts` decides which).
              <div
                // biome-ignore lint/suspicious/noArrayIndexKey: see HostPills
                key={i}
                data-testid={`host-lines-${i}`}
                title={excluded ? EXCLUDED_TIER_TITLE : undefined}
                className={cx(
                  "grid grid-cols-[minmax(0,auto)_44px_1fr] items-center gap-2 text-xs",
                  excluded && EXCLUDED_TIER_CLASS,
                )}
              >
                <span className="break-words rounded border border-secondary bg-tertiary px-1.5 font-mono text-[10.5px] text-tertiary">
                  {host}
                </span>
                <span className="text-right tabular-nums text-quaternary">{lines}</span>
                <span className="h-1 overflow-hidden rounded-full bg-tertiary">
                  <span
                    className="block h-full rounded-full"
                    style={{
                      width: `${(100 * lines) / maxHost}%`,
                      backgroundColor: tierColor,
                    }}
                  />
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="min-w-0">
        <h5 className="mb-1.5 text-[10.5px] font-semibold tracking-wide text-quaternary uppercase">
          Contribution by type
        </h5>
        <table className="w-full border-collapse overflow-hidden rounded-lg border border-secondary bg-primary text-xs">
          <thead>
            <tr className="bg-secondary text-[10.5px] font-medium tracking-wide text-quaternary uppercase">
              <th className="px-3 py-1.5 text-left font-medium">Type</th>
              <th className="px-3 py-1.5 text-right font-medium">Hits</th>
              <th className="px-3 py-1.5 text-right font-medium">%</th>
            </tr>
          </thead>
          <tbody>
            {!recorded ? (
              ["Line", "Branch"].map((type) => (
                <tr key={type}>
                  <td className="px-3 py-1.5 text-left font-medium text-secondary">{type}</td>
                  <td colSpan={2} className="px-3 py-1.5 text-right">
                    <NotRecorded />
                  </td>
                </tr>
              ))
            ) : ctx.status === "stale" ? (
              <tr>
                <td className="px-3 py-1.5 text-left font-medium text-secondary">Line</td>
                <td colSpan={2} className="px-3 py-1.5 text-right font-medium text-secondary">
                  <span className="inline-flex items-center gap-1.5">
                    <TintDot color={index.state_colors.stale} />
                    {ctx.revoked} credits revoked — anchor unverifiable
                  </span>
                </td>
              </tr>
            ) : (
              <>
                <ContribRow
                  type="Line"
                  hit={ctx.lines}
                  total={index.total_lines}
                  figure={linePct}
                  thresholds={index.thresholds}
                />
                <ContribRow
                  type="Branch"
                  hit={ctx.branches}
                  total={totalBranches}
                  figure={branchPct}
                  thresholds={index.thresholds}
                  testId="contrib-branch"
                />
                <tr>
                  <td className="px-3 py-1.5 text-left font-medium text-secondary">Decision</td>
                  <td colSpan={2} className="px-3 py-1.5 text-right text-quaternary">
                    not tracked per-run
                  </td>
                </tr>
              </>
            )}
          </tbody>
        </table>
      </div>

      <div className="flex min-w-0 flex-col">
        <h5 className="mb-1.5 text-[10.5px] font-semibold tracking-wide text-quaternary uppercase">
          Top files
        </h5>
        {!recorded ? (
          <NotRecorded />
        ) : topFiles.length === 0 ? (
          <p className="text-xs text-quaternary">
            no live credits — every line this capture touched has changed
          </p>
        ) : (
          <div className="flex flex-col gap-1">
            {topFiles.map(([path, count]) => (
              <div
                key={path}
                className="grid grid-cols-[minmax(0,1fr)_46px_90px] items-center gap-2.5 text-xs"
              >
                <a
                  href={`#/coverage/${encodePath(path)}`}
                  data-testid={`file-link-${path}`}
                  className="break-all font-mono text-secondary hover:text-brand-secondary hover:underline"
                >
                  {path}
                </a>
                <span className="text-right tabular-nums text-quaternary">{count}</span>
                <span className="h-1 overflow-hidden rounded-full bg-tertiary">
                  <span
                    className="block h-full rounded-full"
                    style={{
                      width: `${(100 * count) / maxFile}%`,
                      backgroundColor: tierColor,
                    }}
                  />
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Its own grid row, spanning all 4 columns (`contexts-page.html`'s
          `.focusbtn { grid-column:1/-1 }`) — a sibling of the 4 column
          `<div>`s above, not nested inside the last one, so it visually
          spans the FULL detail width rather than just the Top-files
          column. */}
      {recorded && (
        <button
          type="button"
          data-testid="focus-context-btn"
          disabled={ctx.emptiedBySelection}
          title={ctx.emptiedBySelection ? NO_SELECTED_TIER_HIT_CONTEXT : undefined}
          aria-description={ctx.emptiedBySelection ? NO_SELECTED_TIER_HIT_CONTEXT : undefined}
          onClick={() => onFocus(ctx.label)}
          className="col-span-full inline-flex w-fit items-center gap-1.5 rounded-lg border
          border-fg-brand-primary_alt bg-brand-primary_alt px-3.5 py-1.5 text-xs font-medium
          text-brand-secondary hover:brightness-105 disabled:cursor-not-allowed disabled:opacity-50
          disabled:hover:brightness-100"
        >
          <Target02 aria-hidden className="size-3.5" />
          Focus this context
        </button>
      )}
    </div>
  );
}

function ContextRow({
  ctx,
  index,
  expanded,
  onToggle,
  onFocus,
  recorded,
}: {
  ctx: Context;
  index: IndexPayload;
  expanded: boolean;
  onToggle: () => void;
  onFocus: (label: string) => void;
  /** The report recorded run contexts (`useFocus().breakdown.contexts`). */
  recorded: boolean;
}) {
  const tierColor = index.tier_colors[ctx.tier] ?? "currentColor";
  const first = ctx.runs[0];
  return (
    <div>
      {/* A real <button>, not a clickable <div> — gets keyboard activation
          (Enter/Space) and the right a11y semantics for free, same
          established pattern as ui/Disclosure.tsx's trigger. `grid` display
          on a button works fine and keeps the pinned column layout. */}
      <button
        type="button"
        data-testid={`run-row-${ctx.label}`}
        onClick={onToggle}
        aria-expanded={expanded}
        className={cx(
          "grid w-full cursor-pointer items-center border-t border-secondary py-2.5 text-left",
          "text-[12.5px] first:border-t-0 hover:bg-secondary",
          expanded && "bg-secondary",
        )}
        style={ROW_STYLE}
      >
        <div className="flex min-w-0 items-center gap-2 font-medium text-primary">
          <ChevronRight
            aria-hidden
            className={cx(
              "size-3.5 shrink-0 text-quaternary transition-transform",
              expanded && "rotate-90",
            )}
          />
          <span title={ctx.label} className="truncate">
            {ctx.label}
          </span>
        </div>
        <div data-testid="run-tiers" className="flex min-w-0 flex-wrap items-center gap-1">
          {ctx.tiers.map((t) => (
            <TierChip key={t} tier={t} index={index} />
          ))}
        </div>
        <HostPills hosts={ctx.hosts} />
        <span className="max-w-full break-words text-tertiary">{first?.board || "—"}</span>
        <span className="max-w-full break-words text-tertiary">
          {first && first.labs.length > 0 ? first.labs.join(", ") : "—"}
        </span>
        <span className="text-tertiary tabular-nums">{first?.captured_at_display || "—"}</span>
        <ContribCell
          ctx={ctx}
          totalLines={index.total_lines}
          tierColor={tierColor}
          recorded={recorded}
        />
        <StatusCell ctx={ctx} recorded={recorded} />
      </button>
      {expanded && <ContextDetail ctx={ctx} index={index} onFocus={onFocus} recorded={recorded} />}
    </div>
  );
}

export interface RunsPageProps {
  index: IndexPayload;
}

export function RunsPage({ index }: RunsPageProps) {
  const [tier, setTier] = useState<string>("all");
  const [query, setQuery] = useState("");
  const [expandedLabel, setExpandedLabel] = useState<string | null>(null);
  const {
    focus,
    setFocus,
    hideAsserted,
    product,
    setProduct,
    selection,
    tiers,
    breakdown,
    pinnableProducts,
  } = useFocus();

  const contexts = groupContexts(index, selection);
  // Counted off the RUN records, not off `ctx.hosts`: those carry the pill
  // text, which names the product too ("h1 · app"), so one host with two
  // products read as two hosts in this header.
  const distinctHosts = new Set(
    contexts.flatMap((ctx) => ctx.runs.map((run) => run.host || run.board || "—")),
  ).size;
  // Independently re-resolved against THIS page's own `index` prop, same
  // defensive pattern every other focus-aware page uses — reusing the
  // `contexts` grouping above rather than making `resolveScope` compute a
  // second one per render.
  const scope = resolveScope(index, focus, product, selection, {
    contextsRecorded: breakdown.contexts,
    contexts,
  });

  const q = query.trim().toLowerCase();
  const visible = contexts.filter((ctx) => {
    if (tier !== "all" && !ctx.tiers.includes(tier)) return false;
    if (q !== "" && !searchHaystack(ctx).includes(q)) return false;
    // A pinned product HIDES contexts it isn't in — this page lists run
    // provenance, and a context with no run of that product contributes
    // nothing to any number on screen. (Run focus deliberately leaves every
    // row visible instead: it pins one of these rows, it doesn't filter
    // them.) Keyed off the RESOLVED scope, never the raw pin: a pin this
    // report can't honour (a hand-typed `?product=ghost`) leaves the card
    // reading "all contexts", and it must leave the rows alone too rather
    // than emptying the list under an unscoped card.
    if (scope?.product != null && !ctx.runs.some((run) => run.product === scope.product)) {
      return false;
    }
    return true;
  });

  return (
    <AppShell
      crumbs={[{ label: index.report_title, href: "#/coverage" }, { label: "runs" }]}
      title="Runs & contexts"
      meta={
        <>
          <b>{fmtCount(contexts.length)}</b> contexts · <b>{fmtCount(distinctHosts)}</b> hosts ·
          report generated <b>{index.generated_at}</b>
        </>
      }
      stats={{
        // This card is the project-wide root rollup, same as DirectoryPage's
        // root — it must narrow/suffix under `hideAsserted` exactly like
        // that page does, or the two silently disagree about "whole project"
        // coverage while the toggle is on.
        scope: scopeLine(scope ? `focused: ${scope.label}` : "all contexts", {
          hideAsserted,
          tierLabels: tierLabels(index, tiers),
        }),
        title: "Coverage — whole project",
        rows: scope
          ? focusedTreeRow(index, index.tree.stats, scope, selection)
          : tierRows(index, index.tree.stats, selection),
        thresholds: index.thresholds,
        // Read off the RESOLVED scope, never the raw pins: a pin that
        // resolves to nothing here (an unknown label, an empty ctx ∧
        // product intersection) leaves the per-tier matrix on screen, and
        // the header must describe the rows actually rendered.
        keyColumnLabel: keyColumnLabel({
          ticket: false,
          context: scope?.ctxLabel != null,
          product: scope?.product != null,
        }),
      }}
    >
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {/* Page-local and single-select, independent of the tier pin: both
            apply. The pin itself is set from the app bar only. */}
        <span className="text-xs font-medium text-quaternary">Captured in:</span>
        <FilterChip active={tier === "all"} onClick={() => setTier("all")} testId="tier-chip-all">
          Any tier
        </FilterChip>
        {index.tier_order.map((t) => (
          <FilterChip
            key={t}
            active={tier === t}
            onClick={() => setTier(t)}
            testId={`tier-chip-${t}`}
            dotColor={index.tier_colors[t]}
          >
            {tierLabel(index, t)}
          </FilterChip>
        ))}
        {/* Per-product spec §10. Gated the same "no data, no control" way
            the ⋮ menu's product section is (AppShell.tsx): a report whose
            runs carry no product emits `products: []`, and then this row —
            separator included — is absent rather than offering a lone "All
            products". Unlike the tier chips (local `useState`), these drive
            the REPORT-WIDE pin, so the app-bar chip and every other page
            follow along. A report that did not record the product breakdown
            has no product pin: `pinnableProducts`, the list `PRODUCT_PIN`
            resolves against, is empty then too. */}
        {pinnableProducts.length > 0 && (
          <>
            <span className="mx-1 h-4 w-px bg-border-secondary" aria-hidden />
            <FilterChip
              active={product === null}
              onClick={() => setProduct(null)}
              testId="product-chip-all"
            >
              All products
            </FilterChip>
            {pinnableProducts.map((name) => (
              <FilterChip
                key={name}
                active={product === name}
                onClick={() => setProduct(name)}
                testId={`product-chip-${name}`}
                // The ⋮ menu's product rows disable the same way, from the same decision.
                disabled={productEmptiedBySelection(index, name, selection)}
                reason={NO_SELECTED_TIER_HIT_PRODUCT}
              >
                {name}
              </FilterChip>
            ))}
          </>
        )}
        {/* Untitled UI's `Input` doesn't forward a `data-testid` it's given
            onto the `<input>` it renders internally (see
            src/pages/SubjectPage.tsx's `log-filter-*` for the same gap) —
            this control's testid contract is on the WRAPPING element
            instead. */}
        <span data-testid="runs-search" className="ml-auto">
          <Input
            aria-label="Filter by run, host, ticket"
            size="sm"
            icon={SearchIcon}
            placeholder="Filter by run, host, ticket…"
            value={query}
            onChange={setQuery}
          />
        </span>
      </div>

      <div
        data-testid="runs-card"
        className="overflow-hidden rounded-xl border border-secondary shadow-xs"
      >
        {/* Keyboard-reachable: a scroll container with no focusable child
            would otherwise leave the right-hand columns unreachable. The
            scrollport is held to the card's width; the table inside keeps
            its full minimum width, so on a narrow page the header row, the
            rows and any expanded detail scroll together and stay aligned. */}
        {/* biome-ignore lint/a11y/useSemanticElements: section would trip noNoninteractiveTabindex, and a scroll region must be focusable */}
        <div
          role="region"
          aria-label="Runs table"
          // biome-ignore lint/a11y/noNoninteractiveTabindex: a scroll container must be focusable for keyboard scrolling
          tabIndex={0}
          className="w-full overflow-x-auto outline-focus-ring focus-visible:outline-2 focus-visible:-outline-offset-2"
        >
          <div style={{ minWidth: RUNS_MIN_WIDTH_PX }}>
            <div
              className="grid border-b border-secondary bg-secondary py-2.5 text-[11px] font-medium
              tracking-wide text-quaternary uppercase"
              style={ROW_STYLE}
            >
              <div>Run</div>
              <div>Tier</div>
              <div>Host</div>
              <div>Board</div>
              <div>Labs</div>
              <div>Date</div>
              <div>Lines contributed</div>
              <div>Status</div>
            </div>
            {visible.map((ctx) => (
              <ContextRow
                key={ctx.label}
                ctx={ctx}
                index={index}
                expanded={expandedLabel === ctx.label}
                onToggle={() => setExpandedLabel((prev) => (prev === ctx.label ? null : ctx.label))}
                onFocus={setFocus}
                recorded={breakdown.contexts}
              />
            ))}
          </div>
        </div>
      </div>
    </AppShell>
  );
}
