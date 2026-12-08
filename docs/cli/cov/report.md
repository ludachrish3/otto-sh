# otto cov report

*Reference.*

Build the HTML coverage report from every tier's data: end-to-end captures,
unit counters from your build tree and the committed manual store. To fetch
captures from the lab's hosts first, see {doc}`get`.

## Synopsis

```text
Usage: otto cov report [OPTIONS] [output_dirs]...

Generate a coverage report from otto test --cov output directories.
```

```console
$ otto --lab my_lab cov report [OUTPUT_DIRS]... [--dir PATH] [--overwrite-dir] \
    [--report-title STR] [--tier NAME=PATH]... [--prefix PATH] [--tickets-json PATH]
```

The report is a directory of static files. Open its `index.html` in a browser,
straight from disk; nothing needs serving ({ref}`coverage-report-output`).

`otto cov report` reads files only and contacts no host, but it still runs
under a lab: pass `--lab` (or set `OTTO_LAB`). The unit tier reads the lab's
products to decide which sources count ({ref}`coverage-unit-filter`).

## Arguments and options

| Argument or option | Type | Default | Description |
| --- | --- | --- | --- |
| `OUTPUT_DIRS` | paths, any number | none | Output directories of `otto test --cov` or `otto cov get` runs, each holding a `cov/` subdirectory. Give several to stitch their coverage into one report. With none, the report is built from the committed manual store and any unit tiers alone. |
| `--dir`, `-d` | path | `cov_report/` under {ref}`this invocation's output directory <invocation-output-directory>` | Where to write the report. |
| `--overwrite-dir` | flag | off | Allow `--dir` to clear an existing, non-empty directory. Without it, a non-empty `--dir` is refused. |
| `--report-title` | string | `Coverage Report` | Title shown in the report's header. Also the `project` field of `--tickets-json`. |
| `--tier` | `NAME=PATH`, repeatable | none: the configured tiers are reported | Report an lcov tracefile as a tier. The order of the flags is the precedence order, first highest. Given at all, `--tier` replaces the settings tiers and reports tracefiles alone ({ref}`coverage-tier-name-path`). |
| `--prefix` | path | none | Strip this leading directory from the file paths the report shows, like `genhtml --prefix`. Display only; files outside the prefix display unchanged. |
| `--tickets-json` | path | not written | Also write the machine-readable per-ticket summary to this path ({ref}`coverage-tickets-json`). Requires `[coverage.tickets]` to have attributed at least one ticket. |
| `-h`, `--help` | flag | | Show the help and exit. |

## Examples

Report one test run into a directory of your choice:

```console
$ otto --lab my_lab cov report path/to/run_output/ --dir ./my_report
```

Stitch several runs into one report, replacing a report already there:

```console
$ otto --lab my_lab cov report run1/ run2/ run3/ --dir ./combined --overwrite-dir
```

Report the committed manual captures alone (no run directory), and write the
per-ticket summary beside the report. This project sets a floor of 95 %, so
the command writes everything and then fails:

```console
$ otto --lab example_lab cov report --dir ./cov_report --tickets-json ./tickets.json
INFO     === Rendering coverage report ===
INFO     Report written to /home/me/proj/cov_report/index.html
INFO     Done. Report: /home/me/proj/cov_report/index.html
INFO     Sources: manual — 1 manual capture(s)
INFO     Coverage: 75.0% overall (1 files)
INFO     Report: /home/me/proj/cov_report/index.html
INFO     Ticket export: ./tickets.json
ERROR    coverage 75.0% is below the floor of 95% ([coverage.report] fail_under)
```

Report an lcov tracefile someone else produced, with no git and no settings
involved, and shorten the paths it shows:

```console
$ otto --lab example_lab cov report --tier unit=u.info --dir ./r2 --prefix /home/me/proj
INFO     Loading u.info as unit coverage
INFO     Loaded 1 files from u.info
INFO     === Rendering coverage report ===
INFO     Report written to /home/me/r2/index.html
INFO     Done. Report: /home/me/r2/index.html
INFO     Sources: unit — 1 tracefile(s)
INFO     Coverage: 100.0% overall (1 files)
INFO     Report: /home/me/r2/index.html
```

