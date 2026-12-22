# otto cov report

*Reference.*

Build the HTML coverage report from every tier's data: e2e captures, unit
counters and the committed manual store. To fetch captures from the lab's
hosts, see {doc}`get`.

```bash
otto --lab my_lab cov report <output_dir> --dir ./my_report
```

The report is a directory of static files: open `./my_report/index.html` in a
browser. Without `--dir` it lands under this invocation's output directory
({ref}`where it lands and what it shows <coverage-report-output>`).

`otto cov report` assembles a store from every source available:

1. **E2E captures** — each given output directory's
   `cov/<host_id>/<product>/` directories ({ref}`the run tree <run-tree>`).
   Each product directory is in one of three states
   ({ref}`coverage-run-tree-product`):
   - **captured** — its `capture.json` loads as one run carrying its host and
     product, subject to the base_commit guard below;
   - **failed** — it holds a `capture.failed`. Every failed product is named
     in one warning line, with the path of each `capture.failed` that holds
     its reason, and the report goes on without it. It is not
     retried here: fix the cause and run `otto cov get` again ({doc}`get`);
   - **not yet captured** — it holds `.gcda` but neither marker, because
     collection stopped before its capture. The report captures it now, by the same
     code as collection, with the {ref}`tier <coverage-tier-kinds>` and commit
     that collection recorded in the run's `.otto_cov_meta.json`. A run directory that records no tier
     or commit is refused by name (exit `2`); it is never guessed or anchored
     to the current `HEAD`. A capture that fails here is written as
     `capture.failed` and named in the same warning.

   A product directory with no `.gcda` and neither marker has nothing to
   capture and is skipped.

   A directory that holds `.gcda` or a `capture.json` *directly* under the
   host — the pre-product one-level tree — is refused by name rather than
   misread as a product; there is no migration shim, so re-collect with this
   version of otto.
2. **Unit harvest** — each `unit`-kind tier's `products` views, swept fresh
   from the current build tree. For a
   `docker_image` product named by reference, this scans the product's
   container (running or stopped) or, with none, its image for its binaries,
   which can take up to the scan's 540-second limit
   ({ref}`coverage-unit-filter`).
3. **Manual store** — every capture committed under the project's
   `.otto/coverage/manual/` ({ref}`the committed manual store
   <coverage-tier-kinds>`), loaded automatically with the validity pass
   applied.

`OUTPUT_DIRS` is optional: with none given, the report is built
from the committed manual-capture store (and any configured unit
tiers) alone.

Once the report is written, one log line names what each tier was built from,
for example
`Sources: system — 3 capture(s) from 2 run dir(s), 1 manual capture(s); unit — 1 product view(s)`.
It counts what the report used, not what it was given: a manual capture that a
newer one supersedes ({ref}`coverage-supersede`), a run directory's copy of a
committed manual capture (counted once, as manual) and a missing `--tier`
tracefile are not counted. It reads the store's per-run `source` and
`run_dir` ({ref}`coverage-store-json`).
`otto test --cov-report` logs the same line.

A report whose assembled store ends up **empty** — no captures, no
harvested counters, no manual store — exits `1` with a one-line error
naming every location that was searched.

`otto cov report` calls {func}`~otto.coverage.reporter.run_coverage_report`
with the parsed `OUTPUT_DIRS` and `--tier` pairs, joined into the run-tree
layout above. These are usage errors and exit `2`, and each is raised before `--dir` is
cleared or created:

- a missing run directory;
- run directories when no `[coverage]` table names the project root (their
  captures are anchored to its commits);
- run directories given together with `--tier`, which reports tracefiles
  alone;
- a run directory whose `.otto_cov_meta.json` was written by an older otto
  (an old key, or a missing one), and a run directory with products not yet
  captured whose metadata is missing, so there is no recorded tier and commit
  to capture them with;
