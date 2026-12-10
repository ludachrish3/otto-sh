# Extending the otto CLI

*How-to guide.*

Add a top-level command or a whole command group of your own, beside `run` and
`test` in `otto --help`. For a command under `otto run` instead, see
{doc}`../setup/writing-instructions`; for a verb under `otto host <id>`, see
{doc}`cli-exposed-verbs`.

A registered command gets everything otto's own commands get: a line in
`otto --help`, tab completion, the lab and the reservation gate, the
per-invocation output directory, `otto -n` handling, and a clean shutdown on
Ctrl-C. otto's built-in commands are registered the same way, through
{func}`~otto.cli.registry.register_cli_command` and the
{func}`~otto.cli.registry.cli_command` decorator built on it. A command your
project registers is listed only while your project takes part in the run
({ref}`project-scope-help`).

## Before you start

Register commands from an `init` module: a module that your project's
`.otto/settings.toml` lists under `init`, which otto imports at startup, before
it parses the command line ({doc}`../configuration/settings`). A test file is
not a place to register one, because tests load only inside `otto test`.

```toml
# .otto/settings.toml
libs = ["pylib"]
init = ["acme_otto"]
```

```python
# pylib/acme_otto/__init__.py
from . import commands  # noqa: F401  (importing it registers the commands)
```

## Registering a top-level command

Decorate an `async def` function with `@cli_command()`. It works like
`@instruction()` ({doc}`../cli/run/index`): a parameter annotated
`OttoContext` is filled in for you and hidden from the CLI, and an `options=`
class expands into one flag per field.

```python
# pylib/acme_otto/commands.py
from typing import Annotated

import typer

from otto import OttoContext, Result, Status, cli_command, options


@options
class SweepOptions:
    count: Annotated[int, typer.Option(help="How many hosts to sample.")] = 1


@cli_command(options=SweepOptions)
async def sweep(ctx: OttoContext, opts: SweepOptions) -> Result:
    """Run `true` on the first hosts of the lab and report how many answered."""
    hosts = list(ctx.all_hosts())[: opts.count]
    for host in hosts:
        await host.run("true")
    return Result(status=Status.Success, value=f"swept {len(hosts)} host(s)")
```

The command now sits beside the built-ins:

```console
$ otto --lab bench --help
...
│ sweep        Run `true` on the first hosts of the lab and report how many answered.    │
$ otto --lab bench sweep --count 3
swept 3 host(s)
```

And it previews under `otto -n` without running its body:

```console
$ otto --lab bench -n sweep --count 2
dry run: no command body was run and no device was contacted
  would run: otto sweep --count 2
  options:
    SweepOptions: count=2
  lab: bench (3 hosts)
```

How the pieces fit:

- **Name.** The command name is the function name with underscores turned into
  dashes (`send_report` becomes `send-report`). Pass `name=` to choose another.
