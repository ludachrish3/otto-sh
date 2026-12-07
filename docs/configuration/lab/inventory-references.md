# Referencing the inventory

*Reference.*

How a host entry points at an inventory record instead of carrying the
machine's own facts: the bare and qualified forms, what must then be left
out, and when two declarations are one machine. For the inventory backends
and their settings, see {doc}`../inventory`.

An **inventory** is where your machines' facts already live: a JSON file, a
Jsonnet file or NetBox. A host entry may name an **inventory key** in place of
those facts, and otto fills them in from the record when it loads the lab.

## A referenced host

With an inventory declared in `.otto/settings.toml`:

```toml
[inventory]
backend = "json"
path = "lab_data/inventory.json"
supplies = ["ip", "site", "rack"]
```

and a record in `lab_data/inventory.json`:

```json
{
    "carrot-b1": {"ip": "10.30.0.11", "site": "austin", "rack": "B4"}
}
```

a host entry names the key and states only what the inventory does not
supply:

```json
{
    "name": "carrot",
    "labs": ["bench"],
    "hosts": [
        {"inventory": "carrot-b1", "os_type": "unix", "hop": "gw"}
    ]
}
```

The host gets `ip`, `site` and `rack` from the record, and `os_type` and `hop`
from its own entry:

```console
$ otto --lab bench --show-lab
╭──────────────────────────────────────╮
│ lab bench                            │
│ ├── gw  UnixHost                     │
│ │   ├── address: 10.0.0.1            │
│ │   └── transports: ssh, scp         │
│ ├── carrot  UnixHost                 │
│ │   ├── address: 10.30.0.11 (via gw) │
│ │   └── transports: ssh, scp         │
│ └── local  LocalHost                 │
│     └── address: this machine        │
╰──────────────────────────────────────╯
```

## What the entry leaves out

otto fills in the fields the inventory declares it `supplies`, typically
`ip`, `interfaces` and the location fields, and every one of them must be
**absent** from the entry. Stating one fails the load, naming the field and
the key:

```text
'ip' is inventory-owned — it comes from inventory key 'carrot-b1'; remove it here, or drop 'inventory' and declare the host inline
```

`creds` is the exception. Stated beside a reference, it **composes** over the
inventory's and the creds store's, field by field within a login
({ref}`credentials-layered`). Fields the inventory does not supply stay on the
entry exactly as for an inline host. An entry with no `inventory` key is
unaffected, so the two forms sit side by side in one file.

`"inventory": null` means the same as no `inventory` key: the entry is
inline. An empty string is an error. A key the inventory does not hold fails
the load:

```text
inventory key 'nokey' not found in inventory 'json:/home/me/proj/lab_data/inventory.json'
```

Which fields the inventory owns is decided once per deployment, in
`[inventory]`, not per host; {doc}`../inventory` covers the settings table,
the backends, and what happens at load.

```{important}
**A referenced Unix host's probe pin (BusyBox included) goes here, beside
`inventory`, never in the inventory record:** paste what
`otto --lab <lab> host <id> probe` prints into this entry. Unpinned, each otto
command that needs its userland probes it again. {doc}`probing-hosts` shows
what the pin looks like and where it goes.
```

## Bare and qualified references

A reference has two forms.

**Bare**: a key on its own, as above. It always means the inventory named
`default`, the one an `[inventory]` table declares, in the project's settings
file or your own. otto never searches other inventories for a bare key. A
project that declares `[[inventories]]` without one named `default` refuses
bare keys ({ref}`named-inventories`).

**Qualified**: an object that names the inventory as well as the key:

```json
{"inventory": {"name": "physical", "key": "edge-17"}, "os_type": "unix"}
```

It has exactly two members, `name` and `key`, both non-empty strings. Any
other member, such as a misspelled `kye`, is an error that names it:

```text
'inventory' must name a key (a non-empty string) or an inventory and a key, {"name": "<inventory>", "key": "<key>"} (unknown key 'kye'), got a table with keys 'kye', 'name'
```

`{"name": "default", "key": "edge-17"}` and `"edge-17"` reference the same
record. The member is called `name`, not `source`, because it names an
inventory, and "source" already means a `[[lab.sources]]` entry.

A qualified reference consults only the inventory it names, and the fields
*that* inventory supplies are the ones that must be absent from the entry:
two inventories may supply different fields. A name that no active project
and not your user settings declare is an error that lists the declared ones:

```text
references inventory 'physical' (key 'edge-17'), which is not configured; declared inventories: 'default'
```

A lab template always writes the qualified form, and a bare key in a
rendered document is refused ({ref}`lab-templating-checks`).

## Provenance

A host built from a reference records where its facts came from as
`host.inventory_ref`: the `key`, the inventory's `backend` label, the
record's opaque `extra`, the inventory's `name` (`default` for a bare
reference), and `qualified`, whether the entry named the inventory. An inline
host carries an empty one, whose `name` is `""`. `otto lab explain <id>`
shows which layer supplied each value ({doc}`../../cli/lab/index`).

## When two declarations are one machine

Combining labs with `+` (`--lab lab_a+lab_b`) keeps one host per id, the
later lab's. Two declarations of one id must describe the same machine, or
the load fails naming both:

- Their addresses must be equal.
- An inline declaration at that address is the same machine as any other
  there.
- Two references must name the same inventory: `physical/edge-17` and
  `virtual/edge-17` (each written `name/key`, as the error writes them) at
  one private address are two isolated machines, not one.
- Two qualified references must also name the same key. A bare key is an
  alias: two bare keys at one address are one machine.

Every declaration of the id counts, not only the last one merged, so the
verdict never depends on the order or grouping of the labs:
`physical/edge-17`, an inline host and `virtual/edge-17` at one address fail
in every order, and so do `{"name": "default", "key": "a"}`, a bare `"a"`
and `{"name": "default", "key": "b"}`.
