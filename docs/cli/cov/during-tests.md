# Coverage during a test run

*Reference.*

How `otto test` collects coverage by itself when the lab runs instrumented
builds, and the options that turn it on, off or elsewhere. To fetch coverage
outside a test run, see {doc}`get`.

## Coverage is automatic

```console
$ otto --lab my_lab test TestMyDevice
```

You do not have to ask for coverage. Before the tests run, `otto test` looks
at every product on every host the `[coverage].hosts` selector matches,
decides on this machine whether each one is an instrumented build, and turns
retrieval on by itself when at least one is. It logs `coverage retrieval on`
with the per-product verdicts, so a run that collected coverage says so.

Two things must be in place:

- a `[coverage]` table in `.otto/settings.toml` (a `hosts` selector is the
  smallest one that counts), and
- a project tracked in git, because every capture is anchored to a commit.

Tiers are optional. With no `[coverage.tiers]` table, otto assumes one tier
named `system` of the `e2e` kind, the kind a test run collects into
({doc}`tiers`).

With coverage on, a run:

1. **cleans** every instrumented product's counters before the first test
   ({ref}`coverage-cov-clean-failures`);
2. runs the tests normally;
3. **fetches** each instrumented product's `.gcda` files from its `cov_dir`
   and writes a `capture.json` per host and product, stamped with the
   project's commit, `base_commit`: the same collection as `otto cov get`;
4. **cleans** the counters of every product that captured, so the next run
   does not count them twice;
5. with `--cov-report`, **renders** the HTML report.

```console
$ otto --lab my_lab test --cov-report TestMyDevice
$ otto --lab my_lab test --no-cov TestMyDevice
```

The first runs with coverage and writes the report at the end; the second
turns coverage off, whatever the lab carries.

(coverage-process-exit)=
## Stop long-running processes before collection

A process writes its `.gcda` files only on its own exit path: a return from
`main` or a call to `exit()`. Collection runs after the last test, and counts
written after the fetch are lost when the counters are cleaned. So stop every
long-running product process before collection; a fixture's teardown is the
place.

How the process stops decides whether it writes anything:

| How it stops | Writes its counters? |
| --- | --- |
| SIGKILL (`kill -9`, `docker rm -f`) | No: it ends before it writes a single counter. |
| SIGTERM (`kill`, `docker stop`) | Only if the program handles SIGTERM by calling `exit()`. |
| The product's own stop command | Yes, when it makes the process exit that way. |

So stop a daemon with its own stop command or a signal it handles, and write
its `uninstall` the same way: otto runs `uninstall` in the middle of a run (an
`ensure` marker, `--recover-partial`) as well as in `otto run uninstall` and
`otto run cleanup` ({ref}`the coverage lifecycle <cov-dir-lifecycle>`). A
`docker_image` product's container needs more steps:
{ref}`coverage-container-stop-to-flush`. A process that runs across the
pre-run clean needs a restart as well ({doc}`long-running`).

## When collection fails

Collection never fails an otherwise successful test run. A project that is
not a git checkout, a misconfigured tier, a product whose counters could not
be fetched, and a product that fails to capture are all logged and
swallowed. Each product that was not collected gets a warning of its own:

```text
Coverage not collected: router1/firmware: fetch failed: <reason>
Coverage not collected: router2/firmware: failed to capture: <reason>
```

The first form means its counters never came down; the second that they did
but could not be captured. A capture failure's reason can run over several
lines, and each failure's reason is printed once. A product fails to capture
when its `.gcda` came from a different build than the local `.gcno` notes, or
when otto cannot pair them ({ref}`coverage-pairing-errors`).

