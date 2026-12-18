---
name: otto-projects
description: "Use for any change to a project's .otto/settings.toml (adding a library or tests directory, an init module, name, version, [project] lab_patterns and host_patterns), and when otto cannot find or load a project (OTTOPATH, `no otto project found`, `failed to load`), or for `otto init` and its doctor. Not for lab files or [[lab.sources]] contents (otto-labs), writing an instruction (otto-instructions), or writing tests (otto-tests)."
metadata:
  generator: otto
  otto_version: "0.23.0"
---

# Managing an otto project

otto drives a lab of hosts (Linux machines, embedded boards, containers, and the
built-in `local` host, the machine otto runs on) from async Python. A project adds
its own `otto run` instructions, `otto test` suites and lab files, declared in its
`.otto/settings.toml`.

## Before anything works

These four rules break every job first. Check them before anything else.

1. **otto finds a project only through `OTTOPATH`**, never the current directory.
   Without it every command that needs the project stops:

```text
$ env -u OTTOPATH otto lab list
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

The example project is `acme`, at `/home/me/acme`; its lab is `bench`. In the user's
project, read its own `.otto/settings.toml` first and keep what it already says.

### 1. A project root and `OTTOPATH`

A project root is the directory holding `.otto/settings.toml`. For a new one,
`mkdir -p /home/me/acme` (`--path` must exist), then
`otto init --all --path /home/me/acme --name acme` writes every area without
prompting: settings, schemas, an example lab, tests and an init module. Then
`export OTTOPATH=/home/me/acme` in the shell that runs otto.

**`OTTOPATH`** lists the project roots otto loads, separated by the OS path
separator (`:` on Linux and macOS, `;` on Windows), like `PATH`. To work on a
project, add its project root to `OTTOPATH`. A root listed twice, under any
spelling, is loaded once. `OTTOPATH` is the only place otto looks: the current
directory is never searched, even when it is a project root. A command that
needs a project when none was found — `otto lab list`, `--list-products`,
`--list-tools`, or anything given `--lab` — stops with exit 1 and one line
saying so, naming `OTTOPATH` as it stands:

```text
error: no otto project found: OTTOPATH is unset, and otto finds projects only through OTTOPATH, never the current directory; /home/me/widget is a project root: export OTTOPATH=/home/me/widget
```

**Mistake: two clones in `OTTOPATH`.** A project's identity is its `name`. When two
project roots in `OTTOPATH` have the same `name` (two clones of one project, say a
checkout and a copy), neither loads, and otto names both roots: keep one.

### 2. The settings file

`acme`'s `.otto/settings.toml`:

```toml
name = "acme"
version = "0.1.0"

tests = ["tests"]             # where test discovery happens
libs = ["pylib"]              # added to sys.path at startup
init = ["acme_instructions"]  # imported at startup: registers instructions and options

[[lab.sources]]
backend = "json"
paths = ["lab_data"]

[project]
lab_patterns = ["bench"]      # labs this project applies to
```

`name` and `version` are required (`version` a string such as `"0.1.0"`); every
other key is optional.

libs
: List of Python package directories to add to `sys.path` at startup.
  This is where you put your instruction modules, shared options, and helper
  libraries.  Defaults to `[]`.

tests
: The project's test directories.  `otto test` hands them to pytest, one session
  per project, and pytest collects them the way it always does: `test_*.py` files
  at any depth, each directory's `conftest.py`, `norecursedirs` honored.  otto
  imports test files only inside a pytest session: `otto test`'s own, and the
  background collection that fills test-name completion.  No other command
  imports them, so a test file or conftest may not register anything;
  registrations belong in `init`.  Defaults to `[]`.

pytest_plugins
: The installed pytest plugins the project's tests use, each written as
  pytest's `-p` takes it: the plugin's entry-point name or its module
  (`["pytest_mock"]`).  `otto test` loads these and the plugins otto runs
  with, and no other installed plugin.  Defaults to `[]`.

init
: List of Python module names (dot-separated) to import at startup.  Use
  this to register instructions (`@instruction()`) and shared option classes.
  These modules must be importable from a `libs` directory or `sys.path`.
  Defaults to `[]`; omitted or `[]` means the project has no init modules, which
  is legitimate (`otto init` reports the instructions area as not present).

Paths in the file expand `~`, and a relative path resolves against the project root
(the directory holding `.otto/`), never the current directory:
`libs = ["../shared/pylib"]` is `<project root>/../shared/pylib`.

**Mistake: a key the file does not know** (`lib =` for `libs =`). The project does
not load: commands that load the project warn, and then refuse to run:

```text
warning: project root /tmp/otto-gs/skills-unknown-key: failed to load .otto/settings.toml: lib: Extra inputs are not permitted [type=extra_forbidden]
Cannot run commands while a project fails to load (see warnings above).
```

Take key names and types from the schema, not from guessing: `otto init --schemas`,
then read `.otto/schemas/settings.schema.json`.

### 3. Add an init module

To add `acme_more` beside `acme_instructions`, write `pylib/acme_more.py` (in a `libs`
directory, so it is importable), for example:

```python
import logging

