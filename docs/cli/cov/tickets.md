(coverage-tickets)=
# Per-ticket coverage

*Reference.*

See, for every ticket in your commit history, how much of the code it wrote
is covered and which lines are not, and how to turn that on. To attach a
ticket to a manual capture instead, see {doc}`get`.

![The report's tickets page: one row per ticket, worst-uncovered first,
with owned, covered, and uncovered line counts, a line percentage, and one
column per tier, with PROJ-311 expanded to its missing lines in
lib/ring.c; the stats card for every attributed line sits above and to the
right](../../_static/generated/coverage-tickets.png)

## How it works

otto reads your commit messages for ticket ids and credits every line to the
tickets named by the commit that last touched it. The report's tickets
page, a per-line ticket column on each file page, and the `tickets.json`
export ({ref}`coverage-tickets-json`) all read from that attribution.

Attribution walks `git log --first-parent`, so a line is credited to the
**merge** that brought it to the main line, not the topic-branch commit that
first wrote it. White-space-only edits do not move a line to a new commit
(`-w`), and renames are followed (`-M`). The design is described in
{doc}`../../architecture/subsystems/coverage/attribution`.

The feature is entirely **opt-in**. With no `[coverage.tickets]` table, none
of it runs: no git log walk, no tickets page, no ticket column, no ticket
data in the store or an export. The coverage numbers are exactly the same
either way.

## Configuration

```toml
[coverage.tickets]
pattern = "#(?P<num>[0-9]+)"
url = "https://github.com/acme/widget/issues/{num}"
```

| Field | Meaning |
| --- | --- |
| `pattern` | Required. A Python regular expression, run with `finditer` over each commit's subject and body. Every match is a ticket id. |
| `url` | Optional. A `str.format` template that turns a ticket id into a link to your tracker. |

**The ticket id is the whole match**, not a named group: a commit that says
`Fixes #1204` shows `#1204` in the report, exactly as the commit wrote it.

**`url` is formatted with `pattern`'s named groups**, plus `{0}` for the whole
match, so a link can use only part of the id. The GitHub example above links
`#1204` to `.../issues/1204` through the named group `num`. For Jira, where
the id carries no punctuation to strip, the whole match is enough:

```toml
[coverage.tickets]
pattern = "[A-Z]{2,10}-[0-9]+"
url = "https://jira.example.com/browse/{0}"
```

A commit naming several ids (`Fixes #101, relates to #205`) credits its lines
to **all** of them ({ref}`coverage-tickets-overlap`).

Both fields are checked **when settings load**, never while rendering:
`pattern` must compile, and every field `url` references must be a named
group of `pattern` (or `0`). A template naming a group the pattern does not
define is a settings error, not a blank link discovered later.

Two extra rows keep every attributed line on the tickets page and in
`tickets.json`:

- **`(uncommitted)`**: working-tree lines not committed yet.
- **`(no ticket)`**: lines whose commit matched `pattern` nowhere.

## Use it

With `[coverage.tickets]` set, every report has a **Tickets** page
(`#/tickets`): one row per ticket, worst-covered first, with owned, covered
and uncovered line counts, a line percentage and one column per tier.
Expanding a row lists its missing lines by file. Pinning a ticket narrows the
whole report to the lines it owns ({ref}`coverage-report-output`).

To get the same data as JSON, add `--tickets-json`:

```console
$ otto --lab my_lab cov report run_output/ --dir ./cov_report --tickets-json ./tickets.json
$ otto --lab my_lab test --cov-tickets-json ./tickets.json TestMyDevice
```

(coverage-tickets-overlap)=
## Overlapping tickets

**A ticket's lines are not a partition of the project.** A commit naming
several tickets credits its lines to all of them, so two tickets can, and
often do, claim the same line. The tickets page says so under its table:
rows overlap and do not add up to the stats card above them, which counts
each attributed line once however many tickets claim it. The same holds for
`tickets.json`: adding every ticket's `lines.owned` can exceed the top-level
`totals.owned`.

(coverage-overrides)=
## Manual-testing overrides

Two related, opt-in features live in one hand-edited file:

- **Asserted manual coverage**: "the work of this ticket or commit was tested
  by hand, before otto could record it; count it."
- **Ticket reattribution**: "this commit's message named the wrong ticket;
  fix it everywhere."

Both build on ticket attribution, so both require `[coverage.tickets]`. With
no override file, and no `[coverage.overrides]` key, neither runs.

The file is a commented TOML record, reviewed like any other change. Its
default location is `.otto/coverage-overrides.toml`, next to `settings.toml`,
versioned with the project. To put it elsewhere:

```toml
# settings.toml
[coverage.overrides]
file = "somewhere-else/coverage-overrides.toml"   # relative to the project root
```

A configured path that does not exist is a load error; only a missing
*default* file is silently ignored.

### File format

