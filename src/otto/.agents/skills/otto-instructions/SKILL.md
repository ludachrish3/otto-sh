---
name: otto-instructions
description: "Write or fix an otto instruction: an async function registered with @instruction that becomes an `otto run <name>` command, its flags and options class, and the host calls it makes (get_host, all_hosts, host.run, host.exec). Use when a project has .otto/settings.toml or code does `from otto.instructions import instruction`, or the user asks for a new `otto run` command. Not for test options (otto-tests), settings.toml or OTTOPATH (otto-projects), or lab files and hosts (otto-labs)."
metadata:
  generator: otto
  otto_version: "0.23.0"
---

# Writing an otto instruction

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

The example project is `acme`: `OTTOPATH` lists it, its lab is `bench`, and the
built-in `local` host serves every step, so nothing remote is needed. In the user's
project, swap in its own names: `otto --list-labs` shows its labs and
`otto run --list-instructions` its instructions.

### 1. Put it in an init module

Its `.otto/settings.toml` names the directory and the module:

```toml
name = "acme"
version = "0.1.0"

tests = ["tests"]             # where test discovery happens
libs = ["pylib"]              # added to sys.path at startup
init = ["acme_instructions"]  # imported at startup: registers instructions and options
```

The instruction goes in `pylib/acme_instructions/__init__.py`, or in a module that
file imports. A new module of its own must be added to `init` (for example
`init = ["acme_instructions", "acme_more"]`).

**Mistake: the module is not reached from `init`.** The command is simply missing.
`otto run --list-instructions` (needs no lab) and `otto run --help` show what is
registered; add the module to `init` or import it from one that is.

### 2. Write the function

```python
"""acme's init module: settings.toml's `init` names it, so otto imports it at startup."""

import logging

from acme.parse import parse_df

from otto import OttoContext
from otto.instructions import instruction
from otto.lab import get_host

from .options import DiskOptions

logger = logging.getLogger(__name__)


@instruction("acme-disk")
async def disk(ctx: OttoContext) -> None:
    """Log the free space under --acme-mount on the machine otto runs on."""
    mount = ctx.options(DiskOptions).acme_mount
    result = await get_host("local").run(f"df -P {mount}")
    for row in parse_df(result.only.output):
        logger.info("%s: %d KiB free", row.mount, row.available_kb)


@instruction("acme-hello")
async def hello(name: str = "world") -> None:
    """Log a greeting. The parameter `name` is the flag --name."""
    logger.info("hello, %s", name)
```

