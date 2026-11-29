# otto run

*Reference.*

`otto run` executes **instructions** -- async functions that have full access
to the lab's hosts.  Each instruction becomes its own subcommand with typed
CLI options.

## `otto run --help`

```{raw} html
:file: ../../_static/generated/termynal/help-run.html
```

## Instructions you already have

Seven of them — `install`, `uninstall`, `cleanup`, `get-logs`,
`install-tools`, `uninstall-tools` and `status` — ship with otto and work in any lab whose projects have declared
products, with no code of your own.  They are **project instructions**: one
name with one walk across the lab's projects and one body per project, declared on
`otto.project`'s `ProjectActions` and listed in their own panel by
`otto run --list-instructions`.  A project customizes what they do — and adds
flags of its own — by declaring the method on a registered `ProjectActions`
subclass, never by defining a standalone instruction of the same name (which is
refused at startup).  See {doc}`defaults`.

## Running instructions

```bash
otto --lab my_lab run deploy                # run with defaults
otto --lab my_lab run deploy --debug        # pass a flag
otto run --list-instructions                # see all available instructions
```

An instruction belongs to the project that registered it, and otto refuses to
dispatch one whose project is not active for this invocation — the loaded labs
decide that by default, and `-I`/`-E` override it. See {doc}`../projects`.

Instruction names tab-complete from the registry:

```{raw} html
:file: ../../_static/generated/termynal/complete-instructions.html
```

## Logging and artifacts

Every `otto run` invocation creates an output directory in the xdir:

```text
<xdir>/run/<timestamp>_<instruction_name>/
```

The timestamp is UTC with millisecond precision (e.g.
`run/20260702_143512_042_deploy/`), so directories sort chronologically —
see the [CLI reference](../index.md#output-directories) for the
layout every command uses.  Use the active context's `output_dir` to
write artifacts there:

```python
from otto import get_context

output_file = get_context().output_dir / "results.json"
```

## Dry run

Use `--dry-run` (or `-n`) to preview what would happen without running any
commands on hosts:

```bash
otto --lab my_lab --dry-run run deploy
```

Nothing is contacted: the lab loads and the run stops before the instruction
body. `--probe` opens a connection, never a command — but only `otto host`
lends it hosts to dial; an `otto run` dry run names none ({doc}`../dry-run`).

## Options

Run registered instructions.

```text
otto run <instruction> [OPTIONS]
otto run --list-instructions
```

| Option | Description |
| ------ | ----------- |
| `--list-instructions` | List the available instructions, otto's panel first and then one per project that takes part ({ref}`project-scope-active`), and exit |

Each instruction defines its own options via Typer annotations.  Use
`otto run <instruction> --help` to see them.

`otto run --help` and `otto run <TAB>` offer only the instructions the
projects taking part contribute. An instruction left out is refused when you
run it, unless you bring its project in with `-I`; its `--help` still prints
({ref}`project-scope-help`).

The seven first-party project instructions (`install`, `uninstall`, `cleanup`,
`get-logs`, `install-tools`, `uninstall-tools`, `status`) walk each project's
{ref}`fleet of interest <project-scope>` rather than the whole loaded lab.  A
project whose declaration admits no host in this run — no loaded lab applies to
it, or none of their hosts match its `host_patterns` — is skipped with a
`WARNING` and reported by `otto run status` as `not applicable` or
`no matching hosts`; if it is the project driving the run, the verb aborts
instead.  See {doc}`defaults`.

```{toctree}
:caption: Topics
:hidden:

defaults
taking-a-lab-down
```
