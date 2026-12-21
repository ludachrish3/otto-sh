// The covapp tickets page. Lists per-ticket coverage rollups
// (`IndexPayload.tickets`, built from commit-message attribution),
// sorted worst-covered-first by default so the least-tested owned work
// floats to the top regardless of ticket age. `#/tickets` sits outside the
// `#/coverage/...` namespace deliberately (App.tsx) so it can never collide
// with a real directory path.
//
// Rows carry no missing-line detail of their own — that's deferred to each
// ticket's own chunk (`cov_data/tickets/<chunk>.js`), loaded lazily on
// expand via `loadTicketChunk` (data.ts), the exact classic-script
// injection + `window.__OTTO_COV_TICKET__` callback mechanism
// `loadFileChunk` already uses for per-file chunks — required because this
// SPA must run from `file://`, where neither ES module imports nor `fetch`
// work.
//
// A ticket's line-ownership set is NOT a partition of the project: one commit
// can name several tickets, so two tickets can both own the same line
// (design §2 — the normal case, not an edge case). The StatsCard above
// reads `index.tickets_totals` (spa_data.py's `_build_ticket_summaries`,
// fix round 1) — a DEDUPED project-truth total computed server-side, where a
// shared line counts once — never a sum of the per-ticket rows below,
// which deliberately DO attribute a shared line to every ticket that names
// it. That's exactly why the rows can overlap and not sum to the card: the
// caption under the table says so explicitly rather than leaving it
// implied.
import { Bookmark, ChevronRight } from "@untitledui/icons";
import { useEffect, useMemo, useState } from "react";

import { Input } from "@/components/base/input/input";
import { SearchIcon } from "@/ui/icons";
import { cx } from "@/utils/cx";

import { AppShell } from "../chrome/AppShell";
import { HitCell } from "../chrome/HitCell";
import { PctCell } from "../chrome/PctCell";
import type { TierStatRow } from "../chrome/StatsCard";
import { loadTicketChunk, StampMismatchError } from "../data";
import { useFocus } from "../focus";
import {
  cardCount,
  encodePath,
  fmtCount,
  pctOf,
  scopeLine,
  summaryRowLabel,
  tierFigureRows,
} from "../format";
import { type TicketFigures, ticketFigures, ticketMissingRanges } from "../tickets";
import { type TierSelection, tierLabel, tierLabels } from "../tiers";
import type { IndexPayload, TicketChunk, TicketSummary } from "../types";
import { GuardScreen } from "./GuardScreen";

type SortKey = "id" | "owned" | "covered" | "uncovered" | "line" | `tier:${string}`;

// Pinned widths for the fixed columns (toggle, id, owned, covered,
// uncovered, line %) — one more `72px` is appended per tier (buildRowGrid,
// below), same literal-`gridTemplateColumns`-string technique RunsPage.tsx's
// ROW_GRID uses.
const FIXED_COLUMNS = "28px minmax(160px,1.2fr) 84px 84px 96px 84px";
const PIN_COLUMN = "32px";

function buildRowGrid(tierOrder: string[]): string {
  return [FIXED_COLUMNS, ...tierOrder.map(() => "72px"), PIN_COLUMN].join(" ");
}

/** Aggregate StatsCard rows scoped to "all attributed lines" (design
 * §6.1): the DEDUPED `index.tickets_totals` read through `ticketFigures`
 * under the tier selection, so the card shows the same figures a ticket row
 * does — one denominator (`tickets_totals.owned`) across every tier row, the
 * summary row the exact union of the selected tiers (hide-asserted
 * included: `tier_sets` carries the starred signatures, so nothing
 * declines). An unselected tier keeps its real count, dimmed. Branch and
 * decision are always "no data": tickets carry line counts only. */
function ticketStatsRows(index: IndexPayload, selection: TierSelection): TierStatRow[] {
  const figures = ticketFigures(index.tickets_totals, index, selection);
  const rows = tierFigureRows(index, { line: figures.line, branch: "na", tiers: figures.tiers });
  rows.push({
    key: "all",
    summary: true,
    label: summaryRowLabel(selection),
    line: cardCount(figures.line),
    branch: null,
    decision: null,
  });
  return rows;
}

