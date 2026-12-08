# Host inventory

*Reference.*

The settings, record fields, backends and credential rules that let a host
entry take its machine facts from an inventory (a JSON file or NetBox). To move
an existing lab onto an inventory step by step, see {doc}`adopting-an-inventory`.

An **inventory** is a list of machines, each stored under a name called its
**inventory key**, with the facts that are true of the machine whatever tool
asks: its management address, its test-network interfaces, its credentials,
the versions it is meant to run, and where it sits in the building. A
**lab file** (`lab.json`) holds otto's own business: which labs exist, which
element joins which lab, and how otto talks to each host.

A host entry that says `"inventory": "<key>"` is a **referenced** host: it
takes its machine facts from the inventory record under that key and keeps
everything otto-specific in the lab file. A host entry without that key is an
**inline** host and carries its own `ip` and `creds`, exactly as before. Both
kinds can sit side by side in one lab file, and nothing on this page is
required: a lab with only inline hosts needs no inventory.

Use an inventory when you want otto's configuration reviewed with the
project's code while the machine facts are owned once, outside it: by a JSON
file your lab team maintains, or by a NetBox instance you already run.

## A first look

Here is one machine described in all three files. The lab file references
the inventory key `carrot-b1`:

```json
{
    "labs": {"rig": {}},
    "elements": [
        {
            "name": "chassis",
            "labs": ["rig"],
            "hosts": [
                {"inventory": "carrot-b1", "os_type": "unix", "valid_terms": ["ssh"]}
            ]
        }
    ]
}
```

The inventory file holds the machine's facts under that key:

```json
{
    "carrot-b1": {
        "ip": "10.10.200.11",
        "interfaces": {"eth2": {"ip": "192.168.1.11", "subnet": "192.168.1.0/24"}},
        "site": "hq",
        "rack": 3
    }
}
```

The creds store holds its logins under the same key:

```json
{
    "carrot-b1": [
        {"login": "root", "password": "CHANGE_ME"}
    ]
}
```

Your settings file says where the two files are, and which record fields the
inventory owns:

```toml
[inventory]
backend = "json"
path = "lab_data/inventory.json"
supplies = ["ip", "interfaces", "site", "rack"]

[creds]
backend = "json"
path = "lab_data/creds.json"
```

When otto loads the lab, the `chassis` host is built from all three: its
address, interfaces and location from the inventory record, its login from
the creds store, and its `os_type` and `valid_terms` from the lab file. The
result is the same host you would get by writing every field inline.

## Three files, one key, one order

```text
lab_data/lab.json                 inventory.json               creds.json (optional)
────────────────────────          ─────────────────────        ──────────────────────
elements[].hosts[]:               "device-01.lab.example":     "device-01.lab.example": [
  inventory: "device-01.lab…"  ──►  ip, interfaces, site,  ──►   {login, password},
  os_type, valid_terms,             rack, shelf, board, …          {login, password}
  valid_transfers, hop, …           creds: [...] (optional)     ]
  creds: [ {login, proxy, via} ]
  (optional)
        HIGHEST  ───────────────────►  middle  ─────────────────►  LOWEST
```

`otto init` writes these three files and the two settings tables that tie
them together. With `--inline-hosts` it writes a single `lab.json` instead and
leaves the tables commented out. Three rules hold, and the loader enforces
each of them:

1. **The inventory key is the only thing the files share.** A referenced host
   takes its machine facts from the inventory record under its key, and its
   credentials from the creds store under the same key. Nothing else (not an
   address, not an element name, not a host id) is ever used to match the
   files up.
2. **The creds store is optional; the inventory is not.** Without `[creds]`,
   credentials come from the inventory record and the lab file. Without
   `creds` in the record, they come from the store and the lab file. With
   neither, they come from the lab file alone. Inline hosts carry their
   credentials inline, as always. Declaring `[creds]` without `[inventory]` is
   an error: the store is keyed by inventory keys, so nothing could ever look
   an entry up.
3. **Credentials are matched by `login`, and the highest layer that states a
   field wins.** The lab file wins over the inventory record, which wins over
   the creds store, one field at a time. A `null` states nothing and removes
   nothing. The resulting list is ordered by the lab file's logins first, then
   logins only the record names (in record order), then logins only the store
   names (in store order). To fix the order of logins the lab file does not
   otherwise change, list them by `login` alone.

So `creds` is the one field the inventory and the lab file **combine**; for
every other supplied field, a value in both places is an error (see the next
section). A password written in the lab file hides the store's password with
no error. A `proxy` names a login proxy that an `init` module registers, so an
inventory or store shared across projects that carries a `proxy` loads only in
projects that register that proxy; `otto init` names the cred and the missing
proxy.

## Two layers, one rule

> **Data lives in exactly one layer. Keys may be stated in both, and must
> agree.**

