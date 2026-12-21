// Report-wide context-focus filter: a single pinned run-label the
// app-bar chip / ⋮ menu / DirectoryPage / FilePage / RunsPage all recompute
// against. State lives in the HASH-EMBEDDED route query
// (`#/coverage/path?ctx=<label>`) — deliberately NOT the real pre-`#`
// `location.search`: wouter's own `useSearch()`/`navigate()` (see
// node_modules/wouter/src/use-hash-location.js and src/index.js) only ever
// read/write that real query, never a hash-embedded one, and — verified
// empirically against this project's pinned wouter version — regexparam's
// compiled `/coverage/*` pattern SWALLOWS a literal "?ctx=..." suffix left
// unstripped in the hash into its wildcard capture (`/coverage/a.c?ctx=x`
// captures as one segment "a.c?ctx=x"), corrupting `findNode` segment
// resolution; the exact `/coverage` route stops matching at all. So this
// module owns its own tiny hash/query parsing (`parseHashQuery`/
// `setHashQuery`/`replaceHashQuery` — push vs. replace, see their doc
// comments) instead of reaching for wouter's hooks, AND exports a drop-in
// replacement `useHashLocation` for `<Router hook={...}>` (App.tsx) that
// always strips the query before route matching sees it.
//
// Mirrors to `localStorage["otto-cov:<stamp>:focus"]` (stamp-namespaced so
// two reports served from one shared CI/artifacts origin don't stomp each
// other's pinned focus).
//
// Centralized here rather than per-page: ONE `FocusProvider` (mounted once
// at App.tsx's root — `setFocus` toasts on
// pin/clear) owns the state, the persistence, and the "survive navigation"
// correction. Every page reads/writes focus through `useFocus()` only —
// never `location.hash`/`localStorage` directly.
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import { useToastStore } from "@/ui/Toast";
import { pinnableProducts, recordedBreakdown } from "./breakdown";
import { contextLabels } from "./contexts";
import { getIndex } from "./data";
import { selectionFor, type TierSelection, tierLabels } from "./tiers";
import type { IndexPayload } from "./types";

/** One pinned value's whole definition — everything that differs between
 * pins. `FocusProvider`'s boot read, boot reconcile, Back/Forward adopt and
 * toasting setter (`usePin`, below) are spelled ONCE over this, so a pin is
 * an instance, never a fifth hand-copied set of branches.
 *
 * `null` is always "no pin": `read` returns it when the URL carries no
 * value for the pin, `write(params, null)` deletes the parameter, `parse`
 * returns it for a stored string it cannot read, and `resolve` returns it
 * for a value the report does not carry (a stale deep link or storage entry
 * — the report was regenerated with a different run set, or storage was
 * hand-edited), so callers always get back either a value the report can
 * resolve or `null`, never a dangling pointer. `read`/`write` take the whole
 * query, so a pin whose value spans several parameters (a repeated one)
 * needs no change to the shared code. */
export interface PinDescriptor<T> {
  /** The hash-query parameter (`#/coverage/path?<param>=...`). */
  param: string;
  /** The localStorage key, namespaced by the report stamp so two reports
   * served from one shared CI/artifacts origin don't stomp each other. */
  storageKey: (stamp: string) => string;
  read: (params: URLSearchParams) => T | null;
  /** Replaces this pin's parameter(s) in `params`, touching no other. */
  write: (params: URLSearchParams, v: T | null) => void;
  serialise: (v: T) => string;
  parse: (stored: string) => T | null;
  resolve: (v: T | null, index: IndexPayload | null) => T | null;
  /** The setter's toast. `resolved` is the value it just set (`null`:
   * cleared); `requested` is what the caller asked for before `resolve`,
   * so a pin whose `resolve` collapses a value to no pin can still say
   * why; `index` is there for display names. */
  toast: (resolved: T | null, requested: T | null, index: IndexPayload | null) => string;
}