- a bad `--tier` (malformed, a tier with no path, or a repeated name);
- a `--dir` that cannot be used (none given and no per-invocation
  directory, or non-empty without `--overwrite-dir`).

Every other refusal — including the empty-store case above — exits `1`.
So does a report whose overall coverage is below the project's
`[coverage.report] fail_under` floor, once the report is written
({ref}`coverage-fail-under`).

## Stitching Multiple Runs

To combine coverage from separate test runs into a single report:

```bash
otto --lab my_lab cov report run1_output/ run2_output/ run3_output/ --dir ./combined_report
```

## Options

| Option                    | Description                                                          | Default             |
|---------------------------|----------------------------------------------------------------------|---------------------|
| `OUTPUT_DIRS`             | `otto test`/`otto cov get` output dirs with `cov/` subdirectories    | none — report is built from the manual store and any configured unit views |
| `--dir, -d PATH`          | Where to place the generated coverage report                        | `cov_report/` under {ref}`this invocation's output directory <invocation-output-directory>` |
| `--overwrite-dir`         | Allow `--dir` to clear an existing non-empty directory               | off                 |
| `--report-title STR`      | Title shown in the report header                                     | `Coverage Report`   |
| `--tier NAME=PATH`        | Report an lcov tracefile as a tier, git-less (see below); repeatable, order = precedence | none: the configured tiers are reported |
| `--contexts / --no-contexts` | Record or drop the per-run breakdown; the flag wins over `[coverage.report] contexts` ({ref}`coverage-report-breakdown`) | the setting (on) |
| `--products / --no-products` | Record or drop the per-product breakdown; the flag wins over `[coverage.report] products` ({ref}`coverage-report-breakdown`) | the setting (on) |
| `--tickets-json PATH`     | Also write a per-ticket coverage summary (see {ref}`coverage-tickets-json`).  Requires `[coverage.tickets]` to have attributed at least one ticket; fails loud (exit 1) otherwise | not written |

(coverage-report-stale-builds)=
## Stale builds and moved commits

Two different errors guard a report against data it cannot read honestly.
The first is about the **build**, the second about the **commit**.

### "Coverage data does not match the current product build"

gcov embeds a build stamp in both the `.gcno` notes files (written at
compile time) and the `.gcda` data files (written at run time).  Raw
counters are therefore only meaningful against the exact build that
produced them — and the moment they are paired is the **capture**, when
`otto cov get` (or the `otto test --cov` tail) pairs each fetched `.gcda`
with its `.gcno` ({ref}`coverage-build-requirement`).  If the product was
rebuilt in between, the stamps disagree, and otto raises a
`CoverageDataMismatchError` explaining the cause instead of dumping raw
`gcov` output:

> Coverage data does not match the current product build: each .gcda data
> file below cannot be decoded against its .gcno notes file. Counters are
> only meaningful against the exact build that produced them, and the usual
> cause is a product rebuilt after it was deployed. Restore the build that
> ran and run `otto cov get` again, or redeploy the current build and re-run
> the tests (`otto test --cov`).

Below it, the error names the product, both files and the reason: a
different build stamp, a different format version (another compiler
generation), changed function checksums (clang), or a header too short to
read. The product is marked failed (`capture.failed`) and keeps its counters
on the host; the other products capture normally. Which of the two remedies
fits is in {ref}`coverage-gcc-stamp-guard`.

Once a `capture.json` exists, the build tree no longer matters: the
capture holds parsed hits, not raw counters, so **reporting on a
captured run directory is immune to rebuilds** — recompiling
the product between collection and `otto cov report` changes nothing.
Only a product directory that is *not yet captured* is paired at report
time, against the build tree as it is then. A rebuild in between fails that
product with the error above: it gets a `capture.failed`, is named in the
failed-products warning with the error printed beneath it, and the report goes
on without it. A product whose `capture.failed` an earlier run wrote is named
by its path only; that run printed the error.