from otto.instructions import instruction

logger = logging.getLogger(__name__)


@instruction()
async def acme_report() -> None:
    """Log a report."""
    logger.info("report")
```

and name it in `init`:

```toml
init = ["acme_instructions", "acme_more"]
```

**Mistake: the module is not under a `libs` directory.** The project then fails to
load: commands that load the project warn, and `otto run` runs nothing:

```text
warning: project root /tmp/otto-gs/skills-outside-libs: failed to load acme_more: ModuleNotFoundError("No module named 'acme_more'")
Cannot run commands while a project fails to load (see warnings above).
```

The doctor (step 5) names the module and the directories it searched. Move the file
under a `libs` directory, or add its directory to `libs`.

**Mistake: registering from a test file or `conftest.py`.** It never registers
(rule 3 above). Instructions and options classes go in `init` modules only.

Every `otto` command starts the same way: it reads `OTTOPATH`, reads each project's
`.otto/settings.toml`, adds its `libs` to `sys.path` and imports its `init` modules
(in `OTTOPATH` order), then loads the lab named by `--lab` or `OTTO_LAB` from every
project's `[[lab.sources]]`. Test files are imported only by `otto test`. So an init
module that fails to import breaks every command, and it cannot use a host at
import time: do that inside an instruction.

### 4. Scope the project to its labs

The optional `[project]` table says which labs and hosts this project targets:

```toml
[project]
lab_patterns = ["bench", "rig-.*"]   # labs it applies to
host_patterns = ["devbox", "gw-\\d+"] # hosts it targets in them (default [".*"])
```

Both are Python regexes matched against the whole name (`bench` does not match
`bench2`; write `bench.*`). `lab_patterns` has no default: a `[project]` table
without it applies to no lab at all. With no `[project]` table the project applies
to every lab. A project that declares a product or dev tool (in
`.otto/products.jsonnet` or `.otto/dev_tools.jsonnet`) must have a `[project]` table.

**Mistake: the lab's name matches no `lab_patterns`.** The project sits that lab out:
`otto lab list` does not list it, and `otto --lab <lab> run <name>` says the
project is inactive for the loaded lab and offers `-l <a matching lab>` or
`-I <project>`. Fix the pattern or pick a matching lab.

What belongs to the person or the machine, not the project, goes in the user-level
`~/.otto/settings.toml` (`[inventory]`, `[creds]`, `[cache]`, and `[[lab.sources]]`
entries, each with a unique `name`). A project uses such a lab source with an entry
holding only `key = "<name>"`:

```toml
[[lab.sources]]
key = "site-labs"
```

That file is not a second project settings file: a project-only table in it is an
error naming the key.

### 5. Check it

The doctor is plain `otto init`: it checks each area of the project at `--path`
(default: the current directory). It asks before scaffolding each missing area;
answer `n`, or run it as `yes n | otto init`, to only check. A clean project:

```text
$ otto init --path /tmp/otto-gs/skills-doctor
                            otto init — /tmp/otto-gs/skills-doctor
┃ area          ┃ status      ┃ detail                                                       ┃
│ settings      │ ✓           │                                                              │
│ schemas       │ ✓           │                                                              │
│ lab           │ ✓           │                                                              │
│ tests         │ ✓           │                                                              │
│ instructions  │ ✓           │                                                              │
│ kmodcov       │ not present │ no kmodcov dev tool declared and no vendored library         │
│ embedded-gcov │ not present │ no embedded-gcov patch under third_party/embedded-gcov-patch │
```

`✗` in a row is a problem named in its detail column; the command then exits 1.
`not present` is only an area the project does not use.

## Done when

- [ ] `yes n | otto init --path <project root>` exits 0, with no `✗` row.
- [ ] `echo "$OTTOPATH"` lists the project root, and no clone of it.
- [ ] A new init module's command is listed by `otto run --help`, as acme's are:

```text
│ acme-disk        Log the free space under --acme-mount on the machine otto runs on.              │
│ acme-hello       Log a greeting. The parameter `name` is the flag --name.                        │
```

- [ ] No command prints `failed to load` for the project.

## Where to look in the source

Every field of `.otto/settings.toml`, with its type and default:
`grep -n "^class SettingsModel(" <otto>/models/settings.py` then read about 60 lines

or, after `otto init --schemas`, `.otto/schemas/settings.schema.json`.

Further reading: https://otto-sh.readthedocs.io/en/stable/configuration/settings.html