Two tracefiles as two tiers, under a custom title:

```console
$ otto --lab example_lab cov report --tier unit=m.info --tier manual=u.info \
    --dir ./r3 --report-title "Nightly"
INFO     Loading m.info as unit coverage
INFO     Loaded 1 files from m.info
INFO     Loading u.info as manual coverage
INFO     Loaded 1 files from u.info
INFO     === Rendering coverage report ===
INFO     Report written to /home/me/r3/index.html
INFO     Done. Report: /home/me/r3/index.html
INFO     Sources: unit — 1 tracefile(s); manual — 1 tracefile(s)
INFO     Coverage: 100.0% overall (1 files)
INFO     Report: /home/me/r3/index.html
```

Every lab-bound command also ends with `Output directory: <path>`, this
invocation's own directory; it is left out of the examples above.

::::{md-tab-set}
:::{md-tab-item} CLI
```console
$ otto --lab my_lab cov report path/to/run_output/ --dir ./my_report --overwrite-dir
```
:::
:::{md-tab-item} Python
```python
import asyncio
from pathlib import Path

import otto
from otto.coverage import resolve_report_inputs, run_coverage_report


async def main() -> None:
    async with otto.open_context(lab="my_lab") as ctx:
        inputs = resolve_report_inputs(ctx.unscoped.projects)
        store = await run_coverage_report(
            [Path("path/to/run_output/cov")],
            output_dir=Path("./my_report"),
            inputs=inputs,
            overwrite=True,
        )
        print(f"{store.overall_pct():.1f}% overall ({store.file_count()} files)")


asyncio.run(main())
```
:::
::::

`run_coverage_report` takes the `cov/` directories themselves, not the run
directories that hold them. It applies the same inputs, refusals and
rendering as the command, but leaves the empty-report, `fail_under` and
`--tickets-json` checks to you. See {doc}`../../extend/python-library`.

## What goes into a report

`otto cov report` assembles one store from every source it can find.

**1. End-to-end captures**, from each `OUTPUT_DIRS` entry's
`cov/<host_id>/<product>/` directories ({ref}`the run tree <run-tree>`).
Each product directory is in one of three states
({ref}`coverage-run-tree-product`):

- **Captured.** Its `capture.json` loads as one run carrying its host and
  product, subject to the commit rule ({ref}`coverage-capture-commit`).
- **Failed.** It holds a `capture.failed`. Every failed product is named in
  one warning line, with the path of each `capture.failed` that holds its
  reason, and the report goes on without it. It is not retried here: fix the
  cause and run `otto cov get` again.
- **Not yet captured.** It holds `.gcda` files but neither marker, because
  collection stopped before its capture. The report captures it now, with the
  same code as collection and the tier and commit that collection recorded in
  the run's `.otto_cov_meta.json`. A run directory that records no tier or
  commit is refused by name (exit `2`); otto never guesses them or anchors
  them to the current `HEAD`. A capture that fails here is written as
  `capture.failed` and named in the same warning.

A product directory with no `.gcda` and neither marker has nothing to capture
and is skipped. A host directory that holds `.gcda` or a `capture.json`
directly, with no product level (the layout of older otto releases), is
refused by name rather than misread as a product. Collect it again with this
version of otto.

**2. Unit counters**, swept fresh from the current build tree for each
`unit`-kind tier's `products` views ({ref}`coverage-unit-filter`). For a
`docker_image` product named by reference, this scans the product's container
(running or stopped), or its image when there is no container, for its
binaries. That scan can take up to its 540-second limit.

**3. The manual store**: every capture committed under the project's
`.otto/coverage/manual/` ({ref}`coverage-tier-kinds`), loaded automatically,
with the validity pass applied ({ref}`coverage-validity`).

Once the report is written, one log line names what each tier was built from,
for example:

```text
Sources: system — 3 capture(s) from 2 run dir(s), 1 manual capture(s); unit — 1 product view(s)
```