(`acme.parse` is the project's own module under `pylib/`.) The function name,
underscores turned to dashes, is the command unless `@instruction("name")` gives
one: `acme-disk`, `acme-hello`. Always call the decorator, `@instruction()`: the
bare `@instruction` is a `TypeError`. The docstring's first line is the command's
help. A parameter annotated `OttoContext` is handed the
run's context and is not a flag; every other parameter is a flag.

**Mistake: a plain `def`.** It is refused when the init module loads, and then
every command of the project refuses to run:

```text
warning: project root /tmp/otto-gs/skills-sync: failed to load acme_instructions: TypeError("instruction 'sync' must be `async def`: the leaf-invoke bridge detects the COROUTINE a leaf returns, so a plain `def` registers and runs but never enters the command lifecycle — hosts it opens are not swept, and SIGINT/SIGTERM are not turned into a clean exit. A body with nothing to await is still correct as `async def`; a wrapper around an async function should itself be `async def` and await it.")
Cannot run commands while a project fails to load (see warnings above).
```

Fix: `async def`, even with nothing to await.

**Mistake: blocking the event loop.** `async def` is not enough: a bare
`subprocess.run(...)` or `time.sleep(...)` freezes the run and Ctrl-C does nothing
until it ends. Lab commands go through `await host.run(...)`; local blocking work
goes in `await asyncio.to_thread(fn, *args)`.

Return `None`, or a `Result` (what `host.run` returns): a returned `Result`
sets the exit code, so a failed one makes `otto run` exit non-zero. `None` prints
nothing.

### 3. Reach hosts

Hosts come from `otto.lab`, never from a parameter: `get_host("router1")` for one
host by id, `all_hosts()` for every host in the run's fleet, narrowed with
`all_hosts(filter=lambda h: h.id.startswith("router"))` or `pattern=re.compile(...)`
(a whole-id match). `ctx.get_host(id)` is the same call when you have `ctx`.

**Mistake: expecting `local` from `all_hosts()`.** The fleet helpers (`all_hosts`,
`run_on_all_hosts`, `do_for_all_hosts`, all in `otto.lab`) leave out `local` and
container hosts; pass `include_local=True` to add `local`. `get_host("local")`
always works.

**Mistake: assuming a selection found something.** A filter or pattern that matches
no host is not an error: the loop body never runs and the fan-out helpers return
`{}`. When the step needs at least one host, pass `allow_empty=False`; the walk then
raises `EmptySelectionError` (from `otto.lab`) naming what emptied it.

`await host.run(cmd)` uses the host's one persistent shell: `cd` and exported
variables carry over to the next `run`, and a list of commands runs in order.
Gathered `run` calls on one host take turns on that shell, each getting its own
result, so they do not run at the same time. `await host.exec(cmd)` takes a session
of its own with no shell state carried over, so independent commands can run at the
same time through `otto.gather(host.exec("a"), host.exec("b"))`. Write `otto.gather`,
not `asyncio.gather`: it takes the same arguments and follows the run, so
`otto --no-concurrency` runs the calls one after another. `Results.gather(...)` does
the same and returns one `Results` for the lot.

`host.run(...)` returns `Results`, one entry per command: `.only` is the single
entry (an error if more than one command ran), so `(await host.run("uname -r")).only.output`
is its text. A result is truthy when it succeeded, whatever its output: `if not result:`
is the failure check. `host.exec(...)` returns one result, read as `.output`.

### 4. Add flags

Flags reach an instruction three ways:

- **Its own parameters**: `async def hello(name: str = "world")` takes `--name`.
  Use `Annotated[str, typer.Option(help="...")]` for help text.
- **Its own options class**: `@instruction(options=MyOpts)` (with `@otto.options` on a
  class `MyOpts` and no `verbs=`) puts its fields on this one command and passes the
  filled instance to the parameter annotated `MyOpts`.
- **A registered options class**: `@otto.options(verbs=[...])` in an init module; the
  instruction takes `ctx: OttoContext` and reads `ctx.options(Cls)` (without a `ctx`,
  `otto.get_options(Cls)`). `verbs=otto.EVERY_VERB` puts the flags on every command.

The example's registered class, on `otto test` and on `otto run acme-disk` only:

```python
"""Options classes: each field is a flag on the commands its `verbs=` names."""

from typing import Annotated

import typer

import otto


@otto.options(verbs=["test", "run acme-disk"])
class DiskOptions:
    """Flags `otto test` and `otto run acme-disk` take."""

    acme_mount: Annotated[str, typer.Option("--acme-mount", help="Mount point to check.")] = "/"
```

Put the class in your project's **init module**, which otto imports at
startup for every command.

A parameter or field `show_env` is the flag `--show-env`: underscores turn into
dashes, and a `bool` becomes the pair `--show-env/--no-show-env`.

**Mistake: the flag after the wrong word.** `otto --lab bench run acme-disk --acme-mount /data`:
the instruction's flags follow its name; `--lab` precedes `run`.

### 5. Check it without touching a device

```text
$ otto --lab bench -n run acme-disk
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)
dry run: no command body was run and no device was contacted
  would run: otto run acme-disk
  options:
    DiskOptions: acme_mount='/'
  lab: bench (2 hosts)

Output directory: /tmp/otto-gs/xdir/run/<run>_acme_disk
```

The dry run builds the command, validates the options and contacts no host; it lists
the options' values. Running an instruction needs a lab (`--lab` or `OTTO_LAB`),
even one that only uses `local`. Then run it for real without `-n`.

## Done when

- [ ] `otto run --help` lists the command (dashes, not underscores):

```text
│ acme-disk        Log the free space under --acme-mount on the machine otto runs on.              │
│ acme-hello       Log a greeting. The parameter `name` is the flag --name.                        │
```

- [ ] `otto --lab <lab> -n run <name>` exits 0 and shows the plan, options included.
- [ ] `otto --lab <lab> run <name> --help` shows each flag you added.
- [ ] Without `-n` it does the work and exits 0.

## Where to look in the source

`@instruction` (name, `options=`, the async rule):
`grep -n "^def instruction(" <otto>/instruction_catalog.py` then read about 60 lines

`all_hosts` (`filter=`, `pattern=`, `include_local=`, `allow_empty=`):
`grep -n "^def all_hosts(" <otto>/fleet.py` then read about 60 lines

`get_host`, and what it raises for an unknown or out-of-scope id:
`grep -n "^def get_host(" <otto>/fleet.py` then read about 34 lines

`Results.only`:
`grep -n "^    def only(" <otto>/result.py` then read about 7 lines

`ctx.options`:
`awk '/^class OttoContext:/{c=1} c && /^    def options\(/{print NR": "$0; exit}' <otto>/run_context.py` then read about 21 lines

Further reading: https://otto-sh.readthedocs.io/en/stable/setup/writing-instructions.html
