# Running instructions

*Tutorial.*

Write a **standalone instruction**, a command of your own under `otto run`, in
the project that `otto init --all` scaffolded in {doc}`shared-setup`, and run it.
To invoke the instructions you already have, see {doc}`../cli/run/index`.

An {term}`instruction` is an async Python function that otto turns into a
subcommand of `otto run`. This tutorial writes one that echoes a message on
the machine you run otto on, then runs it with and without its flag. To change
what a shared command such as `install` does instead, see
{doc}`customizing-project-instructions`.

## Before you start

You need the `acme` project from {doc}`shared-setup`, with its
{term}`project root` listed in `OTTOPATH`. `otto init --instructions` (or
`--all`) scaffolded the {term}`init module`
`pylib/acme_instructions/__init__.py`, which already holds two instructions
named after the project, `acme-smoke` and `acme-wave`. Run one to check that
everything is wired up:

```console
$ otto --lab example_lab run acme-smoke
INFO     hello from acme

Output directory: /home/you/.otto/otto-xdir/run/20261207_040818_617_acme_smoke
```

Running an instruction needs a lab, given with `--lab` or the `OTTO_LAB`
environment variable. Without one, otto stops before the instruction starts:

```console
$ otto run acme-smoke
Error: Missing option '--lab' / '-l' (env var: 'OTTO_LAB'). See otto --list-labs.
```

## Step 1: write the instruction

Create `pylib/my_instructions.py`:

```python
import logging
from typing import Annotated

import typer

from otto.instructions import instruction
from otto.lab import get_host

logger = logging.getLogger(__name__)


@instruction()
async def hello(
    message: Annotated[str, typer.Option(help="Message to echo.")] = "hello from otto",
):
    """Run a simple echo command on the local host."""
    host = get_host("local")
    result = (await host.run(f"echo {message}")).only
    logger.info(f"{host.name}: {result.output}")
```

Each part has a job:

- `@instruction()` registers the function as an `otto run` subcommand. The
  function name becomes the command name, lowercased, with underscores turned
  into hyphens: `async def check_disk` becomes `otto run check-disk`.
- The `message` parameter becomes the flag `--message`. Its `typer.Option`
  carries the help text, and its default is the value used when the flag is
  left out.
- The docstring becomes the command's summary in `--help`.
- `get_host("local")` returns the built-in `local` host, the machine otto
  runs on, so the instruction works without editing the lab.
- `host.run(...)` runs the command and returns its results. `.only` is the
  one result of a single command, and `.output` is what it printed.

## Step 2: register the module

otto knows only about instructions in modules it imports at startup. Add
`"my_instructions"` to the `init` list in `.otto/settings.toml`:

```toml
init = ["acme_instructions", "my_instructions"]
```

The module lives in `pylib/`, which the generated settings already list under
`libs`, so otto can import it by name.

## Step 3: check the generated flags

`--help` shows the command that otto built from the function. It contacts no
host:

```console
$ otto --lab example_lab run hello --help

 Usage: otto run hello [OPTIONS]

 Run a simple echo command on the local host.

╭─ Options ──────────────────────────────────────────────────────────────────────────────╮
│ --message                                   <str>   Message to echo.                   │
│                                                     [default: hello from otto]         │
│ --acme-message                              <str>   Message the sample tests and       │
│                                                     instructions log.                  │
│                                                     [default: hello from acme]         │
│ --acme-loud               --no-acme-loud    <bool>  Uppercase the message.             │
│                                                     [default: no-acme-loud]            │
│ --help                -h                    <bool>  Show this message and exit.        │
╰────────────────────────────────────────────────────────────────────────────────────────╯
```

`--message` is the instruction's own flag. `--acme-message` and `--acme-loud`
come from the {term}`options classes <options class>` that the scaffolded init
module registers for every `otto run` command. {doc}`options-classes` explains
how that works.

## Step 4: run it

Run it with the default message, then with your own:

```console
$ otto --lab example_lab run hello
INFO     @localhost   | echo hello from otto
INFO     @localhost > | hello from otto
INFO     localhost: hello from otto

Output directory: /home/you/.otto/otto-xdir/run/20261207_040737_716_hello
$ otto --lab example_lab run hello --message "hi there"
INFO     @localhost   | echo hi there
INFO     @localhost > | hi there
INFO     localhost: hi there

Output directory: /home/you/.otto/otto-xdir/run/20261207_040737_912_hello
```

The first two lines of each run are otto's log of the command it sent and the
output it read back. The third is the instruction's own `logger.info`. Every
run gets an {term}`output directory`, whose path otto prints last.

## Step 5: find it in the list

`otto run --list-instructions` lists every instruction: otto's own first, then
one panel per project. It needs no lab:

```console
$ otto run --list-instructions
no lab selected, showing every project; -l <lab> narrows
 ╭─────────────── otto defaults ────────────────╮  ╭───────────────── acme 0.1.0 ─────────────────╮
 │                                              │  │                                              │
 │ • install                                    │  │ • acme-smoke                                 │
 │ • uninstall                                  │  │ • acme-wave                                  │
 │ • cleanup                                    │  │ • hello                                      │
 │ • get-logs                                   │  │                                              │
 │ • install-tools                              │  ╰──────────────────────────────────────────────╯
 │ • uninstall-tools                            │
 │ • status                                     │
 │                                              │
 ╰──────────────────────────────────────────────╯
```

The seven names under *otto defaults* are taken. They are
{term}`project instructions <project instruction>`, which every project
shares, and a standalone instruction may not reuse one of their names
([The collision error](project-instructions.md#the-collision-error)).

## Run on the lab's hosts

`hello` uses only the `local` host. To work on every host of the lab instead,
walk {func}`~otto.fleet.all_hosts`. It yields only the lab's configured hosts;
pass `include_local=True` to add `local`. Add this to
`pylib/my_instructions.py`:

```python
from otto.lab import all_hosts


@instruction()
async def uptime_everywhere() -> None:
    """Log the uptime of every host in the lab."""
    for host in all_hosts():
        result = (await host.run("uptime")).only
        logger.info(f"{host.id}: {result.output}")
```

The scaffolded `example-device` cannot be reached until you fill in its
placeholders ({doc}`shared-setup`), so run `otto --lab example_lab run
uptime-everywhere` once your lab describes real machines.

## Next steps

- {doc}`writing-instructions`: options classes, file transfers, coverage mode
  and every keyword that `@instruction()` takes.
- {doc}`selecting-hosts`: narrowing `all_hosts()` and fanning work out across
  hosts.
- {doc}`customizing-project-instructions`: changing what `otto run install`
  and the other shared commands do for your project.
