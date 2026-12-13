# Coverage report: a tier pin

Chris, 2026-12-12. Issue #2027; it builds on the directory-sort fix, #2026. Reviewed by Astra and
Fable (three rounds, all points settled). Status: approved by Chris, 2026-12-12.

## Intent

The coverage report (the covapp, `otto cov report`'s HTML) can be narrowed today by a ticket, a
context (one run label), a product, and "hide asserted". It cannot be narrowed by tier. A report
that holds manual or unit captures beside system ones always counts them; there is no way to see
coverage without them. Tiers are configurable (custom tiers), so the narrowing must work for any
tier a report carries, not a fixed list.

The tier pin is a SELECTION, built the way pins are built: the user adds a tier, then another,
then another. Coverage then counts only lines (and branches) that a selected tier hit. A tier left
out is excluded. No tier selected means no tier pin: every tier counts, as today.

## Goals

1. Select one or more tiers, one at a time, from the report's own `tier_order` (custom tiers
   included). The selection narrows every coverage number on every page (directory, file,
   tickets, runs), with one stated exception: the file page's meta line ("N lines · M covered")
   stays the file's overall coverage, as it does under every pin today.
2. Every number under the pin is EXACT, alone and with every pin combination that is exact today
   (ticket, context, product, context with product, hide asserted). The combinations the tree and
   the stats card decline today ("—") stay declined, with or without the tier pin: a ticket with
   a context, a ticket with a product, a ticket with both (Chris, 2026-12-12; making them exact is
   a separate issue). File pages, exact for those today, stay exact.
3. The pin is a pin like the others: in the URL, restored on load and on Back/Forward, persisted,
   shown as removable chips in the app bar, toasted when it changes, and never silent.

## Non-goals

- The CLI's text and export outputs (`otto cov report` text, `tickets.json`).
- An "exclude" control. Excluding is "do not add it".
- New tiers or tier configuration; no new rules on tier names.
- The search palette's "uncovered only" filter: its line states are all-tier (`search.js`), as
  they already ignore hide-asserted. While a tier pin is active the palette shows a one-line note
  saying its states count every tier.
- A keyboard shortcut for the tier picker (the shortcuts dialog is unchanged).

## Anti-goals

- An approximate number: a union of tiers computed from per-tier counts (which overlap) shown as
  if exact. Where a number cannot be exact it is declined ("—"), never estimated.
- Loading every file's chunk to answer a directory or the root (the ticket pin was designed to
  avoid exactly this).
- A fifth hand-copied pin, or a second spelling of any decision this design touches (the
  project's ONE DECISION, ONE PLACE rule): see "One place for each decision".

## Approaches (decided)

- **A. Tier-combination counts in the report data (CHOSEN).** For every file and directory the
  emitter records how many lines each exact combination of tiers hit (and the same for
  branches). Any selection's hit count is the sum of the combinations that contain a selected
  tier. Exact for every selection, small (only combinations that occur are stored).
- B. Compute directories in the browser from every file chunk: no emitter change, but the whole
  report's chunks load at the root. Rejected (anti-goal).
- C. One tier at a time: exact with today's `per_tier`, but cannot keep system and unit while
  dropping manual. Rejected (not what was asked).

Composition (decided): exact everywhere it is exact today, with the data each composition needs.

## Design

### The signature

A line's **signature** is the set of tiers whose hits on it are positive (`hits.counts`), each
marked when that tier's hit is asserted (override-sourced: `LineRecord.asserted`; `overrides.py`
marks a tier asserted only when it had no real hit). Inside the report data it is written with
`tier_order` INDICES, ascending, joined by `+`, an asserted tier suffixed `*`: `0`, `0+1`,
`0*+2`. Indices never leave the report (the same stamp carries `tier_order`), are the smallest key
on every node, and need no restriction on tier names (tier names are any string today). A line no
tier hit has no signature and is in no map (it is still in `lines.total`). A branch's signature
has no `*` (branches carry no assertion).

**The predicate.** A signature counts for a selection `S` (a set of tier indices) and the
hide-asserted flag `H` when some tier in it is in `S` and, when `H`, that tier is not marked `*`.
With no pin, `S` is every tier: then `H` off is today's `lines.hit`, and `H` on is today's
`hit - asserted_only`.

