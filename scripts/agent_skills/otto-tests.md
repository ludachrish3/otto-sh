---
name: otto-tests
description: "Use for any test work in a project that has .otto/settings.toml: its suite runs under `otto test`, not plain pytest. Adding, fixing, selecting or running a test; otto's fixtures (ctx, module_dir, test_dir, expect, monitor); hosts in a test; flags on `otto test` (options classes); async fixtures; test order and --seed; property-based tests with Hypothesis (@given) for host-free logic such as output parsers. Not for `otto run` instructions (otto-instructions), settings.toml (otto-projects), or lab files and hosts (otto-labs)."
---

# Writing and running otto tests

<!-- skill:preamble -->

## The common path, step by step

The example project is `acme`: its `.otto/settings.toml` has `tests = ["tests"]`,
its lab is `bench`, and the built-in `local` host serves the host test. In the user's
project, `otto test --list-tests` shows the tests it already has.

### 1. A test module

otto tests are pytest tests: `test_*.py` files in a `tests` directory, `test_`
functions and `Test` classes. `tests/test_local_host.py`:

<!-- skill:file docs/examples/agent-skills/tests/test_local_host.py -->

<!-- skill:fact no-asyncio-marker -->
<!-- skill:derived docs/setup/test-reference.md#event-loops sha=76cf149b980a -->
An `async def` test or fixture needs no `@pytest.mark.asyncio`: otto runs
pytest-asyncio in auto mode, on one event loop for the whole run, so a host
connects on first use and later tests reuse the connection.
<!-- skill:end-derived -->

<!-- skill:fact hosts-not-from-ctx -->
<!-- skill:derived docs/setup/writing-tests.md#hosts-in-a-test sha=4c2b8807c5e3 -->
Hosts are not from `ctx` and are not fixtures: a test or fixture calls
`get_host(id)` for one device or `all_hosts()` for a group, both from `otto.lab`.
`all_hosts()` leaves out `local`; `get_host("local")` always works.
`(await host.run(cmd)).only.output` is a command's text, and a result is truthy
when it succeeded, so `assert await host.run(cmd)` checks the exit status. Call the
two inside a test or fixture, never at module level or in a `parametrize` list:
`--list-tests` and TAB completion collect without loading the lab.
<!-- skill:end-derived -->

<!-- skill:fact fixtures -->
<!-- skill:derived docs/setup/test-reference.md#what-every-test-gets sha=d7cc9dd2b894 -->
otto's fixtures, by name in the signature:

| Fixture | Scope | What it is |
| --- | --- | --- |
| `ctx` | session (one per run) | the `OttoContext`; `ctx.options(Cls)` reads a registered options class |
| `module_dir` | module | a `Path` for artifacts shared by the module's tests |
| `test_dir` | test | a `Path` of this test's own |
| `expect` | test | `expect(cond, msg="why")`: a soft check; the test fails at the end, listing every failure |
| `monitor` | test | `await monitor.start(hosts=[...])` collects host metrics; stopped for you |

Both directories are created on first request.
<!-- skill:end-derived -->

For logic with no host in it, see Property-based tests below.

### 2. Flags for tests

The test above reads `--acme-mount`, a field of a registered options class:

<!-- skill:file docs/examples/agent-skills/pylib/acme_instructions/options.py lines=10-14 -->

<!-- skill:fact options-in-init -->
<!-- skill:fragment options-rule -->

**Mistake: the options class in a test file or `conftest.py`.** It registers
nothing, so `otto test --help` lacks the flag. Define it in the init module (here
`pylib/acme_instructions/options.py`, imported by `acme_instructions/__init__.py`)
and import it into the test. `verbs=["test"]` puts it on `otto test` only;
`verbs=otto.EVERY_VERB` on every command. A field `acme_mount` is `--acme-mount`.

### 3. Setup and teardown

<!-- skill:fact async-fixtures -->
<!-- skill:fact classmethod-fixture -->
<!-- skill:derived docs/setup/writing-tests.md#setup-and-teardown-as-fixtures sha=25e5c7fa3fb0 -->
Setup and teardown are pytest fixtures: code before `yield` is setup, after it
teardown. An async fixture uses `@pytest_asyncio.fixture`. A class-scoped fixture
defined on a test class is a `@classmethod`, the fixture decorator on top. A
class-scoped fixture cannot request `test_dir`, `expect` or `monitor`, which are
per test. A fixture in `conftest.py` is a plain function.
<!-- skill:end-derived -->

`tests/test_local_class.py`:

<!-- skill:file docs/examples/agent-skills/tests/test_local_class.py -->

### 4. Select and run

`--list-tests` collects without running and needs no lab:

<!-- skill:fact list-tests-no-lab -->
<!-- skill:capture skills-list-tests -->

<!-- skill:fact bare-test-runs-nothing -->
<!-- skill:derived docs/cli/test/index.md#run-every-test sha=b7f26f95cd72 -->
**Mistake: a bare `otto test`.** It runs nothing: it exits 2 asking for a test name,
`-m EXPR` or `--all`. Name tests (`test_shell_answers`, `TestLocal`,
`TestLocal::test_shell_answers`), select by marker (`-m "not slow"`), or run every test
with `--all` (which takes no names and no `-m`).
<!-- skill:end-derived -->

A run needs a lab, given before `test`:

<!-- skill:fact random-seed -->
<!-- skill:capture skills-test-run -->

Tests run in a random order. A failure that depends on order replays with the seed
the run logged: `otto --lab bench test --seed <n> <names>`; `--no-random` runs them
in file order.

