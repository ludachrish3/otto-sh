# Lab files and membership

*Reference.*

Where otto finds lab files, the three sections a lab file holds, and the
`labs` table that declares each lab. For how an element joins a lab, see
{doc}`elements`.

(lab-files)=

## Lab files

A lab file is a JSON object read by a `json` lab source. Each directory a
`[[lab.sources]]` entry lists in `paths` (in `.otto/settings.toml`) may hold a
`lab.json`. A `paths` entry may also name a `.json` file directly, or a glob
that matches several, `**` included
({ref}`Splitting lab data across files and directories <lab-data-across-files>`):

```toml
[[lab.sources]]
backend = "json"
paths = ["lab_data", "shared/racks/**/*.json"]
```

otto checks `paths` when it prepares the source, after the project's `init`
modules have run, not when it parses the settings.

A lab file has three sections:

```json
{
    "$schema": "../.otto/schemas/lab.schema.json",
    "labs": {
        "unix": {
            "resources": ["unix-bed"],
            "metadata": {"description": "unix regression bed"}
        },
        "embedded": {"resources": ["embedded-bed"]}
    },
    "elements": [
        {
            "name": "test1",
            "labs": ["unix"],
            "metadata": {"rack": "B4"},
            "hosts": [
                {
                    "ip": "10.10.200.11",
                    "os_type": "unix",
                    "creds": [{"login": "vagrant", "password": "vagrant"}]
                }
            ]
        },
        {
            "name": "zephyr37_fat",
            "labs": ["embedded"],
            "hosts": [
                {"ip": "192.0.2.1", "os_type": "zephyr", "os_version": "3.7"}
            ]
        }
    ],
    "links": []
}
```

