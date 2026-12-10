---
name: otto-tests
description: "Use for any test work in a project that has .otto/settings.toml: its suite runs under `otto test`, not plain pytest. Adding, fixing, selecting or running a test; otto's fixtures (ctx, module_dir, test_dir, expect, monitor); hosts in a test; flags on `otto test` (options classes); async fixtures; test order and --seed; property-based tests with Hypothesis (@given) for host-free logic such as output parsers. Not for `otto run` instructions (otto-instructions), settings.toml (otto-projects), or lab files and hosts (otto-labs)."
metadata:
  generator: otto
  otto_version: "0.22.0"
---

# Writing and running otto tests

otto drives a lab of hosts (Linux machines, embedded boards, containers, and the
built-in `local` host, the machine otto runs on) from async Python. A project adds
its own `otto run` instructions, `otto test` suites and lab files, declared in its
`.otto/settings.toml`.

## Before anything works

These four rules break every job first. Check them before anything else.

1. **otto finds a project only through `OTTOPATH`**, never the current directory.
   Without it every command that needs the project stops:

```text
$ env -u OTTOPATH otto --list-labs
error: no otto project found: OTTOPATH is unset and /tmp/otto-gs is not a project root (otto finds projects only through OTTOPATH, never the current directory); set OTTOPATH to your project root, the directory holding .otto/settings.toml
```

   Fix: `export OTTOPATH=/abs/path/to/project` (the directory holding `.otto/`).

2. **Global options go before the verb**: `otto --lab bench -n run acme-disk`, never
   `otto run acme-disk --lab bench`. `--lab`/`-l` (or `OTTO_LAB`), `-n` (dry run) and
   `--log-level` belong to `otto` itself; the verb's own flags come after its name.

3. **Only `init` modules register.** At startup otto adds each `libs` directory to
   `sys.path` and imports each module named in `init`. An `@instruction` or an
   `@otto.options` class anywhere else (a test file, a `conftest.py`, a module no
   `init` module imports) registers nothing.

4. **A lab comes from a `[[lab.sources]]` entry** in `.otto/settings.toml`. If the
   file has a `[project]` table, its `lab_patterns` (regexes, whole-name match) must
   match the lab's name, or the project sits that lab out: its instructions and
   tests disappear.

## Where the reference is

Everything else is in the installed otto package. Find it with the project's own
interpreter, `<python>` from here on: the `python` beside `otto`, or beside the file
`otto` links to if it is a link (a uv tool or pipx install).

```bash
"$(dirname "$(readlink -f "$(command -v otto)")")/python" -c "import otto, pathlib; print(pathlib.Path(otto.__file__).parent)"
```

If the project runs otto as `uv run otto`, `<python>` is `uv run python`.

The directory it prints is `<otto>` in the source pointers at the end: each pointer
prints a line number; read about the stated number of lines from there, not the
whole file. `otto <verb> --help` lists every flag. `otto init --schemas` writes a JSON schema of
every field (`settings`, `lab`, `unix-host`, ...) into `.otto/schemas/`.

## The four otto skills

- `otto-instructions`: an `otto run` instruction, its options, its host calls.
- `otto-projects`: `.otto/settings.toml`, `OTTOPATH`, init modules, project scope.
- `otto-labs`: lab files, hosts, lab sources, reaching and probing a host.
- `otto-tests`: test modules, otto's fixtures, selecting and running tests, Hypothesis.

## The common path, step by step

The example project is `acme`: its `.otto/settings.toml` has `tests = ["tests"]`,
its lab is `bench`, and the built-in `local` host serves the host test. In the user's
project, `otto test --list-tests` shows the tests it already has.

### 1. A test module

otto tests are pytest tests: `test_*.py` files in a `tests` directory, `test_`
functions and `Test` classes. `tests/test_local_host.py`:

```python
"""Drive the built-in `local` host: the machine otto runs on, in every lab."""

import pytest
from acme_instructions.options import DiskOptions

from otto import OttoContext
from otto.host import UnixHost
from otto.lab import get_host


@pytest.fixture
def local() -> UnixHost:
    """Return the machine otto runs on: in every lab, never in the fleet helpers."""
    return get_host("local")


async def test_the_mount_is_a_directory(ctx: OttoContext, local: UnixHost) -> None:
    """--acme-mount reaches the test, and `local` runs a command with it."""
    mount = ctx.options(DiskOptions).acme_mount
    assert await local.run(f"test -d {mount}")
```