A failed fetch or capture keeps that product's counters **on the host**: only
the products that captured are cleaned. A non-git project and a
misconfigured tier fail before anything is cleaned, so every product keeps
its counters. Fix the cause and run `otto cov get` ({doc}`get`) to fetch and
capture them; the same command recovers a run that was interrupted before its
capture. The exception is a product rebuilt after it was deployed: its
counters belong to the old build, so either restore that build and run
`otto cov get`, or redeploy and run the tests again
({ref}`coverage-gcc-stamp-guard`).

A failed **clean after collection** is different. Once captures are written,
the run zeroes the counters of every product that captured, embedded boards
included, exactly as {doc}`clean` does. A reset that fails there fails the
run even though every test passed. The captures already written stay on
disk, and `--cov-report` still writes its report before the run fails. The
pre-run clean refuses in the same way ({ref}`coverage-cov-clean-failures`).

(coverage-run-tree-product)=
## What lands in a product's directory

Each product gets one directory, `cov/<host_id>/<product>/`, in the run's
output directory ({ref}`the run tree <run-tree>` shows the whole layout).
It holds:

- **the fetched `.gcda` files, at their paths relative to the product's
  `cov_dir`.** The tree mirrors the one on the host, which mirrors the
  product's object tree ({ref}`coverage-build-requirement`). An embedded
  board's files sit at the full path the board dumped.
- **`capture.json`** when the product captured, or **`capture.failed`**,
  holding the short reason, when it did not. A directory with neither has not
  been captured yet; `otto cov report` captures it when it reads the run
  ({doc}`report`).
- `board.info` and `board.resolved.info`, the tracefiles the capture was
  built from, kept for debugging. After a failed capture, `board.info.gcov.log`
  holds gcov's full output.

```text
<run>/cov/
├── .otto_cov_meta.json
└── router1/
    └── firmware/
        ├── src/main.gcda
        ├── src/net/arp.gcda
        ├── board.info
        ├── board.resolved.info
        └── capture.json
```

`.otto_cov_meta.json` records the tier and commit the collection ran at,
which `otto cov report` uses to capture a product left uncaptured.

(coverage-tristate)=
## Auto, on and off

`--cov/--no-cov` has three states, and its default is neither on nor off:

| You pass | What happens |
| --- | --- |
| neither flag | **Auto.** Retrieval runs when some product is instrumented **and** a `[coverage]` table is configured. |
| `--cov` | **Insist.** Refuses **before any test runs** when nothing is instrumented, or when the project has no `[coverage]` table. |
| `--no-cov` | **Off**, whatever the lab carries. |

`--cov-dir`, `--cov-report`, `--cov-report-dir` and `--cov-tickets-json` all
imply coverage, so pairing any of them with `--no-cov` is a usage error.
({class}`~otto.suite.run.RunOptions` applies the same rule to a Python
caller.) So is a `--cov-report-dir` that is, or contains, `--cov-dir`'s
`PATH/cov`: clearing the report would clear the coverage data it reports on.
A report beside it (`PATH/cov_report`) is fine.

A `--cov` refusal is one line plus a table of every product it examined and
what it concluded. An excerpt, at a narrow terminal:

```text
        coverage instrumentation
╭───────┬─────────┬──────────────╮
│ host  │ product │ instrumented │
├───────┼─────────┼──────────────┤
│ test1 │ agent   │ no           │
│ test2 │ agent   │ unknown      │
╰───────┴─────────┴──────────────╯
 unknown = the product cannot tell: override Product.instrumented(),
        or set `instrumented = true` on the [[products]] entry

error: otto test --cov: no instrumented product — coverage cannot be collected.
```

The refusal is printed on the console only. What the run log records is the
*auto* decision: retrieval switching itself on, staying off, or going ahead
with some products missing, each with the verdicts as a plain list.

There are three verdicts:

- **yes**: the artifact carries the compiler's coverage markers.
- **no**: it was scanned and carries none.
- **unknown**: otto could not tell, because the artifact is missing,
  unreadable, or an archive the scan cannot see inside. An unknown counts as
  *not* instrumented. It is the only verdict with a remedy, and the table's
  caption, shown only when an unknown is present, names it: override
  `Product.instrumented()`, or set `instrumented = true` on the
  `[[products]]` entry.