- **Help.** The line in `otto --help` is `help=` if you pass it, otherwise the
  docstring's first line. Tab completion serves it from a cache, without
  running your code
  ([Where registration happens](extending-cli-reference.md#where-registration-happens)).
- **Return value.** A `Result` sets the exit code, and an OK one prints its
  `value`; a `bool` exits 0 or 1; any other value is printed
  ([Return values](extending-cli-reference.md#return-values)).
- **Keyword-only.** `@cli_command()` takes keyword arguments only: `options=`,
  `name=`, `help=`, `lab_free=`, `output_dir=`, `gate=`, `dry_run_preview=`,
  `accepts_options=` and `scoped=`. Each is described under
  [Metadata](extending-cli-reference.md#metadata). Unlike `@instruction()`, it
  passes no other arguments on to Typer.

### Commands that never touch the lab

A command that needs no lab, such as one that prints or exports local data,
says so with `lab_free=True`. otto then loads no lab, opens no session, prints
no banner and runs no reservation gate, and the function may be a plain `def`:

```python
from pathlib import Path

from otto import cli_command


@cli_command(lab_free=True, output_dir=False, gate=False)
def changelog() -> str:
    """Print this project's changelog."""
    return Path("CHANGELOG.md").read_text()
```

A lab-bound command must be `async def`. `@cli_command()` refuses a plain `def`
without `lab_free=True`, at import:

```text
TypeError: lab-bound command 'report' must be `async def`: only a coroutine reaches
otto's lifecycle bridge, so a plain `def` runs with its hosts never swept and an
interrupt never turned into a clean exit. Write it as `async def` — a body with
nothing to await is still correct — or, if it touches no lab hosts, register it with
lab_free=True, where sync is exactly right.
```

## Registering a command group

For several related subcommands, build a `typer.Typer` app and register it with
{func}`~otto.cli.registry.register_cli_command`. No decorator is needed: a
`typer.Typer` is itself a loader. Write each subcommand as `async def` so it
runs under otto's command lifecycle.

```python
# pylib/acme_otto/mytool.py
from pathlib import Path
from typing import Annotated

import typer

from otto import Result, Status, all_hosts

mytool_app = typer.Typer(help="Project-specific device utilities.")


@mytool_app.command()
async def flash(
    image: Annotated[Path, typer.Argument(help="Firmware image to write.")],
    verify: Annotated[bool, typer.Option(help="Read the image back after writing.")] = True,
) -> Result:
    """Flash IMAGE onto every board in this run's scope."""
    boards = [h for h in all_hosts() if h.os_type == "acme-rtos"]
    for board in boards:
        await board.put(image, Path("/lfs"))
        await board.run(f"fw flash /lfs/{image.name}" + (" --verify" if verify else ""))
    return Result(status=Status.Success, value=f"flashed {len(boards)} board(s)")


@mytool_app.command()
async def erase() -> None:
    """Erase every board in this run's scope."""
    for board in all_hosts():
        await board.run("fw erase")
```

```python
# pylib/acme_otto/commands.py
from otto import register_cli_command

register_cli_command(
    "mytool",
    "acme_otto.mytool:mytool_app",
    help="Project-specific device utilities.",
)
```

The loader here is the string `"acme_otto.mytool:mytool_app"`, so otto imports
the module only when you run or complete an `otto mytool` command; `otto --help`
shows the `help=` line without importing it. You can pass the app object itself
instead.

```console
$ otto --lab bench mytool --help

 Usage: otto mytool [OPTIONS] COMMAND [ARGS]...

 Project-specific device utilities.

╭─ Options ──────────────────────────────────────────────────────────────────────────────╮
│ --help  -h      <bool>  Show this message and exit.                                    │
╰────────────────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ─────────────────────────────────────────────────────────────────────────────╮
│ flash    Flash IMAGE onto every board in this run's scope.                             │
│ erase    Erase every board in this run's scope.                                        │
╰────────────────────────────────────────────────────────────────────────────────────────╯
$ otto --lab bench mytool flash build/app.bin --no-verify
$ otto --lab bench mytool erase
```

The app is a group because it has two commands. An app with exactly one
command, no callback and no sub-groups flattens into a single command under the
registered name. A loader can also be a plain or `async` function
([Loaders](extending-cli-reference.md#loaders)).

### Tune one subcommand

A group's registration sets its defaults; a subcommand can differ by setting an
attribute on its function, right after the function. A subcommand that loads
no lab hosts skips the reservation gate with `__cli_gate__ = False`:

```python
@mytool_app.command()
async def version() -> None:
    """Print the tool's version."""
    print("mytool 1.4.0")


version.__cli_gate__ = False
```

The other per-subcommand attributes (`__cli_scoped__`,
`__cli_empty_scope_ok__`, `__cli_accepts_options__`, `__cli_lab_free__`) are
listed in {doc}`extending-cli-reference`.

## Make your command safe under `otto -n`

By default `otto -n` stops a registered command after validating its arguments
and prints what would run, as `sweep` showed above: your body never runs, so it
cannot reach a device. To print a richer preview, register with
`dry_run_preview=True` and branch on `is_dry_run()` in the body. The rules for
such a preview are in {doc}`dry-run-contract`.

## Let projects add flags to your command

Any project can register an options class for your command, by naming it in
`verbs=` (`"mytool"`, or `"mytool flash"` for one subcommand). A lab-bound
command accepts those flags with no code of yours, and reads their values with
`otto.get_options(Cls)`. When your command should offer none, register it with
`accepts_options=False`. The details, including how your own parameter names
can clash with a project's fields, are in
[A project's options on your command](extending-cli-reference.md#a-projects-options-on-your-command).

## Test a registered command

Drive a registered command through otto, not through Typer's `CliRunner` on
your app directly: an `async def` command invoked outside otto's dispatch never
runs its body, and Python warns about the coroutine that was never awaited. To
test the logic alone, call or await the function yourself.

## See also

- {doc}`extending-cli-reference`: the lifecycle a registered command gets,
  where registration happens, its metadata, project scope, options,
  collisions, completion and return values
- {doc}`dry-run-contract`: what a command that previews under `otto -n` must do
- {doc}`../cli/run/index`: instructions (`otto run ...`), the closest relative
  of a `@cli_command()` command
- {doc}`cli-exposed-verbs`: verbs under `otto host <id>`
- {doc}`extending-backends`: the term and transfer backend registries, which
  share {class}`~otto.registry.Registry`'s engine
- {doc}`python-library`: using otto without the CLI
- {doc}`Extension points <../architecture/subsystems/extension-points>`: the
  registry machinery behind this and every other place otto can be extended
