# otto lab

*Reference.*

See what otto's lab sources make of their files: the document a Jsonnet
template renders to, and the layer each of a host's values came from. To
change those files, see {doc}`../../configuration/lab-config`.

`otto lab` has two subcommands. Both are read-only: neither contacts a host,
and neither creates an output directory.

| Subcommand | The question it answers |
| --- | --- |
| [`otto lab render`](#otto-lab-render) | What does this Jsonnet entry file render to? |
| [`otto lab explain`](#otto-lab-explain) | Where did each of this host's values come from? |

```{raw} html
:file: ../../_static/generated/termynal/help-lab.html
```

## Synopsis

```text
otto lab [OPTIONS] COMMAND [ARGS]...
otto lab render [OPTIONS] {ENTRY}
otto lab explain [OPTIONS] {HOST_ID}
```

`otto lab` with no subcommand prints its help. `explain` reads the lab that
the global `-l`/`--lab` option names, so write that option before `lab`:
`otto -l NAME lab explain HOST_ID`.

| Subcommand | Argument or option | Value | Default | Description |
| --- | --- | --- | --- | --- |
| `render` | `ENTRY` (required) | file | none | The Jsonnet entry file to render: one that a `jsonnet` lab source's `paths` name. A directory is refused. |
| `render` | `--source NAME` | source label | none | The label of the `jsonnet` lab source to render with, when more than one source reads `ENTRY`. |
| `explain` | `HOST_ID` (required) | host id | none | The id of the host to explain, in the `-l` lab. |
| both | `--help`, `-h` | flag | off | Show the subcommand's help and exit. |

## `otto lab render`

```text
otto lab render ENTRY [--source NAME]
```

`otto lab render` prints the JSON document a Jsonnet entry file renders to.
`ENTRY` is a `.jsonnet` file that a `backend = "jsonnet"` lab source names in
its `paths`. {doc}`../../configuration/lab/templating` shows how to write one,
starting with a {ref}`simple example <lab-templating-simple>`.

The file renders exactly as its source renders it when a lab loads, with the
inventories that source declares, and the document prints as indented JSON on
standard output. `ENTRY` is a file path, not a lab name, so `render` needs no
`--lab`.

### Render a template

The {ref}`simple templating example <lab-templating-simple>` declares one
`jsonnet` source that reads `lab_data/lab.jsonnet`. Rendering it shows every
element and lab the template produces:

```console
$ otto lab render lab_data/lab.jsonnet
{
  "elements": [
    {
      "hosts": [
        {
          "ip": "10.20.1.1",
          "ssh_options": {
            "port": 2301
          }
        }
      ],
      "labs": [
        "bench1"
      ],
      "name": "bench1-dut"
    },
    ...
  ],
  "labs": {
    "bench1": {},
    "bench2": {},
    "bench3": {}
  }
}
```

The output is valid JSON, so you can pipe it to `jq` to answer one question:

```console
$ otto lab render lab_data/lab.jsonnet | jq -c '.labs'
{"bench1":{},"bench2":{},"bench3":{}}
```

### See a document otto would refuse to load

The document prints **before** otto validates it. A document that otto would
refuse to load still prints, so you can see what the template produced and
work out why the load failed.

### Keep the output in a file

An error prints on standard output too, so redirecting the output to a file
hides a failure inside that file. To keep the document in a file and still see
a failure, show the file when the command fails:

```console
$ otto lab render lab_data/lab.jsonnet > /tmp/bench-lab.json || cat /tmp/bench-lab.json
```

On success the file holds the document. On a failure it holds the one-line
error message instead, and `cat` shows it.

### Choose a source with `--source`

When more than one `jsonnet` source names `ENTRY`, pass `--source` with the
label of the one to render with. A source's label is `<project-name>/<name>`,
where `<name>` is the source's `name` key, or `<backend>#<n>` for a source
with no name (see
[Declaring sources](../../configuration/host-sources.md#declaring-sources)):

```console
$ otto lab render lab_data/layouts/router.jsonnet --source sut/routers
```

Without `--source`, the error lists the labels of every source that reads the
file. A file that no source names fails with the labels of the `jsonnet`
sources there are:

```console
$ otto lab render other.jsonnet
other.jsonnet: no jsonnet lab source reads this file; the jsonnet sources: 'benches/jsonnet#1'
```

(lab-render-secrets)=

### Passwords print redacted

A rendered document never prints a password. Every `password` or
`passphrase` key, at any depth, whose value is anything but `null` (a string,
a number, a list or a table) prints as `"<redacted>"`, and one line on
standard error says how many values were replaced:

```console
$ otto lab render lab_data/lab.jsonnet > /tmp/bench-lab.json
warning: 3 secret values printed as '<redacted>'; this output is not a loadable copy of the lab
$ jq -c '.elements[0].hosts' /tmp/bench-lab.json
[{"creds":[{"login":"root","password":"<redacted>"}],"ip":"10.20.1.1","ssh_options":{"port":2301}}]
```

Standard output is still the whole document as valid JSON, so it can still be
piped to `jq`. Do not save it as a lab file: the placeholder would load as the
password. A document with no password prints with no warning.

Passwords belong in {ref}`the credentials store <credentials-layered>` when an
inventory supplies the hosts. A lab whose hosts are written inline, such as
the bed case study's, keeps them in the template, and `render` redacts them
all the same.

### Errors

Every failure exits 1 and never prints the document. A Jsonnet error names the
file and the line where evaluation stopped:

```console
$ otto lab render lab_data/lab.jsonnet
Lab file '/tmp/benches/lab_data/lab.jsonnet' could not be rendered: /tmp/benches/lab_data/lab.jsonnet:1: unexpected: ";" while parsing terminal
```

| Outcome | Exit code |
| --- | --- |
| The document printed | 0 |
| No `jsonnet` source reads `ENTRY`, several do and `--source` names none of them, or the template failed to render | 1 |
| A usage error, such as a missing `ENTRY` | 2 |

## `otto lab explain`

```text
otto -l NAME lab explain HOST_ID
```

`otto lab explain` shows where each of a host's values came from. otto builds
a host from several layers of configuration, and a value from a higher layer
replaces a lower one; {doc}`../../configuration/precedence` lists the layers
and their order. `explain` shows the layer that supplied each value.

### Explain a host built from an inventory record

A host that references an inventory record takes its address from the record,
its password from the credentials store and its otto settings from the lab
file. `explain` shows each of those:

```console
$ otto -l example_lab lab explain example-device
╭─────────────────┬──────────────────┬────────╮
│ field           │ layer            │ detail │
├─────────────────┼──────────────────┼────────┤
│ creds.password  │ creds store      │ admin  │
│ ip              │ inventory record │        │
│ os_type         │ lab file         │        │
│ valid_terms     │ lab file         │        │
│ valid_transfers │ lab file         │        │
╰─────────────────┴──────────────────┴────────╯
host: example-device
source: demo/json#1
entry: /opt/demo/lab_data/lab.json (element 'example-device', hosts[0])
inventory default: live
```

### Explain a host a template rendered

For a host from a Jsonnet template, the layer is `template` and the `entry`
line names the template file:

```console
$ otto -l bench1 lab explain bench1-dut
╭──────────────────┬──────────┬────────╮
│ field            │ layer    │ detail │
├──────────────────┼──────────┼────────┤
│ ip               │ template │        │
│ ssh_options.port │ template │        │
╰──────────────────┴──────────┴────────╯
host: bench1-dut
source: benches/jsonnet#1
entry: /tmp/benches/lab_data/lab.jsonnet (element 'bench1-dut', hosts[0])
```

A template that builds its labs from a `layout` over an inventory also shows
the instance and the role that made the element:

```console
$ otto -l router-lab.east-r7 lab explain east-r7-dut0
╭────────────────┬──────────────────┬────────╮
│ field          │ layer            │ detail │
├────────────────┼──────────────────┼────────┤
│ creds.password │ inventory record │ admin  │
│ ip             │ inventory record │        │
│ os_type        │ template         │        │
│ rack           │ inventory record │        │
│ site           │ inventory record │        │
╰────────────────┴──────────────────┴────────╯
host: east-r7-dut0
source: sut/jsonnet#1
entry: /srv/sut/lab_data/layouts/router.jsonnet (element 'east-r7-dut0', hosts[0])
instance: {"rack": "r7", "site": "east"}
role: dut
host label: dut
inventory physical: live
```

### Which lab is explained

The lab is the one the global `-l`/`--lab` option names, written before
`lab`, as for every other command. `explain` has no `--lab` option of its own,
and a missing or unknown lab fails exactly as it does for any other command:

```console
$ otto lab explain example-device
Error: Missing option '--lab' / '-l' (env var: 'OTTO_LAB'). See otto --list-labs.
```

An id the lab does not hold fails with exit 1, naming every host in the lab:

```console
$ otto -l example_lab lab explain nope
No host 'nope' in lab 'example_lab'. Available: ['example-device', 'local']
```

`explain` is not scoped: it explains any host in the lab, including one that
no project targets ({ref}`project-scope-exceptions`). The lab loads exactly as
a run loads it, and the answer comes from that load; nothing is loaded a
second time.

### Reading the table

Each row of the table is one value the host got:

- **field** is the name of the value. A host field is named as in a lab file
  (`ip`). One key of an option table is named with its table
  (`ssh_options.port`). A field of a credential is named `creds.<field>`
  (`creds.password`).
- **layer** is where the value came from, as one of these labels (their order
  is on {ref}`the precedence page <precedence>`):
  - `creds store`: the `[creds]` store.
  - `os profile`: a default of the host's `os_type` profile.
  - `inventory record`: the host's record, through its `inventory` reference.
  - `lab file`: the host's entry in a hand-written lab file.
  - `template`: the host's entry in the document a Jsonnet template rendered.
  - `host preferences`: a `[host_preferences]` value.
- **detail** says which part of the layer the value came from. For a
  credential it is the credential's login, followed by its `protocols` scope
  when it has one (`root [ssh]`). For a `[host_preferences]` value it is the
  host-id selector the value came from. For a profile default it is the
  profile's name.

Each credential is listed field by field, so one login can show a password
from the credentials store and a `proxy` from the inventory record. The same
login with two `protocols` scopes is two credentials, and each has its own
rows. **No value is ever shown**, so a password never prints: the table names
the field and the layer, and the detail names the login.

### Reading the lines below the table

- `host` is the id you asked about.
- `source` is the label of the lab source the host's entry came from.
- `entry` is the file the entry is in, with its element name and its position
  in the element's `hosts`.
- `instance`, `role` and `host label` say which instance and which role of the
  template's `layout` made the element. They appear only for a rendered entry
  that has them.
- One `inventory <name>` line per configured inventory says how old its
  records are. An age such as `3h` or `2d 7h` is the age of the inventory's
  cached snapshot. `live` means the inventory has no cache and reads its
  source each time. `not read` means the cache was not read for this lab.
  `(served stale: the inventory was unreachable)` follows the age when otto
  used an old snapshot because the inventory could not be reached.

When two lab sources declare the same element, the later source's element
replaces the earlier one ({doc}`../../configuration/host-sources`), and
`explain` shows only the source whose element the host came from.

### Reservations

`explain` touches no host, so it never checks whether you hold the lab's
reservation, and it works on a lab someone else has reserved. It still sets up
the reservation backend, as every command that loads a lab does. If that
backend cannot be reached, `explain` fails the same way other commands do:
pass the global `--skip-reservation-check` (`-R`) option to skip it.

### Errors

| Outcome | Exit code |
| --- | --- |
| The explanation printed | 0 |
| The lab has no such host, or the host was not built from a lab file entry (for example, a declared container) | 1 |
| A usage error, such as a missing `--lab` or `HOST_ID` | 2 |

## See also

- {doc}`../../configuration/lab-config`: the lab file format.
- {doc}`../../configuration/lab/templating`: writing Jsonnet templates.
- {doc}`../../configuration/precedence`: the layers `explain` reports, and
  their order.
- {doc}`../inventory/index`: look up the inventory records a lab references.