The emitter test asserts, per file and per directory, that the signatures sum to `lines.hit` and
that the predicate with every tier reproduces `hit` and `hit - asserted_only`.

### Report data (emitter, `src/otto/coverage/renderer/spa_data.py`)

`Stats` gains (each rolled up by `_add_stats`, as the existing maps are; signatures partition the
hit lines, so summing is exact):

| field | meaning |
|---|---|
| `lines.tier_sets` | `{signature: lines}` |
| `branches.tier_sets` | `{signature: branches}` |
| `ctx_tier_sets` | `{label: {signature: lines}}`, the signature built from THAT label's runs' hits only |
| `product_tier_sets` | `{product: {signature: lines}}`, likewise for that product's runs |
| `ctx_product_tier_sets` | `{label: {product: {signature: lines}}}`, ONLY for a label whose runs carry more than one product (no product counts as one); present, possibly empty, wherever such a label hit a line |

A context is a run label (`<host>/<product>`, `<tier>/<product>` or a bare tier,
`store.model.run_label`), so one label can span tiers (`web/src/covapp/contexts.ts`) and needs its
own map. A label normally determines its product (a bare-tier label has none), so a
context-with-product scope reads `ctx_tier_sets`. A `--tier NAME=PATH` name is free-form, though:
a tracefile tier named `h/app` (no product) carries the same label as host `h` product `app`. For
such a label only, the emitter writes `ctx_product_tier_sets`, and the scope reads the pair's map
there instead (`scopeTreeSets` is the one reader that decides). `ctx_product_lines` is dropped at
this format change: nothing reads it, and the new map replaces it. The `ctx_tier_sets` read is
correct only because `resolveScope` has already proved the label's product is the pinned one: a context and product
that do not match (a bare-tier context under a product pin included) are an empty intersection
BEFORE any tier narrowing, and stay `undefined` ("no scope"), exactly as today. Asserted hits carry no run hits (`overrides.py`), so context and
product signatures never carry `*`.

Ticket data:

| where | field |
|---|---|
| `TicketChunk.files[]` | `tier_sets: {signature: covered lines}` and `owned_by_signature: {signature: [[first, last], ...]}` (the ticket's owned lines in that file grouped by signature as ranges; key `""` for owned lines no tier hit) |
| `TicketSummary` (index) | `tier_sets` (the ticket's totals) |
| `tickets_totals` (index) | `tier_sets`, each line counted once however many tickets own it (the existing loop already visits each ticketed line once) |

The chunk's `covered`, `missing`, `per_tier`, `asserted` and `asserted_only` are derivable from
these and are DROPPED at this format change (no cross-version compatibility is a stated
constraint; keeping them would be a second source). The scoped `tier_sets` have no whole-file
fallback (unlike `scopeFileStats`' fallback for `per_tier` today): a whole-file numerator over a
ticket denominator is the anti-goal.

**Format change:** bump all three `contract.test.ts` participants (`OTTO_COV_DATA_FORMAT` in
`spa_data.py`, `EXPECTED_DATA_FORMAT` in `types.ts`, `data_format` in
`tests/_fixtures/covapp_contract.json`), update the fixture's key inventories (`stats_keys`,
`line_stat_bucket_keys`, `stat_bucket_keys`, `ticket_summary_keys`, `ticket_totals_keys`,
`ticket_chunk_file_keys`) and their `Record<keyof X, true>` mirrors, `_empty_stats`,
`EMPTY_SCOPE_STATS` and the `testUtils.tsx` fixtures (the fixture also documents the `""` key of
`owned_by_signature`, owned lines no tier hit); `tests/unit/cov/test_covapp_contract.py` is
the Python side.

### What each number becomes under a selection `S`

| view | number |
|---|---|
| plain (no other pin) | hit = predicate sum over `lines.tier_sets`; total unchanged; Branch % from `branches.tier_sets`. Per-tier counts are also derived from `tier_sets` (a tier's count is the sum of the signatures that contain it), so the figures function reads one source; the emitter test pins the existing `per_tier`, `asserted_per_tier`, `ctx_lines`, `product_lines` and the ticket summary/totals fields equal to their `tier_sets` derivation |
| a selected tier's column / per-tier stats row | unchanged: that tier's own count |
| an UNSELECTED tier's column / per-tier stats row | its real count, DIMMED, with the title "excluded by tier pin: not counted in Line %"; it sorts by its real value. "—" stays reserved for "cannot be computed" |
| ticket (alone) | hit = predicate sum over the scoped `tier_sets`, summed up the scoped tree as `aggregateDirStats` sums today; total is the ticket's owned lines. The tree's per-tier columns show the ticket-scoped per-tier counts, matching the stats card (`ticketTreeRow`), selected or dimmed as above; Branch % stays declined (not tracked per ticket) |
| context | hit = predicate sum over `ctx_tier_sets[label]`. A context none of whose tiers is selected reads 0 (never falls back to "no scope"). Tier columns: as today, a single-tier context's own column mirrors Line % and others read 0.0%; if its tier is unselected that column is dimmed, its value still computed |
| product, context with product | as context, over `product_tier_sets[product]` / `ctx_tier_sets[label]` (or `ctx_product_tier_sets[label][product]` for a label whose runs carry more than one product) |
| hide asserted | the predicate's `H`, in every view above |
| ticket with context / product / both | declined in the tree and the stats card, as today; exact on the file page, as today |
| summary row (today "All tiers") | labelled "Selected tiers" under a pin (`tierRows`, `chunkTierRows`, the tickets card); "All tiers" only with no pin |
| file page, per line | a line is covered when a selected tier hit it (per-line `hits` and `asserted`); the row tints by the highest-precedence SELECTED tier with a hit; an unselected tier's per-line hit cell is dimmed like its column |
| file page, branches | a branch is taken when a selected tier took it (`branchState`/`branchTitle`); the title lists selected tiers' counts with excluded ones marked; "unreachable" keeps today's meaning (no selected-tier hit does NOT make a branch unreachable); the branch denominator is unchanged |
| file page, context/product scope | the scope's member runs are narrowed to those whose tier is selected, in ONE place (below); an empty result reads 0 coverage, not "no scope" |
| file page meta line | unchanged, overall (the Goal 1 exception) |
| tickets page | the card from `tickets_totals.tier_sets`; each ticket's covered, uncovered (`owned − covered`) and Line % from its summary `tier_sets`; missing-line links from `owned_by_signature`: the owned ranges whose signature the selection and `H` do not count (with `S` = every tier when unpinned, so hide-asserted alone applies too), plus `""`, coalesced into ranges |
| tickets page, hide asserted (no tier pin) | now EXACT (computed with every tier selected), where today it declines covered/uncovered/Line %: a deliberate improvement, stated in the docs and tested |
| runs page | context lines and top files from `ctx_tier_sets`; a member run's `run_contrib` is unchanged when its tier is selected and dimmed otherwise; a context's status ("stale") is computed from its UNFILTERED count, so the pin never turns a context stale |
| runs page tier chips | renamed "Captured in:" with "Any tier" (they filter which contexts are listed, single-select, page-local); the app-bar picker is the only pin control. The two are independent and both apply: the chips choose which contexts are listed, the pin what their numbers count |

### One place for each decision

- **Python:** one signature builder, used by `_file_stats`, the ticket per-file, summary and
  totals paths, and the context/product maps (the existing per-line run-grouping pass in
  `_file_stats` is extended, still once per line). It also owns "asserted-only", spelled twice
  today (`_file_stats` and the ticket pass). `owned_by_signature` reuses the existing range
  grouper (`ticket_export.group_ranges`).
- **covapp, the predicate:** one function over a signature map, and one `LineJson` → signature
  helper that the file page's three spellings of "is this line covered" (`really` in
  `format.ts`, the inline test in `tickets.ts`, `lineForRowClass`/`tierEntries` in `FilePage.tsx`)
  call instead of re-deciding. One range-coalescing helper, with a fixture shared with the Python
  range grouper's test.
- **covapp, the scope:** `resolveScope` (contexts.ts) applies the tier narrowing of member runs.
  Two kinds of empty are kept apart: an intersection empty BEFORE the narrowing (the context and
  product do not match) stays `undefined`, as today; a scope emptied BY the narrowing is a live
  scope that reads 0 (never "no scope"). `focusedFileRow`, `ticketFileRow`,
  `rowClassForFocus` and `tierEntriesFocused` consume it. `scopeTreeLines` gains the signature
  maps (it stays the one context/product dispatch). `groupContexts` takes the selection as a
  parameter and stays the one place that decides "lines this label hit".
- **covapp, the figures:** the sort fix's `rowFigures` moves to `format.ts` and returns COUNTS
  plus availability per figure (`[hit, total]`, `"na"` for declined, distinct from "no lines");
  percentages are derived only in the presentation adapters (tree cells, sorts). The stats card's
  row builders (`tierRows`, `focusedTreeRow`, `ticketTreeRow`) derive from it, so the tree, its
  sort, the card and the runs page read one decision. The tickets page gets the same: one
  per-ticket figures function read by its cells AND its sort (`TicketsPage.tsx` `sortValue`
  reads raw `covered`/`per_tier` today and already ignores hide-asserted).
- **covapp, the pin:** `focus.tsx` spells each of its four pins four times (boot read, boot
  reconcile, Back/Forward adopt, setter). A pin descriptor (param, storage key, parse, serialise,
  resolve, toast text) is extracted first, the four existing pins move onto it, and the tier pin
  is its fifth instance.
- **covapp, the scope line:** `withHideAssertedSuffix` (`format.ts`, the one scope-line builder)
  is generalised for the `tiers: System, Unit` part at its four call sites.

### The pin (covapp state)

- URL: a repeated `tiers=<name>` parameter (`URLSearchParams.append`/`getAll`), tier NAMES in
  `tier_order` order: lossless for any name, readable, hand-editable. localStorage stores the
  canonical JSON array of names; the adopt comparison uses that canonical string.
- Names, never indices, in anything persisted: a deep link or stored pin can outlive a report
  whose `tier_order` changed. On load or adopt, names the report does not carry are dropped; if
  none survive the pin clears. Load and adopt stay silent, as for every pin today ("not a user
  action"); only setters toast.
- Selecting every tier is the same as no pin and collapses to it (no chips, no parameter), with a
  toast ("All tiers selected: tier pin cleared"). Every add and remove toasts, as the other pins'
  setters do.

### The UI

- App bar: a tier picker beside the ticket search, listing `tier_order` with each tier's label and
  colour dot; choosing a tier adds it. Hidden when the report has fewer than two tiers ("no data,
  no control"). Each selected tier is its own chip (the `FocusChip`/`TicketChip`/`ProductChip`
  anatomy, tier colour dot, ✕ removes that tier).
- Context and product pickers (the ⋮ menu rows, whose row shape gains a disabled state, and the
  runs page's "Focus this context" button) show a context or product that the selection empties
  as disabled, with the reason. Whenever the selection leaves a pinned context or product with no
  selected tier (a tier removed, the first tier added, or a URL carrying both), the pin stays,
  reads 0, and the scope line names both pins.
- Never silent: the scope line names the selection (`tiers: System, Unit`); dimmed columns carry
  their title; the coverage key explains dimmed columns.

### Docs

`docs/cli/cov/report.md` describes the pins; the tier pin joins them: the selection model, the
URL parameter, dimmed columns, the declined combinations, the meta-line exception, and the
tickets page's now-exact hide-asserted numbers. A findability task for "see coverage without
manual tests" is added.

## Constraints

- Exact or declined, never approximate.
- No whole-report chunk loading.
- One report, one covapp version (the existing stamp and format contract).
- One decision, one place (the section above).

## Left to the builder

- The picker's exact component (reuse `ui/` pieces and the ticket picker's interaction).
- Data size: measure the index size change on the bed coverage report in file operations; the
  signatures are few, so it is expected small.
- Order of work: the sort fix (#2026) lands first. It now also shows ticket-scoped per-tier
  counts in the ticket-only tree (matching the stats card), with its stale "not tracked
  per-ticket" comment corrected. This feature builds on its `rowFigures`, so its work starts
  from `main` after #2026 has landed, never from the uncommitted #2026 tree.