/** The ticket's Line %: `pctOf`, with a declined or zero-denominator figure as
 * `null` (the cell's "no data", sorting as 0). A ticket's own line count is never
 * declined; the fold only narrows the type. */
function linePct(figures: TicketFigures): number | null {
  const p = pctOf(figures.line);
  return p === "na" ? null : p;
}

/** Every column's sort value, including the per-tier ones (`tier:<tier>`,
 * spec §6.1: "All columns sortable") — read off the ticket's `ticketFigures`,
 * the same ones its cells show (a tier the pin leaves out sorts by its real
 * count). Unlike `tickets_totals`, a ticket's own counts are intentionally NOT
 * deduped; sorting by a tier column ranks tickets by their OWN hit count. */
function sortValue(ticket: TicketSummary, figures: TicketFigures, key: SortKey): number | string {
  if (key === "id") return ticket.id;
  if (key === "owned" || key === "covered" || key === "uncovered") return figures[key];
  // A ratio, not a count: a ticket owning 10 lines with 9 covered outranks
  // one owning 100 with 20, which no count column orders the same way.
  if (key === "line") return linePct(figures) ?? 0;
  const count = figures.tiers[key.slice("tier:".length)]?.line ?? "na";
  return count === "na" ? 0 : count[0];
}

function sortTickets(
  tickets: TicketSummary[],
  figuresOf: (ticket: TicketSummary) => TicketFigures,
  key: SortKey,
  dir: "asc" | "desc",
): TicketSummary[] {
  return [...tickets].sort((a, b) => {
    const va = sortValue(a, figuresOf(a), key);
    const vb = sortValue(b, figuresOf(b), key);
    const cmp = typeof va === "string" ? va.localeCompare(vb as string) : va - (vb as number);
    return dir === "asc" ? cmp : -cmp;
  });
}

/** "12" for a single line, "12-15" for an inclusive range — exported for
 * direct unit testing, same pattern FilePage.tsx's `rowClassFor` uses. */
export function fmtLineRange([start, end]: [number, number]): string {
  return start === end ? String(start) : `${start}-${end}`;
}

/** The two synthetic ticket ids the Python side mints (`NO_TICKET` and
 * `UNCOMMITTED_TICKET` in `coverage/attribution.py`): `(no ticket)` for a
 * commit that named no ticket, `(uncommitted)` for a working-tree line never
 * committed. Used only for the subtle visual de-emphasis below — they are
 * otherwise ordinary `TicketSummary` rows (never `url`-linked, never
 * excluded from sort or search) all the way from `reporter.py` through
 * this page. */
export const SENTINEL_TICKET_IDS = new Set(["(no ticket)", "(uncommitted)"]);

/** A ticket with a `url` renders as a link; one without renders as plain
 * text. Both variants carry the SAME `data-testid="ticket-id"` — the id
 * text itself is what every consumer (sort assertions, search assertions)
 * reads, independent of which variant rendered. A `SENTINEL_TICKET_IDS` id
 * renders italic/muted instead of the usual bold-primary treatment — a
 * purely cosmetic hint that this row isn't a real ticket, never a
 * behavioral special case: it still sorts, searches, and expands exactly
 * like any other row. */
function TicketIdCell({ ticket }: { ticket: TicketSummary }) {
  const isSentinel = SENTINEL_TICKET_IDS.has(ticket.id);
  const className = cx(
    "truncate font-mono text-sm",
    isSentinel ? "text-tertiary italic" : "font-medium text-primary",
  );
  if (ticket.url) {
    return (
      <a
        href={ticket.url}
        data-testid="ticket-id"
        className={cx(className, "hover:text-brand-secondary hover:underline")}
      >
        {ticket.id}
      </a>
    );
  }
  return (
    <span data-testid="ticket-id" className={className}>
      {ticket.id}
    </span>
  );
}

type ChunkState =
  | { status: "loading" }
  | { status: "error"; reason: "stamp" | "other" }
  | { status: "ready"; chunk: TicketChunk };

