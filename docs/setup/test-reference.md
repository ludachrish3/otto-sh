# Test fixtures and the `ensure` marker

*Reference.*

Lists what otto adds to pytest: the fixtures every test can request, the
markers otto runs with, the event loop tests share and the
{term}`ensure marker`. To write a test step by step, see {doc}`writing-tests`.

otto tests are pytest tests. pytest's own documentation is the reference for
pytest itself; this page covers the parts otto adds and the pytest terms the
other test pages use. How `otto test` selects and runs tests, and its flags,
are in {doc}`../cli/test/index`.

## pytest's terms

These pages use pytest's words for the parts of a test:

| Term | In an otto project | pytest docs |
| --- | --- | --- |
| test function | a `test_`-prefixed function or method; pytest runs each one as a test | {external+pytest:ref}`Test discovery <test discovery>` |
| test class | a `Test`-prefixed class that groups test methods; other frameworks call this a {term}`suite` | [Group tests in a class](https://docs.pytest.org/en/stable/getting-started.html#group-multiple-tests-in-a-class) |
| test module | a `test_*.py` file | {external+pytest:ref}`Test discovery <test discovery>` |
| test directory | a directory the project's `tests` setting lists; pytest collects the test modules in it at any depth | {external+pytest:ref}`Test discovery <test discovery>` |
| `conftest.py` | a file whose fixtures every test in its directory, and below, can use | {external+pytest:ref}`conftest.py <conftest.py>` |
| fixture | setup and teardown a test requests by naming it as a parameter | {external+pytest:doc}`how-to/fixtures`, {external+pytest:doc}`reference/fixtures` |
| marker | a `@pytest.mark.NAME` label on a test, class or module; `-m` selects by it | {external+pytest:doc}`how-to/mark` |
| parametrize | `@pytest.mark.parametrize`, which runs one test once per value | {external+pytest:doc}`how-to/parametrize` |

Tests written with `unittest.TestCase` run too, the way pytest runs them:
{external+pytest:doc}`how-to/unittest`.

## What every test gets

otto's additions arrive as fixtures: a test, or another fixture, names one in
its signature. They work the same in a test class and in a test function.

| | Free: runs for every test | On request: name it in the signature |
| --- | --- | --- |
| whole run | one event loop; the hosts it opened are closed when the run ends | `ctx` |
| per module | | `module_dir` |
| per test | the `ensure` marker's converge; a start banner in the log; monitor start and end events under `--monitor`; `expect` failures failing the test | `test_dir`, `expect`, `monitor` |

A test that uses all of them:

```python
from pathlib import Path

from otto import OttoContext
from otto.lab import get_host
from otto.suite import ExpectCollector, MonitorHandle


async def test_everything(
    ctx: OttoContext,
    module_dir: Path,
    test_dir: Path,
    expect: ExpectCollector,
    monitor: MonitorHandle,
) -> None:
    dut = get_host("dut1")
    await monitor.start(hosts=[dut])
    result = (await dut.run("uname -r")).only
    expect(result.output.startswith("6."), msg="expected a 6.x kernel")
    (test_dir / "kernel.txt").write_text(result.output)
    (module_dir / "seen.txt").write_text(f"cov={ctx.cov}\n")
```

Hosts are not a fixture: a test gets them with `all_hosts()` or
`get_host(id)` from `otto.lab`
([Hosts in a test](writing-tests.md#hosts-in-a-test), {doc}`selecting-hosts`).

### `ctx`

The active {class}`~otto.context.OttoContext`, one object for the whole run.
It is session-scoped, so a fixture of any scope may request it.

- `ctx.options(Cls)` reads this run's values of any {term}`options class`
  ({doc}`options-classes`). `ctx.options(Cls)` and `otto.get_options(Cls)`
  take the same options class and return the same values: use `ctx.options`
  where you have `ctx`, and `otto.get_options` where you do not.
- `ctx.cov` is whether this run collects coverage. Branch on it when a
  teardown would otherwise erase the counters; the example is in
  {ref}`coverage-awareness`.

```python
from otto import OttoContext

from acme_instructions import DeviceTestOptions


async def test_firmware(ctx: OttoContext) -> None:
    firmware = ctx.options(DeviceTestOptions).firmware
    assert firmware != ""
```

### `module_dir`

A `Path` shared by every test in the module, for artifacts that belong to the
whole file. A plain test function and every class in the same file share it;
a class that wants a shared space of its own makes a subdirectory. It is
module-scoped.

The directory is the module's path under the project's test directory,
without `.py`: `tests/test_router.py` gives `<run dir>/test_router/`, and
`tests/switch/test_ports.py` gives `<run dir>/switch/test_ports/`.

### `test_dir`

A `Path` that is this test's own: `<module_dir>/<Class>/<test name>`, with any
classes outermost first.

- Parametrized names are made safe for the file system: `test_up[eth0]`
  becomes `test_up_eth0_`.
- In a repeating run (`--iterations` or `--duration`), each repeat gets one
  more level, `iteration_1`, `iteration_2` and so on, so a repeat never
  overwrites the previous one's files.

Both `module_dir` and `test_dir` are created when first requested, like
pytest's `tmp_path`, so a test that never names them leaves nothing behind.
Where they sit under the run's {term}`output directory`, and how a run across
several projects nests them, is in
[Where a run's files go](../cli/test/index.md#where-a-runs-files-go).

### `expect`

Non-fatal assertions: an {class}`~otto.suite.expect.ExpectCollector`, called
as `expect(condition, *, msg=None)`.

- A false `condition` records a failure and the test keeps running. Each
  failure is logged at the moment it happens, as `EXPECT FAILED` with the
  call's file and line.
- When the body returns, the test fails, in the call phase like any other
  failure, with one combined report:
  `N expectation(s) failed:` followed by each failure.
- A hard `assert`, or any other exception, in the body still wins: the test
  fails with that exception, and the failures already recorded stay logged.
- `expect.failures` is the list of reports recorded so far, for a test that
  wants to inspect them.
- Under `@pytest.mark.retry` and `--iterations`, each attempt starts with an
  empty list and is judged on its own.

Each report holds the call's source (every line of a call that spans lines),
the `msg` if you gave one, and `Values:`, the plain variable names the call
reads with their values. Attribute chains are never evaluated, so no property
runs. A value that defines `__otto_summary__`
({class}`~otto.suite.expect.OttoSummary`) shows that one-line summary: otto's
hosts, labs, the run context and command results all do. Anything else shows a
`repr` cut at 100 characters. A variable whose name looks like a credential
(`password`, `passwd`, `passphrase`, `secret`, `token`, or `pw` / `pwd` as a
whole underscore-separated part, such as `db_pwd`) shows `'***'`, and so does
the value under such a key in any mapping the report shows.

```text
test_config.py:6
  expect("ntp server" in config, msg="NTP is not configured")
  Message: NTP is not configured
  Values: config = 'hostname edge1\ninterface eth0\n ip address 10.0.0.1/24\ninterface eth1\n ip address 10.0.1.1/24\nl…
```

The [expect recipe](test-recipes.md#non-fatal-assertions-with-expect) shows it
at work.

### `monitor`

A per-test metrics monitor, a {class}`~otto.suite.monitor_fixture.MonitorHandle`.
It collects samples and serves no dashboard.

`await monitor.start(*, hosts=None, targets=None, interval=5, parsers=None, db_path=None)`
: Start sampling. Give exactly one of `hosts` and `targets`.

  - `hosts`: the hosts to sample. Unix hosts are sampled over a shell, and
    hosts with an `snmp` block over SNMP.
  - `targets`: per-host targets, to give different hosts different parsers.
  - `interval`: seconds between samples, or a `timedelta`; at least 1 second.
  - `parsers`: shell parsers for every Unix host in `hosts`.
  - `db_path`: an SQLite archive to write. `None` keeps the data in memory.
    Review an archive afterwards with `otto monitor <file>.db`.

  It raises `MonitorInputError` for neither or both of `hosts` and
  `targets`, an interval below the floor, or a host otto cannot sample (an
  embedded console, for example), and `RuntimeError` when already started.

`await monitor.event(label, *, color=..., dash="dash")`
: Mark the timeline with a labeled event. `label` can't be blank. `color` is
  a hex string, `#rrggbb` or the short `#rgb` (stored as lowercase
  `#rrggbb`); a CSS name such as `"red"` is refused. `dash` is one of
  `solid`, `dot`, `dash`, `longdash`, `dashdot` and `longdashdot`. The
  arguments are checked as soon as the call is made, and a bad one raises
  `pydantic.ValidationError` (a `ValueError`). While this test's monitor is
  started, the event goes to it; otherwise, under `otto test --monitor`, it
  goes to the run's timeline, and with neither it does nothing.

`await monitor.stop()`
: Stop sampling and close the archive. Calling it twice is harmless. The
  fixture calls it for you when the test ends, even when the test fails, so a
  `db_path=` archive always gets its end time.

`monitor.results()`
: The collected series, `{"host/metric": [(timestamp, value), ...]}`. Empty
  when the monitor never started. Still readable after `stop()`, until the
  next `start()`.

`monitor.events()`
: The recorded events, readable the same way.

`monitor.started`
: Whether the monitor is sampling now.

The [monitoring recipe](test-recipes.md#monitoring-from-a-test) shows it at
work.

## Markers

pytest, otto and the plugins otto runs with provide these markers in every
run. `otto test --list-markers` lists every marker a project can select on,
its own included; [Markers](../cli/test/index.md#markers) says where to
declare your own.

| Marker | Comes from | What it does |
| --- | --- | --- |
| `@pytest.mark.ensure(*steps)` | otto | Converges the lab before the test ([below](#declaring-lab-state-the-ensure-marker)). |
| `@pytest.mark.retry(n)` | otto | Runs a failed test body again, up to `n` attempts in total. |
| `@pytest.mark.timeout(seconds)` | pytest-timeout | Fails the test if it runs longer than `seconds`. |
| `@pytest.mark.parametrize(names, values)` | pytest | Runs the test once per value; each gets its own `test_dir`. |
| `@pytest.mark.asyncio(loop_scope=...)` | pytest-asyncio | Runs a test, class or module on an event loop of its own ({doc}`host-scopes`). |
| `@pytest.mark.skip`, `skipif`, `xfail` | pytest | Skip a test, skip it on a condition, or expect it to fail. |

### `retry`

`@pytest.mark.retry(n)` gives a test `n` attempts in total: `retry(2)` is one
retry. Only the test body runs again. Fixtures are set up once and keep the
failed attempt's state, so retry suits a body that can safely run twice.

- Every failed attempt is logged at `WARNING`, and the run's summary lists the
  tests that needed a retry. The JUnit report gains a `retry_attempts`
  property, so a pass after a retry is recorded, never hidden.
- `pytest.fail()` counts as a failed attempt. A `pytest.skip()` or an
  `xfail` ends the attempts with that outcome.
- Each attempt gets its own `timeout`, and a timed-out attempt is retried, so
  a retried test can take up to `n` times its timeout.

### `timeout`

`@pytest.mark.timeout(seconds)` comes from pytest-timeout. otto sets no
default timeout, so a test runs without one unless it is marked. On a class
or a module (`pytestmark`), the marker applies to each test in it.

## Event loops

otto runs pytest-asyncio in auto mode, so an `async def` test or fixture needs
no `@pytest.mark.asyncio`. Every test and every async fixture runs on **one**
event loop for the whole run, unless it pins a narrower one with
`@pytest.mark.asyncio(loop_scope=...)`. A host connects on first use, every
later test reuses that connection, and otto closes it when the run ends.

| pytest-asyncio setting | Value under `otto test` |
| --- | --- |
| `asyncio_mode` | `auto` |
| `asyncio_default_test_loop_scope` | `session` |
| `asyncio_default_fixture_loop_scope` | `session` |

otto passes these on pytest's command line, so a project's own pytest
configuration can't change them. {doc}`host-scopes` is the home for loops:
when and how to pin, and the rules that come with a pin.

## Declaring lab state: the `ensure` marker

```python
import pytest


@pytest.mark.ensure("clean", "installed")  # every test: cleanup, then a fresh install
class TestWidget:
    async def test_fresh_install_boots(self) -> None: ...

    @pytest.mark.ensure("installed")  # this test: one status sweep
    async def test_service_answers(self) -> None: ...

    @pytest.mark.ensure("none")  # this test: touch nothing
    async def test_reads_only(self) -> None: ...
```

The marker's arguments are a **path**: steps that run in the written order
before the test body. Each step does only the work the lab's state needs:

`installed`
: Runs each project's `install` unless the lab is already installed. A partly
  installed lab is uninstalled first, then installed.

`uninstalled`
: Runs `uninstall` unless the lab is already fully uninstalled.

`clean`
: Runs `cleanup` unless the lab is already clean, which is stricter than
  uninstalled: {term}`dev tools <dev tool>`,
  {term}`toolchain tools <toolchain tool>` and coverage counters count too.
  Under `otto test --cov` that cleanup removes the counters collected so far,
  so a coverage suite marks `ensure("uninstalled", "installed")` instead
  ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

`none`
: Converges nothing. It must be the only step in its path; use it to exempt
  one test from its class's marker.

To mark every test in a module, set `pytestmark`:

```python
import pytest

pytestmark = pytest.mark.ensure("installed")
```

### Which marker applies

The closest marker wins outright (test, then class, then the module's
`pytestmark`) and nothing merges: a class path of `("clean", "installed")`
under a test marked `("installed")` gives that test `("installed")` alone. An
unmarked test converges nothing.

### What a step runs, and how it fails

Each step calls the same `otto.project` function that `otto run <verb>
--ensure` calls (`ensure_installed`, `ensure_uninstalled` or `ensure_clean`),
on the same event loop as the test body. What each {term}`project instruction`
does, and how a project customizes it, is in {doc}`../cli/run/defaults`;
which of `otto test`'s flags reach an install body is in
[Which flags reach an install body under `otto test`](options-advanced.md#which-flags-reach-an-install-body-under-otto-test).

- A step with nothing to do (for example "already installed") passes.
- A convergence that fails **errors the test, naming the failing host**,
  never a skip. The error is an {class}`~otto.errors.EnsureStateError` whose
  message starts `ensure installed failed:` (or the step that failed).
- A misspelled step, an empty marker, or `none` combined with another step
  stops the run at collection, before any test runs:

  ```text
  tests/test_widget.py::TestWidget::test_boots: @pytest.mark.ensure('instaled',): unknown step 'instaled'; steps are installed, uninstalled, clean, none
  ```

### What each step reads, and what it costs

- **The guarantee is per test case.** The marker is a function-scoped autouse
  fixture. When the state already holds, the cost is one probe of it, but not
  the same probe for all three steps. `installed` and `uninstalled` ask
  `status()`, which counts the *counted* projects' products. `clean` asks
  `is_clean()` instead, and that is a much heavier sweep: **every** project
  is asked (not only the counted ones), dev tools are probed alongside
  products, each host is asked once more for `toolchain_tools_absent()`,
  every impairable {term}`link`'s netem state is read, and the lab is scanned
  for {term}`tunnel` processes.
- **`is_clean()` answers for exactly what `cleanup` removes.** A lab dirty
  only in tunnels is not clean, and `otto run cleanup` is what the step runs
  to fix it. A *foreign* qdisc leaves the lab "clean", because `cleanup` does
  not remove one.
- **A state that could not be read is an error, never an answer.** A host
  that did not respond to the toolchain probe, a link whose impairment could
  not be read, a tunnel scan that reached nobody: each raises out of
  `is_clean()` rather than being counted clean or dirty. On each of those
  axes, if the sweep *did* read one link carrying netem, or find one tunnel,
  before it ran out of hosts, the lab is dirty and says so: an unreachable
  host does not undo an answer otto already has. That holds within an axis.
  Once one axis cannot answer, the axes after it are not read at all.
- **`otto run status --full` asks the same probes and never raises.** It
  prints an `unknown` cell where `is_clean()` refuses to answer; see
  [Reading `status`](../cli/run/defaults.md#reading-status).
- **`status()` never moves for either of them.** An impaired link and a live
  tunnel are lab infrastructure; the install answer stays a count of
  products, so a lab under test with 200 ms of injected delay still reads
  INSTALLED.

### When the converge runs

The converge is a function-scoped autouse fixture. pytest sets up
class-scoped fixtures before function-scoped ones, and within a scope it sets
up autouse fixtures before requested ones
({external+pytest:ref}`fixture order`). So:

- a class-scoped fixture of yours runs **before** the marker's converge, and
  can't rely on it having run;
- a function-scoped fixture you request runs **after** it.

A pinned class's marker converges on the class's own loop
({doc}`host-scopes`).