/** The shared shape of a pin whose value is one string parameter. */
function stringPin(
  param: string,
  storageName: string,
  known: (v: string, index: IndexPayload) => boolean,
  toast: (v: string | null) => string,
): PinDescriptor<string> {
  return {
    param,
    storageKey: (stamp) => `otto-cov:${stamp}:${storageName}`,
    read: (params) => params.get(param),
    write: (params, v) => {
      if (v === null) params.delete(param);
      else params.set(param, v);
    },
    serialise: (v) => v,
    parse: (stored) => stored,
    resolve: (v, index) => (v !== null && index !== null && known(v, index) ? v : null),
    toast,
  };
}

/** The context focus: a single pinned run label, resolved against
 * `contextLabels(index)` (whether the label exists, whatever the tier pin
 * would empty), and only when the report recorded run contexts. Narrows the
 * NUMERATOR (only that run's hits count, all code stays visible). */
export const CTX_PIN = stringPin(
  "ctx",
  "focus",
  (label, index) => recordedBreakdown(index).contexts && contextLabels(index).has(label),
  (label) => (label === null ? "Focus cleared" : `Focused ${label}`),
);

// The ticket-context (denominator) filter: a SECOND, entirely independent
// pinned value sharing this module's hash-query/localStorage machinery
// (boot precedence, Back/Forward stamping, "unknown value treated as
// cleared") rather than a parallel implementation, but never sharing STATE
// with the context focus: `ctx` narrows the numerator, `ticket` narrows the
// denominator (only that ticket's lines are in scope at all) — opposite
// axes that must compose, so setting/clearing one must never read or write
// the other's param/storage key. Resolved against `index.tickets` (the
// report's per-ticket rollups).
export const TICKET_PIN = stringPin(
  "ticket",
  "ticket",
  (id, index) => index.tickets.some((t) => t.id === id),
  (id) => (id === null ? "Ticket pin cleared" : `Pinned ticket ${id}`),
);

// Manual-overrides spec §6: a THIRD independent pinned value — "hide
// asserted coverage" — a plain flag rather than an id resolved against
// report data, so it has no "unknown value" degradation: the param is
// either `"1"` (pinned) or anything else (no pin), and ANY stored value
// reads as pinned. Composes with the other pins the same way they compose
// with each other — its own param/storage key, touched by nothing else.
export const ASSERTED_PIN: PinDescriptor<true> = {
  param: "asserted",
  storageKey: (stamp) => `otto-cov:${stamp}:asserted`,
  read: (params) => (params.get(ASSERTED_PIN.param) === "1" ? true : null),
  write: (params, v) => {
    if (v === null) params.delete(ASSERTED_PIN.param);
    else params.set(ASSERTED_PIN.param, "1");
  },
  serialise: () => "1",
  parse: () => true,
  resolve: (v) => v,
  toast: (v) => (v === null ? "Asserted coverage shown" : "Asserted coverage hidden"),
};

// The product filter (spec 2026-09-16 §10): a FOURTH independent pinned
// value — narrows the NUMERATOR to runs tagged with one product, exactly the
// axis `ctx` narrows (by run label). Resolved against `index.products` — the
// report's sorted, distinct, NON-EMPTY run products: a run whose `product`
// is `""` (a `--tier` tracefile run) is absent from that list and can never
// be pinned, so `""` resolves to no pin like any other unknown value. A
// report that did not record the product breakdown has no product pin.
export const PRODUCT_PIN = stringPin(
  "product",
  "product",
  (name, index) => pinnableProducts(index).includes(name),
  (name) => (name === null ? "Product pin cleared" : `Pinned product ${name}`),
);

// The tier pin (spec 2026-12-12): a FIFTH independent pinned value — the set
// of tiers (by NAME, in `tier_order` order) the report's figures count, a
// repeated `?tiers=<name>` in the URL and a JSON array in storage. `null` is
// no pin, which is also what a selection of EVERY tier collapses to, so a
// pin always narrows. `resolve` is the one place that drops names the report
// lacks, orders and dedupes.
export const TIERS_PIN: PinDescriptor<string[]> = {
  param: "tiers",
  storageKey: (stamp) => `otto-cov:${stamp}:tiers`,
  read: (params) => {
    const names = params.getAll(TIERS_PIN.param);
    return names.length > 0 ? names : null;
  },
  write: (params, v) => {
    params.delete(TIERS_PIN.param);
    for (const name of v ?? []) params.append(TIERS_PIN.param, name);
  },
  serialise: (v) => JSON.stringify(v),
  parse: (stored) => {
    try {
      const parsed: unknown = JSON.parse(stored);
      const isNames = Array.isArray(parsed) && parsed.every((n) => typeof n === "string");
      return isNames ? (parsed as string[]) : null;
    } catch {
      return null;
    }
  },
  resolve: (v, index) => {
    if (v === null || index === null) return null;
    const kept = index.tier_order.filter((name) => v.includes(name));
    return kept.length === 0 || kept.length === index.tier_order.length ? null : kept;
  },
  toast: (resolved, requested, index) => {
    if (resolved === null) {
      return requested !== null && requested.length > 0
        ? "All tiers selected: tier pin cleared"
        : "Tier pin cleared";
    }
    return `Tier pin: ${tierLabels(index, resolved).join(", ")}`;
  },
};

