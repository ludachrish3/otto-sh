# Extending the otto CLI

*How-to guide.*

Beyond instructions (`otto run ...`) and tests (`otto test ...`), otto lets a
project register entirely new **top-level commands** — a single leaf command
or a whole command group — that show up in `otto --help` and tab completion
next to the built-ins (`run`, `test`, `monitor`, `host`, ...) while the project
takes part in the run ({ref}`project-scope-help`). First-party and
third-party commands travel the exact same path:
{func}`~otto.cli.registry.register_cli_command` and the
{func}`~otto.cli.registry.cli_command` decorator built on top of it.

## Registering a top-level command

Decorate an async function with `@cli_command()` in a module listed in your
settings file's `init` field (see {doc}`../configuration/settings`). The
ergonomics match `@instruction()` (see {doc}`../cli/run/index`): an
`OttoContext`-annotated parameter is injected and hidden from the CLI, and an
`options=` dataclass expands into individual flags. Unlike `@instruction()`,
`@cli_command()` takes keyword arguments only (`options=`, `name=`, `help=`,
`lab_free=`, `output_dir=`, `gate=`, `dry_run_preview=`, `accepts_options=`, `scoped=`;
what each does is in [Metadata](extending-cli-reference.md#metadata)) and does not
forward extra positional or keyword arguments to Typer.

```python
from typing import Annotated

import typer

from otto import options
from otto.cli.registry import cli_command
from otto.context import OttoContext
from otto.result import Result
from otto import Status


@options
class PingOptions:
    count: Annotated[int, typer.Option(help="Number of hosts to sample.")] = 1


@cli_command(options=PingOptions)
async def ping(ctx: OttoContext, opts: PingOptions) -> Result:
    """Ping the first `count` hosts in the lab and report status."""
    hosts = list(ctx.all_hosts())[: opts.count]
    for host in hosts:
        await host.run("true")
    return Result(status=Status.Success, msg=f"pinged {len(hosts)} host(s)")
```

```bash
otto --lab my_lab ping --count 3
otto ping --help
```

The command name defaults to the function name with underscores turned into
dashes (`send_report` &rarr; `send-report`); pass `name=` to `@cli_command()` to
override it. The one-line help shown in `otto --help` comes from `help=` if
given, otherwise the docstring's first line — read without importing the
module (see [Where registration happens](extending-cli-reference.md#where-registration-happens)).

## Registering a command group

For more than one related subcommand, build a `typer.Typer` app in an `init`
module, as above, and register it directly with {func}`~otto.cli.registry.register_cli_command` — no
decorator needed, since a live `typer.Typer` *is* the loader:

```python
import typer

from otto.cli.registry import register_cli_command

mytool_app = typer.Typer(help="Project-specific device utilities.")


@mytool_app.command()
async def flash(image: str) -> None:
    """Flash IMAGE onto the currently selected device."""
    ...


@mytool_app.command()
async def erase() -> None:
    """Erase the currently selected device."""
    ...


register_cli_command("mytool", mytool_app, help="Project-specific device utilities.")
```

```bash
otto mytool flash --image build/out.bin
otto mytool erase
otto mytool --help
```

The app here is a group because it has two commands; a loader can also be a
single-command app, a plain function or a lazy `"pkg.mod:attr"` string
([Loaders](extending-cli-reference.md#loaders)).

## See also

- {doc}`extending-cli-reference` — the lifecycle a registered command gets, where
  registration happens, its metadata, project scope, options, collisions,
  completion and return values
- [A project's options on your command](extending-cli-reference.md#a-projects-options-on-your-command)
  — the flags a project's options classes add to your command
- {doc}`../cli/run/index` — instructions (`otto run ...`), the closest sibling to a
  `@cli_command()` leaf
- {doc}`extending-backends` — the term/transfer backend registries, which
  share {class}`~otto.registry.Registry`'s engine
- {doc}`../configuration/settings` — the `init` field that makes registration modules load
- {doc}`python-library` — using otto without the CLI at all
- {doc}`Extension points <../architecture/subsystems/extension-points>` — the
  registry machinery behind this and every other seam otto can be extended at
