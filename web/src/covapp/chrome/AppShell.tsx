// Shared chrome for every covapp page. DOM/anatomy reference:
// docs/superpowers/specs/assets/2026-07-24-coverage-ui/file-page.html lines
// 178-197 (⋮ menu with keyboard-shortcuts item + coverage-key sections) —
// recreated with React + Tailwind semantic tokens, not the mockup's literal
// CSS. Menu usage pattern mirrors web/src/shell/AppBar.tsx (Dropdown.Root >
// ButtonUtility trigger > Dropdown.Popover > Dropdown.Menu >
// Dropdown.Section/Item/Separator).
//
// AppShell reads tier/state legend data + report_title straight from
// getIndex() rather than via props: App.tsx only ever mounts AppShell once
// dataGuard() === "ok", so a non-null payload is always available here, and
// every page gluing AppShell in would otherwise have to thread the same
// getIndex() read through as props for no benefit.
import { Command, DotsVertical, Moon01, Sun, XClose } from "@untitledui/icons";
import { type ReactNode, useLayoutEffect, useState } from "react";

import { ButtonUtility } from "@/components/base/buttons/button-utility";
import { Dropdown } from "@/components/base/dropdown/dropdown";
import { loadTheme, saveTheme, type Theme } from "@/theme";
import { cx } from "@/utils/cx";
import { Breadcrumbs, type Crumb } from "../../ui/Breadcrumbs";
import { SearchTrigger } from "../../ui/SearchTrigger";
import { matchesBinding, PALETTE_BINDING } from "../../ui/shortcuts";
import {
  groupContexts,
  NO_SELECTED_TIER_HIT_CONTEXT,
  NO_SELECTED_TIER_HIT_PRODUCT,
  productEmptiedBySelection,
} from "../contexts";
import { getIndex } from "../data";
import { setHashQuery, useFocus } from "../focus";
import { EXCLUDED_TIER_CLASS, EXCLUDED_TIER_TITLE } from "../stats";
import { tierLabel } from "../tiers";
import type { IndexPayload } from "../types";
import { FocusMenuItem } from "./FocusMenuItem";
import { SearchPalette } from "./SearchPalette";
import { ShortcutsDialog } from "./ShortcutsDialog";
import { StatsCard, type StatsCardProps } from "./StatsCard";
import { TicketSearch } from "./TicketSearch";
import { TierPicker } from "./TierPicker";

export interface AppShellProps {
  crumbs: Crumb[];
  title: ReactNode;
  meta: ReactNode;
  stats: StatsCardProps | null;
  /** `?q=` (+ `re=1`/`unc=1`) summary the file page reports for the app-bar
   * pill — `null`/`undefined` when no search is active. */
  searchHit?: { query: string; count: number } | null | undefined;
  children: ReactNode;
}

/** Informational, non-actionable menu row (tier/state/branch legend swatch
 * + label). Dropdown's Item is the only content-bearing element `Menu`'s
 * collection API accepts as a child (a bare `<div>` isn't a recognized
 * collection node) — so key rows render as `isDisabled` Items instead of a
 * dedicated "static row" component, which Dropdown doesn't expose. Passing
 * no `label` prop makes DropdownItem fall through to rendering `children`
 * (see dropdown.tsx), which is how the swatch gets in there at all.
 *
 * `className="opacity-100 cursor-default"`: the vendored `DropdownItem`
 * applies
 * `state.isDisabled && "cursor-not-allowed opacity-50"` ahead of any
 * caller `className` in its own `cx()` call (see dropdown.tsx) — `cx` is
 * `tailwind-merge`, which keeps the LAST conflicting utility in a class
 * list, so passing these two here wins over the vendored disabled
 * treatment and restores full-opacity swatches for what are informational
 * rows, not actually-disabled actions. */
