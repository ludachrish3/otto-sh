(coverage-tickets)=
# Per-ticket coverage

*Reference.*

For every ticket in the commit history, how much of the code it wrote is
covered and which lines are not, and how to turn that on. To attach a
ticket to a manual capture, see {doc}`get`.

The report's tickets page, a per-line gutter chip on the file page, and the
`tickets.json` export ({ref}`coverage-tickets-json`) all read from the same
attribution. The feature is entirely **opt-in**: with no `[coverage.tickets]`
block, none of it runs — no git log walk, no tickets page, no gutter column,
no ticket data anywhere in the store or an export — and the coverage
numbers themselves are exactly what they'd be without this section.

![The report's tickets page: one row per ticket, worst-uncovered first,
with owned, covered, and uncovered line counts, a line percentage, and one
column per tier, with PROJ-311 expanded to its missing lines in
lib/ring.c; the stats card for every attributed line sits above and to the
right](../../_static/generated/coverage-tickets.png)

Attribution walks `git log --first-parent`, so a line is credited to the
**merge** that brought it to the mainline rather than the topic-branch commit
that first wrote it. Design notes:
{doc}`../../architecture/subsystems/coverage/attribution`.

## Configuration

```toml
[coverage.tickets]
pattern = "#(?P<num>[0-9]+)"
url = "https://github.com/acme/widget/issues/{num}"
```

| Field | Meaning |
|-------|---------|
| `pattern` | Required. A Python regex `finditer` over each commit's subject + body. |
| `url` | Optional. A `str.format` template rendering a tracker link for a ticket id. |

**The display id is the whole match**, not a named group — a commit that
writes `Fixes #1204` shows `#1204` in the gutter and the tickets page,
matching what the commit actually wrote. **`url` formats over `pattern`'s
named groups**, plus the positional `{0}` for the whole match, so a
template can consume only part of the id: GitHub's example above links
`#1204` to `.../issues/1204` via the named group `num`, while a Jira-style
`pattern = "(?P<key>[A-Z]{2,10}-\\d+)"` would use `{key}` — identical to the
whole match there, since Jira ids carry no leading punctuation to strip.
A commit naming several ids (`Fixes #101, relates to #205`) attributes its
lines to **all** of them — see "Overlapping tickets" below.

Both fields are validated **loudly, at settings load**, never at render
time: `pattern` must compile as a regular expression, and every field name
that `url` references must exist as a named group in `pattern` (or be `0`)
— a template naming a group the pattern doesn't define is a config error
raised before any report is built, not a blank link discovered later.

Two synthetic rows keep every owned line represented on the tickets page
and in `tickets.json`: **`(uncommitted)`** for working-tree lines that haven't been
committed yet, and **`(no ticket)`** for lines whose owning commit matched
`pattern` nowhere.


(coverage-tickets-overlap)=
## Overlapping tickets

**A ticket's owned lines are not a partition of the project.** Because a
commit naming several ticket ids attributes its lines to all of them, two
tickets can — and in practice regularly do — both claim the same line. The
tickets page states this under its table: rows overlap and do not sum to
the stats card above them, which counts each attributed line once
regardless of how many tickets claim it. The same rule applies to
`tickets.json`: summing every ticket's `lines.owned` across the file can
legitimately exceed the top-level `totals.owned`.

(coverage-overrides)=
## Manual-testing overrides