The ship-step variant of this mistake — deploying a binary, then
rebuilding the local tree it will be decoded against — can be caught in
the build itself, before any test time is spent: see the
{ref}`.gcno stamp guard <coverage-gcc-stamp-guard>` for GCC products,
its {ref}`embedded flavor <coverage-embedded-stamp-guard>`, and the
{ref}`clang differences <coverage-clang-stale-deploys>` (clang's
stale-deploy failure is silent at the toolchain level, so otto verifies
the file pairing structurally at collection instead).

(coverage-capture-commit)=
### "The e2e capture … was taken at commit A, but the tree is at B"

A capture carries its own, git-based guard: its recorded `base_commit`
must equal the tree's current `HEAD`, because its line numbers mean that
commit's lines. A capture taken at a different commit — the tree moved on
since collection — fails the report with a `CaptureCommitError` naming the
capture and both commits, and exits `1`:

> The e2e capture /path/to/output/cov/test1/myapp/capture.json was taken at commit
> 3f2a9c1d0b7e, but the tree is at 8e41b07a2c95. Coverage is reported
> against the commit it was taken at: check that commit out (`git checkout
> 3f2a9c1d0b7e`) and report again, or re-run `otto test --cov` at the
> current commit.

Nothing was rebuilt, so the stamp error's advice does not apply. Check out
the capture's commit and report again, or collect fresh coverage at the
current commit. A product directory not yet captured is held to the same
rule: its recorded commit must be the tree's `HEAD`. Both checks run before
the report writes anything, so with `--overwrite-dir` a refused report leaves
the previous one in `--dir` untouched.

(coverage-report-dirty)=
### A dirty tree at report time

A working tree that is merely **dirty** at report time (same
`HEAD`, uncommitted edits) does not fail: the e2e capture's hits are
remapped from committed-code coordinates onto the current tree — the
report-time mirror of the {ref}`dirty-tree remap at retrieval
<coverage-dirty-remap>` — with a warning, and hits on
locally-modified lines are omitted rather than misattributed. Untracked files
in the tree count as dirty too.

(coverage-tier-name-path)=
## The `--tier NAME=PATH` escape hatch

`--tier NAME=PATH` remains available as a **git-less** fallback for
data the declarative model doesn't produce — a foreign `lcov` `.info`
file, or a report built outside a git repository (retrieval and the
validity pass both require git; this flag does not).  When any
`--tier` flag is given, `otto cov report` **reports tracefiles alone**:
settings tiers, the manual store, and unit harvesting are not consulted,
and only the exact tiers named on the command line are loaded.  Run
directories given together with `--tier` are refused (exit `2`): `--tier`
reports the tracefiles it names and nothing else.

`NAME` is a free-form label; `PATH` is an lcov `.info` tracefile.  Every
`--tier` needs its `=PATH`; a tier without one, and a repeated tier name,
are both rejected.  Each tracefile becomes one run that records its tier
only: it names no host, no product and no commit, because a tracefile
someone else produced carries none of them.  Flag order is precedence
order — the first flag is highest-precedence and wins the row coloring
when multiple tiers hit the same line.

```bash
otto --lab my_lab cov report \
    --tier unit=u.info \
    --tier integration=i.info \
    --tier manual=m.info \
    --dir ./cov_report
```

This produces a three-tier report with precedence
`unit > integration > manual`.  A line hit only by the
manual tier is colored manual; a line hit by all three is colored unit
(the highest-precedence hit wins).  The stats card gains a row per tier,
and the directory tree gains a column per tier. The file page does the same in
its **Per tier** hit mode; in **Total** mode it shows one total column.

(coverage-colors)=
## Colors and Legend

![The coverage key from the ⋮ menu: each tier's color, the four line
states, and the three branch-pill
states](../../_static/generated/coverage-legend.png)

Each tier renders in its configured `color` — a CSS named color or
`#RRGGBB` hex, validated when settings load (an invalid value is a
settings error, not a report-time surprise).  A tier that declares no
explicit `color` gets a default keyed by its `kind`:

| Kind | Default color |
|------|-----------------|
| `e2e` | green |
| `unit` | yellow |
| `manual` | orange |

Line **states** — as opposed to tiers — use fixed, non-configurable
colors:

| State | Color |
|-------|-------|
| uncovered | light red |
| excluded | grey |
| stale | violet |
| aging | tan |

Each annotated source line resolves to exactly one color, in this
precedence order: **excluded** (grey, always wins) → the
highest-precedence **tier** color among tiers with valid evidence on
that line → **aging** (tan — the winning evidence is valid manual data
past its `max_age`, i.e. a faded manual orange) → **stale** (violet —
the only evidence was manual and the code changed since) →
**uncovered** (light red).

A **legend** mapping every tier name and state to its color is always one
click away, in the app bar's **⋮** overflow menu present on every page.

(coverage-report-output)=
## Output

`otto cov report` writes a self-contained **single-page app** to the
`--dir` directory (default: `cov_report/index.html` under
{ref}`this invocation's output directory <invocation-output-directory>`) — there is no
build step and nothing to serve: open `index.html` straight off disk
(`file://`) or point any static host or CI artifacts browser at the
directory. It opens on the root directory page (`#/coverage`). Routes are **hash-based** (`#/coverage/...`, `#/runs`), so deep
links resolve identically from disk, from a CI job's artifacts browser, or
from a GitLab Pages subpath at any URL depth — no server rewrite rule to
configure.

- **Directory pages** (`#/coverage`, `#/coverage/<dir>`) — a tree view from
  the current node down, one row per child directory or file, with
  per-directory **rollups**: hit/total, threshold-colored line and branch
  percentage (see {ref}`coverage-report-thresholds`), one column per
  configured tier, and flag badges for stale/aging/excluded counts. Every
  column is sortable. The root page also shows a collapsed **Runs &
  captures** summary — the full table lives at `#/runs`.
- **File pages** (`#/coverage/<file>`) — annotated source: per-tier hit
  columns (the **Columns** menu chooses which columns show, see
  {ref}`coverage-report-columns`), branch pills (taken/not-taken/unreachable), winner-take-all row
  coloring per {ref}`coverage-colors`, and the per-line **runs** drilldown
  from {ref}`coverage-runs`, listing every run that hit the line with
  revoked/aging credits marked. otto reads source files as bytes and
  guesses no encoding: valid UTF-8 shows as written, and any other byte
  shows as an escape such as `\x93`.

  ![Annotated source: per-tier hit columns, winner-take-all row tinting,
  branch pills, and two lines' run drilldowns open — line 3's two runs with
  their hosts and hit counts, and line 6's smoke-old run tagged
  revoked](../../_static/generated/coverage-file.png)

- **Code search** — press <kbd>Ctrl</kbd>+<kbd>K</kbd> (<kbd>⌘</kbd>+<kbd>K</kbd> on
  macOS) or click the search box in the app bar on any page. Substring
  search over every source file in the report, grouped by file, with a
  **Regex** chip (JavaScript syntax) and an **Uncovered only** chip that
  keeps just the lines no tier ever hit — both off by default, both
  remembered. A query with no uppercase letter is case-insensitive; any
  uppercase letter makes it exact. Type `@name` to jump to a function
  definition instead (from the compiler's own `FN:` records; C++ names
  appear as `gcov` reported them). <kbd>Enter</kbd> opens the file with the
  line scrolled into view and every match painted; <kbd>Ctrl</kbd>+<kbd>Enter</kbd>
  keeps the palette open so you can step through results. The query rides
  along in the link (`?q=`), so a hit is shareable, and a pinned ticket
  narrows the search to the files it touched.

  ![The search palette: matches grouped by file, the Regex and
  Uncovered-only chips, and the total-count footer](../../_static/generated/coverage-search.png)

