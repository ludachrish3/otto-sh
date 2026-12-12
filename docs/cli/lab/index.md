# otto lab

*Reference.*

See the labs your projects apply to, what one lab holds and how otto reaches
each of its hosts, and what otto's lab sources make of their files: the
rendered lab, and where each of a host's values came from. To change those
files, see {doc}`../../configuration/lab-config`.

No verb touches a host: every verb is read-only and creates no output
directory.

```{raw} html
:file: ../../_static/generated/termynal/help-lab.html
```

A verb about a lab (`show`) takes the lab as its `LAB` argument, or from the
global `-l`/`--lab` option or `OTTO_LAB` when you leave it out. A verb about a
host (`explain`) takes the lab from `-l` only.

The output on this page is captured from the example project
`docs/examples/lab-inspection` each time these docs are built. Its lab,
`tour`, holds:

- `gateway`, which otto reaches directly;
- `builder`, reached through `gateway`, which runs containers;
- `dut`, reached through `builder`, so two hops from otto;
- `board`, whose serial console is served on port 4001 of `builder`;
- `builder.staging.web`, a container of the project's `staging` use-case on
  `builder`.

(lab-list)=

## `otto lab list`

```text
otto lab list
```

`otto lab list` prints one panel per project, with the labs that project
applies to. It needs no lab:

```{raw} html
:file: ../../_static/generated/termynal/lab-list.html
```

{ref}`listing-labs` says what each row of a panel means, including a lab that
is unavailable and a source that failed. When an active project's
`.otto/settings.toml` does not load, `otto lab list` lists no lab and exits 1:
a warning names the project and the setting that is wrong, followed by
`Cannot run commands while a project fails to load`. Fix the setting first.

(lab-show)=

## `otto lab show`

```text
otto lab show [LAB] [--depth N | --graph]
```

`otto lab show` draws a lab as a tree: each host's id and kind, its details
below it, then the links among the hosts. It contacts no host, so it needs no
reservation and works while the lab is down. Like `explain`, it still sets up
the reservation backend, so when that backend cannot be reached it fails:
pass `--skip-reservation-check` (`-R`) to skip it ({ref}`lab-explain`).
Name the lab as `LAB`, or leave
it out to use the global `-l`/`OTTO_LAB` lab. `a+b` shows two labs combined
({ref}`combining-labs`). `LAB` replaces an `OTTO_LAB` lab. Naming a different
lab with `-l` as well is a usage error (exit 2) that names both:
`otto -l bench lab show tour` fails with `lab 'tour' conflicts with -l 'bench'; give one`.

The tree holds only the hosts this run may target, with the built-in `local`
host and the links among them. A lab host no active project targets is left
out, along with every link that touches it ({ref}`project-scope`). When no
host is in scope, a warning says why and the tree holds only `local`.

`--depth N` says how many levels of the tree open:

- `--depth 1`: each host's id and kind, and the number of links.
- `--depth 2`: also each host's address, transports and products, and each
  link.
- `--depth 0`, the default: every level.

Here is the same lab at depth 1, then at depth 2:

```{raw} html
:file: ../../_static/generated/termynal/lab-show-depth-1.html
```

```{raw} html
:file: ../../_static/generated/termynal/lab-show-depth-2.html
```

A host's details are:

- `address`: the address otto dials, and `(via <hop>)` when otto reaches the
  host through another lab host ({doc}`../../configuration/lab/hops-and-embedded`).
  For a container it names the container and the host it runs on. For `local`
  it is `this machine`.
- `transports`: the terminal and the file transfer otto uses for the host. A
  console host's terminal is `console`.
- `products`: the products attached to the host
  ({doc}`../../configuration/declared-products-tools`), whether or not they
  are installed. The line is left out when the host has none.

A link reads `<name>  <host> <-> <host>  <protocol>`
({doc}`../../configuration/lab/links`).

To see the details of one host, use `otto host <id> describe`
({ref}`host-describe`).

(lab-show-graph)=

### How otto reaches each host: `--graph`

`--graph` draws the same hosts as a graph: each host under the host otto
reaches it through, from `local`, the machine otto runs on:

```{raw} html
:file: ../../_static/generated/termynal/lab-show-graph.html
```

- A host with a `hop` sits under its hop, so `dut`, two hops away, sits under
  `builder`, under `gateway`.
- Each host ends exactly one branch: the route otto dials to reach it. When
  two hosts reach the same hop by different routes, that hop shows on each
  route, so a host can appear again as a step on another host's way.
- A console host sits under the host that serves its console, as `board` sits
  under `builder`. This holds whether otto logs in to the console server and
  opens the port there (`"dial": "ssh"`) or dials the server's console port
  directly (`"dial": "direct"`) ({ref}`console-term`).
- A container sits under the host it runs on.

`--graph` has no levels, so it takes no `--depth`: the two together are a
usage error (exit 2). Like the tree, it holds only the hosts this run may
target. When otto reaches a host through a hop that is not in the lab, or not
in scope, the host sits under the last hop that is, with the note
`(via hosts outside this lab)`: the graph never names a host outside the lab.
The host's own `address` in the tree still names its hop. A host whose path cannot be
worked out sits under `local` with the reason: its hops loop, a hop or
console server is not a host of the lab, a hop or console server is not a
remote host (such as `hop: local`), a container's parent is not a host of the
lab, or a console host names itself as its console server.

`--graph` reads the lab file. It does not check that a host answers; to
check that, see {ref}`dry-run-probe`.

## `otto lab render`

```text
otto lab render ENTRY [--source NAME]
```