Two related, opt-in capabilities live in one hand-edited file:
**asserted manual coverage** ("the work of this ticket/commit was tested by
hand, before otto could record it — count it") and **ticket reattribution**
("this commit's message named the wrong ticket; fix it everywhere"). Both
build on {ref}`coverage-tickets-json`'s attribution walk, so both require
`[coverage.tickets]` to be configured. With no override file (and no
`[coverage.overrides]` key), neither feature runs — no store change and no
report change.

The file is a hand-edited, commented TOML record, reviewed like any other
change. Default location is `.otto/coverage-overrides.toml`, next to
`settings.toml`, versioned with the project. Point at a different path
with:

```toml
# settings.toml
[coverage.overrides]
file = "somewhere-else/coverage-overrides.toml"   # relative to the project root
```

An explicitly configured path that doesn't exist is a load error, not a
silent no-op — only the *absent* default is silent.

### File format

Top-level table names are manual-tier names (any tier declared
`kind = "manual"` under `[coverage.tiers]`), plus the reserved
`[[reattribute]]` table:

```toml
# Legacy manual-test record for the 3.x line. See the release sign-off docs.

[[bench]]                          # section name = the manual tier it maps to
ticket = "PROJ-412"
as_of = "a1b2c3d4e5"               # required for ticket entries
reason = "Full regression on bench rig 2, 2024-11 release sign-off"

[[bench]]
commit = "deadbeef1234"            # commit entries need no as_of — the sha is the bound
reason = "Hotfix verified by hand on the lab rig before ship"

[[field-trial]]
ticket = "PROJ-101"
as_of = "0badc0ffee0"
reason = "Covered by the customer field trial, spring 2025"

[[reattribute]]
commit = "cafe4321beef"
tickets = ["PROJ-500"]             # replaces the parsed set, everywhere
reason = "Committed under PROJ-388 by mistake; this is PROJ-500's work"
```

### Validation — loud at load, never rendered around

Every rule below fails the load with a named error:

- Every top-level table name is either `reattribute` or a tier declared
  under `[coverage.tiers]` **with `kind = "manual"`**. A typo'd tier, a
  non-manual tier, or an undeclared tier is a config error — and a manual
  tier literally named `reattribute` is a config error too (the name is
  reserved).
- Each asserted entry has **exactly one** of `ticket` / `commit`, and a
  non-empty `reason`.
- `ticket` entries require `as_of`; `commit` entries must not carry one.
- Every sha (`commit`, `as_of`) must resolve in the project's git repository. Abbreviated
  shas are accepted if unambiguous.
- A ticket entry's id must appear in at least one commit at or before its
  `as_of`. Owning zero *current* lines is legal — that's full aging (below),
  not a typo; never having appeared at all is a typo and fails loud.
- `[[reattribute]]` entries carry `commit`, `tickets` (a list; **empty is
  legal** and lands the commit's lines in `(no ticket)` — "this should
  never have named a ticket" is a real mistake), and a non-empty `reason`.
- Unknown keys in any entry are errors.
- **An override file requires `[coverage.tickets]` to be configured.**
  A present override file without that block is a config error, not a
  silent no-op.

### Semantics

**Reattribution applies first**, replacing a commit's message-parsed
ticket ids with the entry's `tickets` list before anything downstream
runs, so every consumer (tickets page, file-page gutter, ticket context,
`tickets.json`, and asserted entries keyed on the corrected ticket) sees
the corrected ids.

**An asserted entry covers the lines currently attributed** — the same
`-w -M --first-parent` rules as everything else in
{ref}`coverage-tickets-json` — to its `commit`, or to its `ticket`
restricted to that ticket's commits **at or before `as_of`** in the
first-parent walk.

Attribution is *live*, so the `as_of` bound is what keeps a later commit
under an old ticket from inheriting the entry's asserted coverage. A
commit-keyed entry needs no bound; the sha it names already is one.

**Aging is by content, not authorship.** A line that's later
rewritten migrates, by ordinary attribution supersession, to the newer
commit — and drops out of the entry's line set automatically. Whitespace-only
edits do not re-attribute (the same `-w -M` as the rest of the walk), so
they don't shed asserted coverage either.

(coverage-asserted-shown)=
### How asserted coverage is shown

![main.c's first rows: line 1's solid bench hit count, and on the next
row line 2's hollow asserted marker, with line 2 expanded to its override entry's key
and reason](../../_static/generated/coverage-asserted.png)

Asserted coverage is never indistinguishable from a recorded run:

- A line covered only by an override renders with a visually distinct,
  hollow/dashed tier marker rather than the solid "proven" marker, and the
  file page's expander shows the entry's `reason` and key on request.
- The app bar shows a small badge ("*n* overrides") whenever any override
  is active; opening the `⋮` overflow menu lists every entry (tier, key,
  reason) — the at-a-glance view of what was bypassed and why.
- The `⋮` menu's **"Hide asserted coverage"** toggle recomputes every
  percentage, bar, and tier column with override-sourced hits excluded, so
  a reader can flip to proven-only numbers. It's never silent: while
  active, the stats-card scope line says so (`· asserted hidden`). The
  tickets page's figures are exact under the toggle and under a
  {ref}`tier pin <coverage-tier-pin>`: a ticket's **Covered** counts its
  owned lines that a counted hit reached (from a selected tier when tiers are
  pinned, and not an asserted one while the toggle is on), **Uncovered** is
  its owned lines minus Covered, and **Line %** is Covered over owned. Each
  tier's column counts the owned lines that tier hit (its real hits only
  while the toggle is on); a tier the pin leaves out keeps its count,
  dimmed. The stats card above the table counts each line once, however
  many tickets own it.
- Once a real recorded run covers a line in a tier, the mark disappears —
  the line is now proven, and the report says so. Two overrides (same or
  different tiers) can cover the same line; each is independently listed
  in the line's provenance.

### Prune signal

When an entry no longer contributes any asserted mark, report generation
logs an info-level line naming the entry so a maintainer can clean up the
file. The message distinguishes the two causes:

```text
override %s (tier %r) is fully aged out — no current line is attributed to
it; prune it from %s (reason: %s)

override %s (tier %r) is fully covered by recorded runs — every line is
proven; prune it from %s (reason: %s)
```

*Fully aged out* means the entry's line set is empty — every line was
rewritten, or (for a ticket entry) superseded past `as_of` — so the
assertion no longer applies to any current code. *Fully covered* means
every line the entry covers already has real recorded coverage in its
tier — the testing was since proven, so the override adds nothing further.
An entry still contributing at least one mark logs nothing.

(coverage-tickets-json)=
## The `tickets.json` Export

`otto cov report --tickets-json PATH` (mirrored on `otto test` as
`--cov-tickets-json PATH`) writes a machine-readable per-ticket coverage
summary with a stable, versioned format, for CI dashboards, ticket-coverage
bots and ad-hoc scripts. (`store.json`, by contrast, is an internal
artifact whose shape may change on any `otto` release.) An example:

```json
{
  "format": 2,
  "generated": "2026-07-26T21:00:00Z",
  "otto_version": "0.8.0",
  "project": "myproduct",
  "traversal": "first-parent",
  "overrides_active": true,
  "thresholds": {"high": 80, "medium": 70},
  "tiers": ["unit", "system", "manual"],
  "totals": {"owned": 17284, "covered": 16240, "uncovered": 1044},
  "tickets": [
    {
      "id": "PROJ-388",
      "url": "https://jira.example.com/browse/PROJ-388",
      "commits": ["a1b2c3d4e5f6..."],
      "lines": {"owned": 97, "covered": 61, "uncovered": 36},
      "per_tier": {"unit": 61, "system": 0, "manual": 0},
      "asserted": {"unit": 0, "system": 0, "manual": 4},
      "files": [
        {
          "path": "src/net/arp.c",
          "owned": 64,
          "covered": 41,
          "missing": [[142, 158], [204, 204], [219, 221]]
        }
      ]
    }
  ]
}
```

Each ticket's `asserted` map counts, per tier, how many of that ticket's
lines are covered in that tier *only* via a {ref}`coverage-overrides`
entry (`tier in line.asserted`) — the same distinction the report UI's
dashed marker draws, exported as numbers. `asserted` counts are additive
to, not subtracted from, `per_tier` — a line counted in `asserted[tier]`
is also counted in `per_tier[tier]`, since it is covered there. The
top-level `overrides_active` flag is `true` whenever an override file is
configured — that is, whenever `.otto/coverage-overrides.toml`
(or the path named by `[coverage.overrides]`) was found and loaded for this
report — regardless of whether it declares any asserted entries at all (a
reattribute-only file is still "active" with an empty `overrides` list) or
whether a declared entry still contributes a mark (see
{ref}`coverage-overrides`'s prune signal).

### Compatibility policy

- **`format` is its own integer, versioned independently of
  `store.json`'s format version** (the versions otto writes are listed in
  `otto.coverage.formats`: `TICKETS_WRITE_VERSIONS` here,
  `STORE_WRITE_VERSIONS` for the store), and changes only when the
  exported shape itself changes.
  **`format` 2** (up from 1) added each ticket's `asserted` map and the
  payload's `overrides_active` flag, and changed the **content** (not the
  shape) of each ticket's `commits` array. v1 (shipped in v0.8.1) listed
  only the commits that currently own an attributed line for that ticket;
  v2 lists **every** commit the first-parent walk visited that named the
  ticket, including a commit whose lines have since been rewritten or
  superseded. Membership is unchanged: a ticket appears in `tickets` only
  when it owns at least one coverable line.
