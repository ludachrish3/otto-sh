# Running tests

*Tutorial.*

Write a test of your own in the project `otto init --all` scaffolded in
{doc}`shared-setup`, give it a flag, and run it with `otto test`. For every
`otto test` flag and marker, see {doc}`../cli/test/index`.

This tutorial assumes the `acme` project from {doc}`shared-setup`, with
`OTTOPATH` pointing at it and one reachable host in `example_lab`. otto tests
are pytest tests, and everything pytest documents about writing them applies;
{doc}`test-reference` names the parts in pytest's terms and lists what otto
adds.

## Run the scaffolded tests

`otto init --tests` (or `--all`) wrote two files:

- `tests/test_example.py`, with a `TestExample` class and a plain
  `test_example_function`;
- `tests/conftest.py`, with a project-wide fixture the example tests use.

They need no host, so they pass straight away. List them, then run each by
name:

```console
$ otto test --list-tests
$ otto --lab example_lab test TestExample
$ otto --lab example_lab test test_example_function
```

`--list-tests` prints every test, grouped by project, module and class, and
contacts no host. A run prints each test's log lines as it goes, a pytest
summary line, and the path of the run's {term}`output directory`, where its
logs and JUnit report are kept.

The rest of this page replaces the example with a more realistic test.

## Flags for your tests

A test's flags come from an **{term}`options class`**, declared in the
project's {term}`init module`: the module otto imports at startup for every
command. The scaffold's init module is `pylib/acme_instructions/__init__.py`,
and it already declares four classes. Two of them reach `otto test`:
`ProjectOptions`, whose `--acme-message` flag every command takes, and
`SuiteOptions`, whose `--acme-note` flag only `otto test` takes:

```python
@otto.options(verbs=otto.EVERY_VERB)
class ProjectOptions: ...


@otto.options(verbs=["test"])
class SuiteOptions: ...
```

Add a class of your own below them, for flags only `otto test` needs:

```python
from pydantic import Field  # the one new import; Annotated, typer and otto are already there


@otto.options(verbs=["test"])
class DeviceOptions:
    """Flags only `otto test` takes."""

    firmware: Annotated[str, typer.Option(help="Firmware version.")] = "latest"
    retries: Annotated[
        int,
        typer.Option(help="Connection retries (>= 0)."),
    ] = Field(default=3, ge=0)
```

`verbs=["test"]` registers the class for `otto test`, which puts `--firmware`
and `--retries` on it. Check that they arrived:

```console
$ otto test --help
```

The class has to live in the init module, or in a module the init module
imports, never in a test module or `conftest.py`
([why](options-advanced.md#registering-a-class-for-a-verb)).

## A test

Replace the scaffolded `tests/test_example.py` with the test below. This
replaces the scaffolded `test_example_function` too; the fixture in
`tests/conftest.py` stays.

```python
import logging

from otto import OttoContext
from otto.lab import get_host

from acme_instructions import DeviceOptions

logger = logging.getLogger(__name__)


class TestExample:
    """Basic connectivity checks."""

    async def test_reachable(self, ctx: OttoContext) -> None:
        opts = ctx.options(DeviceOptions)
        logger.info(f"firmware={opts.firmware} retries={opts.retries}")
        result = (await get_host("dut").run("uname -s")).only
        assert result.output == "Linux"
```

`ctx` is a fixture otto gives every test, and `ctx.options(DeviceOptions)` is
this run's `DeviceOptions`, built from the command line. `get_host("dut")`
returns the host you added to `example_lab`; its first command opens the
connection, and otto closes it when the run ends.

## Run it

```console
$ otto --lab example_lab test TestExample
$ otto --lab example_lab test TestExample --firmware 2.1
$ otto --lab example_lab test test_reachable            # a test by name, whatever its class
$ otto --lab example_lab test TestExample::test_reachable
$ otto --lab example_lab test -m "not integration"      # by marker expression
$ otto --lab example_lab test --all                     # every test
```

A name can be a test (`test_reachable`), a class (`TestExample`) or both
(`TestExample::test_reachable`), and it is looked up in every project. A bare
`otto test` with no name, no `-m` and no `--all` runs nothing.

Two more listings help you find what to run:

```console
$ otto test --list-tests TestExample    # the tests in TestExample only
$ otto test --list-markers              # markers available to --markers
```

{doc}`../cli/test/index` lists every flag, and {doc}`../cli/test/selection`
explains how names and markers select tests.

## What a run prints

Every log line of the run reaches the console as it happens: otto's own,
each command sent to a host and its output, and your test's `logger` lines.
This run, from the shell quickstart's project, runs a test like yours with a
flag of its own, `--shell-rounds 2`:

```{literalinclude} ../examples/captures/qs-shell-options-test.txt
:language: text
```

- `@dut   |` lines are commands sent to the host `dut`, and `@dut > |` lines
  are its output.
- `=== test_the_tools_answer_every_round ===` is the banner otto logs as each
  test starts.
- The last line is the run's output directory. Its paths are the docs build's;
  yours are under your own `OTTO_XDIR`.

otto shuffles the test order by default and logs the seed at the start of the
run; `--no-random`, as here, keeps source order.

## Bad flag values are refused

`@otto.options` is otto's name for **pydantic's** dataclass decorator, so an
options class's fields are validated when it is built, before any test runs.
A value that breaks a constraint stops the command with a clean error and
exit code 2:

```console
$ otto --lab example_lab test TestExample --retries -1
```

The same classes give `otto run` {term}`instructions <instruction>` their
flags. The validation itself, in Python:

```{doctest}
>>> from typing import Annotated
>>> import typer
>>> from pydantic import Field, ValidationError
>>> import otto
>>> @otto.options
... class DeviceOptions:
...     retries: Annotated[int, typer.Option()] = Field(default=3, ge=0)
>>> DeviceOptions().retries
3
>>> try: DeviceOptions(retries=-1)
... except ValidationError: print("rejected")
rejected
```

## Next

- {doc}`writing-tests`: markers, command results, logging, hosts in a test,
  and setup and teardown as fixtures.
- {doc}`test-recipes`: complete examples for common test needs.
- {doc}`options-classes`: every way to give and read an option.
- {doc}`coverage`: measure what your tests exercised.