function rawHash(): string {
  const { hash } = window.location;
  return hash.startsWith("#") ? hash.slice(1) : hash;
}

/** Splits a hash-fragment string (sans leading "#") into its path and raw
 * (undecoded) query, e.g. "/coverage/a.c?ctx=x" -> ["/coverage/a.c",
 * "ctx=x"]; no "?" -> the whole string is the path, query "". */
function splitHash(hash: string): [path: string, query: string] {
  const i = hash.indexOf("?");
  return i === -1 ? [hash, ""] : [hash.slice(0, i), hash.slice(i + 1)];
}

/** Reads the CURRENT hash fragment's query part. See this module's header
 * comment for why this is NOT wouter's `useSearch()`/`useLocation()`. */
export function parseHashQuery(): URLSearchParams {
  const [, query] = splitHash(rawHash());
  return new URLSearchParams(query);
}

/** Writes a full hash string via `history.replaceState` — no new session-
 * history entry — then dispatches a synthetic `hashchange` (replaceState
 * doesn't fire one natively) so wouter's subscription and this module's
 * own `useHashLocation`/`FocusProvider` notice the change. Shared by
 * `useHashLocation`'s `navigate(..., {replace: true})` branch and
 * `replaceHashQuery` below — both are "rewrite the current entry in
 * place" writes, never a real navigation.
 *
 * Passes `window.history.state` through (NOT `null`) so a REWRITE never
 * clobbers `HISTORY_STAMP_KEY` (below) if the current entry already
 * carries one — required for `FocusProvider`'s Back/Forward detection to
 * survive its own reconciliation writes (the entry this function rewrites
 * is often the exact one `stampCurrentEntry` is about to mark, or already
 * has). */
function replaceHash(next: string): void {
  const url = new URL(window.location.href);
  url.hash = next;
  window.history.replaceState(window.history.state, "", url);
  window.dispatchEvent(
    typeof HashChangeEvent !== "undefined"
      ? new HashChangeEvent("hashchange")
      : new Event("hashchange"),
  );
}

/** Same shape as `replaceHash`, but via `history.pushState` (a new session-
 * history entry, `state: null` — the same as any fresh push per the
 * `isKnownEntry()` doc comment below) — for real in-app navigations
 * (`useHashLocation`'s plain, non-`replace` `navigate()`, and `navigateHash`
 * below, for a caller outside that hook). A bare
 * `window.location.hash = next` assignment would ALSO push a new entry, but
 * per the HTML spec its `hashchange` fires as a QUEUED TASK, not
 * synchronously — verified empirically in this project's jsdom (a
 * `location.hash` write updates `.hash` immediately but the event only
 * arrives on a later tick), which lands the resulting route change outside
 * any `act()` a caller's `fireEvent` wrapped, tripping this project's
 * console-error-is-a-failure gate on route-driven tests (App.test.tsx's "%"
 * round-trip regression). Dispatching manually, like wouter's own
 * `navigate()` and this module's `replaceHash`, keeps `useHashLocation` a
 * genuinely faithful drop-in — same synchronous contract wouter's raw hook
 * already had. */
function pushHash(next: string): void {
  const url = new URL(window.location.href);
  url.hash = next;
  window.history.pushState(null, "", url);
  window.dispatchEvent(
    typeof HashChangeEvent !== "undefined"
      ? new HashChangeEvent("hashchange")
      : new Event("hashchange"),
  );
}

