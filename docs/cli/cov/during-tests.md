# Coverage during a test run

*Reference.*

How `otto test` collects coverage by itself when the lab runs instrumented
builds, and the options that turn it on, off or elsewhere. To fetch coverage
outside a test run, see {doc}`get`.

```bash
otto test TestMyDevice
```

Coverage during a test run is **automatic**. `otto test` looks at every
product on every host the `[coverage].hosts` selector matches, decides
locally whether each one is an instrumented build, and turns retrieval on by
itself when at least one is — logging `coverage retrieval on` with the
per-product verdicts, so a run that collected coverage says so.

Two things have to be in place for any of it: a `[coverage]` table in
`.otto/settings.toml` (a `hosts` selector is the smallest one that counts) and
a git-tracked project, because every capture is anchored to a commit.  Tiers are
optional — with no `[coverage.tiers]` table otto assumes one implicit tier
named `system` of the `e2e` kind, the kind a lab run collects into
({doc}`tiers`).

Retrieval then runs the tests normally, fetches each instrumented product's
`.gcda` files from its own `cov_dir`, and — on a best-effort basis — produces
a `capture.json` per host per product: one product's source-resolved
coverage on one host, stamped with the `base_commit` (the project's commit at
capture time) it is valid against.  It is the same capture-production
machinery `otto cov get` runs.

(coverage-process-exit)=
Stop every long-running product process before collection, which runs after
the last test; a fixture's teardown is the place. A process writes its
`.gcda` files only from its own exit path, a return from `main` or a call to
`exit()`, and counts written after the fetch are lost when the counters are
cleaned. How the process stops decides whether it writes anything:

- SIGKILL (`kill -9`, `docker rm -f`) ends it before it writes a single
  counter.
- SIGTERM (`kill`, `docker stop`) ends it without writing them, unless the
  program handles SIGTERM by calling `exit()`.
- The product's own stop command writes them when it makes the process exit
  that way.

So stop a daemon with its own stop command or a signal it handles, and write
its `uninstall` the same way, since otto runs `uninstall` in the middle of a
run (an `ensure` marker, `--recover-partial`) as well as in `run uninstall`
and `run cleanup` ({ref}`the coverage lifecycle <cov-dir-lifecycle>`). A
`docker_image` product's container needs more steps:
{ref}`coverage-container-stop-to-flush`.