(`creds` is the one exception; see [Three files, one key, one
order](#three-files-one-key-one-order).)

Each configured inventory declares, once, **which record fields it
supplies**. For the `json` backend that is the `supplies` setting. For
`netbox` it is the fields NetBox provides natively plus the custom fields you
map. On a referenced host, the supplied fields belong to the inventory; every
other field belongs to otto and stays in the lab file. This split is decided
from your configuration when otto starts, never from what one record happens
to contain.

Writing an inventory-owned field beside `inventory` fails when the lab loads:

```text
Lab file 'lab_data/lab.json': element 'chassis' hosts[1] in lab 'rig': 'ip' is
inventory-owned — it comes from inventory key 'carrot-b1'; remove it here, or
drop 'inventory' and declare the host inline
```

The check reads the entry as written, before otto fills in any field. A field
written as `null` states nothing on either side: `null` in the lab file is not
a collision, and `null` in a record is not a value (the host field's own
default applies).

There is no per-field fallback. Otto never takes a field from the inventory
"if it is filled in, else from the lab file".

**`element_id` is checked, never filled.** It is opt-in: name it in
`supplies` like any other field. Only then does otto compare it: when both
the record and the element state an id, they must be equal, or the load fails
naming both values. A deployment that never lists `element_id` in `supplies`
(the common case) never fills it and never checks it. An element's identity is
its name's slug, not its `id`; see {ref}`host-identity`.

## The key

An inventory key is one string per host entry, chosen by whoever owns the
inventory. Otto treats it as an opaque name and never interprets it:

```json
{ "inventory": "carrot-b1", "os_type": "unix", "hop": "gw" }
```

Choose keys that never change:

- **Never an address or a hostname that may move.** The inventory exists
  because those change; a key that changes with the data is not a key.
- **Never an otto host id or an element name.** Those are otto's names, per
  lab and per project.
- **Never a location.** Sites, racks and slots drift, so they are data.

Use the name people already call the machine, usually its DNS hostname. If
you plan to move to NetBox later, use the names the NetBox devices will carry,
so that switching the backend touches no lab file
({doc}`adopting-an-inventory`). Renaming a key breaks every lab file that
references it.

`"inventory": null` and no `inventory` key at all both mean the entry is
inline. An empty string is an error:

```text
element 'test2' hosts[0] in lab 'unix': 'inventory' must name a key (a
non-empty string) or an inventory and a key, {"name": "<inventory>", "key":
"<key>"}, got ''
```

The `{"name": ..., "key": ...}` form is a **qualified reference** to a named
inventory; see [Named inventories](#named-inventories).

## Record fields

A record holds any subset of these fields. Each name is the name of the host
field it fills, one for one.

| Field | Type | Default | Notes |
| ----- | ---- | ------- | ----- |
| `ip` | string | required | The management address. Every record must carry it. It takes what a host's `ip` takes ({ref}`host-ip-field`). |
| `interfaces` | object | `{}` | Test-network interfaces, `{"eth2": {"ip": ..., "subnet": ...}}`. A bare string is shorthand for `{"ip": ...}`. |
| `creds` | array of objects | `[]` | `{"login": ..., "password": ...}` entries, optionally with a route. The middle credentials layer: the lab file overrides it, and it overrides the creds store ({ref}`credentials-layered`). |
| `hw_version` | string | none | Hardware version. |
| `sw_version` | string | none | The version the device is **meant** to run. It is a declaration, never an observation: what otto finds on the device is never written back to the record. |
| `os_name` | string | none | Free-form operating system name. `os_type` stays in the lab file, because its value selects the host class. |
| `os_version` | string | none | Operating system version. |
| `board` | string | none | The named type of the board. |
| `site` | integer or string | none | The site the machine is installed at. A string of digits (`"3"`) reads as the integer `3`. |
| `rack` | integer or string | none | The rack within the site, read the same way as `site`. |
| `shelf` | integer | none | Shelf or rack position. Zero or greater. |
| `slot` | integer | none | Physical slot number. Zero or greater. |
| `is_virtual` | boolean | `false` | `true` for a virtual machine or an emulator. |
| `element_id` | integer | none | Checked against the element's `id`, never filled. Name it in `supplies` to turn the check on. Zero or greater. |
| `groups` | array of strings | `[]` | Memberships such as a role, a tag or a group (`["edge", "pod-7"]`). Lab templates select machines by them; they are never copied onto a host. Every entry must be a string. |
| `labels` | object | `{}` | Facts about the instance the machine belongs to (`{"pod": "007", "vlan": 12}`). Each value is a string or an integer, kept as written: `"007"` stays a string. A boolean, a fractional number, an array or an object is refused. Never copied onto a host. |
| `extra` | object | `{}` | Free-form data otto never reads. It reaches the host as `host.inventory_ref.extra`. |

An unknown field name is refused, naming the key. Keys that start with `_`
are comments and are ignored.

`element_id`, `extra`, `groups` and `labels` are outside the `supplies`
rule: a record may carry any of them, whatever the deployment declares.

`groups` and `labels` describe the machine for lab templates: a template
selects machines by them and substitutes them into a layout. No host field
has these names, and they are never copied onto a host. Only a JSON record can
state them today; the NetBox backend does not yet map NetBox roles, tags or
custom fields to `groups` or `labels`.

You can check a record in Python with `InventoryRecord.model_validate`, the
same validation the backends apply. `InventoryRecord` has no public
constructor, so always build one this way:

```{doctest}
>>> from otto.models import InventoryRecord
>>> record = InventoryRecord.model_validate({
...     "ip": "10.10.200.11",
...     "interfaces": {"eth2": "192.168.1.11"},
...     "site": "3",
...     "rack": "b4",
...     "labels": {"pod": "007"},
...     "_note": "comment keys are ignored",
... })
>>> record.interfaces["eth2"].ip
'192.168.1.11'
>>> record.site, record.rack, record.labels
(3, 'b4', {'pod': '007'})
>>> record.is_virtual
False
```

An unknown field fails validation:

```{doctest}
>>> from pydantic import ValidationError
>>> from otto.models import InventoryRecord
>>> try:
...     InventoryRecord.model_validate({"ip": "10.0.0.1", "hostname": "edge-17"})
... except ValidationError as e:
...     print(e.errors()[0]["type"], e.errors()[0]["loc"])
extra_forbidden ('hostname',)
```

```{important}
**A referenced Unix host's probe pin (BusyBox included) goes in the lab file,
beside `inventory`, never in the record:** paste what
`otto --lab <lab> host <id> probe` prints into that host entry. Unpinned, each
otto command that needs its userland probes it again. {doc}`lab/probing-hosts`
shows what the pin looks like and where it goes.
```

## Configuration

You usually declare an inventory **once per user**, in otto's user-level
settings file, `~/.otto/settings.toml`. A project may also declare one in its
own `.otto/settings.toml`, which overrides the user file for that project
([Resolution order](#resolution-order)).

```{note}
`~/.otto/settings.toml` is a file you create yourself: otto does not create
it, and `otto init` does not scaffold it. `OTTO_HOME` moves otto's home
directory, and this file with it. See
[The workspace home](../cli/workspace-home.md).
```

### The `[inventory]` table

The same table works in both files. Otto owns two of its keys; every other key
belongs to the backend that `backend` selects, and is checked by that
backend's settings model.

| Key | Type | Default | Description |
| --- | ---- | ------- | ----------- |
| `backend` | string | required | The name of a registered inventory backend: `"json"`, `"netbox"`, or a name an `init` module registers ([Writing your own backend](#writing-your-own-backend)). |
| `cache_ttl` | string | `"24h"` | How long a snapshot of a remote inventory stays fresh: `"0"`, or `<n>m`, `<n>h` or `<n>d`. Only backends that use the snapshot cache read it ([Caching remote inventories](#caching-remote-inventories)). |
| other keys | | | The backend's own settings: [the json backend](#the-json-backend) takes `path`, `supplies` and `import_paths`; [the NetBox backend](#the-netbox-backend) takes `url`, `token_env`, `filter` and the rest. |

An unknown key fails with the backend's own message, naming the settings file:

```text
Inventory unavailable: inventory backend 'json' (registered by
otto.inventory.registry; configured in /home/me/.otto/settings.toml): parse
failed: url: Extra inputs are not permitted [type=extra_forbidden]
```

A complete user settings file for each built-in backend:

::::{md-tab-set}
:::{md-tab-item} json

```toml
[inventory]
backend = "json"
path = "~/lab/inventory.json"          # "~" expands; a relative path anchors to ~/.otto
supplies = ["ip", "interfaces", "site", "rack"]

[creds]
backend = "json"
path = "~/.otto/creds.json"            # the creds store; optional
```

:::
:::{md-tab-item} netbox

```toml
[inventory]
backend = "netbox"
url = "https://netbox.example"
token_env = "NETBOX_TOKEN"                      # the token itself never sits in a file
filter = { site = "lab-a", status = "active" }  # any NetBox device filter
custom_fields = { sw_version = "sw_version" }   # optional: map a custom field
cache_ttl = "12h"

[creds]
backend = "json"
path = "~/.otto/creds.json"            # NetBox holds no credentials
```

:::
::::

### `[creds]`

The creds store is declared the same way, in the same two files, and is
resolved on its own: a project may override `[inventory]` alone and inherit
the user file's `[creds]`, or the reverse.

| Key | Type | Default | Description |
| --- | ---- | ------- | ----------- |
| `backend` | string | required | The name of a registered creds store. Otto ships `"json"`; an `init` module may register more ({doc}`../extend/creds-backends`). |
| `path` | path | required (`json`) | The `json` store's file. `~` expands; a relative path anchors like every settings path ([Paths](#paths)). The `json` store takes no other key. |

A third-party store takes whatever its settings model declares. When more
than one active project declares `[creds]`, the tables must be identical once
defaults are filled in and paths anchored, as for `[inventory]`.

`creds_file`, a key that used to live under `[inventory]`, has been removed.
A settings file that still carries it fails with this message:

```text
creds_file has moved: declare [creds] backend = "json" / path = "<the same
path>" beside [inventory]
```

Move the path into a `[creds]` table with `backend = "json"`; the creds file
itself needs no change.

(named-inventories)=

### Named inventories

A project may declare several inventories, each under a name, as an array of
`[[inventories]]` tables in its `.otto/settings.toml`. Your user file
`~/.otto/settings.toml` may declare them too
([Field reference](settings.md#field-reference),
[User-level settings](settings.md#user-level-settings)):

```toml
[[inventories]]
name = "physical"
backend = "netbox"
url = "https://netbox.example"

[[inventories]]
name = "virtual"
backend = "json"
path = "lab_data/virtual.json"

[[inventories]]
name = "fixtures"
backend = "json"
path = "lab_data/inventory.json"
```

An entry reserves four keys. Every other key belongs to the backend, as under
`[inventory]`; `creds_file` is just another backend key here.

| Key | Type | Default | Description |
| --- | ---- | ------- | ----------- |
| `name` | string | required | The inventory's name, non-empty and shared by the whole process. `"default"` stands in for `[inventory]`. |
| `backend` | string | required | As under `[inventory]`. |
| `cache_ttl` | string | `"24h"` | As under `[inventory]`. |
| `creds` | table | none | This inventory's own creds store, written as an `[inventories.creds]` sub-table with the same keys as `[creds]`. |

A host entry reads a named inventory only through a **qualified reference**,
which names it:

```json
{"inventory": {"name": "physical", "key": "edge-17"}, "os_type": "unix"}
```

The rules for names:

- **Names are shared by the whole process.** Every active project and the
  user file share one list of names. Two active projects that declare the same
  name must declare it the same way: the same backend, the same parsed
  settings (defaults filled in, paths anchored), the same `cache_ttl` and the
  same creds store (both without a `creds` sub-table, or both with the same
  store). Otherwise otto fails at startup, naming both settings files and the
  entry. A name a project declares wins over the same name in the user file;
  a name only the user file declares comes from there.
- **`default` is the inventory a bare reference reads.** A bare
  `"inventory": "edge-17"` resolves through the inventory named `default`,
  which [Resolution order](#resolution-order) builds from `[inventory]` and
  `[creds]`. An `[[inventories]]` entry named `default` takes the place of an
  `[inventory]` table, so one file may declare `default` one way or the other,
  never both. A configuration with no `[[inventories]]` works exactly as
  before.
- **A creds store belongs to one inventory.** An entry's
  `[inventories.creds]` sub-table is that entry's store alone. `[creds]`
  belongs to `default` only; a store is never shared with another inventory
  implicitly.
- **A project with named inventories must bind `default` itself to use
  `[creds]` or bare references.** To bind `default` means the project's own
  file declares it, by keeping its `[inventory]` table or by an entry named
  `default`.

The last rule closes two traps. Without it, a project that declares
`[[inventories]]` and a `[creds]` table could hand those credentials to
whatever `default` the process ends up with (possibly your personal
inventory) while the named inventory loses them; otto refuses that
configuration at startup. Move the table into the entry that owns it:

```toml
[[inventories]]
name = "physical"
backend = "json"
path = "lab_data/physical.json"

[inventories.creds]
backend = "json"
path = "lab_data/creds.json"
```

Likewise, when a project moves its `[inventory]` into an entry named
`physical` while your user file still declares a personal `[inventory]`, its
old bare references would quietly resolve against your personal machines. So
in a project that declares `[[inventories]]` without binding `default`, every
bare reference fails with one error that quotes the qualified form to write
instead. A qualified `{"name": "default", "key": ...}` reference is always
allowed.

**A lab source is not an inventory**
({ref}`Host sources <sources-are-not-inventories>`). A source's host entry
*references* an inventory; the two are declared, named and resolved
separately, which is why the qualified reference's field is `name` and never
`source`.

(inventory-resolution-order)=

### Resolution order

Otto finds `default`, the inventory bare references read, by taking the first
match:

1. `[inventory]` in an **active project's** `.otto/settings.toml`. This is the
   per-project override. An `[[inventories]]` entry named `default` counts as
   that file's `[inventory]`.
2. `[inventory]` in `~/.otto/settings.toml`, or its entry named `default`.
3. Nothing. Inline hosts work as always; a referenced host fails with an
   error naming **both** places the inventory could have been declared.

`[creds]` is found the same way, on its own (a `default` entry's `creds`
sub-table counts as that file's `[creds]`). Every other name follows the same
order: the active projects that declare it, else the user file.

There is no automatic discovery: an inventory is always declared, in one of
exactly two files, and a process has exactly one inventory of each name. An
empty `[inventory]` table declares nothing, so otto moves on to the user file.

When more than one active project declares `[inventory]`, the tables must be
**identical**: the same backend, the same parsed settings (defaults filled
in, paths anchored), **and** the same `cache_ttl`. The `[creds]` tables are
compared with each other the same way. Otherwise otto fails at startup,
naming both settings files.

```{note}
Run in an active project, the doctor (`otto init`) finds `default` and
`[creds]` the same way, across every active project
({ref}`what the doctor checks <doctor-default-inventory>`), so a disagreement
between two projects fails the doctor in each of them, with the same message
otto gives at startup.
```

### Paths

A relative `path` under `[inventory]`, `[creds]` or an `[[inventories]]`
entry anchors to the directory of the settings file that declared it: the
**project root** (the directory holding `.otto/`) for a project file,
`~/.otto` for the user file. `~` expands, and an absolute path is used as
written. This is the rule every otto settings path follows; see
[Path resolution](settings.md#path-resolution).

| Declared in | You write | Otto reads |
| ----------- | --------- | ---------- |
| `/src/my_project/.otto/settings.toml` | `path = "lab_data/inventory.json"` | `/src/my_project/lab_data/inventory.json` |
| `~/.otto/settings.toml` | `path = "creds.json"` | `~/.otto/creds.json` |
| either | `path = "~/lab/inventory.json"` | `~/lab/inventory.json` |
| either | `path = "/srv/lab/inventory.json"` | `/srv/lab/inventory.json` |

### The scaffolded tables

Unless run with `--inline-hosts`, `otto init` writes live `[inventory]` and
`[creds]` tables into a new `.otto/settings.toml`, pointing at
`lab_data/inventory.json` and `lab_data/creds.json`:

```toml
[inventory]
backend = "json"
path = "lab_data/inventory.json"
supplies = ["ip"]

[creds]
backend = "json"
path = "lab_data/creds.json"
```

A new project therefore starts in the three-file layout, and you grow
`supplies` as the inventory takes over more fields. With `--inline-hosts`,
`otto init` writes one `lab.json` and leaves both tables commented out.

The user file is still where a shared inventory lives. Once you have one,
delete the project's tables, or keep them as this project's override. Keep
`[creds]` only while the project binds `default`: once it declares
`[[inventories]]`, a `[creds]` table without `[inventory]` (or an entry named
`default`) beside it is refused ([Named inventories](#named-inventories)).

Two active projects that both keep their scaffolded tables fail at startup,
naming both files. The tables are compared with their paths anchored, and
each project's `lab_data/inventory.json` anchors to its own root, so the paths
never match. Move the tables to `~/.otto/settings.toml`, or delete one
project's.

## Registered backends

A backend reads an inventory from one kind of place. Otto ships two, and an
`init` module can register more:

| Backend | Reads | Snapshot cache | Credentials |
| ------- | ----- | -------------- | ----------- |
| `json` | A JSON file, or a Jsonnet file that renders one. | Never: the file is the snapshot. | In records, when `supplies` allows them, and in a `[creds]` store. |
| `netbox` | Devices, and optionally virtual machines, from a NetBox instance. | Yes, governed by `cache_ttl`. | Only from a `[creds]` store; NetBox holds none. |

The creds store has one built-in backend, `json`.

## The json backend

A json inventory is a JSON object that maps each key to its record. Nothing
in it is otto-specific:

```json
{
  "$schema": "~/.otto/schemas/inventory.schema.json",
  "_note": "keys are the device names NetBox will carry; never rename a key",
  "carrot-b1": {
    "ip": "10.10.200.11",
    "interfaces": { "eth2": { "ip": "192.168.1.11", "subnet": "192.168.1.0/24" } },
    "site": "hq", "rack": 3, "shelf": 2, "slot": 1,
    "board": "cx-4", "sw_version": "4.2",
    "extra": { "asset_tag": "A-1042" }
  }
}
```

Its settings, under `[inventory]` or an `[[inventories]]` entry:

| Key | Type | Default | Description |
| --- | ---- | ------- | ----------- |
| `path` | path | required | The inventory file: a `.json` file, or a `.jsonnet` file that renders one ([A Jsonnet inventory file](#a-jsonnet-inventory-file)). An empty string is refused. |
| `supplies` | array of strings | every fillable field | The record fields this inventory owns. Must include `"ip"`. |
| `import_paths` | array of paths | `[]` | The directories a `.jsonnet` file's imports resolve under, in order. Ignored for a `.json` file. |

Any other key is an error naming it.

The rules for the file:

- `$schema` and `_`-prefixed top-level keys are comments. Every other key is
  an inventory key, and its value must be a valid record; an error names the
  key and the field.
- `supplies` lists record field names. Leave it out and the inventory owns
  every fillable field: `board`, `creds`, `hw_version`, `interfaces`, `ip`,
  `is_virtual`, `os_name`, `os_version`, `rack`, `shelf`, `site`, `slot` and
  `sw_version`. You may also list `element_id` to turn on its check. A name
  that is not a record field, or a list without `"ip"`, is refused:

  ```text
  supplies must include 'ip': a reference that yields no address is pointless
  ```

- A record that carries a field **outside** `supplies` is an error, naming the
  key and the field. The file must not hold what the deployment says the lab
  files hold. This includes `creds`: a record may carry `creds` only when
  `supplies` lists it (or is left out).

  ```text
  /home/me/lab/inventory.json: key 'test1': 'sw_version' is not in this
  inventory's supplies ['board', 'interfaces', 'ip', 'is_virtual', 'os_name',
  'rack', 'shelf', 'site'] — the lab file owns it; remove it from the record
  ```

- The file is read once per process, on the first lookup, and kept in memory.
  A lab that references no key never opens it.
- The inventory's label, which otto prints in messages, is `json:<path>`.
  Shell completion notices a change through the file's resolved path, its
  modification time and its size.
- The file is never cached in a snapshot: it already is one.

`otto init` generates `inventory.schema.json` beside `lab.schema.json`, so an
editor can check this file as you type it; the editor setup is in
{doc}`../cli/schema/editors`.

You can apply the same parsing in Python, for example in a test that checks
your inventory file before a change is merged:

```{doctest}
>>> from otto.inventory import InventoryError, check_supplies, parse_inventory_document
>>> supplies = check_supplies(["ip", "site"])
>>> records = parse_inventory_document(
...     data={"$schema": "inventory.schema.json", "edge-17": {"ip": "10.0.0.17", "site": "lab-a"}},
...     source="inventory.json",
...     supplies=supplies,
... )
>>> records["edge-17"].site
'lab-a'
>>> try:
...     parse_inventory_document(
...         data={"edge-18": {"ip": "10.0.0.18", "sw_version": "4.2"}},
...         source="inventory.json",
...         supplies=supplies,
...     )
... except InventoryError as e:
...     print(str(e).split(" — ")[0])
inventory.json: key 'edge-18': 'sw_version' is not in this inventory's supplies ['ip', 'site']
```

### Declaring instances: the `otto.inventory.v2` document

An **instance** is a set of keys that belong together, such as the machines
of one test rig. Lab templates read instances to decide which labs and
elements to generate ({doc}`lab/templating`). A json inventory declares
instances in a second document format, selected by a top-level `"$format"`
marker:

```json
{
  "$schema": "~/.otto/schemas/inventory.schema.json",
  "$format": "otto.inventory.v2",
  "records": {
    "edge-17": { "ip": "10.0.0.17", "groups": ["dut"] },
    "ixia-9": { "ip": "10.0.0.90" }
  },
  "instances": {
    "rig-7": { "roles": { "dut": ["edge-17"], "tgen": ["ixia-9"] } },
    "rig-8": { "members": ["edge-18", "ixia-10"] },
    "rig-9": {}
  }
}
```

- **Why a marker.** Every bare top-level name, including `instances` and
  `records`, is already a valid inventory key in the flat document, so otto
  never guesses the format from the keys. A document is a v2 document only
  when its `"$format"` value is a string. Without the marker the document is
  flat and keeps its meaning, so a flat file with a host named `$format`,
  `records` or `instances` reads exactly as before.
- **The v2 document.** `records` is the flat document's key-to-record map,
  with the same rules. `instances` maps an instance name to its instance.
  Both are optional. At the top level, `$schema` and `_`-prefixed keys are
  comments. Inside `records` and `instances`, and inside each instance, only
  `_`-prefixed keys are. Any other top-level key is an error, and so is any
  `$format` string other than `otto.inventory.v2`.
- **Roles and plain members.** `roles` maps a role name to the keys that play
  it (`rig-7`'s `dut` is `edge-17`). `members` lists keys that belong to the
  instance without a role. Each list is a set of non-empty keys, which otto
  sorts. Breaking either of these rules is an error naming the instance and
  the key:
  - a key appears at most once in one list;
  - a key in `members` plays no role, so it may not also appear in `roles`.

  One key may play several roles. Role names must be non-empty.
- **Members are this inventory's own keys.** A member needs no record in
  `records`. A rig whose machines have all been retired is still reported,
  which only an explicit list of instances can do.
- **Three outcomes.** A flat document declares no instances: the inventory
  does not support them. A v2 document without `instances` supports them and
  declares none. An instance with no members, like `rig-9`, is valid.

The same rules in Python, through the public `InventoryInstance` model:

```{doctest}
>>> from otto.models import InventoryInstance
>>> rig = InventoryInstance.model_validate({"roles": {"tgen": ["ixia-9"], "dut": ["edge-17"]}})
>>> rig.roles
{'dut': ['edge-17'], 'tgen': ['ixia-9']}
>>> rig.all_members()
['edge-17', 'ixia-9']
```

A backend of your own declares instances through the discovery method
{ref}`described for backend authors <inventory-discovery>`.

### A Jsonnet inventory file

A json inventory's `path` may name a `.jsonnet` file instead of a `.json`
one. Otto decides which it is from the path after resolving symbolic links, so
a symbolic link to a `.jsonnet` file is rendered whatever its own name. Otto
renders the file in memory and reads the JSON it produces exactly as it reads
a written file: flat or `otto.inventory.v2`, with the same `supplies` rule and
the same errors. The common case is a file that stands in for an inventory you
do not have yet, such as NetBox; the
{ref}`advanced templated-lab example <lab-templating-advanced>` uses two.

```toml
[[inventories]]
name = "physical"
backend = "json"
path = "inventories/physical.jsonnet"
import_paths = ["inventories/lib"]   # optional; none by default
```

A small file that generates one record per address:

```jsonnet
local hosts = { 'edge-17': '10.0.0.17', 'edge-18': '10.0.0.18' };
{
  [name]: { ip: hosts[name], groups: ['dut'] }
  for name in std.objectFields(hosts)
}
```

- **It takes no arguments.** The file renders to the document itself, never a
  function: an inventory belongs to no project, and two projects that declare
  the same inventory must read the same records.
- **`import_paths`** lists the directories its imports resolve under, in
  order. It defaults to none, so only `otto.libsonnet` is importable. Each
  entry is anchored like `path` ([Paths](#paths)). The rules are a lab
  template's ({ref}`Imports <lab-templating-imports>`): the file's own
  directory is not an import root, and no settings, inventory or credentials
  file is ever served to an import.
- **It is rendered once per inventory view**, on its first lookup, as a
  written file is read once; the next command renders it again. Shell
  completion notices a change through the metadata of the file, of every file
  its imports could resolve to, and of `otto.libsonnet`, without rendering.
- **A render failure is an inventory error** naming the file
  (`<path>: could not be rendered: <reason>`).

Moving from the stand-in to NetBox changes the entry's `backend` and its
settings ([The NetBox backend](#the-netbox-backend), and
{ref}`its virtual machines <netbox-virtual-machines>` for VMs). Lab files that
reference the inventory stay unchanged only if the stand-in's keys are the
names NetBox gives the devices, and its records state only what a NetBox
record carries. A NetBox record carries no `groups` or `labels` yet
([Record fields](#record-fields)), so a template that selects by them, as the
advanced templated-lab example's `inGroup('dut')` does, finds no members once
the inventory is NetBox.

(credentials-layered)=

## Credentials: the `[creds]` store and the layered merge

Credentials have a store of their own, keyed by the same inventory keys and
read by otto rather than by the inventory backend:

```json
{
  "$schema": "~/.otto/schemas/creds.schema.json",
  "carrot-b1": [
    { "login": "root", "password": "CHANGE_ME" },
    { "login": "test", "password": "Password1", "protocols": ["ftp"] }
  ]
}
```

- Each entry is the same `creds` object a lab file uses: `login` (required),
  `password`, the route fields `proxy`, `via` and `params`, and the scope
  field `protocols`.
  [Credentials and login proxies](host-sources.md#credentials-and-login-proxies)
  has the field reference. A login and `protocols` scope may not repeat under
  one key ({ref}`cred-protocols`).
- Keep the file outside every repository, or at mode `0600`. `otto init` warns
  when the file is readable by its group or by everyone, and when it is named
  in settings but missing.
- Otto reads the store on the first lookup, so a lab with no referenced host
  never opens it. A key the store does not hold is not an error: it is an
  empty list, and whether a Unix host without credentials is a problem is
  decided by the host itself, after the merge.

Configuring `[creds]` makes the inventory supply `creds`, and `otto inventory
lookup` lists `creds` among the supplied fields. With the `json` backend, a
record may still carry `creds` of its own only when `supplies` lists `creds`
or is left out. The merge described in [Three files, one key, one
order](#three-files-one-key-one-order) then runs twice:

1. **Store, then record.** The record's `creds`, if it states any, are layered
   over the store's by identity (the login plus its `protocols` scope). The
   record overrides the store's fields for the logins it names.
2. **Record, then lab file.** The host entry's own `creds`, if any, are
   layered over that result the same way, and the lab file's order becomes the
   list's order.

A worked case. The store has `vagrant` and `test` with passwords, the record
has no credentials, and the lab file lists `vagrant`, `test` and a `root`
login reached through a proxy:

::::{md-tab-set}
:::{md-tab-item} creds.json (lowest)

```json
{
    "test1": [
        {"login": "vagrant", "password": "vagrant"},
        {"login": "test", "password": "Password1"}
    ]
}
```

:::
:::{md-tab-item} lab.json host entry (highest)

```json
{
    "inventory": "test1",
    "os_type": "unix",
    "creds": [
        {"login": "vagrant"},
        {"login": "test"},
        {"login": "root", "proxy": "sudo-root", "via": "vagrant"}
    ]
}
```

:::
::::

The host ends up with `vagrant` (password `vagrant`), then `test` (password
`Password1`), then `root` through the `sudo-root` proxy. The two login-only
entries fix the order; the third adds a route no store could know. Had the lab
file listed only the `root` entry, `root` would have come first and become the
default login.

`merge_creds` is the function otto combines two layers with, so you can try a
merge in Python:

```{doctest}
>>> from otto.inventory import merge_creds
>>> store = [{"login": "vagrant", "password": "vagrant"}, {"login": "test", "password": "Password1"}]
>>> lab_file = [{"login": "vagrant"}, {"login": "test"},
...             {"login": "root", "proxy": "sudo-root", "via": "vagrant"}]
>>> for cred in merge_creds(lower=store, higher=lab_file):
...     print(cred)
{'login': 'vagrant', 'password': 'vagrant'}
{'login': 'test', 'password': 'Password1'}
{'login': 'root', 'proxy': 'sudo-root', 'via': 'vagrant'}
```

The scope is part of the identity, never a field the layers combine: a store
entry `admin` scoped to `ftp` overlays only a lab entry with the same login
and scope, and sits beside an unscoped `admin` as a second entry
({ref}`cred-protocols`).

The merge itself raises two errors, each naming the layer and the inventory
key: an entry whose login and scope repeat within one layer, and an entry with
no `login`. A combined entry that breaks the cred rules (`via` or `params`
without `proxy`) is caught when that entry is next validated. At the
store-to-record step the error names the inventory key and both layers; at the
record-to-lab-file step it comes from the host, naming the lab file, the
element, the host and the cred. A `proxy` that no loaded `init` module
registers fails the same way, naming the cred.

Other stores plug into the same place: {doc}`../extend/creds-backends`
describes the interface and the conformance helper. NetBox holds no
credentials, so a NetBox inventory is always paired with a `[creds]` store,
and moving from a json inventory to NetBox moves no credentials at all.

## The NetBox backend

NetBox needs only three things: a device for each referenced host whose
`name` is its inventory key, an address that `ip_source` can read, and a
read-only API token. A host that NetBox models as a **virtual machine** can be
referenced too, once you set `virtual_machines = true`
({ref}`netbox-virtual-machines`).

| Key | Type | Default | Description |
| --- | ---- | ------- | ----------- |
| `url` | string | required | Base URL of the instance. A trailing slash is removed, so two spellings are one inventory. |
| `token_env` | string | `"NETBOX_TOKEN"` | The name of the environment variable that holds the API token. The token itself never sits in a settings file. |
| `filter` | table | none | A NetBox device filter, passed through unchanged (`{ site = "lab-a" }`). No filter means every device. |
| `virtual_machines` | boolean | `false` | Also read NetBox virtual machines. When off, otto never queries NetBox's virtualization API, so a token that can read only devices keeps working. |
| `vm_filter` | table | none | A virtual machine filter, passed through as `filter` is for devices (`{ cluster = "lab-vms" }`). No filter means every virtual machine. Setting it without `virtual_machines = true` is an error. |
| `ip_source` | string | `"primary_ip4"` | Where a device's management address comes from: `"primary_ip4"`, `"oob_ip"`, or `"cf:<custom field>"`. |
| `vm_ip_source` | string | `"primary_ip4"` | Where a virtual machine's address comes from: `"primary_ip4"` or `"cf:<custom field>"`. NetBox has no out-of-band address on a virtual machine, so `"oob_ip"` is refused. Setting it to anything but the default without `virtual_machines = true` is an error. |
| `custom_fields` | table | none | Record field to NetBox custom field name. Each mapped field joins `supplies`. |
| `extra_custom_fields` | array of strings | none | Custom field names to carry through, unread, in `extra`. They are not record fields and never join `supplies`. |
| `timeout` | number | `30` | Seconds one request to NetBox may take. Must be positive. It bounds an instance that has become unreachable; without it the operating system's TCP connect timeout (around two minutes) does, and it does so **before** a stale snapshot can be served. |

The `netbox` backend takes no `max_stale` setting
([When an expired snapshot is served](#when-an-expired-snapshot-is-served)).

Some typical tables:

::::{md-tab-set}
:::{md-tab-item} Primary address

```toml
[inventory]
backend = "netbox"
url = "https://netbox.example"
filter = { site = "lab-a", status = "active" }
```

:::
:::{md-tab-item} Out-of-band address

```toml
[inventory]
backend = "netbox"
url = "https://netbox.example"
filter = { role = "lab-dut" }
ip_source = "oob_ip"
timeout = 10
```

:::
:::{md-tab-item} Custom fields

```toml
[inventory]
backend = "netbox"
url = "https://netbox.example"
token_env = "LAB_NETBOX_TOKEN"
filter = { tenant = "qa" }
ip_source = "cf:mgmt_address"
custom_fields = { sw_version = "sw_version", slot = "slot_number" }
extra_custom_fields = ["owner"]
```

:::
::::

Otto checks the NetBox instance's certificate against the **operating
system's certificate store** (the same trust a browser on that machine has)
and nothing else: there is no key for a certificate bundle and no way to turn
verification off. An inventory error ending in `SSLError: …` therefore means
the operating system does not trust the instance. Install your organization's
CA (or, for a self-signed instance, its own certificate) in the system store
with the steps in step 2 of {doc}`../cli/monitor/tls-certificates`, and the
error goes away with no settings change. On Linux without root access, set
`SSL_CERT_FILE` to the certificate (or `SSL_CERT_DIR` to a hashed directory);
these are OpenSSL's own overrides, which `curl`, `git` and otto all honor. On
macOS the platform store is the only source, so the CA must be
installed there.

Otto reads the token at the **first fetch**, not when it builds the
inventory. A project with a NetBox table can therefore still run every
command that does not need the inventory, and a lab with no referenced host
never contacts NetBox. A missing variable fails the first fetch:

```text
netbox inventory https://netbox.example: environment variable 'NETBOX_TOKEN'
is not set (the API token never sits in a settings file)
```

### The mapping

How record fields map to NetBox device fields (a virtual machine maps the same
way, without `rack`, `shelf` and `board`; {ref}`netbox-virtual-machines` lists
the differences):

| Record field | NetBox device |
| ------------ | ------------- |
| the key | `name` |
| `ip` | the address at `ip_source`, with the prefix length removed; a value that is not an address ({ref}`host-ip-field`) fails the fetch, naming the device and the `ip_source` |
| `site` | `site.name` |
| `rack` | `rack.name` (absent when the device is not racked) |
| `shelf` | the integer part of `position`, which NetBox returns as a string and which may be a half-unit value such as `"3.5"` |
| `board` | `device_type.model` |
| `os_name` | `platform.name` |
| `is_virtual` | `false` for devices, `true` for virtual machines (`virtual_machines = true`) |
| `extra` | `id`, `serial`, `asset_tag`, `status`, `tags` (names), plus any `extra_custom_fields` |
| `slot`, `hw_version`, `sw_version`, `os_version`, `element_id` | **only if mapped** in `custom_fields`; otherwise the lab file carries them |
| `interfaces` | not populated: this backend reads devices, not their interfaces |

So `supplies` for a NetBox inventory is `ip`, `site`, `rack`, `shelf`,
`board`, `os_name` and `is_virtual`, **plus exactly the custom fields you
map**. Mapping one is how you move a field from the lab files into NetBox;
after that, `otto init` flags every lab file that still states it inline.

### Custom fields

An instance full of custom fields is harmless: the backend reads exactly the
ones `custom_fields` maps and ignores the rest, so nothing reaches a record by
accident.

- Any record field may be mapped **except** `ip`, `creds` and `interfaces`.
  `ip` has `ip_source`, credentials come from the `[creds]` store or the lab
  file, and `interfaces` is a structure no custom field holds.
- A mapped field of the wrong NetBox type (`element_id` mapped to a text
  field) fails the record's validation, naming the device and the field.
- `extra_custom_fields` must be an **array**, and may not name `id`, `serial`,
  `asset_tag`, `status` or `tags`: the backend already puts those in `extra`
  from the device itself. With `virtual_machines = true`, `cluster` is taken
  too.

(netbox-virtual-machines)=
### Virtual machines

If your team models lab machines as NetBox virtual machines, turn them on
next to the devices:

```toml
[inventory]
backend = "netbox"
url = "https://netbox.example"
filter = { site = "lab-a" }            # devices
ip_source = "oob_ip"                   # devices are managed out of band
virtual_machines = true
vm_filter = { cluster = "lab-vms" }    # virtual machines
vm_ip_source = "primary_ip4"           # the default; a VM has no oob_ip
```

Each virtual machine becomes a record keyed by its `name`, mapped as a device
is, with these differences:

| Record field | NetBox virtual machine |
| ------------ | ---------------------- |
| `ip` | the address at `vm_ip_source`, read as a device's is read at `ip_source` |
| `site` | `site.name`, when the virtual machine has a site |
| `os_name` | `platform.name`, when it has a platform |
| `rack`, `shelf`, `board` | not populated: a virtual machine has no rack, position or device type |
| `is_virtual` | `true`, always |
| `extra` | `id`, `cluster` (the cluster's name), `status`, `tags` (names), plus any `extra_custom_fields` |

Custom field mappings apply to virtual machines unchanged, with one
exception: a mapped `is_virtual` applies to devices only (an emulator modeled
as a device can say it is virtual), because a virtual machine is virtual
whatever a custom field says. A virtual machine with no name, or no address at
`vm_ip_source`, is skipped as a device is, and `otto inventory list` reports
it as a virtual machine.

Devices and virtual machines share **one** set of keys. A device and a
virtual machine with the same name fail the fetch, naming both:

```text
netbox inventory https://netbox.example: duplicate name 'edge-17' (device id 3 and virtual machine id 7)
```

Rename one of them in NetBox, or narrow `filter` or `vm_filter` so that only
one is selected.

Both listings share one connection, so `timeout`, certificate checks and error
reporting are the same for both. A token that cannot read virtual machines
fails the fetch with an inventory error that says which listing failed:

```text
netbox inventory https://netbox.example: listing virtual machines: RequestError: …
```

### What a fetch skips, and what fails

Otto fetches the whole filtered set once, on first use, keyed by device name
(and virtual machine name, with `virtual_machines = true`); every lookup after
that is answered from memory.

- A device with **no name** is skipped.
- A device with **no address** at `ip_source` is skipped.

Both are left out of the inventory's keys, and `otto inventory list` reports
how many of each the fetch passed over, so a device "missing from otto" shows
as selected and skipped rather than never seen. Looking up a device without
an address by name says exactly that, naming the device and the `ip_source`.

A filter that trims NetBox's list output (`fields`, `omit`, `brief`) still
works. When the list leaves out a field otto reads, otto reads that object
from its detail page instead: one extra request per object, inside the same
fetch. Everything otto takes from that object, its name included, then comes
from the detail page alone (when it is found by `id`), so an object renamed or
corrected since the listing is read as it is now. Otto finds the detail page
by the object's `id`, or by its `url` when a `fields` projection left out
`id`; a projection that keeps neither fails the fetch, naming the object and
the field. Loaded by `url`, the object keeps any value the list returned that
its detail page omits. A full list response costs no extra request, and
neither does an object the list already shows will be skipped: one returned
with no name, or with an empty address. A field the detail page lacks fails
the fetch, naming the object and the field, except for those two: no name
means unnamed and no address field means no address, even when the list
returned one.

Two devices with the same name in the filtered set is an error naming both
device ids. Connection, TLS, authentication and API failures all raise a
single inventory error naming the URL, never a raw traceback from the HTTP
client.

## Caching remote inventories

Otto keeps a **snapshot** (a local copy) of a remote inventory, so an
ordinary command does not have to contact the remote service. A backend is
wrapped in the snapshot cache when all three of these are true: its
registration declares `snapshot_cache=True`, `cache_ttl` is greater than zero,
and its `fingerprint()` returns `None` (the backend's own statement that it
cannot tell when its data changed). The registration decides, not the
backend's name: the built-in `json` backend declares `snapshot_cache=False`,
NetBox declares `True` and never reports a fingerprint, and a third-party
backend that returns a fingerprint string opts out
({doc}`../extend/inventory-backends`).

- **`cache_ttl`** is `"0"`, or `<n>m`, `<n>h` or `<n>d`: no fractions, no
  spaces, no leading zeros, no other units. The default is `"24h"`. `"0"`
  means every process fetches, as an uncached backend does. A bad value is
  refused when the settings are read:

  ```text
  cache_ttl must be '0' or <n>m / <n>h / <n>d, got '1.5h'
  ```

- **Where.** `<otto home>/inventory-cache/`, which is
  `~/.otto/inventory-cache/` unless `OTTO_HOME` says otherwise. There is one
  snapshot per distinct inventory configuration (the backend's parsed table,
  defaults filled in, plus `cache_ttl`), named after a hash of it. A setting
  added in a newer otto, such as NetBox's `virtual_machines`, is left out of
  the hash while it holds its default, so a table written before it keeps its
  snapshot. The snapshot is written completely or not at all, at mode `0600`,
  with a small `.meta.json` file beside it. Two projects whose tables parse to
  the same configuration share one snapshot. `otto inventory refresh` prints
  the snapshot's full path, so you do not have to work out the hash.
- **Fresh.** A snapshot younger than `cache_ttl` is used **without contacting
  the backend**: an ordinary command costs one file read. An older snapshot
  triggers a fetch, and the snapshot is rewritten.
- **A failed fetch with a snapshot on disk.** Whether the old snapshot is used
  depends on the error the backend raised (see the next section). When it is
  used, a warning names its age and its fetch time in UTC; when it is refused,
  the error names them instead. With no readable snapshot at all, the failure
  is the error, as it would be without a cache.
- **A snapshot is a flat inventory document**, the same format `otto
  inventory export` writes. You can copy one out of `inventory-cache/` and
  point a `json` inventory at it.

```{note}
**Upgrading.** The snapshot name comes from the backend's normalized
configuration and `cache_ttl`, so every snapshot from an older otto misses once
and is fetched again. The old snapshot files stay in `inventory-cache/`;
delete them whenever you like.
```

```{important}
The `otto inventory` read commands print the stale-snapshot notice before
their own output. That includes `export`, whose file is then stale, and
`diff`, whose "no differences" then compares against a stale left side.
```

`otto inventory refresh` fetches unconditionally, whatever the TTL says, and
reports the replaced snapshot's timestamp in **your local time** with its age.
Run against an inventory that has no snapshot (a `json` one, or a remote one
with `cache_ttl = "0"`), it exits with status 1 and says which of the two it
is, so `otto inventory refresh && …` does not continue as though a fetch had
happened:

```console
$ otto inventory refresh
inventory json:/home/me/lab/inventory.json is not cached — nothing to refresh: the json backend reads its file on every command, so there is no snapshot to replace
$ echo $?
1
```

### When an expired snapshot is served

A backend reports a failed fetch with one of three errors, and the error
decides whether the snapshot on disk may stand in for the fetch:

| The backend raised | The snapshot is used |
| ------------------ | -------------------- |
| {class}`~otto.inventory.InventoryError` (a plain one) | At any age, with a warning. The built-in NetBox backend raises only this, so a NetBox table takes no `max_stale`. |
| {class}`~otto.inventory.InventoryUnreachableError` (a temporary outage) | Only when the backend's `max_stale` is set and the snapshot's age is at most `max_stale`, with a warning. Otherwise the fetch fails with an `InventoryUnreachableError` naming the snapshot and its age. |
| {class}`~otto.inventory.InventoryDataError` (bad data from the source) | Never. The fetch fails with an `InventoryDataError` naming the snapshot and its age. |

**`max_stale`** is a setting of a backend that raises
`InventoryUnreachableError`, written beside its other keys, in the
`cache_ttl` format (`"48h"`, `"2d"`). It has no default, so by default an
unreachable backend's expired snapshot is never used. `max_stale = "0"` means
the same as leaving it unset (unlike `cache_ttl = "0"`, which turns caching
off). Five things to know:

- It only applies after a **failed** refresh. A fresh snapshot, younger than
  `cache_ttl`, is used without a fetch whatever `max_stale` says.
- It counts the snapshot's **total** age since it was fetched, not the time
  past `cache_ttl`. With `cache_ttl = "24h"` and `max_stale = "48h"`, a
  snapshot fetched 30 hours ago is used during an outage, one fetched 49 hours
  ago is not, and one exactly 48 hours old still is.
- It is a policy, not part of the snapshot's identity, so raising it during an
  outage uses the snapshot you already have rather than looking for a new one.
  Two declarations of one inventory must still agree on it.
- The age is measured when the fetch gives up, so a slow timeout cannot serve
  a snapshot that passed `max_stale` while otto waited. The warning and the
  refusal name the command that refreshes this inventory:
  `otto inventory refresh --inventory physical` for a named one.
- Each backend decides which keys it takes: check its documentation for
  `max_stale`.

## What the doctor checks

`otto init` in a project checks every host entry the way the loader will,
against the inventories that project would use. Problems fail the run (exit
status 1); warnings never change the exit status. The inventory that answered
is printed once, below the area table, so you can see which one it was:

```text
inventory: json:/home/me/lab/inventory.json
creds:     json:/home/me/lab/creds.json
```

The `creds` row appears when a store resolves.

The doctor checks every inventory the project uses, not only `default`
({ref}`named-inventories`):

(doctor-default-inventory)=

- `default` is the one commands use ({ref}`inventory-resolution-order`) when
  the project is active (named in `OTTOPATH`): the first active project that
  declares it, else the user file, with `[creds]` found the same way. So a
  project that declares no `[inventory]`, or only `[creds]`, passes when
  another project's inventory serves its references, and two active projects
  that declare different `[inventory]` tables fail the doctor in each of them,
  with the same message otto gives at startup. A project that is not active
  takes `default` from its own `[inventory]` (or its `[[inventories]]` entry
  named `default`), else from the user file.
- Each name the project's own settings file declares is built from that file
  alone, so `otto init` checks exactly what it just wrote.
- Any other name a lab file references, such as a `physical` another active
  project declares, comes from the active projects when the project is active.
  Each name is checked on its own: a disagreement about `default`, or about
  another name, never fails the name being checked. A project not yet in
  `OTTOPATH` takes such names from the user file's `[[inventories]]`.

Each inventory other than `default` that resolves gets its own row:

```text
inventory physical: json:/home/me/lab/physical.json
```

When the doctor checks more than `default`, every finding about one inventory
begins with that inventory's name, so two inventories with the same label are
told apart:

```text
physical: inventory 'json:/home/me/lab/hosts.json': 1 record(s) referenced by no lab file here: b …
```

A project that uses only `default` gets its findings with no name in front.

### Problems

- A reference to a key the inventory does not hold, naming the file, the
  element, the host index, the key and the inventory label (and the
  inventory's name, as above).
- A reference to an inventory name that is not configured, listing the names
  that are.
- A bare reference in a project that declares `[[inventories]]` without
  binding `default` itself, naming the qualified form to write instead. It is
  never counted as a reference to `default`.
- A referenced host when **no** inventory is configured, naming both places
  it could have been declared.
- A malformed reference: the empty string, or a value that is neither a
  string nor a `{"name": ..., "key": ...}` table.
- An inventory-owned field stated inline beside `inventory`. When an entry
  does both (states a supplied field *and* names a key that does not exist),
  you are told about the collision first.
- A broken `[inventory]` table, or a user settings file that does not parse,
  reported **once** rather than once per referencing entry. Those entries are
  skipped for that run and are checked again once the table is fixed. The
  same holds for any inventory that fails to build: a broken
  `[[inventories]]` entry, or two active projects that declare one name
  differently, which is reported naming both files. The other inventories are
  still checked. A project with no lab files, one that only supplies
  inventories to other projects, still has each inventory its own settings
  file declares built, and a failure is reported once under `settings`.
- `[creds]` declared with no `[inventory]` to go with it, naming the file.

### Warnings

Each warning is reported for `default` and for each inventory the project's
own settings file declares.

- A **stale snapshot** the doctor was given because the remote backend was
  unreachable, naming its age and the `otto inventory refresh` command that
  replaces it. `otto init` reports it in the table itself, as the `otto
  inventory` commands do.
- **Unreferenced records**: keys no lab file references, up to ten of them by
  name and a count for the rest. The lab files counted are this project's and,
  when it is active, every other active project's whose references resolve
  through that inventory. Only references that select that inventory count:
  `{"name": "physical", "key": "a"}` counts for `physical` alone, never for a
  `virtual` inventory that also holds `a`. A shared inventory is expected to
  be wider than any one project, so this is information, not a defect. A
  project that has moved no host onto the inventory yet gets a warning that
  lists every record; it is how you watch that list shrink as you adopt the
  inventory. An inventory that a `jsonnet` lab source names in its
  `inventories` gets no such warning: which records a template reads is known
  only by rendering it, which the doctor never does
  ({ref}`doctor-templated-labs`).
- A creds store file that its group or everyone can read, naming the mode, or
  one that is named in settings and does not exist.
- **Unreferenced credentials**: keys the store holds that the inventory does
  not, up to ten by name. A renamed or retired inventory key leaves its
  credentials behind.

## The verbs

`otto inventory` reads the configured inventory. Every command is read-only,
needs no lab and touches no host, and each reads `default` unless
`--inventory NAME` names one of the [named inventories](#named-inventories).
The full flag reference and the exit codes `diff` uses are in
{doc}`../cli/inventory/index`.

| Command | What it does |
| ------- | ------------ |
| `otto inventory list` | Lists every key with its address. |
| `otto inventory lookup KEY` | Shows the resolved record for one key, with credentials as login names only. |
| `otto inventory export PATH` | Writes the inventory as a flat JSON document (sorted keys, no credentials), or as an `otto.inventory.v2` document when it declares instances. |
| `otto inventory diff OTHER` | Compares the inventory with a JSON file, field by field; exits with status 1 when anything differs. |
| `otto inventory refresh` | Forces a fetch of a cached remote inventory and rewrites its snapshot. |

List the keys:

```console
$ otto inventory list
╭───────┬──────────────╮
│ key   │ ip           │
├───────┼──────────────┤
│ test1 │ 10.10.200.11 │
│ test2 │ 10.10.200.12 │
│ test3 │ 10.10.200.13 │
╰───────┴──────────────╯
3 record(s) in json:/home/me/lab/inventory.json
creds:    json:/home/me/.otto/creds.json
```

Look up one record, to see what a referenced host will be built from:

```console
$ otto inventory lookup test2
key:      test2
backend:  json:/home/me/lab/inventory.json
creds:    json:/home/me/.otto/creds.json
╭────────────┬──────────────────────────────────────────────────────────────╮
│ field      │ value                                                        │
├────────────┼──────────────────────────────────────────────────────────────┤
│ creds      │ vagrant, test                                                │
│ interfaces │ {"eth2": {"ip": "192.168.1.12", "subnet": "192.168.1.0/24"}} │
│ ip         │ 10.10.200.12                                                 │
│ is_virtual │ true                                                         │
│ rack       │ 1                                                            │
│ shelf      │ 3                                                            │
│ site       │ lab-a                                                        │
╰────────────┴──────────────────────────────────────────────────────────────╯
supplies: board, creds, interfaces, ip, is_virtual, os_name, rack, shelf, site
```

Export a reviewable copy, then compare the live inventory with it later:

```console
$ otto inventory export ~/lab/inventory-export.json
wrote 3 record(s) from json:/home/me/lab/inventory.json to /home/me/lab/inventory-export.json
$ otto inventory diff ~/lab/inventory-export.json
left:  json:/home/me/lab/inventory.json
right: /home/me/lab/inventory-export.json
╭───────┬────────────────┬────────┬─────────╮
│ key   │ field          │ left   │ right   │
├───────┼────────────────┼────────┼─────────┤
│ test2 │ shelf          │ 3      │ 5       │
│ test4 │ (whole record) │ absent │ present │
╰───────┴────────────────┴────────┴─────────╯
'absent' = the key is not in that side at all; 'not stated' = the record is there but says nothing about that field
```

## Completion

Otto's shell completion caches the host ids it offers, and reads them again
when the cache's fingerprint changes. The inventory contributes to that
fingerprint: the file's path, modification time and size for a `json`
inventory, and the snapshot's content hash for a cached remote one. So
NetBox-backed completion is cached exactly as a file-backed one is, and no
TAB keystroke depends on the inventory service being reachable.

Completion finds the inventories **once per process**, as commands do:
`default` and every [named inventory](#named-inventories), each from the
projects in `OTTOPATH` that agree on its declaration, else from the user file
([Resolution order](#resolution-order)). A project that only *references* keys
therefore completes against an inventory another project, or the user file,
declares. A broken declaration of any name empties completion for every
project, not just the one carrying it, until it is fixed. A qualified
reference completes through its named inventory, and every named inventory
contributes to the fingerprint: editing `virtual`'s file refreshes completion
as editing `default`'s does. A bare reference that a project refuses
([Named inventories](#named-inventories)) offers no host, and the refusal is
listed with the other dropped entries. `otto inventory … --inventory <TAB>`
offers every declared name, read from settings alone: no inventory is built or
fetched for it.

Completion does not yet know which labs are available: it still offers the
hosts of a lab marked `unavailable` ({ref}`lab-files`), which `--lab` refuses
to load.

Completion skips an entry it could not build without a warning, so when a
host does not appear, run [`otto cache info`](../cli/cache/index.md#info): its
closing block shows the inventory as completion found it, the hosts offered,
and every entry dropped with the reason.

Two situations leave completion **uncached**. Both stay correct (the ids still
come from a real load) and cost only speed:

- The inventory's `fingerprint()` returns `None` and there is no snapshot
  cache in front of it to supply one, which is the case when
  `cache_ttl = "0"` turns the cache off.
- The inventory's `fingerprint()` **raises**, which means the backend is
  broken. A `fingerprint()` answers from local state and never touches the
  network ({ref}`the contract <inventory-fingerprint-contract>`), so an
  exception is a bug in the backend, not an outage. Otto never lets it reach
  your shell, and nothing is cached.

## Writing your own backend

A JSON file and NetBox are the two backends otto ships. If your machine facts
live somewhere else (a CMDB, a spreadsheet export, an internal API), write a
backend: a class that implements the inventory protocol, registered from an
`init` module with `register_inventory_backend` (from `otto.inventory`) and
selected by name in `[inventory]`:

```toml
[inventory]
backend = "csv"
path = "lab/assets.csv"
```

The interface, the snapshot-cache opt-in and the conformance helper that
checks a backend against it are in {doc}`../extend/inventory-backends`.