/** `history.state` key `FocusProvider` stamps onto every session-history
 * entry it has itself settled (via `stampCurrentEntry`, below) — the
 * Back/Forward-vs-in-app-navigation discriminator its "survive
 * navigation" effect needs. See that effect's doc comment for why a
 * `popstate`/`history.length`-based heuristic (this module's first
 * attempt) is NOT reliable and this replaces it. */
const HISTORY_STAMP_KEY = "ottoCov";

interface StampedState {
  [HISTORY_STAMP_KEY]?: true;
}

/** Marks the CURRENT session-history entry as "known to this app" —
 * idempotent (a no-op `replaceState` call is skipped) and URL-preserving
 * (the 2-arg `replaceState(state, title)` form never touches
 * `location.href`). Call once, at the end of handling any hash
 * transition this module has fully processed (boot, and every
 * "survive navigation" pass) — never at push time itself, which is
 * exactly what keeps a genuinely fresh push's `history.state` reading
 * `null` until THIS module has had a chance to look at it. */
function stampCurrentEntry(): void {
  const prev = (window.history.state ?? {}) as StampedState;
  if (prev[HISTORY_STAMP_KEY]) return;
  window.history.replaceState({ ...prev, [HISTORY_STAMP_KEY]: true }, "");
}

/** Whether the entry the browser is CURRENTLY on was previously settled
 * by `stampCurrentEntry`. A fresh entry always lands with `state: null` —
 * whether it's a native `location.hash = …` push (`setHashQuery` or a
 * plain `<a href="#/...">` click), which browsers create with `state:
 * null` on their own, or this module's own `navigate()`, which pushes via
 * `pushHash`'s explicit `history.pushState(null, ...)` — never something
 * we can stamp in advance, since we only ever stamp AFTER already having
 * processed a hash transition once. So `isKnownEntry() === true` can
 * only mean "we've been at this exact history position before", i.e. a
 * real Back/Forward (or `history.go`) landed here — never a fresh
 * push. */
function isKnownEntry(): boolean {
  const state = window.history.state as StampedState | null;
  return Boolean(state?.[HISTORY_STAMP_KEY]);
}

/** Rewrites the hash fragment's query in place, preserving its path part,
 * via a plain `location.hash` assignment — not wouter's `navigate()`
 * (which sends a "?..." suffix on `to` to the real pre-`#`
 * `location.search` instead, per the header comment). A `location.hash`
 * write fires a native `hashchange` event AND pushes a new session-history
 * entry (same as `history.pushState`) — correct here because every caller
 * of `setHashQuery` is an explicit user action (`setFocus` pinning/
 * clearing), which SHOULD leave a Back-button stop. No-ops (no write, no
 * event) when the computed hash already matches. Reconciliation writes
 * that are NOT a user action (boot restore, the navigation-survival
 * re-append) must use `replaceHashQuery` instead — see its doc comment. */
export function setHashQuery(mutate: (params: URLSearchParams) => void): void {
  const [path, query] = splitHash(rawHash());
  const params = new URLSearchParams(query);
  mutate(params);
  const qs = params.toString();
  const next = (path || "/") + (qs ? `?${qs}` : "");
  if (next !== rawHash()) window.location.hash = next;
}

/** Same contract as `setHashQuery`, but via `replaceHash` (no new
 * session-history entry) — for RECONCILIATION writes only: `FocusProvider`'s
 * boot-time write-back and its navigation-survival re-append. Both react
 * to something that already happened (page load, or another navigation
 * that already pushed its own entry) rather than being the user action
 * itself, so they must not ALSO push — otherwise every in-app navigation
 * while focused produces two entries (the plain nav's, then this one's),
 * and Back lands on the ctx-less intermediate entry, which the re-append
 * effect immediately corrects forward again — Back can never actually
 * leave the page. `setFocus`'s own pin/clear writes (a real user action)
 * still go through `setHashQuery`'s push semantics, unchanged. */
export function replaceHashQuery(mutate: (params: URLSearchParams) => void): void {
  const [path, query] = splitHash(rawHash());
  const params = new URLSearchParams(query);
  mutate(params);
  const qs = params.toString();
  const next = (path || "/") + (qs ? `?${qs}` : "");
  if (next !== rawHash()) replaceHash(next);
}

