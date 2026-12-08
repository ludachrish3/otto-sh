# otto init

*Reference.*

Scaffold a new otto project, or validate and fill in an existing one. To set
up a first project step by step, see {doc}`../setup/shared-setup`.

`otto init` is the first command you run in a fresh checkout, and the one you run
again after upgrading otto to refresh the generated editor schemas.

```{raw} html
:file: ../_static/generated/termynal/help-init.html
```

## Synopsis

```text
Usage: otto init [OPTIONS]
```

`otto init` needs no `--lab` and no `OTTOPATH`, and it never creates a run
directory.

:::{admonition} Full `otto init --help` output
:collapsible:
```text
 Usage: otto init [OPTIONS]

 Scaffold a new otto project or validate an existing one.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --all                         <bool>     Scaffold every missing area without prompting.          │
│ --schemas                     <bool>     Scaffold (or refresh, if present) the schemas area:     │
│                                          .otto/schemas + editor wiring.                          │
│ --lab                         <bool>     Scaffold the lab area (lab_data/lab.json +              │
│                                          inventory.json + creds.json).                           │
│ --inline-hosts                <bool>     Scaffold the lab area as one lab_data/lab.json (mode    │
│                                          0600) whose hosts carry their own address and creds: no │
│                                          inventory.json or creds.json, and the settings'         │
│                                          [inventory] and [creds] tables commented out. Separate  │
│                                          files are the preferred layout.                         │
│ --lab-source                  NAME=PATH  Reference the user lab source NAME from                 │
│                                          ~/.otto/settings.toml instead of scaffolding example    │
│                                          lab files, declaring it there as a json source reading  │
│                                          PATH when the user file has no source NAME. A relative  │
│                                          PATH is taken from the current directory.               │
│ --tests                       <bool>     Scaffold the tests area (example tests + conftest),     │
│                                          plus the instructions area when missing: its init       │
│                                          module declares the options the tests read.             │
│ --instructions                <bool>     Scaffold the instructions area (the init module, under  │
│                                          the first libs dir).                                    │
│ --kmodcov                     <bool>     Scaffold (or refresh, if present) the kmodcov area:     │
│                                          vendor the otto_kmodcov library, a commented            │
│                                          [[dev_tools]] entry, and a consumer starter.            │
│ --kmodcov-dir                 <str>      Where --kmodcov vendors the library (relative to the    │
│                                          project root).                                          │
│                                          [default: third_party/otto_kmodcov]                     │
│ --embedded-gcov               <bool>     Scaffold (or refresh, if present) the embedded-gcov     │
│                                          area: write otto's embedded-gcov runtime patch, a       │
│                                          consumer starter, and a commented [coverage.embedded]   │
│                                          block.                                                  │
│ --embedded-gcov-dir           <str>      Where --embedded-gcov writes the patch (relative to the │
│                                          project root).                                          │
│                                          [default: third_party/embedded-gcov-patch]              │
│ --name                        <str>      Product name for settings.toml (default: directory      │
│                                          name).                                                  │
│ --version                     <str>      Product version for settings.toml. [default: 0.1.0]     │
│ --path                        <dir>      Project root to operate on. [default: .]                │
│ --install-completion          <bool>     Install completion for the current shell.               │
│ --show-completion             <bool>     Show completion for the current shell, to copy it or    │
│                                          customize the installation.                             │
│ --help                -h      <bool>     Show this message and exit.                             │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```
:::

## Options

