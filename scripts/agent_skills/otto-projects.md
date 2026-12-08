---
name: otto-projects
description: "Use for any change to a project's .otto/settings.toml (adding a library or tests directory, an init module, name, version, [project] lab_patterns and host_patterns), and when otto cannot find or load a project (OTTOPATH, `no otto project found`, `failed to load`), or for `otto init` and its doctor. Not for lab files or [[lab.sources]] contents (otto-labs), writing an instruction (otto-instructions), or writing tests (otto-tests)."
---

# Managing an otto project

<!-- skill:preamble -->

## The common path, step by step

The example project is `acme`, at `/home/me/acme`; its lab is `bench`. In the user's
project, read its own `.otto/settings.toml` first and keep what it already says.

### 1. A project root and `OTTOPATH`

A project root is the directory holding `.otto/settings.toml`. For a new one,
`mkdir -p /home/me/acme` (`--path` must exist), then
`otto init --all --path /home/me/acme --name acme` writes every area without
prompting: settings, schemas, an example lab, tests and an init module. Then
`export OTTOPATH=/home/me/acme` in the shell that runs otto.

<!-- skill:fact ottopath-rule -->
<!-- skill:fragment ottopath -->

<!-- skill:fact two-clones -->
<!-- skill:derived docs/overview.md#projects-project-roots-and-ottopath sha=33b2c01c25fe -->
**Mistake: two clones in `OTTOPATH`.** A project's identity is its `name`. When two
project roots in `OTTOPATH` have the same `name` (two clones of one project, say a
checkout and a copy), neither loads, and otto names both roots: keep one.
<!-- skill:end-derived -->

### 2. The settings file

`acme`'s `.otto/settings.toml`:

<!-- skill:file docs/examples/agent-skills/.otto/settings.toml -->

<!-- skill:fact name-version-required -->
<!-- skill:derived docs/configuration/settings.md#field-reference sha=622f3c8e02f6 -->
`name` and `version` are required (`version` a `MAJOR.MINOR.PATCH` string such as
`"0.1.0"`; `"1.0"` is refused); every other key is optional.
<!-- skill:end-derived -->

<!-- skill:fact libs-tests-init -->
<!-- skill:fact tests-cannot-register -->
<!-- skill:fragment settings-fields -->

<!-- skill:fact relative-paths -->
<!-- skill:derived docs/configuration/settings.md#path-resolution sha=6417fe08797f -->
Paths in the file expand `~`, and a relative path resolves against the project root
(the directory holding `.otto/`), never the current directory:
`libs = ["../shared/pylib"]` is `<project root>/../shared/pylib`.
<!-- skill:end-derived -->

**Mistake: a key the file does not know** (`lib =` for `libs =`). The project does
not load: commands that load the project warn, and `otto --list-labs` then finds no project:

<!-- skill:fact unknown-key -->
<!-- skill:capture skills-mistake-unknown-key lines=2-3 -->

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

<!-- skill:capture skills-mistake-outside-libs lines=2-3 -->

The doctor (step 5) names the module and the directories it searched. Move the file
under a `libs` directory, or add its directory to `libs`.

**Mistake: registering from a test file or `conftest.py`.** It never registers
(rule 3 above). Instructions and options classes go in `init` modules only.

<!-- skill:fact startup-order -->
<!-- skill:derived docs/configuration/settings.md#what-happens-at-startup sha=4d7ef78c87da -->
Every `otto` command starts the same way: it reads `OTTOPATH`, reads each project's
`.otto/settings.toml`, adds its `libs` to `sys.path` and imports its `init` modules
(in dependency order), then loads the lab named by `--lab` or `OTTO_LAB` from every
project's `[[lab.sources]]`. Test files are imported only by `otto test`. A project
that fails to load is a warning and is left out; the others keep working. An init
module cannot use a host at import time: do that inside an instruction.
<!-- skill:end-derived -->

### 4. Scope the project to its labs

<!-- skill:fact project-scope -->
<!-- skill:derived docs/configuration/settings.md#field-reference sha=622f3c8e02f6 -->
The optional `[project]` table says which labs and hosts this project targets:

```toml
[project]
lab_patterns = ["bench", "rig-.*"]   # labs it applies to
host_patterns = ["devbox", "gw-\\d+"] # hosts it targets in them (default [".*"])
```

Both are Python regexes matched against the whole name (`bench` does not match
`bench2`; write `bench.*`). `lab_patterns` has no default: a `[project]` table
without it applies to no lab at all. With no `[project]` table the project applies
to every lab. A project that declares `[[products]]` or `[[dev_tools]]`, or
registers a product or dev-tool provider, must have a `[project]` table.
<!-- skill:end-derived -->

**Mistake: the lab's name matches no `lab_patterns`.** The project sits that lab out:
`otto --list-labs` does not list it, and `otto --lab <lab> run <name>` says the
project is inactive for the loaded lab and offers `-l <a matching lab>` or
`-I <project>`. Fix the pattern or pick a matching lab.

<!-- skill:fact user-settings -->
<!-- skill:derived docs/configuration/settings.md#user-level-settings sha=04b6e3d851be -->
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
<!-- skill:end-derived -->

### 5. Check it

The doctor is plain `otto init`: it checks each area of the project at `--path`
(default: the current directory). It asks before scaffolding each missing area;
answer `n`, or run it as `yes n | otto init`, to only check. A clean project:

<!-- skill:capture skills-init-doctor lines=1-13 -->

`✗` in a row is a problem named in its detail column; the command then exits 1.
`not present` is only an area the project does not use.

## Done when

- [ ] `yes n | otto init --path <project root>` exits 0, with no `✗` row.
- [ ] `echo "$OTTOPATH"` lists the project root, and no clone of it.
- [ ] A new init module's command is listed by `otto run --help`, as acme's are:

<!-- skill:capture skills-run-help lines=29-30 -->

- [ ] No command prints `failed to load` for the project.

## Where to look in the source

Every field of `.otto/settings.toml`, with its type and default:
<!-- skill:pointer otto.models.settings:SettingsModel span=60 -->

or, after `otto init --schemas`, `.otto/schemas/settings.schema.json`.

Further reading: https://otto-sh.readthedocs.io/en/stable/configuration/settings.html
