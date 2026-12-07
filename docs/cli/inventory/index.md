# otto inventory

*Reference.*

Look up, list, export, compare and refresh the configured host inventory,
without editing a lab file or touching a host. For the inventory's settings
and how its records map to hosts, see {doc}`../../configuration/inventory`.

The **inventory** is the layer beneath the lab file that holds each machine's
own facts, such as its address, under a key (usually its DNS name). A lab
file host that says `"inventory": "<key>"` takes those facts from the record
under that key. `otto inventory` lets you see what the inventory holds:

- `lookup` and `list` help you debug that join without editing a lab file.
- `export` and `diff` move an inventory between a JSON file and NetBox, and
  check that two copies agree.
- `refresh` fetches a cached remote inventory again.

```{raw} html
:file: ../../_static/generated/termynal/help-inventory.html
```

## Synopsis

```text
otto inventory [OPTIONS] COMMAND [ARGS]...
otto inventory lookup [OPTIONS] {key}
otto inventory list [OPTIONS]
otto inventory export [OPTIONS] {path}
otto inventory diff [OPTIONS] {path} [other]
otto inventory refresh [OPTIONS]
```

`otto inventory` with no subcommand prints its help.

| Subcommand | What it does |
| --- | --- |
| [`lookup KEY`](#lookup) | Show the resolved record for `KEY` as a table (credentials as login names only), with the key, the backend's label and what the inventory `supplies` |
| [`list`](#list) | List every key with its address, the record count and the backend's label, then anything the backend skipped |
| [`export PATH`](#export) | Write the inventory as a stage-1 JSON file (with its instances, when it declares any): sorted keys, no `creds`. Refuses to overwrite a file without `--force` |
| [`diff PATH [OTHER]`](#diff) | Compare the inventory with a stage-1 file, or two files with each other, record by record and instance by instance; exit 1 when anything differs |
| [`refresh`](#refresh) | Fetch a cached remote inventory now and rewrite its snapshot |

### Arguments and options

| Subcommand | Argument or option | Value | Default | Description |
| --- | --- | --- | --- | --- |
| `lookup` | `KEY` (required) | text | none | The inventory key to resolve. |
| `export` | `PATH` (required) | path | none | The stage-1 JSON file to write. |
| `export` | `--force` | flag | off | Overwrite an existing file. |
| `diff` | `PATH` (required) | path | none | The stage-1 JSON file to compare against. |
| `diff` | `OTHER` | path | none | A second stage-1 file. With it, both sides are files and the configured inventory is never read. |
| all five | `--inventory NAME` | inventory name | `default` | The inventory to read: `default`, or the name of an `[[inventories]]` entry ([named inventories](../../configuration/inventory.md#named-inventories)). Ignored by `diff` when `OTHER` is given. |
| all five | `--help`, `-h` | flag | off | Show the subcommand's help and exit. |

## What every subcommand has in common

**Read-only.** No subcommand needs a lab, contacts a host, writes to the
inventory or creates an output directory. None of them ever prints a password,
whether the credentials came from a record or from the `[creds]` store. When a
credentials store is configured, `lookup` and `list` print a `creds:` line
naming it.

**Where the inventory is declared.** Every subcommand reads the `[inventory]`
table from your user settings file (`~/.otto/settings.toml`, or wherever
`OTTO_HOME` puts it) or from a participating project's `.otto/settings.toml`.
A **participating project** is one that takes part in the run
({ref}`project-scope-active`):

- A project switched off with `-E`, or whose `lab_patterns` miss the `-l`
  (or `OTTO_LAB`) labs, contributes no table. `-I <project>` brings it back.
- With no lab selected, every project that `-E` has not switched off
  contributes its table.
- A project that an active project requires is no exception: its root
  commands still run ({doc}`../projects`), but its `[inventory]` table is read
  only when it takes part itself.

**One inventory at a time.** Every subcommand reads one inventory: `default`,
the one a bare `"inventory": "<key>"` reference resolves through, unless
`--inventory NAME` names another. With `--inventory`, only that inventory is
built, so a broken `default` does not stop
`otto inventory list --inventory physical`. A name no settings file declares
fails, listing the names that are declared:

```console
$ otto inventory list --inventory physical
Inventory unavailable: no inventory named 'physical' is configured; declared inventories: 'default'
```

`--inventory` tab-completes the declared names from the settings files alone,
without building any backend.

```{important}
**A stale answer always says so.** When a cached remote inventory cannot be
reached, otto serves its snapshot rather than failing. `lookup`, `list`,
`export` and `diff` then print the snapshot's age and a pointer to
`otto inventory refresh` before their own output. An `export` taken during an
outage is a copy of an old snapshot, and a `diff` run during one compares
against an old left side. Both still answer, and both tell you so.
```

## lookup

```text
otto inventory lookup KEY [--inventory NAME]
```

`lookup` prints the provenance a referencing host carries as
`host.inventory_ref` (the key and the backend's label), then the record
itself, then the inventory's `supplies` declaration:

```console
$ otto inventory lookup device-01.lab.example
key:      device-01.lab.example
backend:  json:/opt/demo/lab_data/inventory.json
creds:    json:/opt/demo/lab_data/creds.json
╭───────┬───────────╮
│ field │ value     │
├───────┼───────────┤
│ creds │ admin     │
│ ip    │ 192.0.2.1 │
╰───────┴───────────╯
supplies: creds, ip
```

Use it when a host built from an inventory reference has a field you did not
expect. `supplies` tells you which fields the inventory owns, and the table
tells you what the inventory said about them.

- Credentials appear as login names only.
- Only the fields the record states are listed, including a field stated at
  its default value.
- A record with an `extra` table gets a second table, `extra (opaque to
  otto)`, holding those keys and values as they are.

A key the inventory does not hold exits 1:

```console
$ otto inventory lookup nope
inventory key 'nope' not found in inventory 'json:/opt/demo/lab_data/inventory.json'
```

## list

```text
otto inventory list [--inventory NAME]
```

`list` prints every key the inventory holds with its address, then the count
and the backend's label:

```console
$ otto inventory list
╭───────────────────────┬───────────╮
│ key                   │ ip        │
├───────────────────────┼───────────┤
│ device-01.lab.example │ 192.0.2.1 │
╰───────────────────────┴───────────╯
1 record(s) in json:/opt/demo/lab_data/inventory.json
creds:    json:/opt/demo/lab_data/creds.json
```

A backend that had to pass over part of what it selected says so afterwards.
The NetBox backend reports two reasons for each kind of object it lists:

- devices with no address at the configured `ip_source`, and devices with no
  name (NetBox allows both, and the default filter selects everything);
- with `virtual_machines = true`, virtual machines with no address at
  `vm_ip_source`, and virtual machines with no name.

```text
skipped <n> device(s) with no address at ip_source '<ip_source>': <name>, <name>
skipped <n> unnamed device(s): id <id>, id <id>
```

Those lines appear only when the command actually fetched. A `list` served
from a fresh snapshot selected nothing this time, so it has nothing to report.

## export

```text
otto inventory export PATH [--force] [--inventory NAME]
```

`export` writes the inventory as a stage-1 JSON document: sorted keys, only
the fields each record states, and never `creds`. Credentials live in the
`[creds]` store, the records or the lab file, so an export is safe to share,
compare and commit.

```console
$ otto inventory export inventory.json
wrote 1 record(s) from json:/opt/demo/lab_data/inventory.json to inventory.json
$ cat inventory.json
{
  "device-01.lab.example": {
    "ip": "192.0.2.1"
  }
}
```

- The file is written whole or not at all (written to a temporary file, then
  renamed into place), with mode `0600`.
- An existing file is refused until you pass `--force`. The check runs before
  the inventory is fetched, so a mistyped path costs no NetBox round trip:

  ```console
  $ otto inventory export inventory.json
  inventory.json exists; pass --force to overwrite it
  $ otto inventory export inventory.json --force
  wrote 1 record(s) from json:/opt/demo/lab_data/inventory.json to inventory.json
  ```

- The document has the shape the `json` backend reads, so an export from
  NetBox works directly as a `json` inventory.

An inventory that declares instances is exported as an
[`otto.inventory.v2` document](../../configuration/inventory.md#declaring-instances-the-ottoinventoryv2-document):
its records under `records`, and every instance, with its `members` and
`roles`, under `instances`. Any other inventory is exported as the flat
document shown above. The closing line then counts both:
`wrote 2 record(s) and 1 instance(s) from …`.

To move from NetBox to a checked-in JSON inventory, export from the NetBox
inventory by name:

```console
$ otto inventory export lab_data/inventory.json --inventory netbox
```

## diff

```text
otto inventory diff PATH [OTHER] [--inventory NAME]
```

`diff` compares record by record and field by field, `creds` excluded. It
exits 0 when the two sides agree, 1 when anything differs, and 2 when it could
not compare at all (see [Exit codes](#exit-codes)).

Compare the configured inventory with a file:

```console
$ otto inventory diff inventory.json
no differences between json:/opt/demo/lab_data/inventory.json and inventory.json
```

When the sides differ, the table names each key and field:

```console
$ otto inventory diff yesterday.json
left:  json:/opt/demo/lab_data/inventory.json
right: yesterday.json
╭───────────────────────┬────────────────┬───────────┬───────────╮
│ key                   │ field          │ left      │ right     │
├───────────────────────┼────────────────┼───────────┼───────────┤
│ device-01.lab.example │ ip             │ 192.0.2.1 │ 192.0.2.9 │
│ device-02.lab.example │ (whole record) │ absent    │ present   │
╰───────────────────────┴────────────────┴───────────┴───────────╯
'absent' = the key is not in that side at all; 'not stated' = the record is there but says nothing about that field
```

With a second path, both sides are files. The configured inventory is never
read, and `--inventory` is ignored, so you can compare yesterday's export with
today's on any machine:

```console
$ otto inventory diff today.json yesterday.json
```

The table tells apart two kinds of blank. `absent` means the key is not on
that side at all; `not stated` means the record is there and says nothing
about that field. A field neither side mentions is not a difference. A field
one side states at its default and the other omits is.

When either side declares instances, a second table, *instance / field / left
/ right*, compares them by name, `members` and `roles`, and a row in either
table exits 1. A role swap therefore shows as one `roles` row even though
every record agrees. When one side declares instances (even none) and the
other is a flat document, which cannot, the table holds a single
`(instances)` row: "declares no instances" and "has no notion of instances"
are different answers.

Because `diff` follows `diff(1)`, it works as a gate in a script:

```bash
otto inventory export today.json --force
if ! otto inventory diff today.json golden.json; then
    echo "the inventory drifted from golden.json, or could not be read" >&2
    exit 1
fi
```

## refresh

```text
otto inventory refresh [--inventory NAME]
```

`refresh` fetches unconditionally and rewrites the snapshot, whatever
`cache_ttl` says. Use it when you know better than the cache: you just added
a device, or the stale-snapshot notice told you the inventory had been
unreachable.

It reports the number of records fetched, when the replaced snapshot was
fetched (in your local time) and how old it was, and where the snapshot lives:

```text
refreshed <backend label>: <n> record(s)
replaced the snapshot fetched <YYYY-MM-DD HH:MM TZ> (<age> old)
snapshot: <path of the snapshot file>
```

A first fetch, with no snapshot to replace, prints `no previous snapshot` on
the second line instead. A NetBox backend's skip lines, as for `list`, follow
the snapshot line.

- With `--inventory NAME`, only that inventory's snapshot is refreshed; every
  other snapshot is left as it was.
- A backend that declares instances keeps them in the snapshot, so a cached
  inventory answers with the same instances its backend does.

An inventory with no snapshot cache exits 1 and says why. A `json` inventory
is read from its file on every command, and a remote one is cached only when
`cache_ttl` is greater than `0` and the backend reports no fingerprint of its
own:

```console
$ otto inventory refresh
inventory json:/opt/demo/lab_data/inventory.json is not cached — nothing to refresh: the json backend reads its file on every command, so there is no snapshot to replace
```

The command fails rather than doing nothing, so `otto inventory refresh &&
next-step` never goes on as though a fetch had happened.

## Exit codes

| Outcome | Exit code |
| --- | --- |
| The subcommand answered; for `diff`, the two sides agree | 0 |
| No inventory is declared anywhere, `--inventory` names an undeclared inventory, the declaration is broken, the backend could not answer, the key does not exist, `export` refused to overwrite or could not write, or `refresh` had nothing to refresh | 1 |
| `diff` found at least one difference | 1 |
| `diff` could not compare at all | 2 |
| A usage error, such as a missing argument | 2 |

`diff` follows `diff(1)`, so a script can tell "the two sides disagree" from
"I never managed to look". A missing or unreadable file, a malformed document,
no configured inventory, an undeclared `--inventory` name and an inventory
backend that is down all exit **2**; only a real difference exits 1:

```console
$ otto inventory diff missing.json
missing.json: [Errno 2] No such file or directory: 'missing.json'
$ echo $?
2
```

With nothing declared anywhere, every subcommand names both places an
`[inventory]` table could go:

```text
no inventory is configured; declare an [inventory] table in the user settings file (<path of your user settings file>) or in a project's .otto/settings.toml
```

## See also

- {doc}`../../configuration/inventory`: declaring an inventory, named
  inventories, NetBox and caching.
- {doc}`../lab/index`: `otto lab explain` shows which values a host took from
  its inventory record.
- {doc}`../schema/index`: the JSON Schema for the inventory file.