- **Runs & contexts page** (`#/runs`) — one row per `<host>/<product>`
  context, the run's label (see {ref}`coverage-runs`), each with an
  expandable per-host lines breakdown, filterable by
  tier, by product, and by free-text search over label/host/ticket/board/product. An
  expanded context shows its **Branch** contribution, taken over total
  and as a percentage, in the row under its **Line** contribution. A
  branch counts once, however many captures of the context took it. A
  report built with `--no-contexts` reads "not recorded" in both rows
  ({ref}`coverage-report-breakdown`). Under a product pin the list is
  filtered to that product's contexts, but an expanded context still shows
  its whole contribution. A stale context shows only its revoked credits,
  with no Branch row.

  ![Runs & contexts page: tier and product filter chips, one row per
  `<host>/<product>` context, and router-a/firmware expanded to its capture
  metadata, per-host lines, and top
  files](../../_static/generated/coverage-runs.png)

- **Report-wide context focus** — pin a run's context from its row on the
  runs page, or from the app bar's **⋮** overflow menu (also home to
  keyboard shortcuts and the tier/state color key); the directory tree,
  the directory, file and Runs stats cards, and the file page's tint, hit
  cells and branch pills recompute to that context's coverage alone, with
  everything else reading as uncovered/neutral. The pinned context encodes
  into `?ctx=<run-label>` on the current route — a focused view is
  bookmarkable and shareable — and persists per report in `localStorage`.
  Branch figures narrow the same way: a branch counts only if that context
  took it, in any of its captures. On the file page, each branch pill shows
  whether the pinned context took the branch. A reachable branch's tooltip
  names the context ("not taken by router-a/firmware"), so it can't be read
  as "nobody took it", and lists the context's own count in each tier it has
  captures in. A branch unreachable in every tier stays struck through under
  any pin.

  In every branch figure, pinned or not, a branch is the compiler's own
  line, block and number. Runs built by different compilers may number the
  same branch differently, so their figures may not mean the same branch.

  ![main.c with the router-a/firmware context pinned: the focus chip in the
  app bar, the stats card scoped to that context, and every instrumented
  line router-a/firmware did not hit reading
  uncovered](../../_static/generated/coverage-context-focus.png)

- (coverage-product-focus)=
  **Product focus** — pin a product from the chip row on the runs page, from
  the app bar's **⋮** menu, or by hand with `?product=<name>` on the current
  route; it persists per report in `localStorage` the same way a context pin
  does. Like run focus it narrows the **numerator**: only runs tagged with
  that product count, so one pin answers "how much of this code did *this*
  product prove?" across every page, whatever host or tier produced the
  evidence. The controls appear only when the report has products to pin —
  a report whose every run names no product (only `--tier` loads) shows none.

  It composes with the other pins. A context and a product together read as
  `nightly · agent` and intersect; a pinned ticket
  keeps owning the denominator while the product narrows the numerator, and
  where that pair is too fine to answer honestly the cell declines rather
  than guessing — the same rule the ticket-plus-context pair already
  follows.

  A product usually **spans tiers**: an `agent` pin gathers that product's
  e2e captures and its unit views alike. So a bare product pin has no single
  tier colour to lend, and file rows tint neutral. The per-tier columns show
  that product's own numbers instead: on the directory page each tier's
  Line % counts only the lines the product's runs in that tier hit, and on
  the file page each tier cell shows the product's hits in that tier. The
  file page's stats card shows the product's Line % per tier too, the same
  figures as the file's row in the directory tree.

  A tier the product has no runs in reads `—` in the directory tree (the
  stats card says "no data"); a tier where it has runs but no hits reads
  `0.0%`. Only the source gutter on the file page draws both cases as `·`;
  the stats card on both pages tells them apart (`0.0%` against "no data").

  Branch figures follow the product too. The directory page's Branch %
  column counts only the branches the product's runs took. Its per-tier
  columns show lines only: per-tier branch figures are in the stats card,
  on the directory page and the file page alike. On the file page, a branch
  pill reads not taken when no run of the product took it, even if another
  product did, and its tooltip says so ("not taken by agent"). That makes
  the pills the place to see which branches one product's tests missed. An
  unreachable branch is the exception: it stays struck through.

  Pinning a context as well counts only that context's runs of the product.
  When the context has captures in more than one tier, the directory page's
  per-tier columns read `—`; the file page still shows hits per tier. If the
  context has no runs of the product, neither pin applies, and the report
  shows its unfocused figures.

  ![The directory page with the agent product pinned: lib/ holds all of
  that product's evidence and product/ none, and the per-tier columns show
  the product's own Line % in the tiers it has runs in and `—` in the
  rest](../../_static/generated/coverage-product-focus.png)