It counts what the report used, not what it was given: a manual capture that
a newer one supersedes ({ref}`coverage-supersede`), a run directory's copy of
a committed manual capture (counted once, as manual) and a missing `--tier`
tracefile are not counted. It reads each run's `source` and `run_dir` from
the store ({ref}`coverage-store-json`). `otto test --cov-report` logs the
same line.

(coverage-report-errors)=
## Exit codes and errors

| Exit | When |
| --- | --- |
| `0` | The report was written and no floor failed. |
| `1` | No coverage data anywhere; a capture taken at another commit; a product rebuilt since its counters were collected; a gcov that cannot read the data, or is missing; not a git repository; a malformed committed manual capture; a gcov failure; a `--tickets-json` with no ticket data; overall coverage below `[coverage.report] fail_under`. |
| `2` | A usage error, refused before `--dir` is cleared or created (listed below). |

The usage errors are:

- a run directory that does not exist;
- run directories when no `[coverage]` table names the project root (their
  captures are anchored to its commits);
- run directories given together with `--tier`, which reports tracefiles
  alone;
- a run directory whose `.otto_cov_meta.json` was written by an older otto (an
  old key, or a missing one), or one with products not yet captured whose
  metadata is missing, so there is no recorded tier and commit to capture them
  with;
- a bad `--tier`: malformed, a tier with no path, or a repeated name;
- a `--dir` that cannot be used: none given and no per-invocation directory,
  or not empty without `--overwrite-dir`.

Real messages:

```console
$ otto --lab example_lab cov report /tmp/nonexistent --dir ./r4
Usage: otto cov report [OPTIONS] [output_dirs]...
Try 'otto cov report -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for OUTPUT_DIRS: output directory does not exist: /tmp/nonexistent                 │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

```console
$ otto --lab example_lab cov report --tier unit=u.info --dir ./r2
Usage: otto cov report [OPTIONS] [output_dirs]...
Try 'otto cov report -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value: --dir target /home/me/r2 is not empty; pass --overwrite-dir to clear it.          │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

```console
$ otto --lab example_lab cov report --tier unit --dir ./r4
Usage: otto cov report [OPTIONS] [output_dirs]...
Try 'otto cov report -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for --tier: Tier 'unit' has no tracefile: every --tier needs NAME=PATH             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```

Other `--tier` mistakes read `missing path after '=': 'unit='`,
`missing tier name: '=x.info'` and `Duplicate tier name: 'a'`.

A report with no data at all still writes its (empty) directory, then fails,
naming every location it searched:

```console
$ otto --lab example_lab cov report --dir ./r1
INFO     === Rendering coverage report ===
INFO     Report written to /home/me/r1/index.html
INFO     Done. Report: /home/me/r1/index.html
INFO     Sources: none
ERROR    no coverage data found in: the given inputs
```

With run directories or a `[coverage]` project root, the list names each
run's `cov/` directory and the project's `.otto/coverage/manual`. A
`--tickets-json` request with no attribution behind it fails after the report
is written:

```text
ERROR    no ticket data in this report — [coverage.tickets] must be configured for --tickets-json
```

Outside a git repository, a report that reads settings fails with
`not a git repository — base_commit-anchored capture features unavailable;
use --tier NAME=PATH`.

(coverage-report-stale-builds)=
## Stale builds and moved commits

Two errors keep a report from showing data it cannot read honestly. The first
is about the **build**, the second about the **commit**.

### "Coverage data does not match the current product build"

gcov writes a build stamp into both the `.gcno` notes files (at compile time)
and the `.gcda` data files (at run time). Raw counters are only meaningful
against the exact build that produced them. otto pairs each fetched `.gcda`
with its `.gcno` when it **captures** a product, during `otto cov get` or at
the end of `otto test --cov` ({ref}`coverage-build-requirement`). If the
product was rebuilt in between, the stamps disagree, and otto raises a
`CoverageDataMismatchError` that explains the cause instead of dumping raw
gcov output:

```text
Coverage data does not match the current product build: each .gcda data file
below cannot be decoded against its .gcno notes file. Counters are only
meaningful against the exact build that produced them, and the usual cause is
a product rebuilt after it was deployed. Restore the build that ran and run
`otto cov get` again, or redeploy the current build and re-run the tests
(`otto test --cov`).
```

Below it, the error names the product, both files and the reason: a
different build stamp, a different format version (another compiler
generation), changed function checksums (clang), or a header too short to
read. The product is marked failed (`capture.failed`) and keeps its counters
on the host; the other products capture normally.
{ref}`coverage-gcc-stamp-guard` helps you choose between the two remedies.

Once a `capture.json` exists, the build tree no longer matters: a capture
holds parsed hits, not raw counters. So **reporting a captured run directory
is immune to rebuilds**: recompiling the product between collection and
`otto cov report` changes nothing. Only a product directory that is *not yet
captured* is paired at report time, against the build tree as it is then. A
rebuild in between fails that product with the error above: it gets a
`capture.failed`, is named in the failed-products warning with the error
printed beneath it, and the report goes on without it. A product whose
`capture.failed` an earlier run wrote is named by its path only; that run
printed the error.

You can catch the shipping version of this mistake (deploying a binary, then
rebuilding the local tree it will be decoded against) in the build itself,
before any test time is spent:

- the {ref}`.gcno stamp guard <coverage-gcc-stamp-guard>` for GCC products
  (`otto cov check-stamp`);
- its {ref}`embedded flavor <coverage-embedded-stamp-guard>`
  (`otto cov embedded-gcov finish`);
- the {ref}`clang differences <coverage-clang-stale-deploys>`: a clang
  stale deploy is silent at the toolchain level, so otto checks the file
  pairing structurally during collection instead.

(coverage-capture-commit)=
### "The e2e capture … was taken at commit A, but the tree is at B"

A capture's line numbers mean the lines of the commit it was taken at, so an
end-to-end capture's `base_commit` must equal the tree's current `HEAD`. A
capture taken at a different commit (the tree moved on since collection)
fails the report with a `CaptureCommitError` naming the capture and both
commits, and exits `1`:

```text
The e2e capture /path/to/output/cov/test1/myapp/capture.json was taken at
commit 3f2a9c1d0b7e, but the tree is at 8e41b07a2c95. Coverage is reported
against the commit it was taken at: check that commit out (`git checkout
3f2a9c1d0b7e`) and report again, or re-run `otto test --cov` at the current
commit.
```

Nothing was rebuilt, so the stamp error's advice does not apply. Check out the
capture's commit and report again, or collect fresh coverage at the current
commit:

```console
$ git checkout 3f2a9c1d0b7e
$ otto --lab my_lab cov report path/to/run_output/ --dir ./cov_report
$ git checkout -
```

A product directory not yet captured is held to the same rule: its recorded
commit must be the tree's `HEAD`. Both checks run before the report writes
anything, so with `--overwrite-dir` a refused report leaves the previous one
in `--dir` untouched.

This is why the order of a session matters when you also commit manual
captures: commit them before the end-to-end run, never between the run and
its report ({doc}`three-tiers`).

(coverage-report-dirty)=
### A dirty tree at report time

A working tree that is merely **dirty** at report time (the same `HEAD`,
with uncommitted edits or untracked files) does not fail. The end-to-end
capture's hits are remapped from committed line numbers onto the current
tree, with a warning, and hits on locally modified lines are left out rather
than shown on the wrong line. It is the report-time mirror of the
{ref}`remap at retrieval <coverage-dirty-remap>`.

(coverage-tier-name-path)=
## Report tracefiles with `--tier NAME=PATH`

`--tier NAME=PATH` reports lcov tracefiles directly, without git and without
your settings. Use it for data otto's own collection does not produce (a
`.info` file from another tool or CI system) or to build a report outside a
git repository. Retrieval and the validity pass both need git; this flag does
not.

When any `--tier` flag is given, `otto cov report` **reports the named
tracefiles and nothing else**: the settings tiers, the manual store, unit
harvesting, the `fail_under` floor and ticket attribution are all skipped,
and the default color cutoffs (80 and 70) apply.
Run directories given together with `--tier` are refused (exit `2`).

