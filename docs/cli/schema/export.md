# otto schema export

*Reference.*

Write otto's JSON Schema for `lab.json`, a project's `settings.toml`, the user
settings file, the reservations file and a `json` inventory file into a
directory. To point your editor at them,
see {doc}`editors`.

## Synopsis

```text
Usage: otto schema export [OPTIONS]
```

`otto schema export` needs no `--lab` and creates no run directory.

:::{admonition} Full `otto schema export --help` output
:collapsible:
```text
 Usage: otto schema export [OPTIONS]

 Write the JSON Schema files into the `--out` directory.

 Custom host classes registered via `.otto/settings.toml` init modules are
 included automatically; pass `--builtins-only` to emit just the built-in
 host types. Orphaned schemas are pruned: in `.otto/schemas` every
 `*.schema.json` this otto no longer emits, elsewhere only otto-stamped
 ones. `--builtins-only` writes fewer files, so in `.otto/schemas` it
 prunes the custom types' schemas too.

╭─ Options ────────────────────────────────────────────────────────────────────────────────────────╮
│ --out            -o      <path>  Directory to write *.schema.json into. [default: .otto/schemas] │
│ --builtins-only          <bool>  Emit only the built-in host types (unix / embedded / zephyr),   │
│                                  excluding any custom types registered via init modules (in      │
│                                  .otto/schemas, their schemas are pruned).                       │
│ --help           -h      <bool>  Show this message and exit.                                     │
╰──────────────────────────────────────────────────────────────────────────────────────────────────╯
```
:::

## Options

| Option | Value | Default | What it does |
| ------ | ----- | ------- | ------------ |
| `--out`, `-o` | directory | `.otto/schemas` | The directory to write `*.schema.json` into, created if missing. A relative path is taken from the current directory |
| `--builtins-only` | flag | off | Write only the built-in host types (`unix`, `embedded`, `zephyr`), leaving out custom types your init modules register |
| `--help`, `-h` | flag | | Print help and exit |

## Examples

Write the schemas into the project you are standing in. The default
`--out` is relative to the current directory, so run it from the project
root:

```console
$ cd /work/acme
$ otto schema export
```

Write them somewhere else, and see each file as it is written:

```console
$ otto schema export --out /tmp/schemas
  wrote unix-host.schema.json
  wrote embedded-host.schema.json
  wrote lab.schema.json
  wrote link.schema.json
  wrote settings.schema.json
  wrote user-settings.schema.json
  wrote reservations.schema.json
  wrote inventory.schema.json
  wrote creds.schema.json
  wrote monitor-meta.schema.json
  wrote monitor-export.schema.json
Wrote schemas to /tmp/schemas
```

Write the schema for your user settings file beside it
({ref}`editor-user-settings`):

```console
$ otto schema export --out ~/.otto/schemas
```

Leave out the host types your projects register:

```console
$ otto schema export --builtins-only
```

A file removed from what otto writes is listed as `pruned` (see
[Refreshing a directory](#refreshing-a-directory)).

## What it writes

| File | Describes |
| --- | --- |
| `lab.schema.json` | The whole `lab.json` object: its `labs` table, its `elements` array (each element's `hosts` accepting any registered `os_type`) and its `links` array |
| `link.schema.json` | One entry in the `links` array |
| `unix-host.schema.json`, `embedded-host.schema.json` | One host of that type. Each custom host type gets its own `<type>-host.schema.json` |
| `settings.schema.json` | A project's `.otto/settings.toml` |
| `user-settings.schema.json` | The user settings file, `~/.otto/settings.toml`, including its `[[lab.sources]]` entries (see {ref}`editor-user-settings`) |
| `reservations.schema.json` | The reservations JSON file |
| `inventory.schema.json` | A `json` inventory file: one record per inventory key (see {doc}`../../configuration/inventory`) |
| `creds.schema.json` | A `json` creds store's file: a list of `CredSpec` entries per inventory key |
| `monitor-meta.schema.json` | The monitor dashboard's internal chart and tab layout. Not a file you edit, and not served at any endpoint |
| `monitor-export.schema.json` | The monitor's historical export document. Not a file you edit |

Every document carries an `x-otto-version` stamp naming the otto that wrote it
([Upgrades and drift](#upgrades-and-drift)).

Custom host classes your init modules register in `.otto/settings.toml` are
included automatically: each gets its own `<type>-host.schema.json` and an
entry in `lab.schema.json`. Run the export again after upgrading otto to pick
up new fields.

## Refreshing a directory

Writing a directory is a refresh. In `.otto/schemas`, every `*.schema.json`
the installed otto no longer writes is deleted (a renamed or removed host
type, for instance), and because `--builtins-only` writes fewer files, there it
also deletes the custom host types' schemas. Anywhere else, only files carrying
otto's `x-otto-version` stamp are deleted, so a schema file of your own outside
`.otto/schemas` is never touched. Each deleted file is listed as `pruned`.
`otto init --schemas` uses the same writer.

Point your editor at what this writes — see {doc}`editors`.

## Upgrades and drift

The schemas reflect the otto version that generated them. Every generated
document carries an `x-otto-version` stamp naming that otto, and the `otto
init` doctor compares each file on disk against what your installed otto emits
now. When the stamps disagree it says so:

```text
.otto/schemas/lab.schema.json: generated by otto 0.8.3, installed otto is
0.9.0 — re-run `otto init --schemas` or `otto schema export`
```

**Upgrading otto flags every scaffolded schema** until you re-export. A file
that differs while carrying the *same* stamp reads as `stale (differs from
installed otto's models)` instead — that is a local edit, not an upgrade. A
`*.schema.json` your otto emits none of is reported as `orphaned`.

These are *problems*, not warnings: `otto init` exits 1 on any of them. Refresh
with `otto init --schemas` (which rewrites the editor snippets alongside,
{doc}`editors`) or `otto schema export`.

## See also

- {doc}`editors`: wiring the schemas into VS Code, Neovim or another editor.
- {doc}`../init`: `otto init --schemas` and the stale-schema check.
- {doc}`../../configuration/index`: what the fields in those files mean.
