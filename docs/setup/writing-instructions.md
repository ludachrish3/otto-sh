# Writing instructions

*How-to guide.*

Write an instruction of your own, with its hosts, file transfers and options.
To invoke the instructions you already have, see {doc}`../cli/run/index`.

## Defining an instruction

An **instruction** is an async Python function that otto exposes as an
`otto run` subcommand. Decorate an async function with `@instruction()` in a module listed in your
settings file's `init` field:

```python
import logging
from typing import Annotated

import typer

from otto.instructions import instruction
from otto.lab import all_hosts

logger = logging.getLogger(__name__)


@instruction()
async def deploy(
    debug: Annotated[
        bool, typer.Option(help="Deploy debug products instead of field products.")
    ] = False,
):
    """Deploy the build to all hosts in the lab."""
    for host in all_hosts():
        result = await host.run(
            [
                "echo deploying...",
                "make install",
            ]
        )
        logger.info(f"{host.name}: {result[-1].status}")
```

The function:

- Must be `async` and return a `Result` (or `None`). A returned `Result`'s
  exit code is honored: a failing result exits the process non-zero, under
  the same "Return values" rules as any registered command
  ({ref}`cli-return-values`); `None` renders nothing. `async` is enforced, not
  merely advised — a plain `def` raises `TypeError` at decoration, because
  only a coroutine reaches the lifecycle bridge that sweeps the instruction's
  hosts and turns an interrupt into a clean exit
- Must not *block* that bridge either. `async def` is necessary, not
  sufficient: the interrupt policy is delivered through the event loop, so a
  body that never yields to it — a bare `subprocess.run(...)`, a
  `time.sleep(...)` — is exactly as uninterruptible as a sync one, and Ctrl-C
  will appear to do nothing until it finishes. Lab work belongs in
  `await host.run(...)`; local blocking work belongs in
  {func}`asyncio.to_thread`. A body with nothing to await at all is fine
- Is imported at startup because the module is listed in `init`
- Gets its own `--help` page automatically from the docstring and type
  annotations

`@instruction()` registration is one seam among many; see
{doc}`Extension points <../architecture/subsystems/extension-points>` for
the registry machinery behind this and every other way otto can be extended.

## Accessing hosts

Inside an instruction body, walk the lab's hosts with `all_hosts()` and
narrow them with a `filter=` function, or reach one device with `get_host()`:

```python
from otto.host import UnixHost
from otto.instructions import instruction
from otto.lab import all_hosts, get_host


@instruction()
async def survey() -> None:
    # Every Unix host the run's fleet holds
    for host in all_hosts(filter=lambda h: isinstance(h, UnixHost)):
        await host.run("uname -a")

    # One specific host, by ID
    router = get_host("router1")
    version = (await router.run("show version")).only.output
```

{doc}`selecting-hosts` is the home for the rest: narrowing with a `filter=`
function or a `pattern=` id regex, grouping recipes, fanning work out with
{func}`~otto.fleet.run_on_all_hosts` and {func}`~otto.fleet.do_for_all_hosts`,
and what the {term}`fleet` holds.

To run several different calls at once, await them through `otto.gather`
rather than `asyncio.gather`:

```python
import otto

version, uptime = await otto.gather(router.exec("show version"), router.exec("uptime"))
```

It takes and returns what `asyncio.gather` does, and it follows the run: under
`otto --no-concurrency` the calls run one after another, in the order written
({doc}`../cli/concurrency`). {meth}`Results.gather <otto.result.Results.gather>`
does the same and hands back one result for the lot
({doc}`../extend/async-patterns`).

(instruction-coverage)=
## Behaving differently under coverage