This tail never fails an otherwise-successful test run **over collection**.
A project that is not a git checkout (no commit to anchor a capture to),
a misconfigured tier, a product whose counters could not be fetched, or a
product that fails to capture are logged and swallowed. Each product that
was not collected gets one warning of its own:
`Coverage not collected: <host>/<product>: fetch failed: <reason>` when its
counters never came down, `… failed to capture: <reason>` when they did (a
capture failure's reason can run over several lines).
A product can fail to capture because its `.gcda` came from a
different build than the local `.gcno` notes files, or because otto cannot
pair them ({ref}`coverage-pairing-errors`). Each failure's reason is printed once.

A failed fetch or capture keeps that product's counters **on the host**: only the
products that captured are cleaned. The exception is
the clean of a `kernel`-method product whose module is not loaded but whose
counters the kernel kept, on Linux 4.7 or later: it resets every gcov counter
on that host ({ref}`kmod-kernel-reset-limits`). A non-git project and a misconfigured tier
fail before anything is cleaned, so every product keeps its counters. Fix
the cause and run `otto cov get` ({doc}`get`) to fetch and capture them
again. The same command recovers a run that was interrupted before its
capture. The exception is a product that was rebuilt after it was
deployed: its counters belong to the old build, so either restore that
build and run `otto cov get`, or redeploy and run the tests again
({ref}`coverage-gcc-stamp-guard`).

A failed **clean after collection** is not swallowed the same way. Once
captures are produced, the tail zeroes the counters of every product that
captured — embedded boards included — exactly as {doc}`clean` does, so the
next run does not double-count. A reset that fails there fails the run even
though every test passed; the captures already written are unaffected and
stay on disk, and `--cov-report` still writes its report before the run
fails. See {ref}`coverage-cov-clean-failures` below for the symmetric
pre-run case.

(coverage-run-tree-product)=
## What lands in a product's directory

Each product gets one directory, `cov/<host_id>/<product>/` in the run's
output directory ({ref}`the run tree <run-tree>` is the whole shape). Inside
it:

- **the fetched `.gcda` files, at their paths relative to the product's
  `cov_dir`.** The tree mirrors the one on the host, which mirrors the
  product's object tree (see {ref}`coverage-build-requirement`). An embedded
  board's files sit at the full path the board dumped.
- **`capture.json`** when the product captured, or **`capture.failed`**,
  holding the short reason, when it did not. A directory with neither has
  not been captured yet. `otto cov report` captures it when it reads the
  run ({doc}`report`).
- `board.info` and `board.resolved.info`, the tracefiles the capture
  was built from, kept for debugging.

(coverage-tristate)=
## Auto, on, off

`--cov/--no-cov` is a **tri-state**, and its default is neither on nor off:

| Mode | What it does |
|---|---|
| *(neither flag)* | Auto — retrieval runs when some product is instrumented **and** a `[coverage]` table is configured |
| `--cov` | Insist. Refuses **before any test runs** when nothing is instrumented, or when the project has no `[coverage]` table |
| `--no-cov` | Off, regardless of what the lab carries |

`--cov-dir`, `--cov-report`, `--cov-report-dir` and `--cov-tickets-json` all
imply coverage ({class}`~otto.suite.run.RunOptions` applies the same rule to
a Python caller), so pairing any of them with `--no-cov` is a usage error.
So is a `--cov-report-dir` that is, or contains, `--cov-dir`'s `PATH/cov`:
clearing the report would clear the coverage data it reports on. A report
beside it (`PATH/cov_report`) is fine.

A `--cov` refusal is **one line plus a table** of every product it examined and what
it concluded.  An excerpt, at a narrow terminal:

```text
        coverage instrumentation
╭───────┬─────────┬──────────────╮
│ host  │ product │ instrumented │
├───────┼─────────┼──────────────┤
│ test1 │ agent   │ no           │
│ test2 │ agent   │ unknown      │
╰───────┴─────────┴──────────────╯
 unknown = the product cannot tell: override Product.instrumented(),
        or set `instrumented` to true in the product's entry

error: otto test --cov: no instrumented product — coverage cannot be collected.
```

A refusal is printed on the console only.  What the run log records is the
*auto* decision: retrieval switching itself on, staying off, or proceeding
with some products missing, each with the verdicts as a plain listing.

Three verdicts:

- **yes** — the artifact carries the compiler's coverage markers.
- **no** — it was scanned and carries none.
- **unknown** — otto could not tell: the artifact is missing, unreadable, or
  an archive the scan cannot see inside. An unknown counts as *not*
  instrumented. It is the only verdict with a remedy, and the table's
  caption, shown only when an unknown is present, names it: override
  `Product.instrumented()`, or set `instrumented` to true in the product's
  entry.

A product whose artifact the tests themselves build at run time is therefore
`unknown` at decision time, which is before the build: build it first, or
declare it instrumented.

When no product on any coverage host exists at all, the refusal says so
directly rather than listing an empty table. When *some* products are
instrumented and others are not, retrieval proceeds and warns, naming the
ones that will contribute nothing.

In auto mode a broken `[coverage].hosts` selector is one warning: coverage
stays off and the tests still run. Under `--cov` the same selector is an
error.

(coverage-awareness)=
## Coverage awareness: `ctx.cov`

Code running under otto can ask whether the lab is in coverage mode by reading
`ctx.cov` on the active {class}`~otto.context.OttoContext`. This works in a
test, a fixture, an instruction or a library script. It is information only,
and reading it never cleans or fetches anything. The usual reason to read it is
a teardown that destroys more than the product's own `uninstall` does: an
`rm -rf` of a directory that holds a `cov_dir`, a reboot (which empties
`/tmp`), or the unload of an embedded product, whose counters live in its
memory ({ref}`coverage-embedded-reset`). A product whose `uninstall` leaves
`cov_dir` alone needs no branch: uninstalling it under coverage loses nothing
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

- **Under `otto test`** it is the run's own decision after resolving
  `--cov`, `--no-cov` or auto. It is also `True` when an auto run turned
  retrieval on by itself.
- **Everywhere else** (`otto run`, `otto host`, a script inside
  `open_context`) the answer is **detected** with the same auto rule. It is
  `True` when a product on a `[coverage].hosts` host is an instrumented build
  **and** a `[coverage]` table is configured. This is the same local artifact
  scan, and no host is contacted. It runs the first time something reads
  `ctx.cov` and is cached for the rest of the invocation, so a command that
  never asks pays nothing.

Only `otto test` overrides the detected answer. Any other command has no
coverage flag. If detection cannot finish, `ctx.cov` is `False` and one warning
is logged, just as an auto `otto test` behaves. A broken `[coverage].hosts`
selector is one example.

In a test, read it from the
[`ctx` fixture](../../setup/test-reference.md#what-every-test-gets).
The usual case is a teardown that would otherwise erase the counters before
the post-run fetch. Here the product keeps its `cov_dir` under its install
tree, so wiping the tree waits for a run without coverage:

```python
import pytest_asyncio

from otto import OttoContext


class TestProduct:
    @pytest_asyncio.fixture(autouse=True, scope="class")
    @classmethod
    async def deployed(cls, ctx: OttoContext):
        await install_product()
        yield
        if ctx.cov:
            await stop_product()  # exits cleanly; its .gcda files stay for the fetch
        else:
            await wipe_install_tree()  # rm -rf /opt/app, its cov_dir included
```

{ref}`instruction-coverage` shows the same for an instruction.

```{note}
This `otto test --cov` tail calls the async library function
`collect_coverage()`; `otto cov get` calls `otto.coverage.get.get_coverage()`,
which adds the command's rules and composes the same `collect_coverage()`.
`run_coverage_report()` builds the HTML report from what either one fetched. To drive collection and reporting from your own Python (CI glue or
a custom pipeline), see the *Collecting coverage from Python* section of
{doc}`../../extend/python-library`.
```

## Options

| Option | Description |
| ------ | ----------- |
| `--cov / --no-cov` | Force retrieval on or off; the default is auto (see {ref}`coverage-tristate`). On, each instrumented product's `.gcda` is fetched into `<run>/cov/<host_id>/<product>/` |
| `--cov-dir PATH` | Stage coverage in `PATH/cov` instead of `<run>/cov/` (implies `--cov`). PATH stands in for the run dir: counters land in `PATH/cov/<host_id>/<product>/`, and `otto cov report PATH` reads them |
| `--overwrite-cov-dir` | Allow `--cov-dir` to clear a non-empty `PATH/cov` (nothing else under PATH) |
| `--cov-clean / --no-cov-clean` | Reset every instrumented product's counters before the run — the same reset {doc}`clean` performs — on by default; `.gcda` counters are additive. See {ref}`coverage-cov-clean-failures` |
| `--cov-report, -r` | Also render the HTML report inline after the run (implies `--cov`). A `docker_image` container the tests stopped is read stopped ({ref}`coverage-container-stop-to-flush`) |
| `--cov-report-dir PATH` | Explicit destination for the inline HTML report (implies `--cov-report`) |
| `--cov-tickets-json PATH` | Also write the per-ticket coverage summary to PATH after the run (implies `--cov-report`). Needs `[coverage.tickets]` configured, checked before any test runs — see {ref}`coverage-tickets-json` |

See {doc}`../test/index` for the rest of `otto test`'s options, and
{doc}`index` for the collection workflow these flags plug into.

(coverage-cov-dir)=
## Choosing a Destination

Use `--cov-dir` to stage coverage under an explicit run directory —
for example, a persistent CI directory:

```bash
otto test --cov-dir /var/artifacts/myrun TestMyDevice
```

`--cov-dir` implies `--cov`, so the `--cov` flag is optional when you
supply a path.  PATH stands in for the run directory: everything
{ref}`a product's directory <coverage-run-tree-product>` holds lands in
`PATH/cov/<host_id>/<product>/`, exactly as it would under `<run>/cov/`, and
`otto cov report PATH` reads it.  `PATH/cov` is created if it does not
already exist, and must not be a symlink.  If it exists and is non-empty,
the run aborts to avoid mixing stale coverage into the new results; pass
`--overwrite-cov-dir` to clear `PATH/cov` first (nothing else under PATH is
touched):

```bash
otto test --cov-dir /var/artifacts/myrun --overwrite-cov-dir TestMyDevice
```

Omitting every coverage flag leaves the decision to otto (see
{ref}`coverage-tristate`); `--no-cov` is how you say no outright.

## Inline Reports

`--cov-report` renders the HTML report immediately after the run,
without a separate `otto cov report` invocation.  It goes through the
same collection model: the configured tiers (colors, precedence),
the exclusion rules, the unit-tier harvest (each `kind = "unit"` tier's build
directories, swept for `.gcda` at report time) and the committed manual store
(the captures under the project's `.otto/coverage/manual/`, recorded by hand and
reviewed like any other file) all apply, exactly as they would in a standalone
report.
Like the capture tail, inline report generation is best-effort — a
report-side problem is logged and never fails an otherwise-successful
test run.

(coverage-cov-clean-failures)=
## Pre-Run Cleanup

By default, a run with coverage on resets every instrumented product's
counters **before** the test run — the same per-kind reset {doc}`clean`
performs (Unix/container `.gcda`, a kernel module's sysfs reset, an embedded
board's `reset_fn`). This is important because `.gcda` counters are
**additive** — without cleanup, coverage data from previous runs
contaminates the current results. A long-running process keeps its counts
through this clean; {ref}`zeroing a running process
<coverage-clean-running-process>` gives the order that zeroes it.

This pre-run clean refuses **before any test runs** when it cannot clear a
counter, naming the host, the product, and the fix — the same failure
`otto cov clean` would exit `1` on. `--no-cov-clean` skips the reset and
that failure-refusal only; it does **not** bypass the missing-`[coverage]`
or bad-`hosts`-selector refusal, which comes from `--cov` itself
(see {ref}`coverage-tristate` above) whichever way `--cov-clean` is set.

To skip pre-run cleanup and accumulate coverage across runs:

```bash
otto test --cov --no-cov-clean TestMyDevice
```