`otto lab render` prints the JSON document a Jsonnet entry file renders to.
ENTRY is a `.jsonnet` file that a `backend = "jsonnet"` lab source names in its
`paths` ({doc}`../../configuration/lab/templating` covers writing one, starting
with a {ref}`simple example <lab-templating-simple>`). The
file renders exactly as that source renders it when a lab loads, with the
inventories the source declares, and the document prints as indented JSON on
standard output:

```bash
otto lab render lab_data/layouts/router.jsonnet
```

An error prints on standard output too, so redirecting the output
to a file hides a failure in that file. To keep the document in a file and
still see a failure, show the file when the command fails:

```bash
otto lab render lab_data/layouts/router.jsonnet > /tmp/router-lab.json || cat /tmp/router-lab.json
```

On success the file holds the document. On a failure it holds the one-line
message instead, which the `cat` shows.

ENTRY is a file path, not a lab name, so `render` needs no `--lab`.

The document prints **before** otto validates it. A document that otto would
refuse to load still prints, so you can see what the template produced and
why the load failed.

When more than one `jsonnet` source names ENTRY, pass `--source` with the
label of the one to render with. A source's label is
`<project-name>/<name>` (see the `name` key under
[Declaring sources](../../configuration/host-sources.md#declaring-sources)).
Without `--source`, the error lists the labels of every source that reads the
file. A file that no source names fails with the labels of the `jsonnet`
sources there are.

(lab-render-secrets)=

### Passwords print redacted

A rendered document never prints a password. Every `password` or
`passphrase` key, at any depth, whose value is anything but `null` (a
string, a number, a list or a table) prints as `"<redacted>"`, and one line
on standard error says how many values were replaced:

```text
warning: 2 secret values printed as '<redacted>'; this output is not a loadable copy of the lab
```

Standard output is still the whole document as valid JSON, so it can be
piped to `jq`. Do not save it as a lab file: the placeholder would load as
the password. A document with no password prints with no warning.

Passwords belong in {ref}`the credentials store <credentials-layered>` where
an inventory supplies the hosts; a lab whose hosts are written inline, such
as the bed case study's, keeps them in the template, and `render` shows it
redacted all the same.

Every failure exits 1 and never shows the document. A Jsonnet error names the
file and line where evaluation stopped.

(lab-explain)=

## `otto lab explain`

```text
otto -l NAME lab explain HOST_ID
```

`otto lab explain` shows where each of a host's values came from. otto builds
a host from several layers of configuration, and a value from a higher layer
replaces a lower one; {doc}`../../configuration/precedence` gives the layers
and their order. `explain` shows, for each value, the layer it came from:

```bash
otto -l router-lab.east-r7 lab explain east-r7-dut0
```

```text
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

The lab is the one the global `-l`/`--lab` option names, written before
`lab`, as for every other command. `explain` has no `--lab` option of its own,
and an unknown or missing lab fails exactly as it does for any other command.
An id the lab does not hold fails with exit 1, naming every lab host, for
example
`No host 'east-r7-dut9' in lab 'router-lab.east-r7'. Available: ['east-r7-dut0', 'east-r7-dut1']`.
`explain` is not scoped: it explains any lab host, one no project targets
included ({ref}`project-scope-exceptions`).
The lab loads exactly as a run loads it, and the answer comes from that load:
nothing is loaded a second time.

Each row of the table is one value the host got:

- **field** is the name of the value. A host field is named as in a lab file
  (`ip`). One key of an option table is named with its table (`ssh_options.port`).
  A field of a credential is named `creds.<field>` (`creds.password`).
- **layer** is where the value came from, as one of these labels (their
  order is on {ref}`the precedence page <precedence>`):
  - `creds store`: the `[creds]` store.
  - `os profile`: a default of the host's `os_type` profile.
  - `inventory record`: the host's record, through its `inventory` reference.
  - `lab file`: the host's entry in a hand-written lab file.
  - `template`: the host's entry in the document a Jsonnet template rendered.
  - `host preferences`: a `[host_preferences]` value.
- **detail** says which part of the layer the value came from. For a
  credential it is the credential's login, with its `protocols` scope when
  it has one (`root [ssh]`). For a `[host_preferences]` value it is the host-id
  selector the value came from. For a profile default it is the profile's
  name.

Each credential is listed field by field, so one login can show a password
from the credentials store and a `proxy` from the inventory record. The same
login with two `protocols` scopes is two credentials, and each has its own
rows. **No value is ever shown**, so a password never prints: the table names
the field and the layer, and the detail names the login.

Below the table:

- `source` is the label of the lab source the host's entry came from.
- `entry` is the file the entry is in, with its element name and its position
  in the element's `hosts`.
- `instance`, `role` and `host label` say which instance and which role of the
  template's `layout` made the element. They show only for a rendered entry
  that has them.
- One `inventory` line per configured inventory says how old its records are.
  An age like `3h` or `2d 7h` is the age of the inventory's cached snapshot.
  `live` means the inventory has no cache and reads its source each time.
  `not read` means the cache was not read for this lab. `(served stale: the
  inventory was unreachable)` follows the age when otto used an old snapshot
  because the inventory could not be reached.

When two lab sources declare the same element, the later source's element
replaces the earlier one ({doc}`../../configuration/host-sources`), and
`explain` shows only the source whose element the host came from.

`explain` touches no host, so it never asks whether you hold the lab's
reservation, and it works on a lab someone else has reserved. It still sets
up the reservation backend, as every command that loads a lab does. If that
backend cannot be reached, `explain` fails the same way: pass
`--skip-reservation-check` (`-R`) to skip it.