- `NAME` is a free-form label; `PATH` is an lcov `.info` tracefile.
- Every `--tier` needs its `=PATH`; a tier without one, and a repeated name,
  are refused.
- Each tracefile becomes one run that records its tier only. It names no
  host, no product and no commit, because a tracefile someone else produced
  carries none of them.
- Flag order is precedence order: the first flag is the highest-precedence
  tier and wins the row coloring when several tiers hit the same line.

```console
$ otto --lab my_lab cov report \
    --tier unit=u.info \
    --tier integration=i.info \
    --tier manual=m.info \
    --dir ./cov_report
```

This produces a three-tier report with the precedence `unit`, `integration`,
`manual`. A line hit only by the manual tier is colored manual; a line hit by
all three is colored unit. The summary and the file tables grow one column
per tier, in the same left-to-right order.

(coverage-colors)=
## Colors and legend

![The coverage key from the ⋮ menu: each tier's color, the four line
states, and the three branch-pill
states](../../_static/generated/coverage-legend.png)

Each tier renders in its configured `color`: a CSS color name or `#RRGGBB`
hex, checked when settings load, so an invalid value is a settings error
rather than a surprise at report time. A tier that sets no `color` gets the
default for its `kind`:

| Kind | Default color |
| --- | --- |
| `e2e` | green |
| `unit` | yellow |
| `manual` | orange |

Line **states**, as opposed to tiers, use fixed colors:

| State | Color | Meaning |
| --- | --- | --- |
| uncovered | light red (`#f4a9a8`) | No tier hit the line. |
| excluded | grey | An exclusion rule removed the line ({doc}`exclusions`). |
| stale | violet | Only manual evidence covered the line, and the code changed since ({ref}`coverage-validity`). |
| aging | tan | The winning evidence is valid manual data older than its tier's `max_age`: a faded manual orange. |

Each annotated source line resolves to exactly one color, in this order:

1. **excluded**, which always wins;
2. the color of the highest-precedence **tier** with valid evidence on the
   line;
3. **aging**;
4. **stale**;
5. **uncovered**.

A **legend** mapping every tier and state to its color is always one click
away, in the app bar's **⋮** menu on every page.

(coverage-report-output)=
## Output

`otto cov report` writes a self-contained **single-page app** into the
`--dir` directory (by default `cov_report/` under
{ref}`this invocation's output directory <invocation-output-directory>`).
There is no build step and nothing to serve: open `index.html` straight from
disk (`file://`), or publish the directory on any static host or CI
artifact browser. The report opens on the root directory page
(`#/coverage`). Routes are **hash-based** (`#/coverage/...`, `#/runs`), so
deep links work the same from disk, from a CI job's artifacts and from a
GitLab Pages subpath at any depth, with no server rewrite rule.

```text
cov_report/
├── index.html      the report; open it in a browser
├── store.json      the report's data, for other tools
└── ...             the report's assets
```

### Pages and views

- **Directory pages** (`#/coverage`, `#/coverage/<dir>`): a tree from the
  current node down, one row per child directory or file, with per-directory
  **rollups**: hits and totals, line and branch percentages colored by the
  {doc}`thresholds`, one column per tier, and badges counting stale, aging
  and excluded lines. Every column sorts. The root page also shows a collapsed
  **Runs & captures** summary; the full table is at `#/runs`.
- **File pages** (`#/coverage/<file>`): annotated source with per-tier hit
  columns (the **Columns** menu chooses which show, see
  {ref}`coverage-report-columns`), branch pills (taken, not taken,
  unreachable), one row color per line by {ref}`coverage-colors`, and a
  per-line **runs** list ({ref}`coverage-runs`) naming every run that hit
  the line, with revoked and aging credit marked. otto reads source files as
  bytes and guesses no encoding: valid UTF-8 shows as written, and any other
  byte shows as an escape such as `\x93`.

  ![Annotated source: per-tier hit columns, winner-take-all row tinting,
  branch pills, and two lines' run drilldowns open — line 3's two runs with
  their hosts and hit counts, and line 6's smoke-old run tagged
  revoked](../../_static/generated/coverage-file.png)