`ctx.cov` is `True` when the lab is in coverage mode: an instrumented product
is deployed and `[coverage]` is configured. otto detects this on its own
({ref}`coverage-awareness`). Take the context as a parameter and branch on it
wherever the body would destroy counters that a later fetch (`otto cov get`,
or this run's own post-test fetch) still needs. A product's own `uninstall` is not
such a place when it leaves `cov_dir` alone ({ref}`the coverage lifecycle
<cov-dir-lifecycle>`); an `rm -rf` of a directory that holds a
`cov_dir` is:

```python
from otto import OttoContext
from otto.instructions import instruction


@instruction()
async def exercise_failover(ctx: OttoContext) -> None:
    router = ctx.get_host("router1")
    await router.run("failover-test --all")
    if not ctx.cov:
        await router.run("rm -rf /opt/failover-test")  # would take the .gcda with it
```

An instruction never cleans or collects coverage itself; `ctx.cov` only
informs it.

## File transfers

Instructions can transfer files to and from hosts via
{meth}`~otto.host.host.Host.put` and
{meth}`~otto.host.host.Host.get`.  See the
[async patterns page](../extend/async-patterns.md)
for the lab-wide dispatch pattern, and
[From Python](../cli/host/put.md#from-python) for both calls and `put`'s `mode`.

## Options

An instruction's flags come from three places: its inline parameters (above),
its own {term}`options class`, and the options classes a project registers for it.
Each is a pydantic-validated `@options` class; {doc}`options-classes` covers
how to declare, validate and register one.

### An instruction's own options class

`@instruction(options=...)` expands an options class into flags on this one
command, and hands your function a populated instance. A bare `@options`, with
no `verbs=`, puts the class on no command by itself; `options=` is what puts
its flags on this instruction alone:

```python
# pylib/acme_instructions/deploy.py
import logging
from typing import Annotated

import typer

from otto import options
from otto.instructions import instruction

logger = logging.getLogger(__name__)


@options
class _DeployOpts:
    debug: Annotated[
        bool,
        typer.Option(help="Deploy debug products instead of field products."),
    ] = False


@instruction(options=_DeployOpts)
async def deploy(opts: _DeployOpts):
    """Deploy the build to all hosts in the lab."""
    logger.info(f"debug={opts.debug}")
```

The ``opts`` parameter (you can name it anything) receives a fully populated
``_DeployOpts`` instance. You can combine it with inline parameters; the
class's fields and the inline parameters all become CLI options:

```python
@instruction(options=_DeployOpts)
async def deploy(
    opts: _DeployOpts,
    verbose: Annotated[bool, typer.Option("--verbose/--quiet")] = False,
):
    if verbose:
        logger.info("Verbose mode enabled")
    ...
```

The ``options=`` parameter is optional; an instruction may use inline
parameters alone.

### Using registered options in an instruction

A class registered with `verbs=otto.EVERY_VERB` puts its flags on every
command that accepts registered options, `otto run` commands included, so
project-wide flags such as a device type or a lab environment are declared
once, in an {term}`init module`:

```python
# pylib/acme_instructions/__init__.py, listed in `init`
from typing import Annotated

import typer

import otto


@otto.options(verbs=otto.EVERY_VERB)
class ProjectOptions:
    device_type: Annotated[str, typer.Option(help="Type of device under test.")] = "router"
    lab_env: Annotated[str, typer.Option(help="Lab environment to target.")] = "staging"
```

An instruction that wants the values declares a `ctx: OttoContext` parameter
and reads them with `ctx.options`:

```python
import logging

from otto import OttoContext
from otto.instructions import instruction

from acme_instructions import ProjectOptions  # declared in the init module above

logger = logging.getLogger(__name__)


@instruction()
async def show_env(ctx: OttoContext) -> None:
    opts = ctx.options(ProjectOptions)
    logger.info(f"device_type={opts.device_type!r} lab_env={opts.lab_env!r}")
```

`otto run show-env --help` shows `--device-type` and `--lab-env`, and so
does every other `otto run` command, whether or not it reads them. A test
reads the same values the same way ({doc}`writing-tests`).
`ctx.options(Cls)` and `otto.get_options(Cls)` take the same options class and
return the same values: use `ctx.options` where you have `ctx`, and
`otto.get_options` where you do not. To put a flag on
one instruction only, register with `verbs=["run install"]`; see
[An option for one instruction](options-classes.md#an-option-for-one-instruction).

An instruction's own options class may inherit a registered class. Each
inherited field stays one flag, and the instruction adds its own; see
[Sharing fields by inheritance](options-advanced.md#sharing-fields-by-inheritance).
A field an unrelated class of its own declares under the same name as a
registered one is refused when the command is built.

## Where the rest is

- **Overriding otto's defaults.** The rules for the override ladder,
  {term}`project instructions <project instruction>` and the collision error are in {doc}`project-instructions`;
  {doc}`customizing-project-instructions` walks through an override.
- **Declaring lab state in tests.** The `ensure` marker is in
  [Declaring lab state](test-reference.md#declaring-lab-state-the-ensure-marker).
- **Calling an instruction by name from Python.** See
  [Calling an instruction by name](../extend/python-library.md#calling-an-instruction-by-name).
- **Log modes.** How `log=` keeps a command's I/O off the console or out of
  the logs is in [Log modes](../cli/host/exec.md#log-modes).