/** `pushHash` for a caller that isn't a Route of `useHashLocation`'s Router —
 * `SearchPalette`'s tests render it with no `<Router>` ancestor at all, where
 * wouter's `useLocation()` would silently resolve to a non-hash hook instead.
 * No-ops (no push, no dispatch) when `target` already matches the current
 * hash, as the native `location.hash` setter does for an already-encoded
 * target. */
export function navigateHash(target: string): void {
  const normalized = target.startsWith("#") ? target.slice(1) : target;
  if (normalized === rawHash()) return;
  pushHash(normalized);
}

/** `<Router hook={...}>` (App.tsx) — a drop-in replacement for wouter's own
 * `wouter/use-hash-location`, differing in exactly one respect: it ALWAYS
 * strips a trailing "?..." query before handing the path to wouter's route
 * matcher (see header comment for why that's required once `ctx` lives
 * inside the hash). `navigate()` here deliberately does NOT try to
 * preserve an existing query when writing a plain path — `FocusProvider`'s
 * re-append effect below corrects that after ANY navigation (this hook's
 * own `navigate`, wouter's, or a plain `<a href="#/...">` click), so this
 * function doesn't need special-case query-preserving logic itself. */
export function useHashLocation(): [string, (to: string, opts?: { replace?: boolean }) => void] {
  const subscribe = useCallback((callback: () => void) => {
    window.addEventListener("hashchange", callback);
    return () => window.removeEventListener("hashchange", callback);
  }, []);
  const getSnapshot = useCallback(() => splitHash(rawHash())[0] || "/", []);
  const getServerSnapshot = useCallback(() => "/", []);
  const location = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);

  const navigate = useCallback((to: string, opts: { replace?: boolean } = {}) => {
    const path = to.startsWith("/") ? to : `/${to}`;
    if (opts.replace) {
      replaceHash(path);
    } else {
      pushHash(path);
    }
  }, []);

  return [location, navigate];
}

export interface UseFocusResult {
  focus: string | null;
  setFocus: (label: string | null) => void;
  /** The pinned ticket id (`?ticket=<id>`), or `null` — resolved/
   * persisted exactly like `focus` above (same boot precedence, same
   * Back/Forward stamping), just against `index.tickets` instead of
   * `contextLabels(index)`, and via its own, entirely independent param/
   * storage key so it can never clear (or be cleared by) `focus`. */
  ticket: string | null;
  setTicket: (id: string | null) => void;
  /** Whether asserted (override-sourced) coverage is currently
   * hidden from every stat recompute/cell that consumes it — resolved/
   * persisted exactly like `ticket` above (same boot precedence, same
   * Back/Forward stamping), but via its own, entirely independent param/
   * storage key so toggling it can never touch `focus`/`ticket`. */
  hideAsserted: boolean;
  setHideAsserted: (v: boolean) => void;
  /** The pinned product (`?product=<name>`), or `null` — resolved/persisted
   * exactly like `ticket` above (same boot precedence, same Back/Forward
   * stamping), just against `index.products` instead of `index.tickets`, and
   * via its own, entirely independent param/storage key so it can never
   * clear (or be cleared by) any of the other three. */
  product: string | null;
  setProduct: (name: string | null) => void;
  /** The pinned tier NAMES in `tier_order` order (`?tiers=<name>`, repeated);
   * `[]` is no pin. Independent of the other pins like each of them is. */
  tiers: string[];
  addTier: (name: string) => void;
  removeTier: (name: string) => void;
  /** `selectionFor(index, tiers, hideAsserted)` — the one value every page
   * reads to count under the tier pin and hide-asserted; never rebuilt. */
  selection: TierSelection;
  /** `recordedBreakdown(index)`: the breakdowns the report recorded, the
   * same answer the ctx and product pins resolve through. A page offers a
   * context or product picker, or shows per-run figures, only when its
   * breakdown is on. */
  breakdown: IndexPayload["breakdown"];
  /** `pinnableProducts(index)`: the products a picker offers, the same list
   * `PRODUCT_PIN` resolves against. Empty when the report recorded no
   * product breakdown or its runs carry no product. */
  pinnableProducts: string[];
}

