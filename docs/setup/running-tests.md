# Running tests

*Tutorial.*

Write a test of your own in the project `otto init --all` scaffolded in
{doc}`shared-setup`, and run it with `otto test`. For `otto test`'s flags and
markers, see {doc}`../cli/test/index`.

`otto init --tests` (or `--all`) scaffolds `tests/test_example.py` (a
`TestExample` class plus a plain `test_example_function`) and a
`tests/conftest.py` with a project-wide fixture, so
`otto --lab example_lab test TestExample` and
`otto --lab example_lab test test_example_function` both work immediately.
This page hand-writes a more realistic test.

otto tests are pytest tests, and everything pytest documents about writing
them applies. {doc}`test-reference` names the parts in
pytest's terms and lists what otto adds.

## Flags for your tests

A test's flags come from an **{term}`options class`**, declared in the project's init
module: the module otto imports at startup for every command. The scaffold's
is `pylib/acme_instructions/__init__.py`, and it already declares four. Two
reach `otto test`: `ProjectOptions`, whose `--acme-message` flag every command
takes, and `SuiteOptions`, whose `--acme-note` flag only `otto test` takes:

```python
@otto.options(verbs=otto.EVERY_VERB)
class ProjectOptions: ...


@otto.options(verbs=["test"])
class SuiteOptions: ...
```

Add a class of your own under them, for flags only `otto test` needs:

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

`verbs=["test"]` registers the class for `otto test`, which puts
`--firmware` and `--retries` on it. The class has to live in the {term}`init module`,
or in a module the init module imports, never in a test module or
`conftest.py`
([why](options-advanced.md#registering-a-class-for-a-verb)).

## A test

Replace the scaffolded `tests/test_example.py` with the test below (this
replaces the scaffolded `test_example_function` too; the fixture in
`tests/conftest.py` stays):

```python
import logging

from otto import OttoContext

from acme_instructions import DeviceOptions

logger = logging.getLogger(__name__)


class TestExample:
    """Basic connectivity checks."""

    async def test_reachable(self, ctx: OttoContext) -> None:
        opts = ctx.options(DeviceOptions)
        logger.info(f"firmware={opts.firmware} retries={opts.retries}")
        assert True
```

`ctx` is a fixture otto gives every test; `ctx.options(DeviceOptions)` is this
run's `DeviceOptions`, built from the command line.

Run it:

```bash
otto --lab example_lab test TestExample
otto --lab example_lab test TestExample --firmware 2.1
otto --lab example_lab test test_reachable     # a test by name, whatever its class
otto --lab example_lab test -m "not integration"   # by marker expression
otto --lab example_lab test --all                  # every test
otto test --list-tests                # every test, grouped by project, module and class
otto test --list-tests TestExample    # the tests in TestExample only
otto test --list-markers              # markers available to --markers
```

A name can be a test (`test_reachable`), a class (`TestExample`) or both
(`TestExample::test_reachable`), and it is looked up in every project. See
{doc}`../cli/test/index` for every flag and {doc}`../cli/test/selection` for
how names and markers select tests.

`@otto.options` is otto's name for **pydantic's** dataclass decorator, so an
options class's fields are validated when it is built, before any test runs:
`otto --lab example_lab test TestExample --retries -1` fails with a clean CLI
error (exit code 2). The same classes give `otto run` {term}`instructions <instruction>` their
flags. See {doc}`options-classes` for the full picture,
and {doc}`writing-tests` and {doc}`test-reference` for everything else a
test can use. The validation itself, in Python:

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
