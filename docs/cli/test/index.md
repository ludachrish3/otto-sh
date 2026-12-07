# otto test

*Reference.*

Run your projects' pytest tests, chosen by name, by marker expression or all
at once. To write a test, see {doc}`../../setup/writing-tests`; for how names
match, see {doc}`selection`.

Each [project](../../overview.md#projects-project-roots-and-ottopath)
keeps a `.otto/settings.toml` at its project root, and its **test
directories** are the ones that file's `tests` setting lists
({doc}`../../configuration/settings`). pytest collects them as it
always does: by default every `test_*.py` file in them, with its
`Test`-prefixed classes and `test_`-prefixed functions.

`otto test` is one command: the tests to run are positional name
arguments, `--all` runs every test, and `--list-tests` shows what a selection
would run.

## `otto test --help`

```{raw} html
:file: ../../_static/generated/termynal/help-test.html
```

The capture comes from the docs' example project, `acme`, so its flags are
`--acme-message` and `--acme-note`, and the first's default reads
`hello from acme`; in a scaffolded project they name that project.

## Synopsis

```text
otto test [OPTIONS] [NAMES...]...
```

In practice you use one of these forms:

```text
otto --lab LAB test [OPTIONS] NAMES...
otto --lab LAB test [OPTIONS] -m EXPR [NAMES...]
otto --lab LAB test --all [OPTIONS]
otto test --list-tests [NAMES...] [--markers EXPR]
otto test --list-markers
```

- **`NAMES`** are tests to run, any number of them: a test name
  (`test_reboot`), a class name (`TestDevice`, every test in it) or both
  (`TestDevice::test_reboot`). Each name is looked up in every project that
  takes part in the run ({ref}`project-scope`). {doc}`selection` has the forms and how they match.
- **A run needs a name, `-m` or `--all`.** With none of them, `otto test`
  exits 2 with `otto test needs a test name, -m EXPR, or --all to run every
  test`, so a bare `otto test` never starts a whole run by accident. `-m`
  alone selects by marker; with names, it narrows the named tests. `--all`
  runs every test and takes no names and no `-m`
  ({ref}`run-every-test`).
- **Options and names mix freely.** `otto test TestDevice --firmware 2.1` and
  `otto test --firmware 2.1 TestDevice` are the same command.
- **`--help` and the `--list-*` flags** answer and exit before that check, so
  they need no name. `--list-tests` and `--list-markers` also need no
  `--lab`: they read what pytest collects from the test files. A run does
need `--lab`. Without one
  they show every project that `-E` has not switched off and say so ({ref}`project-scope-active`); with
  `--lab` they show only the projects active for that lab and contact no host.
- **Global options go before `test`.** `--lab`, `-n` (dry run) and
  `--log-level` belong to `otto` itself
  ([Global options](../global-options.md)):
  `otto --lab my_lab --log-level DEBUG test TestDevice`.

## Coming from pytest

`otto test` runs pytest, so what you know carries over:

| In pytest | With `otto test` |
| --- | --- |
| node ID `tests/test_device.py::TestDevice::test_reboot` | a name without the file: `TestDevice::test_reboot`, `TestDevice` or `test_reboot` |
| a parametrized ID, `test_up[eth0]` | its base name, `test_up`, which runs every variant |
| `-m EXPR` | `-m EXPR`, pytest's own marker expression |
| fixtures, `conftest.py`, markers, plugins | work as-is |

{doc}`selection` has the details of names and `-m`. On top of pytest, the
command line adds:

- **the lab:** `otto --lab NAME test ...` picks the lab whose hosts the
  tests reach ([Global options](../global-options.md));
- **options:** the flags of every options class that covers `otto test`
  (an entry `"test"`, or `otto.EVERY_VERB`; [Options](#options));
- **repeating:** `--iterations`, `--duration` and `--threshold`
  ([Repeating a test](#repeating-a-test));
- **monitoring:** `--monitor` samples the hosts for the whole run
  ([Monitoring a run](#monitoring-a-run));
- **a results layout:** each run gets its own directory, with its logs,
  `junit.xml` and the per-module and per-test directories otto's fixtures
  hand out ([Where a run's files go](#where-a-runs-files-go)).

## Running tests

```bash
otto --lab my_lab test TestDevice                     # every test in TestDevice
otto --lab my_lab test TestDevice --firmware 2.1      # with a registered flag
otto --lab my_lab test test_login TestB::test_plain   # a test by name, any class; one test in TestB
otto --lab my_lab test -m "not integration"           # by marker expression
otto --lab my_lab test --all                          # every test
otto --lab my_lab test TestDevice -m slow             # TestDevice's tests marked slow
otto test --list-tests                                # every test, grouped
otto test --list-tests --markers slow TestDevice      # what that selection would run
otto test --list-markers                              # each project's own markers, then the shared ones
otto --lab my_lab -n test TestDevice                  # dry run: what would run, nothing runs
```

(run-every-test)=

### Running every test

`--all` runs every test of every project that takes part in the run:

```bash
otto --lab my_lab test --all
```

It takes no names and no `-m`: with either, `otto test` exits 2, since
`--all` would ignore them. A bare `otto test` runs nothing; it exits 2 and
names `--all`.

Names tab-complete; see {doc}`selection`. Tests can also run from Python,
without the command line; see
[Running tests from Python](../../extend/python-library.md#running-tests-from-python)
under Extend.

## Options

| Option | Default | Description |
| ------ | ------- | ----------- |
| `--list-tests` | | List what the names and `--markers` select, grouped by project, module and class, and exit |
| `--list-markers` | | List each project's own markers, then otto's built-in markers and pytest's and its plugins', and exit |
| `--all` | | Run every test of every project that takes part; takes no names and no `--markers` ({ref}`run-every-test`) |
| `--markers, -m EXPR` | `""` | Pytest marker expression, such as `"not slow"`. Narrows the named tests, or selects on its own when no name is given |
| `--random / --no-random` | on | Shuffle test order (pytest-randomly); the seed is logged at session start. `--no-random` runs tests in source order |
| `--seed N` | drawn | Fix the random-order seed to reproduce a previous run's order (implies `--random`; refused with `--no-random`) |
| `--iterations, -i N` | `0` | Repeat each test N times in one setup/teardown cycle |
| `--duration, -d N` | `0` | Repeat tests for SECONDS in one setup/teardown cycle |
| `--threshold FLOAT` | `100.0` | Minimum per-test pass rate percent when repeating with `--iterations`/`--duration` (0-100) |
| `--results PATH` | auto | JUnit XML output path |
| `--cov / --no-cov` | auto | Collect gcov coverage from remotes after the run; with neither flag, on when a product built with coverage counters is found ({ref}`coverage-tristate`) |
| `--cov-dir PATH` | the run dir | Stage coverage in `PATH/cov`; the default stages in `<run dir>/cov` (implies `--cov`) |
| `--overwrite-cov-dir` | off | Allow `--cov-dir` to clear a non-empty `PATH/cov` |
| `--cov-clean / --no-cov-clean` | on | Reset every instrumented product's counters before the run, each its own way (see {doc}`../cov/clean`) |
| `--cov-report, -r` | off | Generate an HTML coverage report after the run (implies `--cov`) |
| `--cov-report-dir PATH` | `<run dir>/cov_report` | Override HTML report destination (implies `--cov-report`) |
| `--overwrite-cov-report-dir` | off | Allow `--cov-report-dir` to clear an existing non-empty dir |
| `--report-title NAME` | `Coverage Report` | Title shown in the HTML report header (with `--cov-report`) |
| `--cov-tickets-json PATH` | not written | Also write a per-ticket coverage summary after the run (implies `--cov-report`; see {ref}`coverage-tickets-json`) |
| `--monitor / --no-monitor` | off | Collect host performance metrics for the entire run |
| `--monitor-interval SECONDS` | `5.0` | Sampling interval for `--monitor` (minimum 1.0) |
| `--monitor-output PATH` | `<run dir>/monitor.json` | Override monitor data destination (`.json` or `.db`; implies `--monitor`) |
| `--monitor-hosts REGEX` | all hosts | Regex FULLY matched against host IDs (`re.fullmatch`) restricting which hosts `--monitor` samples — `sensor` does not select `sensor-1`; write `sensor.*` (implies `--monitor`) |

The implications in this table are the library's:
{class}`~otto.suite.run.RunOptions` applies them for `otto.run_tests` too.

`otto test` also takes the flags of every options class that covers
`otto test` (an entry `"test"`, or `otto.EVERY_VERB`), and `otto test --help` lists them with the
rest. A test reads their values with
[`ctx.options(Cls)`](../../setup/test-reference.md#what-every-test-gets); see
{doc}`../../setup/options-classes` for declaring a class. A value that fails the
class's validation stops the run with exit code 2 before any test runs.

### Listing tests

`--list-tests` runs pytest's collection and prints what
the names and `--markers` select, grouped by project, module and class. Each
parametrization is listed:

```console
$ otto test --list-tests
demo 0.1.0
└── test_example.py
    ├── TestExample
    │   ├── test_logs_message
    │   └── test_expect_and_artifacts
    └── test_example_function
no lab selected, showing every project; -l <lab> narrows
```

Give names to see what they select. A bare test name matches it in any class:

```console
$ otto test --list-tests test_logs_message
demo 0.1.0
└── test_example.py
    └── TestExample
        └── test_logs_message
no lab selected, showing every project; -l <lab> narrows
```

With no names and no `--markers` it lists every collected test of the
projects that take part. A project that does not (inactive for the `--lab`, or
switched off with `-E`) has no tree and is not searched; what the command
says about it is in
[Tests and listings search only the active projects](../projects.md#tests-and-listings-search-only-the-active-projects).
`--list-tests --lab` loads
the lab, which builds the reservation backend as `--list-products --lab` does
(the reservation is not evaluated; `-R` skips it). Every
listing is a fresh pytest collection of the files it covers, and what it
collects updates the test-name cache
([What a run collects](selection.md#what-a-run-collects)).

### Dry run

`otto -n test NAMES` (or `--dry-run`) runs nothing. It builds and validates
the registered options exactly as a real run would, so a bad value fails the
same way, and prints what the run would do, then the tests the run would
run:

```console
$ otto --lab example_lab -n test TestExample
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be
         contacted.
dry run: no command body was run and no device was contacted
  would run: otto test TestExample
  options:
    ProjectOptions: demo_message='hello from demo'
    SuiteOptions: demo_note='message.txt'
  lab: example_lab (2 hosts)
dry run: pytest collected these tests; nothing ran
demo 0.1.0
└── test_example.py
    └── TestExample
        ├── test_logs_message
        └── test_expect_and_artifacts
```

The test list is the run's own pytest collection, with `--collect-only`: the
same files a run would collect, parametrizations expanded and the marker
expression evaluated. Collecting imports those test files and their
conftests, so module-level code in them runs; no test, fixture or host is
touched. An unknown name is refused with the same did-you-mean a run gives.
What a dry run means for every command, including how sensitive option
values are shown, is {doc}`../dry-run`.

### Test order and reproducibility

Tests run in a **random order** by default (pytest-randomly), so an order
dependence between two tests surfaces as a failure instead of hiding behind
source order. Before each test, pytest-randomly also resets Python's `random`
module to a seed derived from the run's seed and the test's ID, so a test
that draws random numbers draws the same ones whatever order it runs in.
Every run logs the seed it drew at session start:

```text
INFO     random test order, seed 1234 (reproduce with --seed 1234)
```

Pass that value back to replay the exact order that failed, or opt out for
tests that genuinely depend on each other:

```bash
otto --lab my_lab test --seed 1234 TestDevice      # same order as the run that logged 1234
otto --lab my_lab test --no-random TestDevice      # collection order
```

`--seed` implies `--random`; combining it with `--no-random` is a usage
error (exit 2).

### Where a run's files go

Each run writes into its own output directory,
`<xdir>/test/<timestamp>/` ([Output directories](../output-directories.md)),
called `<run dir>` on this page, and prints the path when it ends. The run's
logs and `junit.xml` sit at the top. Below them, the directories the
[`module_dir` and `test_dir` fixtures](../../setup/test-reference.md#what-every-test-gets)
hand out mirror each test's pytest ID:

```text
<xdir>/test/20260906_143205_412/
├── console.log
├── verbose.log
├── junit.xml
├── test_router/                 module_dir for tests/test_router.py
│   ├── TestRouter/
│   │   └── test_uplink/         test_dir for TestRouter::test_uplink
│   └── test_plain/              test_dir for the plain function test_plain
└── switch/
    └── test_ports/              module_dir for tests/switch/test_ports.py
```

- **A module's directory** is its path under the project's test directory,
  without `.py`: `tests/test_router.py` gives `test_router/`, and
  `tests/switch/test_ports.py` gives `switch/test_ports/`.
- **A test's directory** is inside its module's, under its class if it has
  one. Parametrized names are made filesystem-safe: `test_up[eth0]` becomes
  `test_up_eth0_`.
- **With more than one project configured** (each with a test directory), each
  project's directories go under a directory named after the project,
  `<run dir>/<project>/test_router/...`, whichever projects the names turn out to
  match. A single-project setup keeps the shorter layout.
- **The JUnit file** is `<run dir>/junit.xml`, or `--results PATH`. With
  several projects, each project runs its own pytest session and writes its own
  file, so none overwrites another: `junit_<project>.xml`, and an explicit
  `--results PATH` gets `_<project>` appended to its stem (`--results
  custom.xml` becomes `custom_alpha.xml`, `custom_beta.xml`, ... for projects
  `alpha` and `beta`). A project with no selected test leaves no file.
- **Directories are created when a test first asks for them,** like pytest's
  `tmp_path`. A test that never names `module_dir` or `test_dir` leaves
  nothing behind.

### Repeating a test

`--iterations` repeats each test N times inside a single setup/teardown cycle;
`--duration` repeats for N seconds in the same cycle. Given both, testing stops
at whichever limit is reached first. `--threshold` sets the minimum per-test
pass rate the repeated run must clear:

```bash
otto --lab my_lab test TestDevice --iterations 50 --threshold 95
```

In a repeated run the threshold decides the exit code: 0 when every test's
pass rate is at or above it, 3 when one is below it. Failed iterations still
show as failures in the report and the JUnit file, but they do not by
themselves fail the run. Only an iteration that passes counts toward the pass
rate: one that fails, is skipped or is an expected failure (`xfail`) counts
against it. The default `--threshold` is 100, so a repeated run with the
default exits 3 when any iteration of any test does not pass. A run is repeated
as soon as `--iterations` or `--duration` is given, `--iterations 1` included.
A repeated run that stops early (`-x`, `--maxfail`) was not completed, so the
threshold does not judge it and it exits with pytest's code.

Anything that is not a failed iteration exits with pytest's own code whatever
the threshold: a setup or teardown error (1), a collection error, and a
failing test in a run that is not repeated (1). With several projects in one
run, the largest pytest code among them is the run's, and the threshold
decides only when failed iterations are all that failed in every project.
3 means an unstable run and nothing else; see
[Exit codes](../exit-codes.md).

Each iteration gets its own artifact directory, so one repeat's logs and
files cannot overwrite the previous one's. The `test_dir` a test writes into
gets one more level, `iteration_1/`, then `iteration_2/`, and so on, numbered
to match the `--- <test name> iteration 1 ---` banners in the log:

```text
<run dir>/
└── test_device/
    └── TestDevice/
        └── test_capture_logs/
            ├── iteration_1/
            │   └── device.log
            ├── iteration_2/
            │   └── device.log
            └── iteration_3/
                └── device.log
```

Without `--iterations` or `--duration` there is no extra level. `module_dir`
never moves either way.

### Monitoring a run

`--monitor` samples every host — or those `--monitor-hosts` matches — on a
fixed interval for the whole run, emitting per-test start and end events
automatically. At the end a `format:1` JSON snapshot of every metric and event
is written to `<run dir>/monitor.json`, loadable with `otto monitor <path>`
([Reviewing a capture](../monitor/review.md#reviewing-a-capture)):

```bash
otto --lab my_lab test --monitor --monitor-interval 2 --monitor-hosts router TestPerformance
```

`--monitor-output` overrides that destination and infers the format from the
suffix: `.json` writes the self-contained snapshot, `.db` a SQLite session
archive. Both load the same way. To read the data from a script, write `.db`
and query it with any SQLite client: {ref}`monitor-headless` lists its tables.

`--monitor-hosts` is fully matched against host ids (`re.fullmatch`), so
`sensor` does not select `sensor-1` — write `sensor.*`. A pattern that matches
none of the hosts the run may walk **stops the run before any test executes**,
naming the pattern, the size of the set it was matched against, and the
wildcard to add. That refusal exits 4 (pytest's usage-error code) with a
message beginning `--monitor-hosts:`; a malformed regex or a
`--monitor-interval` below the floor is refused earlier, at parse time, with
exit 2.

Hosts are sampled over a shell (Unix hosts) or over SNMP (a host that declares
an `snmp` block). A selection with nothing sampleable in it, or a lab with no
hosts at all, also stops the run before any test executes, with the
same exit 4 and a message beginning `--monitor:`. When only some of the selected
hosts can be sampled, the run samples those and names the rest once, at start
(see {ref}`the line live mode prints <monitor-not-monitoring>`).

A single test can also start and stop a monitor of its own through the
`monitor` fixture (collection only, no dashboard); see
[Monitoring from a test](../../setup/test-recipes.md#monitoring-from-a-test).

## Markers

`-m EXPR` selects by marker ({doc}`selection`). Declare your own markers,
such as `integration` or `slow`, in the project's `pyproject.toml`, where pytest
reads them:

```toml
[tool.pytest.ini_options]
markers = [
    "integration: needs a live device",
    "slow: takes more than a minute",
]
```

`otto test --list-markers` prints one panel per participating project (every
project without `--lab`; see {ref}`project-scope`), then one column holding
two panels, one above the other, for the markers no project owns:

- **A project's panel** lists only that project's own markers: the ones
  registered from a file in the project (its pytest config, a conftest, a
  plugin of its own) and the ones its tests apply that nothing registers. A
  project with none says `(none of its own)`. A plugin installed into the
  environment is listed as shared, even one only this project depends on or
  one in a virtual environment kept inside the project.
- **otto (built in)** lists the markers otto itself adds, `ensure` and
  `retry`.
- **pytest and plugins** lists the markers pytest and the plugins otto runs
  with provide, such as `parametrize`, `skipif` and `asyncio`, once however
  many projects know them.

In a project made with `otto init`, which registers no markers of its own,
the listing looks like this. The **pytest and plugins** panel depends on the
plugins installed in your environment, so yours differs:

```console
$ otto test --list-markers
 ╭────────────── demo 0.1.0 ──────────────╮  ╭─────────── otto (built in) ────────────╮
 │                                        │  │                                        │
 │ (none of its own)                      │  │ • ensure(*steps): converge the lab     │
 │                                        │  │ through STEPS, in order, before        │
 ╰────────────────────────────────────────╯  │ the test body — steps: installed,      │
                                             │ uninstalled, clean; or the single      │
                                             │ step none (touch nothing). The         │
                                             │ closest marker (test, then class,      │
                                             │ then module) replaces the whole        │
                                             │ path; an unmarked test converges       │
                                             │ nothing.                               │
                                             │ • retry(n): re-run a failed test       │
                                             │ body until it passes, n TOTAL          │
                                             │ attempts (retry(2) = one retry);       │
                                             │ the body must be idempotent            │
                                             │                                        │
                                             ╰────────────────────────────────────────╯
                                             ╭────────── pytest and plugins ──────────╮
                                             │                                        │
                                             │ • anyio                                │
                                             │ • asyncio                              │
                                             │ • parametrize                          │
                                             │ • skip                                 │
                                             │ • skipif                               │
                                             │ • timeout                              │
                                             │ • xfail                                │
                                             │   ...                                  │
                                             ╰────────────────────────────────────────╯

no lab selected, showing every project; -l <lab> narrows
```

The listing reads what pytest recorded when it last collected each project's
tests. When a project's test-name cache must be collected whole (the first
time, for instance; see [What the cache can't follow](selection.md#what-the-cache-cant-follow)),
`--list-markers` collects it first; otherwise it collects nothing. TAB for
`--markers` still offers every marker, whichever panel lists it.

pytest, otto and the plugins otto runs with provide these markers in every
run:

`@pytest.mark.timeout(seconds)`
: Fail the test if it runs longer than *seconds*.

`@pytest.mark.retry(n)`
: Re-run a failed test body until it passes, *n* total attempts
  (`retry(2)` is one retry); the body must be idempotent.

`@pytest.mark.ensure("installed")`
: Converge the lab through the named steps before the test; see
  [Declaring lab state](../../setup/test-reference.md#declaring-lab-state-the-ensure-marker).

`@pytest.mark.parametrize("arg", [values])`
: Run the test once per value.  Each parameter combination gets its own
  `test_dir`.

`@pytest.mark.asyncio(loop_scope="class")`
: Run a test, class or module on an event loop of its own (`"class"`,
  `"module"` or `"function"`) instead of the run's one loop; see
  {doc}`../../setup/host-scopes`.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | Every selected test passed, or a listing, dry run or `--help` finished. |
| `1` | A test failed, or a setup or teardown errored. |
| `2` | A usage error: no name, `-m` or `--all`; `--all` with names or `-m`; an unknown test name; `--seed` with `--no-random`; a bad option value; or no `--lab`. |
| `3` | A repeated run (`--iterations` or `--duration`) fell below `--threshold` ([Repeating a test](#repeating-a-test)). |
| `4` | pytest's usage-error code, which `--monitor` and `--monitor-hosts` also use when nothing can be sampled ([Monitoring a run](#monitoring-a-run)). |
| `5` | pytest collected no tests. |
| `130`, `143` | Stopped by `Ctrl+C` (SIGINT) or SIGTERM. |

{doc}`../exit-codes` lists the codes every command shares.

## Common errors

A bare `otto test` runs nothing:

```console
$ otto --lab example_lab test
Usage: otto test [OPTIONS] [NAMES...]...
Try 'otto test -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ otto test needs a test name, -m EXPR, or --all to run every test (see otto test      │
│ --help)                                                                              │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

`--all` takes no names and no `-m`:

```console
$ otto --lab example_lab test --all -m slow
Usage: otto test [OPTIONS] [NAMES...]...
Try 'otto test -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ --all runs every test: give it no test names and no -m                               │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

A name that matches no collected test is refused, with a suggestion when one
is close:

```console
$ otto --lab example_lab -n test TestExampel
...
Usage: otto test [OPTIONS] [NAMES...]...
Try 'otto test -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for NAMES: no collected test matches: 'TestExampel' (did you mean:     │
│ TestExample?)                                                                        │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

`--seed` with `--no-random` is refused:

```console
$ otto --lab example_lab test --seed 3 --no-random --all
Usage: otto test [OPTIONS] [NAMES...]...
Try 'otto test -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ Invalid value: --seed cannot be combined with --no-random: a --seed with nothing to  │
│ --seed                                                                               │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

## See also

- {doc}`selection`: how names and `-m` select tests, and how names complete.
- {doc}`../../setup/writing-tests`: write a test.
- {doc}`../exit-codes`: what each exit code means.
- {doc}`../monitor/index`: review a `--monitor` capture.
- {doc}`../dry-run`: what a dry run shows.