Each top-level table name is a manual-kind tier (any tier declared
`kind = "manual"` under `[coverage.tiers]`), or the reserved
`[[reattribute]]`:

```toml
# Manual-test record for the 3.x line. See the release sign-off docs.

[[bench]]                          # table name = the manual tier it credits
ticket = "PROJ-412"
as_of = "a1b2c3d4e5"               # required for ticket entries
reason = "Full regression on bench rig 2, 2024-11 release sign-off"

[[bench]]
commit = "deadbeef1234"            # commit entries take no as_of: the commit is the bound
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

| Entry | Keys |
| --- | --- |
| Asserted, by ticket | `ticket`, `as_of` (a commit), `reason` |
| Asserted, by commit | `commit`, `reason` |
| `[[reattribute]]` | `commit`, `tickets` (a list), `reason` |

### Validation

Every rule below fails the load with a named error; nothing is rendered
around a broken file:

- Every top-level table name is `reattribute` or a tier declared under
  `[coverage.tiers]` **with `kind = "manual"`**. A misspelled, non-manual or
  undeclared tier is an error, and so is a manual tier literally named
  `reattribute` (the name is reserved).
- Each asserted entry has **exactly one** of `ticket` and `commit`, and a
  non-empty `reason`.
- A `ticket` entry requires `as_of`; a `commit` entry must not have one.
- Every commit (`commit`, `as_of`) must resolve in the project's repository.
  Abbreviated hashes are accepted when unambiguous.
- A ticket entry's id must appear in at least one commit at or before its
  `as_of`. Owning no *current* lines is fine (that is full aging, below);
  never having appeared at all is a typo and fails.
- A `[[reattribute]]` entry has `commit`, `tickets` (a list; **an empty list
  is allowed** and moves the commit's lines to `(no ticket)`, for a commit
  that should never have named a ticket) and a non-empty `reason`.
- Unknown keys in any entry are errors.
- **An override file requires `[coverage.tickets]`.** A file without that
  table is an error, not a silent no-op.

### What the entries do

**Reattribution applies first.** It replaces a commit's parsed ticket ids
with the entry's `tickets` before anything else runs, so every consumer (the
tickets page, the file page's ticket column, ticket pins, `tickets.json`, and
asserted entries keyed on the corrected ticket) sees the corrected ids.

**An asserted entry covers the lines currently attributed** to its `commit`,
or to its `ticket` restricted to that ticket's commits **at or before
`as_of`** in the first-parent walk.

Attribution is live, so the `as_of` bound is what keeps a later commit under
an old ticket from inheriting the entry's coverage. A commit entry needs no
bound: the commit it names already is one.

**Aging follows the content, not the author.** A line that is later rewritten
moves, by ordinary attribution, to the newer commit, and drops out of the
entry's lines by itself. White-space-only edits do not move a line, so they
do not shed asserted coverage either.

### How asserted coverage is shown

![main.c's first rows: line 1's solid bench hit count, and on the next
row line 2's hollow asserted marker, with line 2 expanded to its override entry's key
and reason](../../_static/generated/coverage-asserted.png)

Asserted coverage is never mistaken for a recorded run:

- A line covered only by an override shows a hollow, dashed tier marker
  instead of the solid "proven" marker, and the file page's expander shows
  the entry's `reason` and key.
- The app bar shows a badge, "*n* overrides", whenever an override is active.
  The **⋮** menu lists every entry (tier, key, reason): what was bypassed and
  why, at a glance.
- The **⋮** menu's **Hide asserted coverage** toggle recomputes every
  percentage, bar and tier column without override hits, so a reader can see
  proven-only numbers. While it is on, the stats card says so
  (`· asserted hidden`), and the tickets page's figures show "—" instead of a
  recomputed number.
- Once a real recorded run covers a line in a tier, the mark disappears: the
  line is now proven. Two overrides can cover the same line, in the same tier
  or in different ones; each is listed in the line's provenance.

### When to prune an entry

When an entry no longer contributes any asserted mark, report generation logs
an INFO line naming it, so you can clean up the file. The message tells the
two causes apart:

```text
override <key> (tier '<tier>') is fully aged out — no current line is attributed to it; prune it from <file> (reason: <reason>)
override <key> (tier '<tier>') is fully covered by recorded runs — every line is proven; prune it from <file> (reason: <reason>)
```

*Fully aged out* means the entry owns no line any more: every line was
rewritten or, for a ticket entry, superseded past `as_of`. *Fully covered*
means every line the entry covers already has real recorded coverage in its
tier: the testing has since been proven, so the override adds nothing. An
entry still contributing at least one mark logs nothing.

(coverage-tickets-json)=
## The `tickets.json` export

`otto cov report --tickets-json PATH`, and `--cov-tickets-json PATH` on
`otto test`, write a machine-readable per-ticket summary with a stable,
versioned format, for CI dashboards, ticket-coverage bots and scripts. Unlike
`store.json` ({doc}`store`), which follows the report's needs, this export
changes only by a deliberate format version.

An export from a project with two tiers, one ticket and one uncovered line:

```json
{
  "format": 2,
  "generated": "2026-12-07T04:35:29Z",
  "otto_version": "%OTTO_VERSION%",
  "project": "Coverage Report",
  "traversal": "first-parent",
  "overrides_active": false,
  "thresholds": {"high": 90.0, "medium": 75.0},
  "tiers": ["system", "manual"],
  "totals": {"owned": 4, "covered": 3, "uncovered": 1},
  "tickets": [
    {
      "id": "PROJ-101",
      "url": "https://jira.example.com/browse/PROJ-101",
      "commits": ["4bfc85ea4b8f961434d03321ffbb7641f3188360"],
      "lines": {"owned": 4, "covered": 3, "uncovered": 1},
      "per_tier": {"system": 0, "manual": 3},
      "asserted": {"system": 0, "manual": 0},
      "files": [
        {"path": "src/add.c", "owned": 4, "covered": 3, "missing": [[5, 5]]}
      ]
    }
  ]
}
```

| Key | Contents |
| --- | --- |
| `format` | The export's version, `2`. |
| `generated` | When the file was written, in UTC. |
| `otto_version` | The otto that wrote it. |
| `project` | The report title (`--report-title`, default `Coverage Report`). |
| `traversal` | How commits were walked: `first-parent`. |
| `overrides_active` | `true` whenever an override file is configured and loaded, whether or not it declares asserted entries, and whether or not they still contribute a mark. |
| `thresholds` | The `[coverage.report]` color cutoffs. |
| `tiers` | The tiers, in precedence order. |
| `totals` | Owned, covered and uncovered lines over every attributed line, each counted once. |
| `tickets` | One entry per ticket that owns at least one coverable line. |

Each ticket entry has `id`, `url` (`null` without a `url` template),
`commits` (every commit the first-parent walk visited that named the ticket),
`lines`, `per_tier` (covered lines per tier), `asserted` and `files` (each
with `path`, `owned`, `covered` and `missing` line ranges).

A ticket's `asserted` map counts, per tier, how many of its lines are covered
in that tier *only* through an override entry ({ref}`coverage-overrides`):
the same distinction the report's dashed marker draws, as numbers. `asserted`
adds to `per_tier`, it does not subtract from it: a line counted in
`asserted[tier]` is also counted in `per_tier[tier]`, since it is covered
there.

A short script that lists the worst-covered tickets:

```python
import json