- **Tickets page** (`#/tickets`) — present only when `[coverage.tickets]`
  is configured (see {ref}`coverage-tickets`); one row per ticket id, sorted
  worst-uncovered-first, with the same overall stats card scoped to every
  attributed line. Each row carries owned/covered/uncovered counts, a
  threshold-colored line percentage, one column per tier, and a pin control;
  every column is sortable. Expanding a row lists its missing lines grouped
  by file as ranges, each linking straight into the annotated source.

- **Ticket context** — pin a ticket from its row on the tickets page, or from
  the ticket **search box** in the app bar (press <kbd>/</kbd> to jump straight
  to it); unlike run focus, which dims non-participating code, pinning a
  ticket **hides** files (and directories) it never touched from the tree
  entirely, and every remaining percentage — including the per-tier rows —
  recomputes over that ticket's owned lines alone. A hidden-count row above
  the tree names what was removed. The file page keeps the opposite rule: it
  **dims**, never hides, a non-owned line. Composes with run focus
  (`?ticket=<id>` alongside `?ctx=<label>`) to show this ticket's lines as
  proven by that context. A ticket owns lines, not branches, so its branch
  figures stay blank; with a context or a product pinned as well, the file
  page's branch pills follow that context or product.

  ![A pinned ticket at the directory page: utils.c's row is hidden (it
  owns none of the ticket's lines), the stats card is scoped to the
  ticket, and the line under the tree counts what was
  hidden](../../_static/generated/coverage-ticket-context.png)

- (coverage-tier-pin)=
  **Tier pin** — narrow every number to the tiers you choose. A report that
  holds manual or unit captures beside system ones counts them all by
  default; to see coverage from system tests only, open the **Tiers** picker
  in the app bar and choose **System**. The picker
  lists the report's own tiers, custom tiers included, and is absent when the
  report has a single tier.

  Build the selection one tier at a time: each tier you choose adds one
  removable chip, and a tier you leave out is excluded. Coverage then counts
  only the lines and branches that a selected tier hit. Removing the last
  chip, or selecting every tier, clears the pin (the second case toasts
  `All tiers selected: tier pin cleared`). The selection rides in the link as
  a repeated `tiers=<name>` parameter in tier order, for example
  `?tiers=system&tiers=unit`, and persists per report in `localStorage` like
  the other pins. A name the report does not carry is dropped; if none
  remain, there is no pin.

  Every figure stays exact. The stats card's summary row reads **Selected
  tiers** instead of **All tiers**, and the scope line under the title names
  the selection (`… · tiers: System, Unit`). A tier you left out still shows
  its own count in the tree, but its column is dimmed and titled "excluded by
  tier pin: not counted in Line %" (on the file page, a branch pill names
  such a tier "…not counted in Branch %"); the coverage key from the **⋮**
  menu explains the dimming. In the **⋮** menu a
  context or product that none of the selected tiers hit is disabled with
  "No selected tier hit this context" (or "product"), and so are the runs
  page's **Focus this context** button and product chips. On the runs page
  the chips that filter the listed contexts are labelled **Captured in:**
  with an **Any tier** choice; they are independent of the pin, which decides
  what each listed context's numbers count.

  ![The directory page pinned to System alone: the app bar's tier pin chip,
  the stats card's Selected tiers row, and the tree's Unit, Manual and Bench
  columns dimmed, each still showing its own
  count](../../_static/generated/coverage-tier-pin.png)

  The tier pin composes with the context, product and hide-asserted pins.
  The pairs that already decline with "—" (a ticket with a context, with a
  product, or with both, in the tree and the stats card) stay declined, with
  or without a tier pin; the file page stays exact for them. Two things do
  not follow the pin. The file page's meta line (`N lines · M covered`) is
  always the file's overall coverage, as under every other pin. The search
  palette's uncovered states count every tier, and the palette says so while
  a tier pin is active. The tickets page follows the pin and **Hide asserted
  coverage** with exact figures: see {ref}`how asserted coverage is shown
  <coverage-asserted-shown>`.