- **Code search**: press <kbd>Ctrl</kbd>+<kbd>K</kbd> (<kbd>⌘</kbd>+<kbd>K</kbd>
  on macOS) or click the search box in the app bar. It searches every source
  file in the report for a substring, grouped by file. The **Regex** chip
  switches to JavaScript regular expressions, and **Uncovered only** keeps
  just the lines no tier hit; both start off and are remembered. A query with
  no uppercase letter ignores case; any uppercase letter makes it exact. Type
  `@name` to jump to a function definition instead (from the compiler's own
  `FN:` records; C++ names appear as gcov reported them). <kbd>Enter</kbd> opens
  the file with the line in view and every match highlighted;
  <kbd>Ctrl</kbd>+<kbd>Enter</kbd> keeps the palette open so you can step
  through results. The query rides along in the link (`?q=`), so a result is
  shareable, and a pinned ticket narrows the search to the files it touched.

  ![The search palette: matches grouped by file, the Regex and
  Uncovered-only chips, and the total-count footer](../../_static/generated/coverage-search.png)

- **Runs page** (`#/runs`): one row per `<host>/<product>` context, labeled
  as {ref}`coverage-runs` describes, each expandable to its per-host line
  counts. Filter by tier, by product, or by free text over label, host,
  ticket, board and product. Branch hits are recorded per line, not per line
  and run, so a run's branch contribution reads "not tracked per-run".

  ![Runs & contexts page: tier and product filter chips, one row per
  `<host>/<product>` context, and router-a/firmware expanded to its capture
  metadata, per-host lines, and top
  files](../../_static/generated/coverage-runs.png)

- **Tickets page** (`#/tickets`): present only when `[coverage.tickets]` is
  configured ({doc}`tickets`). One row per ticket, worst-covered first, with
  owned, covered and uncovered line counts, a line percentage, one column per
  tier and a pin control; every column sorts. Expanding a row lists its
  missing lines, grouped by file as ranges, each linking into the annotated
  source.

### Focusing the report

Three kinds of pin narrow every number in the report. Each is stored in the
link, so a focused view can be bookmarked and shared, and each persists per
report in the browser's `localStorage`.

- **Context focus** (`?ctx=<run-label>`): pin a run's context from its row on
  the runs page, or from the app bar's **⋮** menu (which also holds the
  keyboard shortcuts and the color key). Every statistic, percentage and file
  tint recomputes to that run's coverage alone; everything else reads as
  uncovered. Branch cells show "—" while a context is pinned, because focus
  filters line statistics only.

  ![main.c with the router-a/firmware context pinned: the focus chip in the
  app bar, the stats card scoped to that context, and every instrumented
  line router-a/firmware did not hit reading
  uncovered](../../_static/generated/coverage-context-focus.png)

- **Product focus** (`?product=<name>`): pin a product from the chip row on
  the runs page or from the **⋮** menu. Only runs tagged with that product
  count, so one pin answers "how much of this code did *this* product prove?"
  across every page, whatever host or tier produced the evidence. The control
  appears only when the report has products to pin; a report whose runs name
  no product (only `--tier` tracefiles) shows none.

  A product, unlike a context, **spans tiers**: an `agent` pin gathers that
  product's end-to-end captures and its unit views alike. So a product pin on
  its own has no tier color to lend: file rows tint neutral and the per-tier
  columns read "—". Pin a context as well to get the per-tier breakdown back.
  A context and a product together read as `nightly · agent` and intersect.

  ![The directory page with the agent product pinned: lib/ holds all of
  that product's evidence and product/ none, and the per-tier columns read
  `—`](../../_static/generated/coverage-product-focus.png)