export = json.load(open("tickets.json"))
for ticket in sorted(export["tickets"], key=lambda t: -t["lines"]["uncovered"])[:5]:
    lines = ticket["lines"]
    print(f'{ticket["id"]}: {lines["uncovered"]} of {lines["owned"]} lines uncovered')
```

### Compatibility

- **`format` is its own number**, independent of `store.json`'s, and changes
  only when the exported shape changes. Format `2`, up from `1`, added each
  ticket's `asserted` map and the top-level `overrides_active` flag, and
  changed the **content** (not the shape) of each ticket's `commits`. Format
  `1` (shipped in v0.8.1) listed only the commits that currently own an
  attributed line for the ticket; format `2` lists **every** commit the walk
  visited that named it, including one whose lines were since rewritten. A
  ticket still appears in `tickets` only when it owns at least one coverable
  line.
- **The output is deterministic apart from `generated`.** Tickets are sorted
  by `id`, each ticket's `files` by `path`, and `missing` ranges ascend. Two
  exports of identical coverage with the same `generated` stamp are
  byte-identical, so a diff between two exports, the timestamp aside, is
  exactly the coverage change.
- **Every `path` is project-relative POSIX**, never an absolute,
  machine-specific path. Two CI runners with different checkout locations
  write identical bytes for identical coverage, and a consumer can map a path
  onto its own checkout.
- **`missing` ranges are inclusive `[start, end]` pairs**: `[142, 142]` for a
  single line, the same grouping the tickets page shows.
- **`(uncommitted)` and `(no ticket)` are ordinary entries**, so the export's
  `totals` add up the way the tickets page's stats card does.
- **It fails loudly without ticket data.** Without `[coverage.tickets]`, or
  with a configuration that attributed nothing, `otto cov report` exits `1`
  with the cause:

  ```text
  ERROR    no ticket data in this report — [coverage.tickets] must be configured for --tickets-json
  ```

  `otto test --cov-tickets-json` fails the same way *before any test runs*
  when `[coverage.tickets]` is not configured at all. A walk that ran but
  matched nothing is only known after the run, so there it is a warning on
  the otherwise successful run, like every other `--cov-*` step after the run.
- **No flag, no file.** There is no default path.

## See also

- {doc}`report`: the tickets page and ticket pins.
- {doc}`store`: the full report data, `tickets` table included.
- {doc}`get`: attach a ticket to a capture with `--ticket`.