const FocusContext = createContext<UseFocusResult | null>(null);

/** Boot precedence (spec-pinned): the hash query wins — even when its value
 * does not resolve — else localStorage, else no pin. */
function bootValue<T>(desc: PinDescriptor<T>, index: IndexPayload | null): T | null {
  const params = parseHashQuery();
  if (params.has(desc.param)) return desc.resolve(desc.read(params), index);
  if (index !== null) {
    const stored = localStorage.getItem(desc.storageKey(index.stamp));
    if (stored !== null) return desc.resolve(desc.parse(stored), index);
  }
  return null;
}

/** Mirrors `v` into the pin's storage key (removed for `null`). */
function storeValue<T>(desc: PinDescriptor<T>, index: IndexPayload | null, v: T | null): void {
  if (index === null) return;
  if (v === null) localStorage.removeItem(desc.storageKey(index.stamp));
  else localStorage.setItem(desc.storageKey(index.stamp), desc.serialise(v));
}

/** Pin equality, by the stored form (identity for a string pin; the
 * canonical string for a pin whose value is not a primitive). */
function samePin<T>(desc: PinDescriptor<T>, a: T | null, b: T | null): boolean {
  if (a === null || b === null) return a === b;
  return desc.serialise(a) === desc.serialise(b);
}

/** One pin's live state as `FocusProvider` drives it. The type parameter
 * only reaches `value`/`set`, so the provider loops over its pins'
 * `reconcile`/`adopt`/`reassert` without knowing their value types. */
interface Pin<T> {
  value: T | null;
  /** The user action: resolve, push a history entry, store, toast. */
  set: (v: T | null) => void;
  /** Boot: make the precedence winner the sole source in both channels. */
  reconcile: () => void;
  /** Back/Forward: adopt the landed entry's value, silently. */
  adopt: (params: URLSearchParams) => void;
  /** In-app navigation: write the pinned value back into `params`. */
  reassert: (params: URLSearchParams) => void;
}

/** One pin's state and setter over its descriptor. Exported for tests. */
export function usePin<T>(
  desc: PinDescriptor<T>,
  index: IndexPayload | null,
  show: (message: string) => void,
): Pin<T> {
  const [value, setValue] = useState<T | null>(() => bootValue(desc, index));

  // The pin's own `setHashQuery`/`localStorage` calls only ever touch its
  // own param/storage key, so setting or clearing one pin can never clear
  // (or be cleared by) another — the compose guarantee the descriptors'
  // comments describe.
  const set = useCallback(
    (next: T | null) => {
      const resolved = desc.resolve(next, index);
      setHashQuery((p) => desc.write(p, resolved));
      storeValue(desc, index, resolved);
      setValue(resolved);
      show(desc.toast(resolved, next, index));
    },
    [desc, index, show],
  );

  return useMemo<Pin<T>>(
    () => ({
      value,
      set,
      reconcile: () => {
        if (value !== null || parseHashQuery().has(desc.param)) {
          replaceHashQuery((p) => desc.write(p, value));
        }
        storeValue(desc, index, value);
      },
      adopt: (params) => {
        const landed = desc.resolve(desc.read(params), index);
        if (!samePin(desc, landed, value)) {
          setValue(landed);
          storeValue(desc, index, landed);
        }
      },
      reassert: (params) => {
        if (value !== null) desc.write(params, value);
      },
    }),
    [desc, index, value, set],
  );
}

/** Mounted once at App.tsx's root, (this provider
 * calls `showToast` itself, to fire the pin/clear toast from the ONE
 * place a pin actually changes, rather than duplicating that call at
 * every `setFocus` call site). */