- **Output is deterministic apart from the `generated` timestamp**:
  tickets sorted by `id`, each ticket's `files` sorted by `path`, and
  `missing` ranges ascending. Two reports built from identical coverage
  data at the same `generated` stamp produce byte-identical files, so a
  diff between two regenerations (the timestamp aside) is exactly the
  coverage delta.
- **Every `path` is project-relative POSIX**, never the internal store's
  absolute, machine-specific path — two CI runners with different
  checkout locations emit identical bytes for identical coverage, and an
  external consumer can map a path onto its own checkout without knowing
  anything about the machine that produced the file.
- **`missing` ranges are inclusive `[start, end]` pairs** — `[142, 142]`
  for a single line — the same grouping the tickets page renders.
- **`(uncommitted)` and `(no ticket)` appear as ordinary ticket entries**,
  so the export's `totals` sum the same way the tickets page's stats card
  does.
- **Loud-fails without `[coverage.tickets]` configured, or with a
  configuration that attributed nothing** — exit `1` with a clear cause.
  `otto test --cov-tickets-json` fails this same way *before any test
  runs* when `[coverage.tickets]` isn't configured at all; a git walk that
  ran but matched nothing is only knowable after the run, so that case is
  a warning on the otherwise-successful test run instead, like every
  other `--cov-*` post-run tail.
- **Omitted flag → no file written**, ever — there is no implicit default
  path.