// `color?: string | undefined`, not `color?: string`: under
// `exactOptionalPropertyTypes` the two differ, and every caller below reads a
// `Partial<IndexPayload["state_colors"]>` entry, which IS `string | undefined`
// whenever no index has loaded. "No colour" and "colour omitted" render
// identically here (the `{color && …}` guard), so accepting the explicit
// undefined once at this declaration is honest and beats four conditional
// spreads at the call sites.
function KeyRow({
  id,
  color,
  children,
}: {
  // A react-aria collection Key, forwarded straight to Dropdown.Item — NOT a
  // DOM id (react-aria mints the real element id itself). That is why KeyRow
  // is listed in biome.json's useUniqueElementIds `excludedComponents`; if
  // this ever renders a real element with id={id}, take it back off that list.
  id: string;
  color?: string | undefined;
  children: ReactNode;
}) {
  return (
    <Dropdown.Item id={id} isDisabled textValue={id} className="opacity-100 cursor-default">
      <span className="flex items-center gap-2">
        {color && (
          <span
            aria-hidden
            className="inline-block size-2 shrink-0 rounded-sm"
            style={{ backgroundColor: color }}
          />
        )}
        <span className="text-sm font-medium text-secondary">{children}</span>
      </span>
    </Dropdown.Item>
  );
}

/** The one look every header pin/search chip shares: a single line (never
 * wraps), with a long name truncated at `max-w-48` — each chip's label span
 * carries the full name in `title`. */
const PIN_CHIP_CLASS = cx(
  "inline-flex max-w-48 items-center gap-1.5 whitespace-nowrap rounded-full border",
  "border-fg-brand-primary_alt bg-brand-primary_alt px-2.5 py-1 text-xs font-medium",
  "text-brand-secondary",
);

/** App-bar pin (spec §4, `contexts-page.html`'s `.focus-chip` anatomy): dot
 * + label + ✕, the one chip every pin (context, ticket, product, each
 * selected tier) renders. Brand-tinted (`PIN_CHIP_CLASS`) — the same violet
 * tokens `RunsPage.tsx`'s active tier chip and "Focus this context" button
 * already use, so this reads as one consistent "brand pin" treatment. A chip
 * with no `dotColor` gets the neutral `bg-fg-quaternary` dot (a ticket or a
 * product spans every tier, so has no tier colour of its own). `mono` sets
 * an identifier (a ticket id, a product name) in the monospace face. */
function PinChip({
  testId,
  clearTestId,
  clearLabel,
  label,
  dotColor,
  mono = false,
  onClear,
}: {
  testId: string;
  clearTestId: string;
  clearLabel: string;
  label: string;
  dotColor?: string | undefined;
  mono?: boolean;
  onClear: () => void;
}) {
  return (
    <span data-testid={testId} className={PIN_CHIP_CLASS}>
      <span
        aria-hidden
        className={cx("size-2 shrink-0 rounded-sm", !dotColor && "bg-fg-quaternary")}
        style={dotColor ? { backgroundColor: dotColor } : undefined}
      />
      <span title={label} className={cx("truncate", mono && "font-mono")}>
        {label}
      </span>
      <button
        type="button"
        data-testid={clearTestId}
        aria-label={clearLabel}
        title={clearLabel}
        onClick={onClear}
        className="shrink-0 opacity-70 outline-none hover:opacity-100"
      >
        ✕
      </button>
    </span>
  );
}

/** One disabled row per manual-testing override entry (the ⋮ menu's
 * "Overrides" section) — informational, same `isDisabled` `Dropdown.Item`
 * pattern `KeyRow` above uses, but shaped for an `OverrideJson` rather than
 * a fixed tier/state swatch: a DASHED tier dot (never solid — mirrors
 * `FilePage.tsx`'s `AssertedChip`, "declared", never "recorded") plus the
 * override's own `key` and a truncated `reason` (full text in `title`, for
 * a reason too long to fit the menu's fixed width). */
function OverrideEntryRow({
  entry,
  tierColor,
}: {
  entry: IndexPayload["overrides"][number];
  tierColor?: string | undefined;
}) {
  return (
    <Dropdown.Item
      id={`override-${entry.id}`}
      isDisabled
      textValue={entry.key}
      data-testid="override-entry"
      className="opacity-100 cursor-default"
    >
      <span title={entry.reason} className="flex min-w-0 items-center gap-2">
        <span
          aria-hidden
          className="size-2 shrink-0 rounded-sm border border-dashed border-current"
          style={tierColor ? { borderColor: tierColor } : undefined}
        />
        <span className="truncate font-mono text-xs font-medium text-secondary">{entry.key}</span>
        <span className="truncate text-xs text-quaternary">{entry.reason}</span>
      </span>
    </Dropdown.Item>
  );
}

