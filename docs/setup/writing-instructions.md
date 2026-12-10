# Writing instructions

*How-to guide.*

Write an instruction of your own, with its hosts, file transfers and options.
To invoke the instructions you already have, see {doc}`../cli/run/index`.

An {term}`instruction` is an async Python function that otto exposes as a
subcommand of `otto run`. This page covers the {term}`standalone instruction`:
one function, one command, belonging to one project. If you have never written
one, {doc}`running-instructions` walks through a first one step by step.

## Defining an instruction

Decorate an async function with `@instruction()` in a module listed in your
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

```console
$ otto --lab bench1 run deploy --debug
```

otto imports the module at startup, because it is listed in `init`, and builds
the command `otto run deploy` from the function. The docstring and the type
annotations become its `--help` page. A `bool` parameter becomes an on/off
pair of flags, here `--debug/--no-debug`.

The function must follow three rules:

- **It is `async def`.** A plain `def` raises `TypeError` when the decorator
  runs. Only a coroutine enters otto's command lifecycle, which closes the
  hosts the instruction opened and turns Ctrl-C into a clean exit. A body with
  nothing to await is still correct as `async def`.
- **It does not block the event loop.** `async def` is necessary but not
  enough: Ctrl-C is delivered through the event loop, so a body that never
  yields to it, such as one that calls `subprocess.run(...)` or
  `time.sleep(...)`, cannot be interrupted until it finishes. Do lab work with
  `await host.run(...)`, and run local blocking work with
  {func}`asyncio.to_thread`.
- **It returns a `Result`, `None` or a plain value.** A returned `Result` sets
  the exit code, so a failing result exits the process non-zero. `None` prints
  nothing. Any other value is printed. The full rules are in
  {ref}`cli-return-values`.

Here is an instruction whose exit code reports what it found:

```python
from otto import Status
from otto.instructions import instruction
from otto.lab import get_host
from otto.result import Result


@instruction()
async def check_disk() -> Result:
    """Fail when the router's flash is more than 90% full."""
    router = get_host("router1")
    used = int((await router.run("df --output=pcent /flash | tail -1")).only.output.strip(" %"))
    if used > 90:
        return Result(status=Status.Failed, msg=f"flash is {used}% full")
    return Result(status=Status.Success, msg=f"flash is {used}% full")
```

```console
$ otto --lab bench1 run check-disk
flash is 93% full

Output directory: /home/you/.otto/otto-xdir/run/20261207_040859_475_check_disk
$ echo $?
1
```

`@instruction()` registration is one seam among many; see
{doc}`Extension points <../architecture/subsystems/extension-points>` for
the registry machinery behind this and every other way otto can be extended.

### Naming the command

By default the command name is the function name, lowercased, with
underscores turned into hyphens. `@instruction()` takes these keywords to
change that and the rest of its registration:

| Keyword | What it does |
| --- | --- |
| a positional string, or `name=` | The command name, in place of the function's. Give one or the other, not both. |
| `help=` | The summary shown in `--help`, in place of the docstring's first line. |
| `options=` | An {term}`options class` whose fields become this command's flags ([An instruction's own options class](#an-instructions-own-options-class)). |
| `overwrite=True` | Replace an instruction already registered under the same name, instead of failing with {class}`~otto.registry.DuplicateRegistration`. |

```python
@instruction("reboot-all", help="Reboot every host in the lab and wait for it.")
async def reboot_everything() -> None: ...
```

This registers `otto run reboot-all`. The walk keywords (`walk=`,
`continue_on_failure=` and the others) apply only to a
{term}`project instruction`; on a standalone instruction they raise
`TypeError` ({doc}`project-instructions`).

A standalone instruction may not take the name of a project instruction,
such as `install` or `status`. That name is refused at startup; see
[The collision error](project-instructions.md#the-collision-error).

### Taking the context

Declare a parameter annotated with `OttoContext` to receive the run's
context. otto removes it from the command line and passes the active context
when the instruction runs:

```python
from otto import OttoContext
from otto.instructions import instruction


@instruction()
async def show_lab(ctx: OttoContext) -> None:
    """Print the id of every host this run targets."""
    for host in ctx.all_hosts():
        print(host.id)
```

The context gives the same hosts as the module-level functions, plus the
option values (`ctx.options`) and the coverage flag (`ctx.cov`) described
below.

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

`all_hosts()` yields the run's {term}`fleet`, the lab's configured hosts. It
leaves out the built-in `local` host unless you pass `include_local=True`.

{doc}`selecting-hosts` is the home for the rest: narrowing with a `filter=`
function or a `pattern=` id regex, grouping recipes, fanning work out with
{func}`~otto.fleet.run_on_all_hosts` and {func}`~otto.fleet.do_for_all_hosts`,
and what the fleet holds.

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

Copy files to a host with {meth}`~otto.host.host.Host.put` and back with
{meth}`~otto.host.host.Host.get`. Both take a source (one path or a list) and
a destination directory, and return a `Result`:

```python
from pathlib import Path

from otto.instructions import instruction
from otto.lab import get_host
from otto.result import Result


@instruction()
async def collect_config() -> Result:
    """Push a probe script to the router, run it and bring its report back."""
    router = get_host("router1")
    pushed = await router.put(Path("tools/probe.sh"), Path("/tmp"), mode="755")
    if not pushed.is_ok:
        return pushed
    await router.run("/tmp/probe.sh > /tmp/probe-report.txt")
    return await router.get(Path("/tmp/probe-report.txt"), Path("reports"))
```

`put` also takes `mode=` for the copied files' permissions, `user=`, and
`recursive=True` for a directory. See the
[async patterns page](../extend/async-patterns.md)
for the lab-wide dispatch pattern, and
[From Python](../cli/host/put.md#from-python) for both calls and `put`'s `mode`.

## Options

An instruction's flags come from three places:

- its own parameters, as in `deploy` above;
- its own {term}`options class`, named with `options=`;
- the options classes a project registers for `otto run` commands.

Each options class is a pydantic-validated `@options` class, so its values are
checked before the body runs. {doc}`options-classes` covers how to declare,
validate and register one.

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

The `opts` parameter (you can name it anything) receives a fully populated
`_DeployOpts` instance. The function must have a parameter annotated with the
class; otherwise the decorator raises `TypeError`:

```text
instruction 'deploy' declares options=_DeployOpts but has no parameter annotated as _DeployOpts
```

You can combine the class with inline parameters. The class's fields and the
inline parameters all become flags:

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

The `options=` keyword is optional; an instruction may use inline
parameters alone. Choose a class when code that the instruction calls, such
as a product hook, must read the same values: a plain parameter is visible
only inside the instruction's body.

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

```console
$ otto --lab bench1 run show-env --device-type switch
INFO     device_type='switch' lab_env='staging'
```

`otto run show-env --help` shows `--device-type` and `--lab-env`, and so
does every other `otto run` command, whether or not it reads them. A test
reads the same values the same way ({doc}`writing-tests`).
`ctx.options(Cls)` and `otto.get_options(Cls)` take the same options class and
return the same values: use `ctx.options` where you have `ctx`, and
`otto.get_options` where you do not.

A parameter annotated with a class that covers the instruction's command
receives the instance directly, with no `ctx` needed:

```python
@instruction()
async def show_device(opts: ProjectOptions) -> None:
    logger.info(f"device_type={opts.device_type!r}")
```

To put a flag on one instruction only, register with
`verbs=["run <name>"]`, for example `verbs=["run install"]`; see
[An option for one instruction](options-classes.md#an-option-for-one-instruction).

An instruction's own options class may inherit a registered class. Each
inherited field stays one flag, and the instruction adds its own; see
[Sharing fields by inheritance](options-advanced.md#sharing-fields-by-inheritance).
A field that an unrelated class of its own declares under the same name as a
registered one is refused when the command is built.

## Errors when you define an instruction

otto checks the decorator when your module is imported, so a mistake stops
startup with a message instead of failing on the first run:

| You wrote | otto raises |
| --- | --- |
| `@instruction` without parentheses | `TypeError: write @instruction(), with parentheses` |
| a plain `def` | `TypeError`, saying the instruction must be `async def` |
| `options=Cls` with no parameter annotated `Cls` | `TypeError`, naming the instruction and the class |
| a positional name and `name=` | `TypeError`, naming both |
| a walk keyword such as `walk=` on a free function | `TypeError`: those apply only to a `ProjectActions` method |
| a name that is already registered | {class}`~otto.registry.DuplicateRegistration`, unless `overwrite=True` |
| a project instruction's name, such as `install` | `ValueError`: [The collision error](project-instructions.md#the-collision-error) |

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
