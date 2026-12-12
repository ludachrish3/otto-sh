# Writing tests

*How-to guide.*

Write an otto test: a test module, its markers, options, hosts in a test, and
setup and teardown as fixtures. To run tests you already have, see
{doc}`../cli/test/index`.

otto tests are pytest tests. Everything pytest documents about writing tests
applies to them unchanged, so pytest's documentation is the reference for
pytest itself; this page covers what otto adds. The pytest terms the test
pages use, otto's fixtures and the {term}`ensure marker` are listed by name in
{doc}`test-reference`.

## An example project

Each [project](../overview.md#projects-project-roots-and-ottopath) keeps a
`.otto/settings.toml` at its {term}`project root`. The examples on this page and the
other authoring pages use one project, `acme`:

```text
acme/
├── .otto/
│   └── settings.toml         # tests = ["tests"], libs = ["pylib"], init = ["acme_instructions"]
├── pylib/
│   └── acme_instructions/
│       └── __init__.py       # the init module: options classes and instructions
└── tests/
    ├── conftest.py           # fixtures shared by the tests below it
    └── test_device.py
```

- `tests` lists the project's test directories.
- `libs` directories are put on `sys.path`, so a test imports
  `from acme_instructions import DeviceTestOptions`.
- `init` names the **{term}`init modules <init module>`**, which otto imports at startup for every
  command. Anything you register with otto (an {term}`options class`, an
  {term}`instruction`) is registered there.

{doc}`../configuration/settings` explains every setting, and
{doc}`../cli/init` scaffolds this shape. Commands on this page leave out
`--lab`, which a real run passes before `test`:
`otto --lab my_lab test TestDevice`.

## A test module

`tests/test_device.py`:

```python
import logging

import pytest

from otto import OttoContext

from acme_instructions import DeviceTestOptions

logger = logging.getLogger(__name__)


class TestDevice:
    """Validate device configuration and connectivity."""

    async def test_device_reachable(self, ctx: OttoContext) -> None:
        """Verify the device responds to basic connectivity checks."""
        logger.info(f"firmware={ctx.options(DeviceTestOptions).firmware!r}")

    @pytest.mark.timeout(30)
    async def test_firmware_version(self, ctx: OttoContext) -> None:
        """Fail if this takes longer than 30 seconds."""

    @pytest.mark.retry(2)
    async def test_management_plane(self) -> None:
        """Verify management-plane access (two attempts)."""

    @pytest.mark.integration
    async def test_interface_state(self, ctx: OttoContext) -> None:
        """Verify all expected interfaces are up (requires live device)."""
        if not ctx.options(DeviceTestOptions).check_interfaces:
            pytest.skip("Interface check disabled via --no-check-interfaces")

    @pytest.mark.parametrize("interface", ["eth0", "eth1", "mgmt0"])
    async def test_interface_up(self, interface: str) -> None:
        """Parametrized: runs once per interface name."""


def test_version_string_format() -> None:
    """A test function outside any class."""
    assert "2.1".count(".") == 1
```

`ctx` is otto's fixture for the run, which a test names to read this run's
options ([What every test gets](test-reference.md#what-every-test-gets)).
The tests are `async def` and need no `@pytest.mark.asyncio`
([Event loops](test-reference.md#event-loops)).

`otto test TestDevice` runs the class, `otto test test_interface_up` runs
every test of that name in any class or module, and
`otto test TestDevice --firmware 2.1` passes a flag.
{doc}`../cli/test/selection` lists the name forms.
[Markers](../cli/test/index.md#markers) is the home for `timeout`,
`retry` and the other markers otto runs with, and for where your own
markers, such as `integration`, are declared.

(test-logging)=
**Logging.** Put `logger = logging.getLogger(__name__)` at the top of the
file. Everything that logs during a run (your tests, otto, any library
either imports) reaches otto's console and log files. Known-noisy libraries
are quieted by default; the floor is per-logger configurable in
{ref}`[logging.levels] <logging-levels>`.

Every line shows once, live on otto's console, as it does for an
instruction: at the run's log level, with a `quiet` host's output held back.
A failed test's report adds no captured-log section, and `verbose.log` keeps
every record. pytest's `caplog` holds your loggers' records, not otto's.

(log-markup)=
### Styled log messages

A log message is printed as written: brackets, backslashes and `:emoji:`
codes reach the console, `console.log` and `verbose.log` unchanged. To style
one with [Rich markup](https://rich.readthedocs.io/en/stable/markup.html),
opt in on that call with `extra={"markup": True}`:

```python
logger.info("[bold green]firmware flashed[/bold green]", extra={"markup": True})
```

Markup is off by default and opting in is per record; every other call stays
plain. Opting in renders Rich markup and substitutes `:emoji:` codes
(`:thumbs_up:` becomes the emoji). An opted-in message is parsed as markup in
full, including whatever it interpolates, so a `[word]` in a host's output or a library's error would be
read as a tag and dropped. Escape text you did not write with
`rich.markup.escape`. Passing text you did not write through an
opted-in message means doing both things: `escape(...)` its brackets and add
`"emoji": False` so colon-words such as `root:x:0:0` or `:warning:` stay
literal:

```python
from rich.markup import escape

logger.warning(
    f"[yellow]retrying:[/yellow] {escape(result.msg)}",
    extra={"markup": True, "emoji": False},
)
```

Text you wrote yourself needs neither the escape nor `"emoji": False`.

pytest's own captured-log sections and the junit report show the message before
Rich renders it, so an escaped value appears there with its backslash.

## Options

An **options class** turns its fields into flags on `otto test`. Declare it
in the init module, and register it with `verbs=["test"]` for a flag that
only `otto test` takes. `verbs=otto.EVERY_VERB` puts a flag on every command
that accepts registered options.

```python
# pylib/acme_instructions/__init__.py, the init module
from typing import Annotated

import typer

import otto


@otto.options(verbs=["test"])
class DeviceTestOptions:
    firmware: Annotated[str, typer.Option(help="Firmware version to validate.")] = "latest"
    check_interfaces: Annotated[
        bool, typer.Option(help="Also check every interface's link state.")
    ] = True
```

`otto test` now takes `--firmware` and the pair
`--check-interfaces/--no-check-interfaces`, and `otto test --help` lists
them. A test imports the class from the init module and reads this run's
values with `ctx.options(DeviceTestOptions)`, as the test module above does.

**The one rule:** the class must be defined in an init module, or in a
module an init module imports; a test module or `conftest.py` cannot register
one (why:
[Registering a class for a verb](options-advanced.md#registering-a-class-for-a-verb)).
Validating fields is in {doc}`options-classes`; the lazy `register_options`
form, sharing fields, and
[naming commands](options-advanced.md#naming-commands) are in
{doc}`options-advanced`.

## Hosts in a test

In a test, hosts don't come from the `ctx` fixture: a test or fixture calls
`all_hosts()` for a group or `get_host(id)` for one device, both from
`otto.lab`. A test that checks every router the lab holds, whatever their
number:

```python
from otto.lab import all_hosts


async def test_routers_answer() -> None:
    for host in all_hosts(filter=lambda h: h.id.startswith("router")):
        assert (await host.run("echo ok")).only.output == "ok"
```

A bare `assert` stops at the first failing host; to check every host and list
each failure, see the
[check-every-host recipe](test-recipes.md#check-every-host-in-a-group).
{doc}`selecting-hosts` covers narrowing and grouping the {term}`fleet`.
{doc}`host-scopes` covers how widely one connection is shared.

To check the hosts at once, await the calls through `otto.gather` rather
than `asyncio.gather`:

```python
import otto
from otto.lab import all_hosts


async def test_routers_answer_at_once() -> None:
    routers = list(all_hosts(filter=lambda h: h.id.startswith("router")))
    answers = await otto.gather(*(host.exec("echo ok") for host in routers))
    assert [answer.output for answer in answers] == ["ok"] * len(routers)
```

It takes and returns what `asyncio.gather` does, and it follows the run: under
`otto --no-concurrency test ...` the hosts are taken one after another, which
makes a failing test's log read top to bottom ({doc}`../cli/concurrency`).

## Setup and teardown as fixtures

Setup and teardown are pytest fixtures ({external+pytest:doc}`how-to/fixtures`):
code before `yield` is setup, code after it is teardown, `scope` says how
often it runs, and `autouse` says whether every test gets it or only the
tests that name it. The example below uses otto's fixtures and a lab host
inside fixtures of its own. Its `@pytest.mark.ensure("installed")` converges
the lab before each test
([the `ensure` marker](test-reference.md#declaring-lab-state-the-ensure-marker)).

```python
import logging

import pytest
import pytest_asyncio

from otto.lab import get_host

logger = logging.getLogger(__name__)


@pytest.mark.ensure("installed")
class TestRouter:
    @pytest_asyncio.fixture(scope="class", autouse=True)
    @classmethod
    async def dut(cls, module_dir):
        host = get_host("dut1")  # once per class
        (module_dir / "boot.log").write_text((await host.run("dmesg")).only.output)
        yield host  # tests take it by name
        await host.close()  # optional: without it, otto closes it when the run ends

    @pytest_asyncio.fixture(autouse=True)
    async def _reset_counters(self, dut):  # before and after every test
        await dut.run("counters clear")
        yield
        await dut.run("counters dump")

    async def test_uplink(self, dut, expect, test_dir) -> None:
        result = (await dut.run("show uplink")).only
        expect("up" in result.output, msg="uplink down")
        (test_dir / "uplink.txt").write_text(result.output)

    @pytest.mark.ensure("clean", "installed")
    async def test_first_boot(self, dut) -> None: ...
```

`test_first_boot` is not a coverage test: its `clean` removes the counters a
`--cov` run has collected so far ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).

A fixture can hand out a group as easily as one host. This one yields every
Unix host in the fleet, for tests that check them all:

```python
import pytest

from otto.host import UnixHost
from otto.lab import all_hosts


@pytest.fixture(scope="session")
def fleet():
    return [h for h in all_hosts() if isinstance(h, UnixHost)]
```

`host.run(...)` returns a {class}`~otto.result.Results`, one entry per
command; `.only` asserts exactly one command ran and returns it, and `.output`
is its text ({doc}`../architecture/utilities/results`).

- **Async fixtures use `@pytest_asyncio.fixture`.** A plain `@pytest.fixture`
  on an `async def` also works, but it takes no `loop_scope`, so it can't
  follow a pinned loop ({doc}`host-scopes`).
- **A class-scoped fixture defined on the test class is a `@classmethod`**
  (fixture decorator on top, `classmethod` beneath); the instance-method
  form is
  {external+pytest:ref}`deprecated <class-scoped-fixture-as-instance-method>`.
  A fixture in `conftest.py` is a plain function.
- **Any fixture may request otto's.** `ctx`, `module_dir`, `test_dir`,
  `expect` and `monitor` are fixtures like any other
  ([What every test gets](test-reference.md#what-every-test-gets)). A class-scoped fixture
  can't request `test_dir`, `expect` or `monitor`, which are per test.
- **The `ensure` converge runs between your class-scoped and your
  function-scoped fixtures.** It is a function-scoped autouse fixture, and
  pytest runs class-scoped fixtures first and, within a scope, autouse
  fixtures before requested ones ({external+pytest:ref}`fixture order`). A
  class-scoped fixture of yours therefore can't rely on the marker's
  converge having run; converge there yourself, or let the test do it.