`store.json` is written alongside the report with the same data —
validity states, colors, runs, tickets, each file's excluded lines, and
its functions with per-tier hits included — as the explicit data contract
for tooling built on top of a report without touching the pipeline. Its
schema, `files[].functions` included, is {ref}`coverage-store-json`.
`tickets.json` (see
{ref}`coverage-tickets-json`) is a separate, public export built for
consumers otto does not control.

(coverage-report-columns)=
### Choosing the source view's columns

A file page's **Columns** button opens a menu that chooses which columns the
annotated source shows. It is on file pages only; the directory tree and the
runs table are unchanged.

- **Show columns** — **Tickets**, **Line numbers**, **Branches** and **Hit
  counts**, each a checkbox. **Tickets** appears only on files that have
  ticket attribution.
- **Hit counts as** — **Per tier** shows one count per tier; **Total** shows
  one **Hits** column.
- **Reset columns** — drops every choice you made and goes back to the
  defaults.

**Defaults follow the window width.** At 820 px wide and up, every column
shows, with a hit count per tier. Below 820 px the page shows line numbers, the
hit counts and the source, with **Tickets** and **Branches** off; in a report
with more than one tier the hit counts are one **Hits** total column. A row's
colour already tells you whether and how a line is covered, so the narrow
default spends the width on the source.

**Total** adds the line's per-tier counts into one number. It carries the
dashed *asserted* marker (see {ref}`coverage-overrides`) only when every tier
that contributes hits to the line is covered by an override alone; a line with
any recorded run in the sum shows a plain count. **Per tier** shows the split.
A report with a single tier always shows **Per tier**, and the **Per tier** /
**Total** choice is greyed out.

**Your choices last for the open report.** Each setting you change holds on
every file page of that report and across window resizes, until **Reset
columns**; a setting you have not changed keeps following the window width.
Turning **Hit counts** off keeps whichever mode was in effect, and from then on
that mode stays put across resizes until **Reset columns**; while **Hit
counts** is off, **Per tier** and **Total** are greyed out.
Choices are not kept across a reload, in a new tab, or in another report.

## Hosting the report in CI

The report has no server-side requirements: every asset reference is
relative, there are no ES module scripts, no inline `<script>`, no
`eval`, and no WASM. That makes it render identically whether it's opened
straight from disk (`file://`, zero serving) or published by a CI job.

**GitLab** works out of the box — publish the `--dir` directory as a
Pages site, or just let GitLab's artifacts browser serve it. No
configuration is needed.

**Jenkins** applies a strict Content-Security-Policy to archived HTML by
default, which blocks all JavaScript. The report only needs that CSP
relaxed enough to run same-origin classic scripts — nothing else. Publish
the report with the HTML Publisher plugin and set this minimal policy via
the `hudson.model.DirectoryBrowserSupport.CSP` system property:

```text
default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'
```

The report runs under this policy because it only uses classic
`<script src="...">` tags loading relative, self-hosted assets.