function TicketDetail({ state, sel }: { state: ChunkState; sel: TierSelection }) {
  if (state.status === "loading") {
    return (
      <div
        data-testid="ticket-detail-loading"
        className="border-t border-dashed border-secondary bg-secondary px-4 py-3 text-xs text-tertiary"
      >
        Loading missing lines…
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <div
        data-testid="ticket-detail-error"
        className="border-t border-dashed border-secondary bg-secondary px-4 py-3 text-xs text-error-primary"
      >
        Failed to load this ticket's missing-line detail.
      </div>
    );
  }
  const { chunk } = state;
  return (
    <div
      data-testid="ticket-detail"
      className="border-t border-dashed border-secondary bg-secondary px-4 py-3"
    >
      <h5 className="mb-1.5 text-[10.5px] font-semibold tracking-wide text-quaternary uppercase">
        Missing lines by file
      </h5>
      <div className="flex flex-col gap-1.5">
        {chunk.files.map((file) => {
          const missing = ticketMissingRanges(file, sel);
          return (
            <div
              key={file.path}
              className="grid grid-cols-[minmax(160px,1fr)_2fr] items-start gap-2.5 text-xs"
            >
              <span className="truncate font-mono text-secondary">{file.path}</span>
              {missing.length === 0 ? (
                <span className="text-quaternary">fully covered</span>
              ) : (
                <div className="flex flex-wrap gap-1">
                  {missing.map((range) => (
                    // Each range links into the code (spec §6.1/§12.1): the
                    // file page's `?lines=A-B` (bare `?lines=A` for a single
                    // line, same shape `fmtLineRange` already produces)
                    // consumer scrolls to and highlights the span
                    // (FilePage.tsx's `parseLinesRange`, as committed — read,
                    // not edited, per this round's instructions).
                    <a
                      key={`${range[0]}-${range[1]}`}
                      href={`#/coverage/${encodePath(file.path)}?lines=${fmtLineRange(range)}`}
                      data-testid="missing-range-link"
                      className="rounded border border-secondary bg-primary px-1.5 font-mono text-[10.5px]
                      text-tertiary hover:border-fg-brand-primary_alt hover:text-brand-secondary"
                    >
                      {fmtLineRange(range)}
                    </a>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function SortHeader({
  label,
  active,
  dir,
  onClick,
}: {
  label: string;
  active: boolean;
  dir: "asc" | "desc";
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={cx(
        "flex items-center gap-1 text-left font-medium hover:text-primary",
        active ? "text-primary" : "text-quaternary",
      )}
    >
      {label}
      {active && (
        <ChevronRight
          aria-hidden
          className={cx("size-3", dir === "asc" ? "-rotate-90" : "rotate-90")}
        />
      )}
    </button>
  );
}

function TicketRow({
  ticket,
  index,
  expanded,
  chunkState,
  onToggle,
  pinned,
  onPin,
  figures,
  selection,
}: {
  ticket: TicketSummary;
  index: IndexPayload;
  expanded: boolean;
  chunkState: ChunkState | undefined;
  onToggle: () => void;
  pinned: boolean;
  onPin: () => void;
  figures: TicketFigures;
  selection: TierSelection;
}) {
  return (
    <div>
      <div
        data-testid="ticket-row"
        className="grid items-center gap-x-2.5 border-t border-secondary px-4 py-2.5 text-[12.5px] first:border-t-0"
        style={{ gridTemplateColumns: buildRowGrid(index.tier_order) }}
      >
        <button
          type="button"
          data-testid={`ticket-toggle-${ticket.id}`}
          aria-expanded={expanded}
          aria-label={`${expanded ? "Collapse" : "Expand"} ${ticket.id}`}
          onClick={onToggle}
          className="flex size-5 shrink-0 items-center justify-center rounded text-quaternary
            outline-none hover:bg-tertiary hover:text-primary"
        >
          <ChevronRight
            aria-hidden
            className={cx("size-3.5 transition-transform", expanded && "rotate-90")}
          />
        </button>
        <TicketIdCell ticket={ticket} />
        <span className="tabular-nums text-tertiary">{fmtCount(ticket.owned)}</span>
        <span className="tabular-nums text-tertiary">{fmtCount(figures.covered)}</span>
        <span className="font-semibold tabular-nums text-primary">
          {fmtCount(figures.uncovered)}
        </span>
        <PctCell p={linePct(figures)} thresholds={index.thresholds} testId="ticket-line-pct" />
        {index.tier_order.map((tier) => {
          const figure = figures.tiers[tier];
          const count = figure?.line ?? "na";
          return (
            // Each tier gets its OWN column (spec §6.1's mockup), not one blended
            // cell, which keeps per-tier sorting (`sortValue`) a single scalar.
            <HitCell
              key={tier}
              value={count === "na" ? 0 : count[0]}
              excluded={figure?.excluded === true}
            />
          );
        })}
        <button
          type="button"
          data-testid={`ticket-pin-${ticket.id}`}
          aria-pressed={pinned}
          aria-label={`${pinned ? "Unpin" : "Pin"} ${ticket.id}`}
          title={`${pinned ? "Unpin" : "Pin"} ${ticket.id}`}
          onClick={onPin}
          className={cx(
            "flex size-5 shrink-0 items-center justify-center rounded outline-none hover:bg-tertiary",
            pinned ? "text-brand-secondary" : "text-quaternary hover:text-primary",
          )}
        >
          <Bookmark aria-hidden className="size-3.5" />
        </button>
      </div>
      {expanded && <TicketDetail state={chunkState ?? { status: "loading" }} sel={selection} />}
    </div>
  );
}

export interface TicketsPageProps {
  index: IndexPayload;
}

export function TicketsPage({ index }: TicketsPageProps) {
  // Pinning from a row is the same denominator filter the app-bar search
  // sets, so it goes through the SAME focus state — never a second source of
  // truth for "which ticket is pinned".
  const { ticket: pinnedTicket, setTicket, hideAsserted, selection, tiers } = useFocus();
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState<SortKey>("uncovered");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [chunks, setChunks] = useState<Record<string, ChunkState>>({});

  const tickets = index.tickets;

  // Loads the expanded ticket's chunk exactly once per chunk id, keyed off
  // WHICH ticket is expanded — re-running this every time `chunks` itself
  // changes would re-request the chunk it just finished caching.
  // biome-ignore lint/correctness/useExhaustiveDependencies: see comment above — deliberately keyed on expandedId alone
  useEffect(() => {
    if (expandedId === null) return;
    const ticket = tickets.find((t) => t.id === expandedId);
    if (!ticket || chunks[ticket.chunk]) return;
    let cancelled = false;
    setChunks((prev) => ({ ...prev, [ticket.chunk]: { status: "loading" } }));
    loadTicketChunk(ticket.chunk)
      .then((chunk) => {
        if (!cancelled) {
          setChunks((prev) => ({ ...prev, [ticket.chunk]: { status: "ready", chunk } }));
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setChunks((prev) => ({
            ...prev,
            [ticket.chunk]: {
              status: "error",
              reason: err instanceof StampMismatchError ? "stamp" : "other",
            },
          }));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [expandedId]);

  function onToggle(id: string) {
    setExpandedId((prev) => (prev === id ? null : id));
  }

  function onSort(key: SortKey) {
    if (key === sortKey) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir(key === "id" ? "asc" : "desc");
    }
  }

  const q = query.trim().toLowerCase();
  // One figures call per ticket, read by the row's cells AND the sort. `tickets` is the
  // only list that is filtered, sorted and rendered, so every lookup hits.
  const figuresById = useMemo(
    () => new Map(tickets.map((t) => [t.id, ticketFigures(t, index, selection)])),
    [tickets, index, selection],
  );
  const figuresOf = (t: TicketSummary): TicketFigures => figuresById.get(t.id) as TicketFigures;
  const visible = sortTickets(
    tickets.filter((t) => q === "" || t.id.toLowerCase().includes(q)),
    figuresOf,
    sortKey,
    sortDir,
  );

  // A stamp mismatch means the report on disk changed since the index
  // loaded (design §5) — the WHOLE report is stale, not just this one
  // ticket's chunk, so this guard-screens the entire page exactly like
  // FilePage.tsx does on the same error, rather than leaving every other
  // row looking normal beside one broken one.
  const stampMismatch = Object.values(chunks).some(
    (c) => c.status === "error" && c.reason === "stamp",
  );
  if (stampMismatch) {
    return <GuardScreen reason="report changed on disk" />;
  }

  return (
    <AppShell
      crumbs={[{ label: index.report_title, href: "#/coverage" }, { label: "tickets" }]}
      title="Tickets"
      meta={
        <>
          <b>{fmtCount(tickets.length)}</b> tickets attributed · report generated{" "}
          <b>{index.generated_at}</b>
        </>
      }
      stats={
        tickets.length > 0
          ? {
              scope: scopeLine("all attributed lines", {
                hideAsserted,
                tierLabels: tierLabels(index, tiers),
              }),
              title: "Coverage — attributed to a ticket",
              rows: ticketStatsRows(index, selection),
              thresholds: index.thresholds,
            }
          : null
      }
    >
      {tickets.length === 0 ? (
        <div data-testid="tickets-empty" className="p-8 text-center text-sm text-tertiary">
          No ticket data attributed to any commit yet.
        </div>
      ) : (
        <>
          <div className="mb-3 flex items-center gap-2">
            <span data-testid="tickets-search" className="ml-auto">
              <Input
                aria-label="Search tickets by id"
                size="sm"
                icon={SearchIcon}
                placeholder="Search tickets…"
                value={query}
                onChange={setQuery}
              />
            </span>
          </div>

          <div
            data-testid="tickets-card"
            className="overflow-hidden rounded-xl border border-secondary shadow-xs"
          >
            <div
              className="grid items-center gap-x-2.5 border-b border-secondary bg-secondary px-4 py-2.5
                text-[11px] font-medium tracking-wide text-quaternary uppercase"
              style={{ gridTemplateColumns: buildRowGrid(index.tier_order) }}
            >
              <span aria-hidden />
              <SortHeader
                label="Ticket"
                active={sortKey === "id"}
                dir={sortDir}
                onClick={() => onSort("id")}
              />
              <SortHeader
                label="Owned"
                active={sortKey === "owned"}
                dir={sortDir}
                onClick={() => onSort("owned")}
              />
              <SortHeader
                label="Covered"
                active={sortKey === "covered"}
                dir={sortDir}
                onClick={() => onSort("covered")}
              />
              <SortHeader
                label="Uncovered"
                active={sortKey === "uncovered"}
                dir={sortDir}
                onClick={() => onSort("uncovered")}
              />
              <SortHeader
                label="Line %"
                active={sortKey === "line"}
                dir={sortDir}
                onClick={() => onSort("line")}
              />
              {index.tier_order.map((tier) => {
                const tierKey = `tier:${tier}` as const;
                return (
                  <SortHeader
                    key={tier}
                    label={tierLabel(index, tier)}
                    active={sortKey === tierKey}
                    dir={sortDir}
                    onClick={() => onSort(tierKey)}
                  />
                );
              })}
              <span aria-hidden />
            </div>
            {visible.map((ticket) => (
              <TicketRow
                key={ticket.id}
                ticket={ticket}
                index={index}
                expanded={expandedId === ticket.id}
                chunkState={chunks[ticket.chunk]}
                onToggle={() => onToggle(ticket.id)}
                pinned={pinnedTicket === ticket.id}
                onPin={() => setTicket(pinnedTicket === ticket.id ? null : ticket.id)}
                figures={figuresOf(ticket)}
                selection={selection}
              />
            ))}
          </div>

          <p data-testid="tickets-caption" className="mt-2 text-xs text-quaternary">
            Rows overlap and do not sum to the card above — a commit can name several tickets, so
            per-ticket line sets are not a partition of the project.
          </p>
        </>
      )}
    </AppShell>
  );
}