export function FocusProvider({ children }: { children: ReactNode }) {
  const index = getIndex();
  const show = useToastStore((s) => s.showToast);
  // Independent pieces of state — never derived from or combined with each
  // other (see the descriptors' comments on why the pins must compose
  // rather than share a slot). Their order is the order every loop below
  // visits them in.
  const ctxPin = usePin(CTX_PIN, index, show);
  const ticketPin = usePin(TICKET_PIN, index, show);
  const assertedPin = usePin(ASSERTED_PIN, index, show);
  const productPin = usePin(PRODUCT_PIN, index, show);
  const tiersPin = usePin(TIERS_PIN, index, show);

  // Boot reconciliation (runs once, at mount): whichever source won the
  // query>storage precedence becomes the sole source going forward —
  // write it into both channels (a no-op if already in agreement), or
  // clear both if boot resolved to null. That last branch is what makes an
  // unknown/stale value "no crash, treated as cleared" rather than a
  // dangling ?ctx= or storage entry the user can never escape. Not a user
  // action, so no toast here — only explicit setter calls toast.
  // `replaceHashQuery`, NOT `setHashQuery`: this fires on every page load
  // (including a bare reload with a pre-existing history), so pushing here
  // would grow session history by one entry per load with no corresponding
  // user action — see `replaceHashQuery`'s doc comment.
  //
  // Each pin reconciles as its own `replaceHashQuery` call — each call
  // independently re-reads the CURRENT hash (see `setHashQuery`/
  // `replaceHashQuery`'s "read, mutate, write" contract) and only ever
  // touches its own param, so running them sequentially composes correctly
  // (whichever ran first is still present in the hash when the next one
  // reads it) rather than one clobbering another.
  //
  // `stampCurrentEntry()` at the end (unconditionally): the entry the app
  // BOOTED on needs to be marked "known" too, same as every entry the
  // "survive navigation" effect below settles — otherwise the very first
  // Back press (with no in-app navigation in between) would land on an
  // unstamped boot entry and get misread as a fresh push rather than the
  // real traversal it is.
  // biome-ignore lint/correctness/useExhaustiveDependencies: boot-only effect (see comment above) — deliberately `[]`, not re-run on any pin's change (each setter keeps both channels in sync for its own value directly)
  useEffect(() => {
    for (const pin of [ctxPin, ticketPin, assertedPin, productPin, tiersPin]) pin.reconcile();
    stampCurrentEntry();
  }, []);

  // Survive navigation: wouter's navigate() and a plain `<a href="#/...">`
  // click both REPLACE the whole hash fragment, dropping an embedded
  // `?ctx=` — restore it after every such `hashchange` so the chip stays
  // pinned across pages (the reassert branch below). A real Back/Forward
  // is the opposite case: the landed entry's OWN `?ctx=` (or lack of one)
  // is exactly what was true at that point in history, so this ADOPTS it
  // into the pin's state instead of reasserting — otherwise Back could
  // never actually leave a focused page.
  //
  // Discriminating the two: `isKnownEntry()` (see its doc comment) —
  // `history.state` carries our own stamp iff this module has already
  // settled this exact history position before, which can only be true on
  // a real Back/Forward/`history.go` landing, never a brand-new push (a
  // push always creates its entry with `state: null`, and nothing stamps
  // an entry before this module has processed a hashchange for it at
  // least once).
  //
  // This replaces an EARLIER version of this discriminator that combined
  // `popstate` + "did `history.length` grow" — provably wrong, found by
  // review: a push made from MID-STACK (i.e. after at least one Back)
  // TRUNCATES the forward entries it replaces, so `history.length` does not
  // reliably grow on a push either — e.g. pin (push B) -> navigate (push C)
  // -> Back once (now at B, C still "forward") -> click any link (push D,
  // which drops C and appends D: length unchanged) got misread as a
  // Back/Forward and silently cleared the pin. The `history.state` stamp
  // has no such failure mode: it doesn't infer from a COUNT that can
  // coincidentally match, it reads a durable per-entry marker this module
  // itself wrote.
  //
  // Landing on an entry this module has genuinely never seen (a fresh
  // push, OR a Back/Forward far enough to reach a pre-app entry that
  // predates this page load, which was never stamped) both fall through
  // to the SAME reassert branch below — deliberately: an entry this
  // module can't prove is a real "clear focus" traversal is treated as
  // "keep reasserting", the old round-1 behavior. Silently DROPPING a
  // user's pin on an ambiguous landing is the worse failure; reasserting
  // it one entry too eagerly just costs an extra Back press, which the
  // (unambiguous, stamped) entries below it will still honor correctly.
  //
  // The adopt branch runs the landed value through the descriptor's
  // `resolve`, not the raw param, so a Back to a stamped-but-now-stale/
  // unknown value still degrades to "cleared" rather than crashing (same
  // contract as boot). Each pin adopts independently, compared against its
  // own state, so a landing that changes one pin but not another only
  // touches the one that actually changed. Explicit setter calls update
  // state synchronously, so neither branch here ever fights them.
  //
  // `replaceHashQuery`, NOT `setHashQuery`, in the reassert branch: the
  // navigation that triggered this handler ALREADY pushed its own history
  // entry (wouter's navigate() or the browser's own `<a href>` handling) —
  // pushing AGAIN here would leave a ctx-less intermediate entry behind
  // every single in-app navigation while focused, which is the push-based
  // version of the same trap. Rewriting the CURRENT (just-pushed) entry in
  // place instead means every navigation while focused costs exactly one
  // Back-button stop, and it always already carries the right `?ctx=`. The
  // single `replaceHashQuery` call composes every pin's params in one
  // rewrite (each pin only touches its own key) rather than separate
  // writes racing each other.
  //
  // `replaceHashQuery` itself is guarded internally (a no-op mutate never
  // actually writes — see its own doc comment), so calling it
  // unconditionally here was never a CORRECTNESS bug, only pointless work
  // (constructing a `URLSearchParams`, running every pin's check,
  // serializing back to a string) on every navigation while NO pin is set
  // — the overwhelmingly common case. The outer guard here skips that work
  // entirely rather than relying on the callee to no-op it.
  useEffect(() => {
    const pins = [ctxPin, ticketPin, assertedPin, productPin, tiersPin];
    function onHashChange() {
      if (isKnownEntry()) {
        const params = parseHashQuery();
        for (const pin of pins) pin.adopt(params);
        return;
      }
      if (pins.some((pin) => pin.value !== null)) {
        replaceHashQuery((p) => {
          for (const pin of pins) pin.reassert(p);
        });
      }
      stampCurrentEntry();
    }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [ctxPin, ticketPin, assertedPin, productPin, tiersPin]);

  const setAssertedPin = assertedPin.set;
  const setHideAsserted = useCallback(
    (v: boolean) => setAssertedPin(v ? true : null),
    [setAssertedPin],
  );

  const tiers = useMemo(() => tiersPin.value ?? [], [tiersPin.value]);
  const setTiersPin = tiersPin.set;
  const addTier = useCallback(
    (name: string) => {
      // A no-op (a name the report lacks, or one already pinned) neither
      // pushes a history entry nor toasts.
      if (index === null || !index.tier_order.includes(name) || tiers.includes(name)) return;
      setTiersPin([...tiers, name]);
    },
    [index, setTiersPin, tiers],
  );
  const removeTier = useCallback(
    (name: string) => {
      if (!tiers.includes(name)) return;
      setTiersPin(tiers.filter((t) => t !== name));
    },
    [setTiersPin, tiers],
  );
  const selection = useMemo(
    () => selectionFor(index, tiers, assertedPin.value !== null),
    [index, tiers, assertedPin.value],
  );

  const value = useMemo<UseFocusResult>(
    () => ({
      focus: ctxPin.value,
      setFocus: ctxPin.set,
      ticket: ticketPin.value,
      setTicket: ticketPin.set,
      hideAsserted: assertedPin.value !== null,
      setHideAsserted,
      product: productPin.value,
      setProduct: productPin.set,
      tiers,
      addTier,
      removeTier,
      selection,
      breakdown: recordedBreakdown(index),
      pinnableProducts: pinnableProducts(index),
    }),
    [
      ctxPin,
      ticketPin,
      assertedPin,
      productPin,
      setHideAsserted,
      tiers,
      addTier,
      removeTier,
      selection,
      index,
    ],
  );
  return <FocusContext.Provider value={value}>{children}</FocusContext.Provider>;
}

/** Must be called under a `FocusProvider` (mounted once near the app root —
 * see App.tsx), the same contract the toast store already
 * establishes for this codebase. */
export function useFocus(): UseFocusResult {
  const ctx = useContext(FocusContext);
  if (ctx === null) throw new Error("useFocus must be used within a FocusProvider");
  return ctx;
}