- **Ticket context** (`?ticket=<id>`): pin a ticket from its row on the
  tickets page, or from the ticket search box in the app bar (press
  <kbd>/</kbd> to jump to it). Unlike a context pin, which dims code, a
  ticket pin **hides** the files and directories the ticket never touched,
  and every remaining percentage, the per-tier rows included, recomputes over
  that ticket's lines alone. A row above the tree counts what was hidden. The
  file page keeps the opposite rule: it **dims**, never hides, a line the
  ticket does not own.

  A ticket pin combines with a context pin (`?ticket=<id>&ctx=<label>`) to show
  this ticket's lines as proven by that run, and with a product pin, where
  the ticket keeps the denominator and the product narrows the numerator.
  Where a pair is too fine to answer honestly, the cell shows nothing rather
  than guessing.

  ![A pinned ticket at the directory page: utils.c's row is hidden (it
  owns none of the ticket's lines), the stats card is scoped to the
  ticket, and the line under the tree counts what was
  hidden](../../_static/generated/coverage-ticket-context.png)

### `store.json`

`store.json` is written beside the report with the same data: validity
states, colors, runs, tickets, each file's excluded lines, and its functions
with per-tier hits. It is the data contract for tools built on a report
without touching otto's pipeline; its schema is {ref}`coverage-store-json`.
The per-ticket `tickets.json` ({ref}`coverage-tickets-json`) is a separate,
stable export for tools otto does not control.

(coverage-report-columns)=
### Choosing the source view's columns

A file page's **Columns** button opens a menu that chooses which columns the
annotated source shows. It is on file pages only; the directory tree and the
runs table do not change.

- **Show columns**: **Tickets**, **Line numbers**, **Branches** and **Hit
  counts**, each a checkbox. **Tickets** appears only on files with ticket
  attribution.
- **Hit counts as**: **Per tier** shows one count per tier; **Total** shows
  one **Hits** column.
- **Reset columns** drops every choice you made and returns to the defaults.

**Defaults follow the window width.** At 820 px wide and up, every column
shows, with a hit count per tier. Below 820 px the page shows line numbers,
the hit counts and the source, with **Tickets** and **Branches** off; in a
report with more than one tier, the hit counts are one **Hits** total column.
A row's color already tells you whether and how a line is covered, so the
narrow default spends the width on the source.

**Total** adds the line's per-tier counts into one number. It carries the
dashed *asserted* marker ({ref}`coverage-overrides`) only when every tier
that contributes hits to the line is covered by an override alone; a line
with any recorded run in the sum shows a plain count. A report with a single
tier always shows **Per tier**, and the **Per tier** / **Total** choice is
greyed out.

**Your choices last for the open report.** Each setting you change holds on
every file page of that report and across window resizes, until **Reset
columns**; a setting you have not changed keeps following the window width.
Turning **Hit counts** off keeps whichever mode was in effect, and that mode
then stays put across resizes until **Reset columns**; while **Hit counts**
is off, **Per tier** and **Total** are greyed out. Choices are not kept across
a reload, in a new tab, or in another report.

## Hosting the report in CI

The report needs nothing from a server: every asset reference is relative,
and it uses no ES module scripts, no inline `<script>`, no `eval` and no
WASM. It renders the same opened straight from disk or published by a CI job.

**GitLab** works as is: publish the `--dir` directory as a Pages site, or let
GitLab's artifacts browser serve it.

```yaml
coverage-report:
  script:
    - otto --lab nightly cov report run_output/ --dir public --overwrite-dir
  artifacts:
    paths: [public]
```

**Jenkins** applies a strict Content-Security-Policy to archived HTML by
default, which blocks all JavaScript. The report only needs that policy
relaxed enough to run same-origin classic scripts. Publish the report with
the HTML Publisher plugin and set this minimal policy in the
`hudson.model.DirectoryBrowserSupport.CSP` system property:

```text
default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'
```

The report runs under this policy because it only loads relative,
self-hosted assets through classic `<script src="...">` tags.

To fail the CI job when coverage drops, set `[coverage.report] fail_under`
({ref}`coverage-fail-under`). The report is written before the floor is
checked, so the job can still publish it.

## See also

- {doc}`get`: produce the captures this command reports.
- {doc}`thresholds`: the color cutoffs and the `fail_under` floor.
- {doc}`tiers`: tier kinds, the unit tier and manual validity.
- {doc}`store`: the `store.json` schema.
