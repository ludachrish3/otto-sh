# otto run

*Reference.*

Run **instructions**, the async functions that act on a lab's hosts. Each
instruction is its own subcommand with typed options; to write one, see
{doc}`../../setup/writing-instructions`.

## Synopsis

```text
otto run [OPTIONS] COMMAND [ARGS]...
```

In practice you use one of two forms:

```text
otto --lab LAB run INSTRUCTION [INSTRUCTION OPTIONS]
otto run --list-instructions
```

`--lab` and the other global options go before `run`
({doc}`../global-options`). An instruction's own options go after its name.

```{raw} html
:file: ../../_static/generated/termynal/help-run.html
```

## Options

| Option | Description |
| ------ | ----------- |
| `--list-instructions` | List the available instructions and exit: otto's panel first, then one panel per project that takes part ({ref}`project-scope-active`). |
| `-h`, `--help` | Show the help and exit. |

Each instruction defines its own options. To see them, run
`otto run <instruction> --help`. An instruction's help also shows the flags
every project adds to every command and to every instruction
({doc}`../../setup/options-classes`).

## Instructions you already have

Seven instructions ship with otto: `install`, `uninstall`, `cleanup`,
`get-logs`, `install-tools`, `uninstall-tools` and `status`. They work in any
lab whose projects have declared products, with no code of your own.

They are **project instructions**: one name, one walk across the lab's
projects and one body per project, declared on `otto.project`'s
`ProjectActions`. They walk each project's
{ref}`fleet of interest <fleet-of-interest>` rather than the whole loaded
lab. A project changes what they do, and adds flags of its own, by declaring
the method on a registered `ProjectActions` subclass. A standalone
instruction with the same name is refused at startup. {doc}`defaults`
documents all seven, and {doc}`taking-a-lab-down` gives the order to take a
lab down in.

## Examples

List what you can run. With no lab selected, every project's instructions
are listed:

```console
$ otto run --list-instructions
 ╭──────────── otto defaults ─────────────╮  ╭────────────── demo 0.1.0 ──────────────╮
 │                                        │  │                                        │
 │ • install                              │  │ • demo-smoke                           │
 │ • uninstall                            │  │ • demo-wave                            │
 │ • cleanup                              │  │                                        │
 │ • get-logs                             │  ╰────────────────────────────────────────╯
 │ • install-tools                        │
 │ • uninstall-tools                      │
 │ • status                               │
 │                                        │
 ╰────────────────────────────────────────╯

no lab selected, showing every project; -l <lab> narrows
```

Add `--lab` to list only the instructions of the projects that take part in
that lab:

```bash
otto --lab my_lab run --list-instructions
```

Run an instruction and pass it a flag. This one comes from a project made
with `otto init`:

```console
$ otto --lab example_lab run demo-smoke --demo-message "hi there"
INFO     hi there

Output directory: <xdir>/run/20261207_044352_331_demo_smoke
```

`<xdir>` stands for your xdir's path ([Output
directories](../output-directories.md)).

Preview a run without contacting any host:

```console
$ otto --lab example_lab --dry-run run demo-smoke
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be
         contacted.
dry run: no command body was run and no device was contacted
  would run: otto run demo-smoke
  options:
    ProjectOptions: demo_message='hello from demo'
    RunOptions: demo_loud=False
    SmokeOptions: demo_times=1
  lab: example_lab (2 hosts)
```

The lab loads, and the run stops before the instruction body. The `options:`
lines show the value each options class would get. `--probe` opens a
connection without running a command, but only `otto host` gives it hosts to
dial; an `otto run` dry run names none ({doc}`../dry-run`).

Instruction names tab-complete from the registry:

```{raw} html
:file: ../../_static/generated/termynal/complete-instructions.html
```

## Which instructions you can run

An instruction belongs to the project that registered it. Otto refuses to run
one whose project does not take part in this invocation. By default the
loaded labs decide that; `-I` brings a project in and `-E` switches one off
({doc}`../projects`).

`otto run --help` and `otto run <TAB>` offer only the instructions that the
projects taking part contribute. An instruction left out is refused when you
run it, unless you bring its project in with `-I`. Its `--help` still prints
({ref}`project-scope-help`).

```console
$ otto --lab example_lab -E demo run demo-smoke
'demo-smoke' belongs to project 'demo', which was switched off for this run (--exclude-projects demo)
  activate it: remove --exclude-projects demo    or: -I demo
```

## Logging and artifacts

Every `otto run` invocation creates an output directory in the xdir, and
prints its path last:

```text
<xdir>/run/<timestamp>_<instruction_name>/
```

The timestamp is UTC with millisecond precision, such as
`run/20260702_143512_042_deploy/`, so the directories sort in time order. A
dash in the instruction name becomes an underscore. [Output
directories](../output-directories.md) describes the layout every command
uses.

To write an artifact there from an instruction, use the active context's
`output_dir`:

```python
from otto import get_context

output_file = get_context().output_dir / "results.json"
```

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | The instruction succeeded. |
| `1` | The instruction failed, or otto refused to run it (its project does not take part). |
| `2` | A usage error: an unknown instruction or option, or no `--lab`. `otto run status` also uses `2` for a partially installed lab ({ref}`run-status`). |
| `130`, `143` | Stopped by `Ctrl+C` (SIGINT) or SIGTERM. |

{doc}`../exit-codes` lists the codes every command shares.

## Common errors

An instruction needs a lab:

```console
$ otto run demo-smoke
Error: Missing option '--lab' / '-l' (env var: 'OTTO_LAB'). See otto --list-labs.
```

An unknown instruction or option is a usage error:

```console
$ otto run nope
Usage: otto run [OPTIONS] COMMAND [ARGS]...
Try 'otto run -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ No such command 'nope'.                                                              │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

If the instruction exists but is not listed, its project does not take part
in this run; see [Which instructions you can
run](#which-instructions-you-can-run).

## See also

- {doc}`defaults`: the seven instructions that ship with otto.
- {doc}`taking-a-lab-down`: the order to take a lab down in.
- {doc}`../../setup/writing-instructions`: write your own instruction.
- {doc}`../dry-run`: what `--dry-run` shows.
- {doc}`../projects`: which projects take part in a run.