| Section | Type | Holds |
|---------|------|-------|
| `labs` | object | The declared labs, keyed by name ([The labs table](#the-labs-table)). |
| `elements` | array | The element entries, each grouping the host entries that address it ([Elements](elements.md#elements)). |
| `links` | array | The declared data-plane routes ({ref}`lab-links`). |

All three are optional: leaving a section out is the same as writing it
empty. A `jsonnet` source renders a document of the same shape from a template
({ref}`When hosts share a shape <lab-config-shared-shape>`, {doc}`templating`).

### Comments and the schema

A top-level `$schema` is comment space, and so is any key that begins with
`_`, at **every** level: the document, the `labs` table, a `labs` entry, an
element, a host entry, a link. otto removes them before it validates, so a
file can carry a note anywhere and still be wired to the generated schema in
your editor (`otto schema export` writes it):

```json
{
    "$schema": "../.otto/schemas/lab.schema.json",
    "_comment": "Bench B: ask the platform team before recabling.",
    "labs": {"bench": {"_note": "bed reserved on weekdays"}},
    "elements": [
        {
            "_todo": "move creds into the creds store",
            "name": "devbox",
            "labs": ["bench"],
            "hosts": [{"ip": "10.0.0.5", "_owner": "qa"}]
        }
    ]
}
```

Every other unknown key fails the load, naming itself. A top-level `hosts`
key is the shape lab files had before elements, and it fails with a message
that points at
[Migrating from the hosts array](migrating.md#migrating-from-the-hosts-array).

### Selecting a lab

Pass `--lab unix` (or set `OTTO_LAB=unix`) and otto loads every host of every
element whose `labs` patterns match `unix`. The lab has to be declared in a
`labs` table first: elements alone never create one.

```console
$ otto --lab unix --list-hosts
• test1
• local
```

The host **id** that `get_host()`, `--list-hosts` and the rest of the CLI use
is built from the element's name and the host's `board` and `slot`
({ref}`host-identity`). `--list-hosts` also prints `local`, the built-in host
every lab holds, and `--show-lab` shows each host's address
([Inspecting what a lab holds](../../cli/selecting-a-lab.md#inspecting-what-a-lab-holds)).

### Splitting a lab across files

Hundreds of elements do not belong in one file. One source can read many
files, from one directory or from a whole tree, and an element in one file
joins a lab declared in another. {ref}`Splitting lab data across files and
directories <lab-data-across-files>` shows how to name the files, and
{ref}`how the files combine <one-source-several-files>` follows it.

## The labs table

`labs` is keyed by lab name. Each value declares what belongs to that lab as
a whole, and `{}` is a complete declaration.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `resources` | array of strings | `[]` | Reservation identifiers the lab holds as a whole: a switch, a power strip, a bed. The reservation backend matches them byte for byte. Elements and hosts may declare their own beside them ({doc}`../../cli/reservation/index`). Each must be a non-empty string. |
| `metadata` | object | `{}` | Your own lab-level data; otto never reads it. Reached as `lab.metadata["<lab name>"]`, and on every host of the lab as `host.lab_info.metadata`. |
| `unavailable` | string | none | Why the lab cannot be used now, such as `"rack B is being recabled"`. The lab stays declared and its status carries the reason. It must not be empty or blank. Left out, the lab is available. |

A lab under maintenance:

```json
{
    "labs": {
        "bench": {"unavailable": "rack B is being recabled"}
    },
    "elements": [
        {"name": "devbox", "labs": ["bench"], "hosts": [{"ip": "10.0.0.5"}]}
    ]
}
```

`otto --list-labs` lists it with its reason, and `--lab` refuses to load it,
naming the file and the lab ({ref}`listing-labs`). Tab completion still
offers its hosts.

```console
$ otto --list-labs
• bench — unavailable: rack B is being recabled
$ otto --lab bench --list-hosts
error: Lab 'bench' is unavailable: rack B is being recabled (/home/me/proj/lab_data/lab.json: lab 'bench')
```

### A lab exists only once it is declared

`otto --list-labs` reads the declared names. Loading a name that no source
declares fails, naming every configured source, even when an element's
pattern would have matched it:

```text
error: Lab 'nope' is not declared by any configured source (proj/json#1). A lab exists only once a 'labs' table entry (or a backend's list_labs) declares it.
```

The reverse is a mistake too. A declared lab that no element anywhere matches
fails the load rather than giving an empty lab:

```text
error: Lab 'empty' is declared by proj/json#1 but no element in any source matches it — add a 'labs' pattern to an element or remove the declaration
```

A `labs` entry in a file that holds none of that lab's elements is fine:
another file, or another source, supplies them.

**A template writes the declaration for you.** A `jsonnet` source
({doc}`templating-reference`) derives its `labs` table, its elements and their
`resources` from inventory records each time it renders. What it renders is
still a declaration, read by the rules on this page: a lab exists only when
the rendered `labs` table declares it, and the rendered elements join it by
their membership patterns.

### Resources at three levels

Resources are declared, never derived: a `labs` entry's `resources` are what
the lab holds *as a whole*. An element or a host may declare its own beside
them, and the three levels combine freely ([Elements](elements.md#elements),
[Per-host fields](host-fields.md#per-host-fields),
{doc}`../../cli/reservation/index`):

```json
{
    "labs": {
        "unix": {"resources": ["unix-bed"]},
        "busybox": {"resources": ["bb-bed"]}
    },
    "elements": [
        {
            "name": "test1",
            "labs": ["unix", "busybox"],
            "resources": ["test1-chassis"],
            "hosts": [
                {"ip": "10.10.200.11", "board": "cpu", "resources": ["test1-slot1"]}
            ]
        }
    ]
}
```

A run on lab `unix` that touches `test1-cpu` needs `unix-bed`,
`test1-chassis` and `test1-slot1`. A run on `busybox` needs `bb-bed` and the
same two element and host locks, so the two labs contend for this host only.

Two labs that share an element contend with each other only if something they
both hold locks that element. `otto init` warns about any pair of labs that
shares an element, reserves nothing in common, **and** leaves that element
unprotected, with no element- or host-level `resources` on it. The warning
names the labs, the unprotected elements, and three remedies: a shared lab
identifier, a `resources` entry on the element (or on each of its hosts), or
making one lab a sub-lab of the other. A lab that declares no resources
reserves nothing at all, so it is never half of such a pair.

### Sub-labs

A **sub-lab** is another declared lab whose name follows a scheme, such as
`unix.rack-b4` beside `unix`, with its own `resources` and `metadata`.
Elements opt in through their membership patterns: `"unix(\\..*)?"` joins
`unix` and every dotted sub-lab of it.

```json
{
    "labs": {
        "unix": {"resources": ["unix-bed"]},
        "unix.rack-b4": {"resources": ["rack-b4"]}
    },
    "elements": [
        {"name": "b4-server1", "labs": ["unix(\\..*)?"], "hosts": [{"ip": "10.4.0.1"}]},
        {"name": "c1-server1", "labs": ["unix"], "hosts": [{"ip": "10.5.0.1"}]}
    ]
}
```

`--lab unix` loads both servers; `--lab unix.rack-b4` loads `b4-server1`
alone and reserves `rack-b4`. To reserve part of a lab, declare that part as a
lab. Elements stay the smallest unit a lab can hold, and no lab addresses a
single host.