A product whose artifact the tests themselves build at run time is therefore
`unknown` when the decision is made, which is before the build: build it
first, or declare it instrumented:

```toml
[[products]]
name = "agent"
kind = "shell"
artifact = "build/agent"
instrumented = true
```

When no product exists on any coverage host, the refusal says so directly
instead of showing an empty table. When *some* products are instrumented and
others are not, retrieval goes ahead and warns, naming the ones that will
contribute nothing.

In auto mode a broken `[coverage].hosts` selector is one warning: coverage
stays off and the tests still run. Under `--cov` the same selector is an
error.

(coverage-awareness)=
## Check for coverage mode in your code: `ctx.cov`

Code running under otto can ask whether the lab is in coverage mode by
reading `ctx.cov` on the active {class}`~otto.context.OttoContext`, in a test,
a fixture, an instruction or a library script. It is information only:
reading it never cleans or fetches anything.

The usual reason to read it is a teardown that destroys more than the
product's own `uninstall` does: an `rm -rf` of a directory that holds a
`cov_dir`, a reboot (which empties `/tmp`), or the unload of an embedded
product, whose counters live in its memory ({ref}`coverage-embedded-reset`).
A product whose `uninstall` leaves `cov_dir` alone needs no branch:
uninstalling it under coverage loses nothing
({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

- **Under `otto test`** it is the run's own decision after resolving `--cov`,
  `--no-cov` or auto. It is also `True` when an auto run turned retrieval on
  by itself.
- **Everywhere else** (`otto run`, `otto host`, a script inside
  `open_context`) the answer is **detected** with the same auto rule: `True`
  when a product on a `[coverage].hosts` host is an instrumented build **and**
  a `[coverage]` table is configured. It is the same scan of local artifacts,
  and no host is contacted. It runs the first time something reads `ctx.cov`
  and is cached for the rest of the invocation, so a command that never asks
  pays nothing.

Only `otto test` overrides the detected answer; no other command has a
coverage flag. If detection cannot finish (a broken `[coverage].hosts`
selector, for example), `ctx.cov` is `False` and one warning is logged, just
as an auto `otto test` behaves.

In a test, read it from the
[`ctx` fixture](../../setup/test-reference.md#what-every-test-gets). Here the
product keeps its `cov_dir` under its install tree, so wiping the tree waits
for a run without coverage:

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

## Options

These are the coverage options of `otto test`; {doc}`../test/index` lists the
rest.

| Option | Default | Description |
| --- | --- | --- |
| `--cov` / `--no-cov` | auto | Force retrieval on or off; the default decides by itself ({ref}`coverage-tristate`). With retrieval on, each instrumented product's `.gcda` is fetched into `<run>/cov/<host_id>/<product>/`. |
| `--cov-dir PATH` | the run's own output directory | Stage coverage in `PATH/cov` instead of `<run>/cov/` ({ref}`coverage-cov-dir`). Implies `--cov`. |
| `--overwrite-cov-dir` | off | Allow `--cov-dir` to clear a non-empty `PATH/cov`; nothing else under `PATH` is touched. |
| `--cov-clean` / `--no-cov-clean` | `--cov-clean` | Reset every instrumented product's counters before the run, the same reset {doc}`clean` performs ({ref}`coverage-cov-clean-failures`). |
| `--cov-report`, `-r` | off | Also render the HTML report after the run, into `<run>/cov_report`. Implies `--cov`. A `docker_image` container the tests stopped is read stopped ({ref}`coverage-container-stop-to-flush`). |
| `--cov-report-dir PATH` | `<run>/cov_report` | Where to write the report. Implies `--cov-report`. |
| `--overwrite-cov-report-dir` | off | Allow `--cov-report-dir` to clear an existing, non-empty directory before the report is written. |
| `--report-title STR` | `Coverage Report` | Title in the report's header; used only with `--cov-report`. |
| `--cov-tickets-json PATH` | not written | Also write the per-ticket summary after the run ({ref}`coverage-tickets-json`). Implies `--cov-report`. Needs `[coverage.tickets]`, checked before any test runs. |

(coverage-cov-dir)=
## Choose where coverage lands

Use `--cov-dir` to stage coverage under a run directory you choose, for
example a persistent CI directory:

```console
$ otto --lab my_lab test --cov-dir /var/artifacts/myrun TestMyDevice
$ otto --lab my_lab cov report /var/artifacts/myrun --dir ./cov_report
```

`--cov-dir` implies `--cov`. `PATH` stands in for the run directory:
everything {ref}`a product's directory <coverage-run-tree-product>` holds lands
in `PATH/cov/<host_id>/<product>/`, exactly as it would under `<run>/cov/`,
and `otto cov report PATH` reads it. `PATH/cov` is created if it does not
exist, and must not be a symbolic link. If it exists and is not empty, the
run stops before it starts, rather than mix old coverage into the new
results. Pass `--overwrite-cov-dir` to clear `PATH/cov` first; nothing else
under `PATH` is touched:

```console
$ otto --lab my_lab test --cov-dir /var/artifacts/myrun --overwrite-cov-dir TestMyDevice
```

Leaving out every coverage flag leaves the decision to otto
({ref}`coverage-tristate`); `--no-cov` is how you say no outright.

## Render the report inline

`--cov-report` renders the HTML report right after the run, without a
separate `otto cov report`:

```console
$ otto --lab my_lab test --cov-report --cov-report-dir ./cov_report \
    --overwrite-cov-report-dir --report-title "Nightly" TestMyDevice
```

It uses the same collection model as a standalone report: the configured
tiers (colors, precedence), the exclusion rules, the unit-tier harvest (each
`kind = "unit"` tier's build directories, swept for `.gcda` at report time)
and the committed manual store (the captures under
`.otto/coverage/manual/`). Like collection, the inline report is best effort:
a problem with it is logged and never fails a successful test run, and the
`fail_under` floor is not checked ({ref}`coverage-fail-under`).

(coverage-cov-clean-failures)=
## The clean before the run

By default, a run with coverage on resets every instrumented product's
counters **before** the tests, the same per-kind reset {doc}`clean` performs:
`.gcda` files on Unix hosts and containers, a kernel module's sysfs reset, an
embedded board's `reset_fn`. This matters because `.gcda` counters **add
up**: without it, counts from earlier runs would leak into this one. A
long-running process keeps its counts through this clean;
{ref}`coverage-clean-running-process` gives the order that zeroes it.

The pre-run clean refuses **before any test runs** when it cannot clear a
counter, naming the host, the product and the fix: the same failure that
makes `otto cov clean` exit `1`. `--no-cov-clean` skips the reset and that
refusal only. It does **not** bypass the refusal for a missing `[coverage]`
table or a bad `hosts` selector, which comes from `--cov` itself
({ref}`coverage-tristate`).

To skip the clean and let coverage add up across runs:

```console
$ otto --lab my_lab test --cov --no-cov-clean TestMyDevice
```

## From Python

The end of an `otto test --cov` run calls the async library function
`collect_coverage()`; `otto cov get` calls `get_coverage()`, which adds the
command's rules on top of the same `collect_coverage()`. `run_coverage_report()`
builds the HTML report from what either fetched. All three are exported at
`otto.coverage`. To drive collection and reporting from your own Python (CI
glue or a custom pipeline), see the *Collecting coverage from Python* section
of {doc}`../../extend/python-library`.

## See also

- {doc}`index`: the collection workflow these options plug into.
- {doc}`long-running`: daemons and container processes.
- {doc}`../test/index`: every `otto test` option.
