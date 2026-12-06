# Test fixtures and the `ensure` marker

*Reference.*

Lists the pytest terms the test pages use and what otto adds to pytest: the
fixtures every test gets, the event loop tests share and the
{term}`ensure marker`. To write a test step by step, see {doc}`writing-tests`.

The `timeout` and `retry` markers are in
[Markers](../cli/test/index.md#markers).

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

otto's additions arrive as fixtures: a test, or another fixture, names one
in its signature. They work the same in a test class and in a test function.

| | free: runs for every test | on request: name it in the signature |
| --- | --- | --- |
| whole run | one event loop; the hosts it opened are closed when the run ends | `ctx` |
| per module | | `module_dir` |
| per test | the `ensure` marker's converge; a start banner in the log; monitor start/end events under `--monitor`; `expect` failures failing the test | `test_dir`, `expect`, `monitor` |

- `ctx`: the active {class}`~otto.context.OttoContext`.
  - `ctx.options(Cls)` reads this run's values of any {term}`options class`
    ({doc}`options-classes`). `ctx.options(Cls)` and `otto.get_options(Cls)`
    take the same options class and return the same values: use `ctx.options`
    where you have `ctx`, and `otto.get_options` where you do not.
  - `ctx.cov` is whether this run collects coverage. Branch on it when a
    teardown would otherwise erase the counters; the example is in
    {ref}`coverage-awareness`.
- `module_dir`: a `Path` shared by every test in the module, for artifacts
  that belong to the whole file. A class that wants a shared space of its own
  makes a subdirectory.
- `test_dir`: a `Path` that is this test's own. The cases of one
  parametrized test get unique names, even when their ids hold characters a
  file name cannot or are very long
  ([how the name is made](../cli/test/index.md#where-a-runs-files-go)), and a
  repeating run adds one level per iteration.

  Both directories are created when first requested, like `tmp_path`, so a
  test that never names them leaves nothing behind. Where they sit under the
  run's {term}`output directory` is in
  [Where a run's files go](../cli/test/index.md#where-a-runs-files-go).
- `expect`: non-fatal assertions. `expect(cond, msg="why")` records a failure
  and keeps the test running; the test fails at the end with every failure
  listed, in the call phase like any other failure. A hard `assert` in the
  body still wins. A fixture that requests `expect` shares the test's: its
  setup failures are listed with the body's, and its teardown failures fail
  the teardown (an error). See the
  [expect recipe](test-recipes.md#non-fatal-assertions-with-expect).
- `monitor`: a per-test metrics monitor. `await monitor.start(hosts=[...])`
  starts collection (no dashboard; archive with `db_path=` and review it with
  `otto monitor <file>.db`);
  `await monitor.event("label")` marks the timeline; `monitor.results()` and
  `monitor.events()` read what was collected, also after
  `await monitor.stop()`. The fixture stops a started monitor for you when
  the test ends. See the
  [monitoring recipe](test-recipes.md#monitoring-from-a-test).

Hosts are not a fixture: a test gets them with `all_hosts()` or
`get_host(id)` from `otto.lab` ([Hosts in a test](writing-tests.md#hosts-in-a-test),
{doc}`selecting-hosts`).

## Event loops

otto runs pytest-asyncio in auto mode, so an `async def` test or fixture
needs no `@pytest.mark.asyncio`. Every test and every async fixture runs on
**one** event loop for the whole run unless it pins a narrower one with
`@pytest.mark.asyncio(loop_scope=...)`: a host connects on first use, every
later test reuses that connection, and otto closes it when the run ends.
{doc}`host-scopes` is the home for loops: the pytest-asyncio settings otto
applies, when and how to pin, and the rules that come with a pin.

## Declaring lab state: the `ensure` marker

```python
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

- `installed` runs each project's `install` unless the lab is already
  installed; a partly installed lab is uninstalled first, then installed.
- `uninstalled` runs `uninstall` unless the lab is already fully
  uninstalled.
- `clean` runs `cleanup` unless the lab is already clean, which is stricter
  than uninstalled: {term}`dev tools <dev tool>`, {term}`toolchain tools <toolchain tool>` and coverage counters count
  too. Under `otto test --cov` that cleanup removes the counters collected so
  far, so a coverage suite marks `ensure("uninstalled", "installed")` instead
  ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).
- `none`, the only step in its path, converges nothing; use it to exempt one
  test from its class's marker.

The closest marker wins outright (test, then class, then the module's
`pytestmark`) and nothing merges: a class path of `("clean", "installed")`
under a test marked `("installed")` gives that test `("installed")` alone. An
unmarked test converges nothing. Each step calls the same `otto.project`
function `otto run <verb> --ensure` calls, on the same event loop as the test
body; a convergence that fails **errors the test with the failing host
named**, never a skip ({class}`~otto.errors.EnsureStateError`). A misspelled
step stops the run at collection. What each {term}`project instruction` does, and how
a project customizes it, is {doc}`../cli/run/defaults`; which of `otto test`'s
flags reach an install body is in
[Which flags reach an install body under `otto test`](options-advanced.md#which-flags-reach-an-install-body-under-otto-test).

What each step reads, and what it costs:

- **Function-scoped**: the guarantee is per test *case*. When the state already
  holds, the cost is one probe of it — but not the same probe for all three.
  `installed` and `uninstalled` ask `status()`, which counts the
  *counted* projects' products. `clean` asks `is_clean()` instead, and that
  is much the heavier sweep: **every** project is asked (not only the counted
  ones), dev tools are probed alongside products, each host is asked once more
  for `toolchain_tools_absent()`, every impairable {term}`link`'s netem state is read,
  and the lab is scanned for {term}`tunnel` processes.
- **`is_clean()` answers for exactly what `cleanup` removes**: a lab dirty
  only in tunnels is not clean, and `otto run cleanup` is what the step runs
  to fix it. A *foreign* qdisc leaves the lab "clean", because `cleanup` will
  not remove one.
- **A state that could not be read is an error, never an answer.** A host that
  did not respond to the toolchain probe, a link whose impairment could not be
  read, a tunnel scan that reached nobody: each raises out of `is_clean()`
  rather than being counted clean or dirty. On every one of those axes, if the
  sweep *did* read one link carrying netem, or find one tunnel, before it ran
  out of hosts, the lab is dirty and says so — an unreachable host does not
  undo an answer otto already has. That holds within an axis. Once one of them
  cannot answer, the axes after it are not read at all.
- **`otto run status --full` asks the same probes and never raises.** It
  prints an `unknown` cell where `is_clean()` refuses to answer; see
  [Reading `status`](../cli/run/defaults.md#reading-status).
- **`status()` never moves for either of them.** An impaired link and a live
  tunnel are lab infrastructure; the tri-state install answer stays a count of
  products, so a lab under test with 200 ms of injected delay still reads
  INSTALLED.