| Option | Value | Default | What it does |
| ------ | ----- | ------- | ------------ |
| `--all` | flag | off | Scaffold every missing area without prompting |
| `--schemas` | flag | off | Scaffold the schemas area, or refresh it when present: `.otto/schemas/`, the editor wiring and the generated snippets |
| `--lab` | flag | off | Scaffold the lab area: `lab_data/lab.json`, `inventory.json`, `creds.json` and a `README.md` |
| `--inline-hosts` | flag | off | Scaffold the lab area as one `lab_data/lab.json` whose hosts carry their own `ip` and `creds`, with no `inventory.json` or `creds.json` ([details below](#what-it-scaffolds-lab-files)) |
| `--lab-source` | `NAME=PATH` | none | Reference the user lab source `NAME` instead of scaffolding example lab files, declaring it in `~/.otto/settings.toml` when that file has no source `NAME`. See {ref}`init-lab-source` |
| `--tests` | flag | off | Scaffold the tests area (example tests and a conftest), plus the instructions area when it is missing. Never overwrites an existing file |
| `--instructions` | flag | off | Scaffold the instructions area: the init module, `pylib/<name>_instructions/` in a fresh project |
| `--kmodcov` | flag | off | Scaffold or refresh the kmodcov area ([below](#kmodcov)). Never part of `--all` or the prompts |
| `--kmodcov-dir` | directory | `third_party/otto_kmodcov` | Where `--kmodcov` vendors the library, relative to the project root |
| `--embedded-gcov` | flag | off | Scaffold or refresh the embedded-gcov area ([below](#embedded-gcov)). Never part of `--all` or the prompts |
| `--embedded-gcov-dir` | directory | `third_party/embedded-gcov-patch` | Where `--embedded-gcov` writes the patch, relative to the project root |
| `--name` | text | the directory's name | Product name for `settings.toml` |
| `--version` | `X.Y.Z` | `0.1.0` | Product version for `settings.toml` |
| `--path` | directory | `.` | The project root to work on. It must already exist |
| `--install-completion`, `--show-completion` | flag | | The same as the root options of that name ({doc}`shell-completion`) |
| `--help`, `-h` | flag | | Print help and exit |

### How the flags combine

- **No flags**: `otto init` runs interactively. It asks every question first
  (which missing areas to scaffold, and `--name` and `--version` only when
  `.otto/settings.toml` itself is missing) and writes nothing until the last
  answer is in.
- **`--all`**: scaffolds every missing area with no prompts.
- **`--lab`, `--tests`, `--instructions`**: scaffold those areas when missing,
  plus their prerequisites. `settings` is a prerequisite of every other area,
  so it is scaffolded whenever any other area is, and `otto init` says so.
- **`--kmodcov` and `--embedded-gcov`** are opt-in: neither is scaffolded by
  `--all` or offered by the prompts, only by its own flag. The two combine
  (`--kmodcov --embedded-gcov` writes both).

## Examples

Scaffold a complete new project in the current directory, without prompts:

```console
$ mkdir acme && cd acme
$ otto init --all --name acme
created .otto/settings.toml
created .otto/schemas/unix-host.schema.json
...
created lab_data/lab.json
created lab_data/inventory.json
created lab_data/creds.json
created lab_data/README.md
created tests/test_example.py
created tests/conftest.py
created pylib/acme_instructions/__init__.py
                                otto init — /work/acme
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ area          ┃ status      ┃ detail                                                       ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ settings      │ scaffolded  │                                                              │
│ schemas       │ scaffolded  │                                                              │
│ lab           │ scaffolded  │                                                              │
│ tests         │ scaffolded  │                                                              │
│ instructions  │ scaffolded  │                                                              │
│ kmodcov       │ not present │ no kmodcov dev tool declared and no vendored library         │
│ embedded-gcov │ not present │ no embedded-gcov patch under third_party/embedded-gcov-patch │
└───────────────┴─────────────┴──────────────────────────────────────────────────────────────┘
```

The run ends with a "Next steps" panel ([below](#next-steps)).

Refresh the editor schemas after upgrading otto:

```console
$ otto init --schemas
refreshed .otto/schemas/unix-host.schema.json
...
kept .vscode/settings.json
kept .vscode/extensions.json
refreshed .vscode/otto.code-snippets
```

Validate an existing project. When no area is missing, `otto init` asks
nothing and changes nothing; it only reports:

```console
$ otto init --path /work/acme
                         otto init — /work/acme
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ area          ┃ status      ┃ detail                                         ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ settings      │ ✓           │                                                │
│ schemas       │ ✓           │                                                │
│ lab           │ ✓           │                                                │
│ tests         │ ✓           │                                                │
│ instructions  │ ✓           │                                                │
│ kmodcov       │ not present │ no kmodcov dev tool declared and no vendored   │
│               │             │ library                                        │
│ embedded-gcov │ not present │ no embedded-gcov patch under                   │
│               │             │ third_party/embedded-gcov-patch                │
└───────────────┴─────────────┴────────────────────────────────────────────────┘
inventory: json:/work/acme/lab_data/inventory.json
creds:     json:/work/acme/lab_data/creds.json
```

Scaffold a project whose lab data lives in a shared lab repository:

```console
$ otto init --all --lab-source site-labs=~/src/acme-labs/labs
```

Add kernel-module coverage support to an existing project:

```console
$ otto init --kmodcov
```

A bad flag value stops before anything is written, with exit code 2:

```console
$ otto init --kmodcov --kmodcov-dir ../x
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for --kmodcov-dir: '../x' must be a relative path strictly     │
│ inside the project root (/work/acme); it resolves to /work/x                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

## What gets written, and what is never touched

Every file goes through one write policy. Otto-owned files are regenerated
from the installed otto, so they are refreshed; user-owned files are created
once and never edited again — apart from the commented block `--kmodcov` or `--embedded-gcov`
appends to an existing `settings.toml` (see the kmodcov and embedded-gcov
sections below).

`otto init` writes no `.gitignore` or `.dockerignore`: a run's output goes to
`$OTTO_HOME/otto-xdir` by default, outside the project. If you keep it in the
project with `--xdir .`, {ref}`invocation-output-directory` says what to ignore.
Ignoring build outputs is the project's job too: otto never writes `*.o`, `*.ko`,
`*.gcno` or `build/` lines. The quickstart examples each carry their own
`.gitignore`; the {doc}`../setup/tracks/kmod` and {doc}`../setup/tracks/embedded`
tracks show theirs.

| Owner | Files | When the file exists |
| ----- | ----- | -------------------- |
| otto | `.otto/schemas/*.schema.json`, `.vscode/otto.code-snippets`, the vendored `otto_kmodcov` library, the embedded-gcov patch | refreshed |
| you | `.otto/settings.toml`; `lab_data/{lab,inventory,creds}.json` (`lab.json` alone with `--inline-hosts`) and `lab_data/README.md`; `tests/test_example.py` and `tests/conftest.py`; the init module; `.vscode/settings.json` and `.vscode/extensions.json`; the kmodcov and embedded-gcov consumer starters | kept, byte for byte |

Each file in the run is listed as `created`, `refreshed`, `kept` or (for the
kmodcov entry or embedded-gcov block added to an existing `settings.toml` — the
only edits `otto init` makes to a file of yours) `appended`; refreshing
`.otto/schemas` also lists each orphaned `*.schema.json` it deleted as
`pruned` — see {doc}`schema/export` for exactly what is pruned. So `--tests`
never overwrites an example test you edited, and apart from those appended
lines, nothing `otto init` does ever edits a file you own.

## Verdicts and exit codes

An area that already exists is validated with the same ingestion code otto
uses elsewhere, and does not modify it, except that an explicit
`--schemas`, `--kmodcov` or `--embedded-gcov` refreshes (and, for schemas, prunes) the otto-owned
files. The summary table gives each area one status:

| Status | Meaning |
| ------ | ------- |
| `✓` | present and loadable |
| `✗` | present, and something the loader would refuse (the detail says what) |
| `scaffolded` | written in this run, or refreshed by an explicit flag such as `--schemas`, and the result validates |
| `not present` | nothing there; the detail says what is missing |
| `blocked` | cannot be judged yet: `lab` when the settings do not compile, `instructions` when the settings are not valid TOML or `init` is not a list of strings — the settings row already shows that error once |

| Exit code | Meaning |
| --------- | ------- |
| `0` | no area failed |
| `1` | at least one area is `✗` |
| `2` | a bad flag value: `--path` is not a directory; `--kmodcov-dir` or `--embedded-gcov-dir` is not strictly inside the project root (`.` and an empty value are refused too); or a `--lab-source` value is refused ([below](#referencing-a-user-lab-source)) |

The name used for areas scaffolded on a later run is read from the existing
`settings.toml`'s `name` field, falling back to the directory name.

## What it scaffolds: tests and instructions

The init module is the Python module `settings.toml`'s `init` key names (see
{doc}`../configuration/settings`). How `otto init` treats it:

- **`init` omitted or `[]` means the project has no init modules.** That is
  legitimate: the instructions area reads `not present`, and `--all` does not
  offer it. Asking for it explicitly (`--instructions`, or `--tests`, whose
  example tests import their options classes from it) writes the module under the
  first `libs` directory (`pylib/` when `libs` is empty) and prints the
  `init = [...]` line to set in `settings.toml`, plus the `libs` line when
  `libs` is empty; `otto init` never edits the file for you.
- **Every declared `init` entry must resolve, and every `libs` directory must exist**, or the area is `✗` with one
  problem per unresolved module, because the loader would stop on the missing
  import. Scaffolding runs only when no entry resolves, and writes the first
  entry under the first `libs` directory (a dotted name as nested packages). A
  module that already resolves is never overwritten or shadowed; it is
  reported `kept`.
- **Resolution is importlib's.** A single-file module, a dotted name, a
  namespace package and a module reachable only through `sys.path` all count.
- **A settings file written from the template brings its init module.** The
  template declares `init = ["<name>_instructions"]`, so writing it also writes
  that module, and every project `otto init` creates loads — including
  `otto init --lab` on a fresh checkout, which writes
  `pylib/<name>_instructions/` too.

The files:

- **`pylib/<name>_instructions/__init__.py`** (in a fresh project) declares
  one options class of each kind ({doc}`../setup/options-classes`) and two
  instructions. Every flag and instruction name starts with the project's
  name, lowercased with each run of other characters turned into one `-`
  (`acme` gives `--acme-message` and `acme-smoke`, `My_Proj 2.0` gives
  `my-proj-2-0-smoke`), so two scaffolded projects on one `OTTOPATH` never
  offer the same one. For `acme`:
  - `ProjectOptions`, registered with `verbs=otto.EVERY_VERB`, puts `--acme-message` on every command.
  - `SuiteOptions`, registered with `verbs=["test"]`, puts `--acme-note` on `otto test` alone.
  - `RunOptions`, registered with `verbs=["run"]`, puts `--acme-loud` on every instruction.
  - `SmokeOptions`, registered with `verbs=["run acme-smoke"]`, puts `--acme-times` on that one instruction.
  - The instruction `acme-smoke` reads `ProjectOptions`, `RunOptions` and `SmokeOptions` with `ctx.options`.
  - The instruction `acme-wave` reads `ProjectOptions` and `RunOptions` with `ctx.options`, and refuses `--acme-times`, which `SmokeOptions` gives `acme-smoke` alone.
- **`tests/test_example.py`** holds the test class `TestExample` and the test
  function `test_example_function`. The tests import `ProjectOptions` and
  `SuiteOptions` from the init module and read them with `ctx.options(...)`.
  When the project already has an init module, they import from the first one
  `init` names, and `otto init` prints what that module must declare for them
  to run: `ProjectOptions` with an `acme_message` field and `SuiteOptions`
  with an `acme_note` field, both registered for `otto test`.
- **`tests/conftest.py`** holds a fixture every test under `tests/` can use.

{doc}`../setup/options-classes` covers options classes, and
{doc}`../setup/writing-tests` covers tests.

## What it scaffolds: lab files

Each directory a json source's `paths` names holds a `lab.json` file
describing the equipment at that location (a `paths` entry may also name a
`.json` file directly, or a glob).  The full schema — the `labs` table, the
element entry, every host field, the connection-option tables and the link
entry — lives in {doc}`../configuration/lab-config`.

The default three-file layout (`lab.json`, `inventory.json`, `creds.json`) is
the preferred practice: machine facts and secrets live in sources of their own,
joined to `lab.json` by an inventory key. `--inline-hosts` is the explicit
convenience for a small or throwaway lab: one `lab.json` whose hosts carry their
own address and creds. An inventory declared in `~/.otto/settings.toml` still
applies to such a project, and its records then show as unreferenced in the
doctor's warnings. {doc}`../configuration/inventory` covers both layouts and
moving a host between them.

(init-lab-source)=

### Referencing a user lab source

When the lab data lives outside the project (a lab repository several
projects share), reference it instead of scaffolding example lab files:

```console
$ otto init --all --lab-source site-labs=~/src/acme-labs/labs
wrote [[lab.sources]] name = "site-labs" to /home/you/.otto/settings.toml
```

The project's `.otto/settings.toml` gets the reference alone:

```toml
[[lab.sources]]
key = "site-labs"
```

No `lab_data` directory and no example lab files are written. The example
`lab_data` source follows the reference commented out, to add when the project
has lab data of its own, and the `[inventory]` and `[creds]` tables are
commented out as `--inline-hosts` leaves them. With no example lab, the "Try
it" and probe steps that name `example_lab` drop out of the Next steps.

In the user file, `otto init` adds a `json` entry named `NAME` reading
`PATH` when the file declares no source of that name, and says what it wrote.
An existing entry of that name is left alone, whatever it reads, and init
says so:

```text
/home/you/.otto/settings.toml already declares lab source "site-labs"; left alone
```

When that entry reads other paths than the `PATH` you gave, the same line
shows both and where to change it:

```text
/home/you/.otto/settings.toml already declares lab source "site-labs" reading ["/old/labs"], not ["/home/you/src/acme-labs/labs"]; left alone: edit /home/you/.otto/settings.toml to change it
```

The edit keeps the rest of the user file as written. A user file that does
not parse, or whose `[lab]` table is malformed, is refused before anything is
written, as an invalid value for `--lab-source`; so is a `NAME` that is not a
valid source name, a value with no `=`, or a `PATH` that does not exist. A
`[lab]` table whose `sources` is an inline array is refused too: convert it to
`[[lab.sources]]` tables first. If `PATH` exists but holds no lab file, the
entry is written and the doctor's lab row names the user file and the source.

`PATH` is read as a path you typed at the shell: a relative `PATH` is joined
to the directory you ran otto from before it is written (a relative path in
the user file would anchor to `~/.otto`); `~` and absolute values are written
as given. Whether your shell expands the `~` or not, the result is
the same: otto writes the value it receives and expands `~` itself when it
reads the source.

An existing `.otto/settings.toml` is never rewritten. Init prints the
reference for you to add:

```text
/path/to/project/.otto/settings.toml already exists; add this reference to it:
[[lab.sources]]
key = "site-labs"
```

`--lab-source` does not stop the prompts: the scripted form is
`otto init --all --lab-source NAME=PATH`. It cannot be combined with `--lab` or
`--inline-hosts`, which scaffold the example lab it replaces. Whether a source
belongs to the user or the project is covered in
{ref}`choosing-where-a-lab-source-lives`.

Everything `otto init` writes is read back by the same loader every other
command uses — see {doc}`../configuration/settings` for the settings schema and
what happens to it at startup, and {doc}`../configuration/lab-config` for the
`lab.json` schema.

(init-editor-snippets)=

## What it scaffolds: editor snippets

The schemas say what is *wrong* once you have typed it; the snippets say what
to type. `otto init --schemas` writes `.otto/schemas/` and, beside it,
`.vscode/otto.code-snippets`: generated `lab.json` skeletons built from the
same models. VS Code auto-loads any `.vscode/*.code-snippets` file, so there
is nothing to wire up. Using them in an editor is in {doc}`schema/editors`.

| Prefix | Inserts |
|--------|---------|
| `otto-lab` | A `labs` table entry: declared `resources` and `metadata` |
| `otto-element` | An `elements` entry: `name`, `labs` patterns, `metadata`, an empty `hosts` array with the cursor inside it |
| `otto-unix-host` | A Unix host entry with every required field, `os_type` and the `valid_*` menus pre-filled |
| `otto-embedded-host` | The same for an embedded host |
| `otto-cred` | One `creds` entry |

A project that registers its own host classes gets a snippet per registered type,
named the same way — the set follows the live registry, exactly as the schema
export does.

Hoisted keys never appear in a host-entry snippet: `element`, `element_id`,
`labs` belong to the element. So the three snippets nest the way the file
does — `otto-lab` in the `labs` table, `otto-element` in `elements`,
`otto-unix-host` at the cursor the element snippet leaves inside its `hosts`
array.

The snippets file is otto-owned and rewritten whenever the schemas area is —
by `otto init --schemas`. It is *not* checked by the stale-schema check
([Upgrades and drift](schema/export.md#upgrades-and-drift)).

(init-lab-doctor)=

## The lab doctor

Validating an existing lab area is more than checking that a `lab.json` is
there.  `otto init` runs every file the project's json sources name through the
loader's own parsers — the section shape, the `labs` table, the element
entries, each host entry against its host spec, and the links.  It applies
the in-source duplicate rules **per source** too, so a lab declared twice
within one source, or one element name repeated (compared by slug) across two
of that source's files, is reported here exactly as it would fail at load.
Anything it finds is a *problem*: it lands in the summary table and the run
exits 1. Settings that do not compile fail the settings row and leave the lab
area `blocked`.

Some findings are advisory instead, printed in a yellow `Warnings` block that
never changes the exit code. Two are about lab shape:

- A **dead membership pattern** — `element 'x' labs pattern 'p' matches no
  declared lab`.  A shared lab file may legitimately serve projects that
  declare different labs, so this is advice, not breakage.
- **Two labs that share an element but declare disjoint resources**, when both
  declare at least one *and* no element- or host-level resource protects the
  shared element.  Reserving either would not contend with the other; the
  warning names the labs, the unprotected elements, and three remedies —
  declare a shared lab identifier, give the element (or each of its hosts) a
  `resources` entry, or make one lab a sub-lab of the other.  (A lab that
  reserves nothing is never half of such a pair.)

In an active project (one `OTTOPATH` names), the doctor resolves the
`default` inventory as `otto` itself does across every active project, so its
exit code agrees with whether the lab loads there; see
{ref}`what the doctor checks <doctor-default-inventory>`.

When an inventory is configured, its own doctor findings join the same
`Warnings` block — see the
[Warnings](../configuration/inventory.md#warnings) section of the inventory
guide.

(doctor-templated-labs)=

### Templated labs

The doctor's own checks never render a template. For a `jsonnet` source
({doc}`../configuration/lab/templating-reference`), it asks the functions
`otto --list-labs` and `--lab` call instead, so it reports what those commands
would:

- **Inside an active project** (one `OTTOPATH` names), it lists the labs as
  `--list-labs` does, then loads each lab one of this project's `jsonnet`
  sources declares, as `--lab` would. Each finding is a *problem*, one of:
  - `host source unavailable: <reason>` when the listing itself fails, as
    `--list-labs` shows it ({ref}`listing-labs`);
  - `source <label> unavailable: <reason>` for one of this project's scoped
    sources that failed (once, however many of its labs that leaves
    unavailable);
  - `<lab> — unavailable: <reason>` for a lab that a failed scoped source
    holds when no row above reports that source, such as another project's
    source;
  - the load's own error for a lab that does not load.

  A lab the rendered document itself declares unavailable
  (`router-lab.west — unavailable: tgen: expected 1, found 0 (none)` in
  `--list-labs`) is not a problem, just as a hand-written `lab.json` lab
  declared unavailable is not one.
- **Otherwise**, nothing is rendered. Each entry file gets one *warning*,
  `<entry>: not rendered: <why>`, which says to run `otto init` from inside an
  active project or to see `otto --list-labs`. A warning never changes the exit
  code.

Two more findings are warnings, never problems:

- `source <label>: overrides entry '<name>' matches no element the source
  generates`: the entry no longer names an element of that source (compared by
  slug, as elements are), so it only keeps the permission to replace a
  different machine's element of that name
  ({ref}`Generated elements that replace others <lab-templating-overrides>`).
  Nothing is said when the doctor cannot tell: a source that is unavailable or
  has a problem in any entry, or a project it does not render.
- An inventory a source lists in `inventories` is never reported as holding
  unused records: the records a template reads are known only by rendering it
  ([Warnings](../configuration/inventory.md#warnings)).

A `.jsonnet` inventory file
([A Jsonnet inventory file](../configuration/inventory.md#a-jsonnet-inventory-file))
is not rendered either: the inventory checks leave it unchecked, with one
warning naming it, and leave the host entries that reference it unchecked too.

## kmodcov

This area is optional. A project needs it only when it measures a kernel
module with `coverage = "module"`, the method for a host whose kernel cannot provide a
gcov tree in debugfs (`/sys/kernel/debug/gcov`); a `kmod` product with no coverage, or with
`coverage = "kernel"`, needs none of it
([Choosing a method](cov/instrumenting/kernel-modules.md#choosing-a-method)).

`otto init --kmodcov` vendors the `otto_kmodcov` kernel-module coverage library
into the project (`--kmodcov-dir`, default `third_party/otto_kmodcov`) and writes
a consumer starter beside it — two sentinel translation units
(`kmodcov_begin.c`, `kmodcov_end.c`), a `Kbuild.example` fragment, and a
`README.md`. Re-running `--kmodcov` refreshes the vendored library itself
(otto-owned) and keeps every starter file you already have.

When the settings declare no `kmodcov` dev tool (commented or not), it appends
a commented `[[dev_tools]]` entry (kind `kmodcov`, `source` naming that
directory) to the end of `.otto/settings.toml` for you to uncomment and fill
in, and lists the file as `appended`. Nothing already in the file changes, and
the block is comments only, so the settings mean what they meant before. A
second run finds the block and appends nothing; a `settings.toml` created in
the same run already includes it.

Validating an existing kmodcov area checks every declared `[[dev_tools]]` entry
of kind `kmodcov`: a `source` naming a directory with no library there at all
is a *problem* (the run exits 1), while a vendored copy that differs from the
installed otto's library is only a *warning* — advisory, like the lab
findings above, and naming the differing files and the `otto cov kmodcov
export` remedy.

See {doc}`cov/instrumenting/kernel-modules` for how the library attaches to a
module and how otto loads/removes it around a run.

## embedded-gcov

`otto init --embedded-gcov` writes otto's patch to NASA's embedded-gcov runtime
into the project (`--embedded-gcov-dir`, default
`third_party/embedded-gcov-patch`) and a consumer starter beside it,
`<dir>-consumer/`: `cov_entry.c`, a copy of the starter otto ships, and a
`README.md`. The runtime itself is not shipped; the patch is applied to your
own embedded-gcov checkout. The area needs a GNU compiler and the gcov format.
Re-running `--embedded-gcov` refreshes the patch (otto-owned) and keeps every
starter file you already have.

When the settings declare no `[coverage.embedded]` table (commented or not),
it appends a commented one to the end of `.otto/settings.toml`, lists the file
as `appended`, and appends nothing on a second run; a `settings.toml` created
in the same run already includes it. A symlinked `settings.toml` is never
written through: the run prints the block to paste instead.

The area is present when the patch is under the default directory. Unlike
kmodcov, no settings key names the patch directory, so a copy under a custom
`--embedded-gcov-dir` is neither detected nor checked for drift. A present
patch that differs from the installed otto's is a *warning*, never a failure,
naming the differing files and the `otto cov embedded-gcov export` remedy.

See {doc}`cov/instrumenting/embedded` for applying the patch and building the
extension.

For a full first-project walkthrough, see {doc}`../setup/index`, then
{doc}`../setup/running-instructions` and
{doc}`../setup/running-tests`; for the
one-time team decisions around it,
{ref}`team-setup-checklist`.

## Next steps

The last thing `otto init` prints is a "Next steps" panel: the
`export OTTOPATH=...` line (omitted when the project is already listed
there), the tab-completion commands, and the commands to try first. Only
commands the project can run are listed: `otto --lab example_lab --list-hosts`
when the lab files declare `example_lab`, `otto test --list-tests` when there
are tests, the example test and instruction runs when both the lab and those
exist, `otto cov kmodcov check <dir>` when the kmodcov library is vendored, and
`otto cov embedded-gcov check <dir>` when the embedded-gcov patch is there
— so `otto init --kmodcov` in an empty directory, which writes no lab, never
points you at one. When the lab files declare `example_lab`, a last step
follows: once `lab_data/lab.json` names your real hosts, run
`otto --lab example_lab host <id> probe` for each Unix host, BusyBox
included, and paste the pin it prints into its entry;
{doc}`../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes. It is not a "Try it" command because the scaffold's example
host is a placeholder address until you edit it. When a command would not fit inside the
box at your terminal's width (a long project-root path), the same steps print
unboxed under a "Next steps" rule, so every command stays on one line you
can copy. The panel repeats the completion
commands; what they do and where to put them lives in
{ref}`enabling-tab-completion`. A project that references no user lab source
gets one line before the "Try it" step, `Shared lab data? otto init --lab-source
NAME=PATH`: lab data several projects share belongs in a user lab source
({ref}`init-lab-source`; the rule is {ref}`choosing-where-a-lab-source-lives`).

## As a library

The doctor and the scaffolder are the importable package `otto.init`
({func}`otto.init.doctor.check_project`, {func}`otto.init.scaffolder.scaffold`): they return
reports and never print, so `otto init` is a thin renderer over them — see
{doc}`../api/init/index`.

```python
from pathlib import Path
from otto.init import InitConfig, check_project, scaffold, scaffold_candidates

config = InitConfig.for_project(Path("."), name="acme")
report = scaffold(config, areas=scaffold_candidates(config.root, all_areas=True))
assert check_project(config.root).ok
```

## See also

- {doc}`../setup/shared-setup`: setting up a first project step by step.
- {doc}`schema/export` and {doc}`schema/editors`: the schemas `otto init`
  writes, and wiring them into an editor.
- {doc}`../configuration/settings`: every key in `settings.toml`.