An `async def` test or fixture needs no `@pytest.mark.asyncio`: otto runs
pytest-asyncio in auto mode, on one event loop for the whole run, so a host
connects on first use and later tests reuse the connection.

Hosts are not from `ctx` and are not fixtures: a test or fixture calls
`get_host(id)` for one device or `all_hosts()` for a group, both from `otto.lab`.
`all_hosts()` leaves out `local`; `get_host("local")` always works.
`(await host.run(cmd)).only.output` is a command's text, and a result is truthy
when it succeeded, so `assert await host.run(cmd)` checks the exit status. Call the
two inside a test or fixture, never at module level or in a `parametrize` list:
`--list-tests` and TAB completion collect without loading the lab.

otto's fixtures, by name in the signature:

| Fixture | Scope | What it is |
| --- | --- | --- |
| `ctx` | session (one per run) | the `OttoContext`; `ctx.options(Cls)` reads a registered options class |
| `module_dir` | module | a `Path` for artifacts shared by the module's tests |
| `test_dir` | test | a `Path` of this test's own |
| `expect` | test | `expect(cond, msg="why")`: a soft check; the test fails at the end, listing every failure |
| `monitor` | test | `await monitor.start(hosts=[...])` collects host metrics; stopped for you |

Both directories are created on first request.

For logic with no host in it, see Property-based tests below.

### 2. Flags for tests

The test above reads `--acme-mount`, a field of a registered options class:

```python
@otto.options(verbs=["test", "run acme-disk"])
class DiskOptions:
    """Flags `otto test` and `otto run acme-disk` take."""

    acme_mount: Annotated[str, typer.Option("--acme-mount", help="Mount point to check.")] = "/"
```

Put the class in your project's **init module**, which otto imports at
startup for every command.

**Mistake: the options class in a test file or `conftest.py`.** It registers
nothing, so `otto test --help` lacks the flag. Define it in the init module (here
`pylib/acme_instructions/options.py`, imported by `acme_instructions/__init__.py`)
and import it into the test. `verbs=["test"]` puts it on `otto test` only;
`verbs=otto.EVERY_VERB` on every command. A field `acme_mount` is `--acme-mount`.

### 3. Setup and teardown

Setup and teardown are pytest fixtures: code before `yield` is setup, after it
teardown. An async fixture uses `@pytest_asyncio.fixture`. A class-scoped fixture
defined on a test class is a `@classmethod`, the fixture decorator on top. A
class-scoped fixture cannot request `test_dir`, `expect` or `monitor`, which are
per test. A fixture in `conftest.py` is a plain function.

`tests/test_local_class.py`:

```python
"""Setup and teardown as fixtures: one class-scoped fixture on `local`, shared by the class."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio

from otto.host import UnixHost
from otto.lab import get_host
from otto.suite import ExpectCollector


class TestLocal:
    """Every test in the class shares one host fixture, set up once."""

    @pytest_asyncio.fixture(scope="class", autouse=True)
    @classmethod
    async def host(cls, module_dir: Path) -> AsyncIterator[UnixHost]:
        """Once per class: record that `local` answers, then hand it to the tests."""
        host = get_host("local")
        (module_dir / "ready.txt").write_text((await host.run("echo ready")).only.output)
        yield host

    async def test_shell_answers(self, host: UnixHost, expect: ExpectCollector) -> None:
        """`expect` is a soft check: the test goes on, and fails at the end if it failed."""
        expect(await host.run("true"), msg="true failed")
```

### 4. Select and run

`--list-tests` collects without running and needs no lab:

```text
$ otto test --list-tests
no lab selected, showing every project; -l <lab> narrows
acme 0.1.0
├── test_local_class.py
│   └── TestLocal
│       └── test_shell_answers
├── test_local_host.py
│   └── test_the_mount_is_a_directory
└── test_parse_property.py
    └── test_parse_df_reads_back_what_df_prints
```