## Property-based tests with Hypothesis

<!-- skill:fact hypothesis-property-first -->
When the code under test is a pure function (a parser of a command's output, an
options class's validation, a conversion), write a property test first, not a few
hand-picked examples. Examples check only the inputs you thought of; a property
states what must hold for every input, and Hypothesis generates hundreds of inputs
to break it, then shrinks a failure to the smallest one.

<!-- skill:fact hypothesis-boundary -->
**Not on a host.** A test that drives a host stays example-based: each generated
example would cost a command on the device, and the device's state carries over
between examples. Never put `@given` on a test that calls `get_host`, `all_hosts`
or `host.run`. Test the project's own parser instead, fed generated text. Do not
write a parser just to have something to test.

<!-- skill:fact hypothesis-check-first -->
<!-- skill:fact hypothesis-fallback -->
<!-- skill:fact hypothesis-no-self-install -->
<!-- skill:fact hypothesis-no-random-loop -->
<!-- skill:fact hypothesis-say-missing -->
**Check first:** `<python> -c "import hypothesis"`. otto does not install Hypothesis.
- It imports: write the property (below).
- `ModuleNotFoundError`: do not install it yourself (no `pip install`, `uv add` or
  `uv pip install`); a dependency is the user's decision. Suggest adding
  `hypothesis` to the project's test dependencies and ask. If nobody can answer, or
  nothing can be installed, write the fallback.
- **The fallback** is one `@pytest.mark.parametrize` test over cases you choose for
  the edges, each with its expected result: empty input, one item, the format's
  separator inside a value, a repeated key, long input. Not a loop over `random`: a
  home-made generator has no shrinking and no saved failing example.
  Say in your answer that Hypothesis is missing and the test is a parametrized
  stand-in for a property.

The example: `acme`'s parser of `df -P` output, `pylib/acme/parse.py`:

<!-- skill:file docs/examples/agent-skills/pylib/acme/parse.py lines=6-22 -->

and its property, `tests/test_parse_property.py`: whatever rows `df` prints, the
parser reads them back.

<!-- skill:file docs/examples/agent-skills/tests/test_parse_property.py -->

Run it like any test: `otto --lab bench test test_parse_df_reads_back_what_df_prints`.

**The traps:**

<!-- skill:fact hypothesis-fixture-health-check -->
<!-- skill:fact hypothesis-database -->
<!-- skill:fact hypothesis-no-retry -->
<!-- skill:fact hypothesis-special-characters -->
- **No per-test fixture in a `@given` test** (`test_dir`, `expect`, `monitor`,
  `tmp_path`): Hypothesis's `function_scoped_fixture` health check fails the test,
  because the fixture is not reset between examples. Autouse fixtures and `ctx` are
  fine.
- **No `@settings`** beyond `@settings(max_examples=...)`.
- **No `@pytest.mark.retry`** on a property: a failure is a real counterexample.
- **Reproducing a failure:** Hypothesis saves each failing example in `.hypothesis/`
  in the directory you ran `otto` from and replays it first when the test runs
  there again. `otto test --seed` does not: it fixes only the test order. Add
  `.hypothesis/` to the project's `.gitignore`. The failure report may not show the
  failing input, so give the assertion a message that names it:
  `assert parse_df(render(usages)) == usages, f"input: {usages!r}"`.
- **A strategy that never hits the special characters.** `st.text()` rarely
  produces the one character a format cares about (its separator, a quote, a
  newline). Give it a small alphabet that includes them, `st.text(alphabet="ab= #")`,
  or build values around them with `st.one_of`. Then break the code on purpose: the
  property must fail every run, not some.
- **A strategy that mostly generates invalid input** and filters it away
  (`.filter(...)`, `assume(...)`) fails a health check or tests little: build valid
  input directly (`from_regex`, `builds`, bounded `integers`).
- **A property that restates the implementation** proves nothing: check a round
  trip (render, then parse), an invariant, or agreement with a simpler model.

The strategies that cover most needs (`from hypothesis import strategies as st`):

<!-- skill:fact hypothesis-strategies -->
| Strategy | Generates |
| --- | --- |
| `st.text(alphabet=..., max_size=...)` | strings |
| `st.integers(min_value=..., max_value=...)` | integers in a range |
| `st.lists(s, min_size=..., max_size=...)` | lists of `s`'s values |
| `st.sampled_from(["a", "b"])` | one of the given values |
| `st.from_regex(r"...", fullmatch=True)` | strings matching a regex |
| `st.builds(Cls, s1, s2)` | `Cls(...)` from the given strategies |
| `st.one_of(s1, s2)` | a value from either |
| `@st.composite` | a strategy written as a function that `draw`s from others |

## Done when

- [ ] `otto test --list-tests` shows the new test under the project.
- [ ] `otto --lab <lab> test <name>` passes (and a property test fails when the code
      under test is broken on purpose, then passes again once restored).
- [ ] Any new flag shows in `otto test --help`.
- [ ] For a property test: `.hypothesis/` is in `.gitignore`.

## Where to look in the source

`expect` (the soft check):
<!-- skill:pointer otto.suite.expect:ExpectCollector.expect span=30 -->

`monitor.start`:
<!-- skill:pointer otto.suite.monitor_fixture:MonitorHandle.start -->

`ctx.options`:
<!-- skill:pointer otto.run_context:OttoContext.options -->

Further reading: https://otto-sh.readthedocs.io/en/stable/setup/writing-tests.html