function BranchPill({ tone }: { tone: "high" | "low" | "na" }) {
  return (
    <span
      className={
        tone === "high"
          ? "rounded px-1 py-0.5 font-mono text-xs font-semibold text-success-primary"
          : tone === "low"
            ? "rounded px-1 py-0.5 font-mono text-xs font-semibold text-error-primary"
            : "rounded px-1 py-0.5 font-mono text-xs font-semibold text-quaternary line-through"
      }
    >
      B{tone === "high" ? 0 : tone === "low" ? 1 : 2}
    </span>
  );
}

export function AppShell({ crumbs, title, meta, stats, searchHit, children }: AppShellProps) {
  const index = getIndex();
  const {
    focus,
    setFocus,
    ticket,
    setTicket,
    hideAsserted,
    setHideAsserted,
    product,
    setProduct,
    tiers,
    addTier,
    removeTier,
    selection,
    breakdown,
    pinnableProducts,
  } = useFocus();
  const [theme, setTheme] = useState<Theme>(() => loadTheme());
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  // Wired here (not ShortcutsDialog) because it's the app-wide "?" binding,
  // not something scoped to the dialog itself.
  // `useLayoutEffect`: see the Ctrl+K listener below.
  useLayoutEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "?") return;
      const target = event.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || target?.isContentEditable) return;
      setShortcutsOpen(true);
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  // Ctrl+K/⌘K toggles the palette — a local listener (the TicketSearch
  // pattern), not useGlobalShortcuts: covapp has no command registry.
  // `useLayoutEffect`: the first render's passive effects run in a later
  // task than its commit, so a `useEffect` listener could miss a key pressed
  // once the shell is visible.
  useLayoutEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (!matchesBinding(event, PALETTE_BINDING)) return;
      event.preventDefault();
      setPaletteOpen((open) => !open);
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);

  function toggleTheme() {
    const next: Theme = theme === "dark" ? "light" : "dark";
    saveTheme(next); // applies the .dark-mode class as a side effect
    setTheme(next);
  }

  const tierOrder = index?.tier_order ?? [];
  const tierColors = index?.tier_colors ?? {};
  // Partial, unlike IndexPayload's own (closed, always-populated) field: with
  // no index loaded there is no palette, and colors are never hard-coded
  // here (Global Constraints). Each KeyRow below simply renders no swatch —
  // the type now says that can happen instead of claiming a `string`.
  const stateColors: Partial<IndexPayload["state_colors"]> = index?.state_colors ?? {};

  // Contexts for the chip's tier dot + the ⋮ menu's "Focus context"
  // switcher — derived here (not read off `focus`, which is only ever a
  // label string) via the same `groupContexts` every other page uses.
  const contexts = index ? groupContexts(index, selection) : [];
  const focusedContext = contexts.find((ctx) => ctx.label === focus) ?? null;
  // The ticket pin switcher lives in its own app-bar search box
  // (TicketSearch) rather than the ⋮ menu — an empty `tickets.json` (no
  // `[coverage.tickets]` attribution anywhere in this report) hides the box
  // rather than showing an empty, useless one.
  const tickets = index?.tickets ?? [];
  // Manual-overrides spec §6: the ⋮ menu's "Overrides" section and
  // the toggle row both only exist when the report actually carries at
  // least one asserted entry — an empty `overrides` list means nothing to
  // hide, so both stay absent rather than showing a useless empty section
  // (same "no data, no control" pattern `tickets.length > 0` above already
  // uses for `TicketSearch`).
  const overrides = index?.overrides ?? [];
  // Per-product spec §10: the ⋮ menu's "Pin product" section, gated the same
  // "no data, no control" way — a report whose runs carry no product (every
  // run a `--tier` tracefile run) emits `products: []`, so there is nothing to
  // pin and the section stays absent rather than offering "All products"
  // alone. A report that did not record the product breakdown has no
  // product pin either: `pinnableProducts` is the list `PRODUCT_PIN`
  // resolves against, empty in both cases.
  const products = pinnableProducts;
  // Tier-pin spec, "The UI": a selection needs at least two tiers to choose
  // between, so a single-tier report gets neither the picker nor the key
  // row explaining dimmed columns ("no data, no control").
  const tiersPinnable = tierOrder.length > 1;

  return (
    <div className="flex min-h-screen flex-col">
      <header
        data-testid="app-bar"
        className="flex min-h-12 shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-secondary px-4 py-1"
      >
        <div className="flex min-w-0 flex-wrap items-center gap-x-5 gap-y-1">
          <div
            data-testid="brand"
            className="flex min-w-0 items-center gap-2 text-sm font-semibold text-secondary"
          >
            <span aria-hidden className="text-brand-500">
              ⬡
            </span>
            <span className="whitespace-nowrap">otto coverage</span>
            {index && (
              <span title={index.report_title} className="min-w-0 truncate text-quaternary">
                · {index.report_title}
              </span>
            )}
          </div>
          {/* Top-level page nav. `#/tickets` sits outside the
              `#/coverage/...` namespace deliberately (see App.tsx) so it can
              never collide with a real directory path. */}
          <nav data-testid="app-nav" className="flex items-center gap-1 text-xs font-medium">
            <a
              href="#/runs"
              data-testid="nav-runs"
              className="rounded-md px-2 py-1 text-tertiary hover:bg-tertiary hover:text-primary"
            >
              Runs
            </a>
            <a
              href="#/tickets"
              data-testid="nav-tickets"
              className="rounded-md px-2 py-1 text-tertiary hover:bg-tertiary hover:text-primary"
            >
              Tickets
            </a>
          </nav>
          {overrides.length > 0 && (
            // Always-visible indicator (spec §6) — the ⋮ menu's
            // "Overrides" section (below) holds the actual listing; this is
            // just "something is being asserted here", visible without
            // opening the menu at all. Dashed border echoes `AssertedChip`/
            // `OverrideEntryRow`'s "declared, not recorded" treatment.
            <span
              data-testid="overrides-badge"
              title="manual-testing overrides are active — open the ⋮ menu for the list"
              className="whitespace-nowrap rounded-full border border-dashed border-secondary px-2 text-xs text-tertiary"
            >
              {overrides.length} override{overrides.length === 1 ? "" : "s"}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-2">
          {searchHit && (
            <span data-testid="search-pill" className={PIN_CHIP_CLASS}>
              <span title={searchHit.query} className="truncate font-mono">
                {searchHit.query}
              </span>
              <span>
                · {searchHit.count} {searchHit.count === 1 ? "match" : "matches"}
              </span>
              <button
                type="button"
                data-testid="search-pill-clear"
                aria-label="Clear search highlight"
                title="Clear search highlight"
                onClick={() =>
                  setHashQuery((p) => {
                    p.delete("q");
                    p.delete("re");
                    p.delete("unc");
                  })
                }
                className="shrink-0 opacity-70 outline-none hover:opacity-100"
              >
                <XClose aria-hidden className="size-3" />
              </button>
            </span>
          )}
          {focus !== null && (
            <PinChip
              testId="focus-chip"
              clearTestId="focus-clear"
              clearLabel="Clear focus"
              label={focus}
              dotColor={focusedContext ? tierColors[focusedContext.tier] : undefined}
              onClear={() => setFocus(null)}
            />
          )}
          {ticket !== null && (
            // A ticket spans every tier, so it has no tier colour: neutral dot.
            <PinChip
              testId="ticket-chip"
              clearTestId="ticket-clear"
              clearLabel="Clear ticket pin"
              label={ticket}
              mono
              onClear={() => setTicket(null)}
            />
          )}
          {product !== null && (
            // A product spans every tier too: neutral dot.
            <PinChip
              testId="product-chip"
              clearTestId="product-clear"
              clearLabel="Clear product pin"
              label={product}
              mono
              onClear={() => setProduct(null)}
            />
          )}
          {tiers.map((name) => (
            <PinChip
              key={name}
              testId="tier-pin-chip"
              clearTestId={`tier-pin-clear-${name}`}
              clearLabel={`Remove tier ${tierLabel(index, name)}`}
              label={tierLabel(index, name)}
              dotColor={tierColors[name]}
              onClear={() => removeTier(name)}
            />
          ))}
          <ButtonUtility
            aria-label={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            tooltip={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
            data-testid="theme-toggle"
            icon={theme === "dark" ? Sun : Moon01}
            color="tertiary"
            size="sm"
            onClick={toggleTheme}
          />
          <SearchTrigger onOpen={() => setPaletteOpen(true)} />
          {tickets.length > 0 && (
            <TicketSearch tickets={tickets} ticket={ticket} onPin={setTicket} />
          )}
          {index && tiersPinnable && (
            <TierPicker index={index} tiers={tiers} onAdd={addTier} onRemove={removeTier} />
          )}
          <Dropdown.Root>
            <ButtonUtility
              aria-label="More actions"
              data-testid="appbar-menu"
              icon={DotsVertical}
              color="tertiary"
              size="sm"
            />
            <Dropdown.Popover className="w-72">
              <Dropdown.Menu>
                <Dropdown.Section>
                  <Dropdown.Item
                    id="shortcuts"
                    label="Keyboard shortcuts"
                    icon={Command}
                    onAction={() => setShortcutsOpen(true)}
                    data-testid="menu-shortcuts"
                  />
                </Dropdown.Section>
                {(breakdown.contexts || products.length > 0) && <Dropdown.Separator />}
                {/* A report that did not record run contexts has no context
                    pin (`CTX_PIN` resolves through the same `breakdown`). */}
                {breakdown.contexts && (
                  <Dropdown.Section>
                    <Dropdown.SectionHeader className="px-2.5 pt-2 pb-1 text-xs font-medium text-quaternary">
                      Focus context
                    </Dropdown.SectionHeader>
                    <FocusMenuItem
                      active={focus === null}
                      label="All contexts"
                      testId="menu-focus-all"
                      onAction={() => setFocus(null)}
                    />
                    {contexts.map((ctx) => (
                      <FocusMenuItem
                        key={ctx.label}
                        active={focus === ctx.label}
                        dotColor={tierColors[ctx.tier]}
                        label={ctx.label}
                        testId={`menu-focus-${ctx.label}`}
                        onAction={() => setFocus(ctx.label)}
                        disabled={ctx.emptiedBySelection}
                        reason={NO_SELECTED_TIER_HIT_CONTEXT}
                      />
                    ))}
                  </Dropdown.Section>
                )}
                {products.length > 0 && (
                  <Dropdown.Section>
                    <Dropdown.SectionHeader className="px-2.5 pt-2 pb-1 text-xs font-medium text-quaternary">
                      Pin product
                    </Dropdown.SectionHeader>
                    <FocusMenuItem
                      active={product === null}
                      label="All products"
                      testId="product-menu-all"
                      onAction={() => setProduct(null)}
                    />
                    {products.map((name) => (
                      <FocusMenuItem
                        key={name}
                        active={product === name}
                        label={name}
                        testId={`product-menu-${name}`}
                        onAction={() => setProduct(name)}
                        disabled={
                          index !== null && productEmptiedBySelection(index, name, selection)
                        }
                        reason={NO_SELECTED_TIER_HIT_PRODUCT}
                      />
                    ))}
                  </Dropdown.Section>
                )}
                {(overrides.length > 0 || hideAsserted) && (
                  // Manual-overrides spec §6: the row shows when the report
                  // carries at least one asserted entry — see `overrides`'
                  // doc comment above — OR when `hideAsserted` is already
                  // true: a hand-typed `?asserted=1` deep link on a
                  // no-overrides report must not blank the tickets/coverage
                  // data with no visible control to clear it, so the toggle
                  // stays reachable even though the report itself has
                  // nothing to hide. The always-visible badge above stays
                  // gated on `overrides.length > 0` only — it announces
                  // "overrides are active", which isn't true here. The
                  // toggle row reuses `FocusMenuItem` (no `dotColor`, same
                  // as "All contexts") rather than a bespoke checkbox
                  // component, so it reads as one more menu action among the
                  // others instead of a one-off control.
                  <>
                    <Dropdown.Separator />
                    <Dropdown.Section>
                      <Dropdown.SectionHeader className="px-2.5 pt-2 pb-1 text-xs font-medium text-quaternary">
                        Overrides
                      </Dropdown.SectionHeader>
                      <FocusMenuItem
                        active={hideAsserted}
                        label="Hide asserted coverage"
                        testId="toggle-hide-asserted"
                        onAction={() => setHideAsserted(!hideAsserted)}
                      />
                      {overrides.map((entry) => (
                        <OverrideEntryRow
                          key={entry.id}
                          entry={entry}
                          tierColor={tierColors[entry.tier]}
                        />
                      ))}
                    </Dropdown.Section>
                  </>
                )}
                <Dropdown.Separator />
                {tierOrder.length > 0 && (
                  <Dropdown.Section>
                    <Dropdown.SectionHeader className="px-2.5 pt-2 pb-1 text-xs font-medium text-quaternary">
                      Coverage key — tiers
                    </Dropdown.SectionHeader>
                    {tierOrder.map((tier) => (
                      <KeyRow key={tier} id={`key-tier-${tier}`} color={tierColors[tier]}>
                        {tierLabel(index, tier)}
                      </KeyRow>
                    ))}
                    {tiersPinnable && (
                      // A dimmed column: the tier pin leaves it out. Same class
                      // and wording the dimmed columns themselves carry; the
                      // sample is a number, since a dimmed cell keeps its real
                      // count ("—" is reserved for a figure that cannot be computed).
                      <KeyRow id="key-tier-excluded">
                        <span
                          data-testid="key-dimmed-sample"
                          title={EXCLUDED_TIER_TITLE}
                          className={cx("tabular-nums", EXCLUDED_TIER_CLASS)}
                        >
                          12
                        </span>{" "}
                        {EXCLUDED_TIER_TITLE}
                      </KeyRow>
                    )}
                  </Dropdown.Section>
                )}
                <Dropdown.Section>
                  <Dropdown.SectionHeader className="px-2.5 pt-2 pb-1 text-xs font-medium text-quaternary">
                    States
                  </Dropdown.SectionHeader>
                  <KeyRow id="key-state-uncovered" color={stateColors.uncovered}>
                    uncovered
                  </KeyRow>
                  <KeyRow id="key-state-excluded" color={stateColors.excluded}>
                    excluded
                  </KeyRow>
                  <KeyRow id="key-state-stale" color={stateColors.stale}>
                    stale (revoked)
                  </KeyRow>
                  <KeyRow id="key-state-aging" color={stateColors.aging}>
                    aging
                  </KeyRow>
                </Dropdown.Section>
                <Dropdown.Section>
                  <Dropdown.SectionHeader className="px-2.5 pt-2 pb-1 text-xs font-medium text-quaternary">
                    Branches
                  </Dropdown.SectionHeader>
                  <KeyRow id="key-branch-taken">
                    <BranchPill tone="high" /> taken
                  </KeyRow>
                  <KeyRow id="key-branch-not-taken">
                    <BranchPill tone="low" /> not taken
                  </KeyRow>
                  <KeyRow id="key-branch-unreachable">
                    <BranchPill tone="na" /> unreachable
                  </KeyRow>
                </Dropdown.Section>
              </Dropdown.Menu>
            </Dropdown.Popover>
          </Dropdown.Root>
        </div>
      </header>

      <div className="flex flex-1 flex-col gap-4 p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <Breadcrumbs items={crumbs} />
            <h1 className="mt-2 text-lg font-semibold text-primary">{title}</h1>
            <div data-testid="page-meta" className="mt-1 text-sm text-tertiary">
              {meta}
            </div>
          </div>
          {stats && <StatsCard {...stats} />}
        </div>
        {children}
      </div>

      <ShortcutsDialog isOpen={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
      {index && (
        <SearchPalette index={index} open={paletteOpen} onClose={() => setPaletteOpen(false)} />
      )}
    </div>
  );
}