**Mistake: a bare `otto test`.** It runs nothing: it exits 2 asking for a test name,
`-m EXPR` or `--all`. Name tests (`test_shell_answers`, `TestLocal`,
`TestLocal::test_shell_answers`), select by marker (`-m "not slow"`), or run every test
with `--all` (which takes no names and no `-m`).

A run needs a lab, given before `test`:

```text
$ otto --lab bench test --all
INFO     fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)
INFO     random test order, seed <n> (reproduce with --seed <n>)
======================================= test session starts ========================================
INFO     @localhost   | echo ready
INFO     @localhost > | ready
INFO     === test_shell_answers ===
INFO     @localhost   | true
INFO     === test_the_mount_is_a_directory ===
INFO     @localhost   | test -d /
INFO     === test_parse_df_reads_back_what_df_prints ===

------------- generated xml file: /tmp/otto-gs/xdir/test/<run>/junit.xml -------------
=== 3 passed in <t>s ===

Output directory: /tmp/otto-gs/xdir/test/<run>
```

Tests run in a random order. A failure that depends on order replays with the seed
the run logged: `otto --lab bench test --seed <n> <names>`; `--no-random` runs them
in file order.

## Property-based tests with Hypothesis

When the code under test is a pure function (a parser of a command's output, an
options class's validation, a conversion), write a property test first, not a few
hand-picked examples. Examples check only the inputs you thought of; a property
states what must hold for every input, and Hypothesis generates hundreds of inputs
to break it, then shrinks a failure to the smallest one.

**Not on a host.** A test that drives a host stays example-based: each generated
example would cost a command on the device, and the device's state carries over
between examples. Never put `@given` on a test that calls `get_host`, `all_hosts`
or `host.run`. Test the project's own parser instead, fed generated text. Do not
write a parser just to have something to test.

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

```python
@dataclass(frozen=True)
class DiskUsage:
    """One filesystem's line of `df -P`: sizes in KiB."""

    filesystem: str
    used_kb: int
    available_kb: int
    mount: str


def parse_df(output: str) -> list[DiskUsage]:
    """Return one DiskUsage per line of `df -P` output, skipping its header."""
    rows = []
    for line in output.splitlines()[1:]:
        filesystem, _size, used, available, _capacity, mount = line.split(maxsplit=5)
        rows.append(DiskUsage(filesystem, int(used), int(available), mount))
    return rows
```

and its property, `tests/test_parse_property.py`: whatever rows `df` prints, the
parser reads them back.

```python
"""A property of the parser: whatever rows df prints, parse_df reads them back."""

from acme.parse import DiskUsage, parse_df
from hypothesis import given
from hypothesis import strategies as st

devices = st.from_regex(r"/[a-z0-9_/]{0,20}", fullmatch=True)
# A mount point may hold a space, the character df's columns are split on: generate it.
mounts = st.from_regex(r"/[a-z0-9_/ ]{0,20}", fullmatch=True)
kib = st.integers(min_value=0, max_value=2**40)
rows = st.lists(st.builds(DiskUsage, devices, kib, kib, mounts))


def render(usages: list[DiskUsage]) -> str:
    """Print usages the way `df -P` does: a header, then one line per filesystem."""
    lines = ["Filesystem 1024-blocks Used Available Capacity Mounted on"]
    for u in usages:
        size = u.used_kb + u.available_kb
        lines.append(f"{u.filesystem} {size} {u.used_kb} {u.available_kb} 0% {u.mount}")
    return "\n".join(lines)


@given(rows)
def test_parse_df_reads_back_what_df_prints(usages: list[DiskUsage]) -> None:
    """A plain `def`, and no per-test fixture: Hypothesis runs it once per example."""
    assert parse_df(render(usages)) == usages
```

Run it like any test: `otto --lab bench test test_parse_df_reads_back_what_df_prints`.

**The traps:**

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
`grep -n "^    def expect(" <otto>/suite/expect.py` then read about 30 lines

`monitor.start`:
`grep -n "^    async def start(" <otto>/suite/monitor_fixture.py` then read about 50 lines

`ctx.options`:
`awk '/^class OttoContext:/{c=1} c && /^    def options\(/{print NR": "$0; exit}' <otto>/run_context.py` then read about 21 lines

Further reading: https://otto-sh.readthedocs.io/en/stable/setup/writing-tests.html
