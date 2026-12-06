# Adopting an inventory

*How-to guide.*

Move a lab's machine facts out of its lab files into an inventory: a JSON file
first, then NetBox. For the inventory's fields and settings, see {doc}`inventory`.

The move has three stages: a JSON inventory file, then NetBox, then keeping
NetBox healthy for otto. This page walks them, then shows a three-host `unix`
lab at stage 1 and the settings change that starts stage 2.

This page uses {doc}`inventory`'s terms without restating them:
a host entry's inventory reference and inline form, `supplies`, the `[creds]`
store, and NetBox's `ip_source`, `filter`, `token_env` and custom-field
mapping ([The mapping](inventory.md#the-mapping)).

## The three stages

Each stage has a verb that proves it. The **references** never
change between them ([The key](inventory.md#the-key)), so a lab file is touched at stage 2
only where NetBox turns out not to supply a field the JSON file did (step 3
below).

### Stage 1 — the JSON inventory

- **One file**, owned like code — its own small repository, or a directory the
  lab team reviews changes to. A `$schema` line, sorted keys (`otto inventory
  export` normalises them). Split it along *ownership* lines if you must, never
  along otto lines: the `json` backend reads one `path`.
- **Decide the naming scheme once**, in that file's README, before the first
  entry. The keys are the device's canonical name — see [The key](inventory.md#the-key).
- **Records carry facts only**: the management address, test-network
  interfaces, `is_virtual`, the location fields where you know them, versions
  as the declared state. If a value only matters to otto, it belongs in the lab
  file. `labels` are facts *about the instance*, available to templates, and
  never otto behaviour: `os_type`, terms and option tables stay in otto's
  files.
- **Declare `supplies` to match what your eventual owner will supply.** The lab
  files are then already in their stage-2 shape, and `otto inventory diff`
  compares like with like. Leaving it at the default (everything) is fine for a
  file-only future; it just means more re-homing later.
- **Credentials in a `[creds]` store from day one**, mode `0600`, outside every
  repository. The inventory file then holds no secrets, and stage 2 migrates
  none.
- **Checks**: `otto inventory list` parses and counts, `otto init` in each
  project finds dead references and orphans, `otto inventory lookup KEY`
  explains a host that built oddly.

### Stage 2 — moving to NetBox

1. In NetBox, make sure every device that will be referenced exists with its
   `name` **equal to its inventory key**. Rename the NetBox device, never the
   key.
2. Decide what NetBox supplies. The native set costs nothing: an address
   `ip_source` can read, plus whatever of site / rack / position / device type
   / platform is already filled in. **Map a custom field only if NetBox already
   has one you want otto to read**, or you have decided to add it. Everything
   unmapped stays in the lab files.
3. Mind the fields NetBox does **not** supply. `interfaces` is the one to check
   first — the `netbox` backend fetches devices, not their interfaces — so a stage-1
   file that owned `interfaces` re-homes them into the lab files at this step.
4. Pick a `filter` that selects the lab devices: a site, a role, a tenant, a
   tag — whatever NetBox already distinguishes them by. It bounds the fetch; it
   is not an otto convention.
5. If you mapped custom fields, populate them from the JSON file. A script over
   `otto inventory export` output is the obvious tool: otto never writes to
   NetBox.
6. Point `[inventory]` at NetBox and keep `[creds]` exactly as it was.
   While projects migrate one at a time, one project can do this alone, with
   its own `[inventory]` override, while the others stay on the file.
7. Run `otto inventory diff ~/lab/inventory.json` and iterate in NetBox until
   the table is empty — it tells you field by field what is left. Then run
   `otto init` in every project: zero dead references.
8. Keep `otto inventory export ~/lab/inventory.json` as the periodic,
   *reviewable* snapshot. The offline fallback and fast completion are handled
   by the automatic cache without it.

### Stage 3 — keeping NetBox otto-healthy

Two things otto depends on:

- **The device name is the key.** Treat it as immutable. Retiring a device — a
  status outside your `filter`, or a deletion — surfaces as a dead reference in
  every project's doctor. A rename is a retirement plus a new device plus a
  lab-file edit.
- **The address `ip_source` reads stays filled in.** A device that loses it is
  skipped by the fetch and reported by `otto inventory list`; a host that
  references it fails to build.

Practices that help, none of which otto requires:

- A NetBox custom validation rule refusing to save a device in your filter
  without an address — the UI then catches what otto would report later.
- If you map custom fields, keep them typed as the mapping expects
  (`element_id` and `slot` integer, versions text). Grouping them is purely for
  the NetBox UI.
- **Versions are declarations.** What a device is found to be running is an
  observation; when the two disagree, update NetBox by hand. otto never writes
  to it.
- **Read-only, per-user API tokens** through `token_env`; never a shared token
  in a file.
- **Review NetBox change through otto's eyes**: `otto inventory diff` against
  the last export shows what moved, and `otto init` in CI catches a dead
  reference before a run does.

## Worked example — the unix lab

Three virtual hosts in a `unix` lab, one of which is also a member of
`busybox`. The referenced hosts below build **identically** to the same three
hosts declared inline. (The `_note` keys are comment space — `_`-prefixed keys
are ignored in every otto JSON file.)

The files are written out entry by entry, because they are the JSON forms
{doc}`inventory` documents. A lab file that repeats one element per inventory record,
as this one does, can come from a template instead: the bed case study's
{doc}`inventory twin <../developing/bed-case-study/defining-hosts/inventory>`
makes one element per record of its inventory ({doc}`lab/templating`).

`~/lab/inventory.json` — facts, no otto vocabulary, no secrets:

<!-- fixture: tech1-inventory/inventory.json -->
```json
{
    "$schema": "~/.otto/schemas/inventory.schema.json",
    "_note": "keys are the device names NetBox will carry; never rename a key",
    "test1": {
        "ip": "10.10.200.11",
        "interfaces": {
            "eth2": {"ip": "192.168.1.11", "subnet": "192.168.1.0/24"},
            "bbeth-1350": {"ip": "198.51.100.18", "subnet": "198.51.100.16/30"}
        },
        "is_virtual": true,
        "site": "lab-a",
        "rack": 1,
        "shelf": 3,
        "extra": {"asset_tag": "VM-0011"}
    },
    "test2": {
        "ip": "10.10.200.12",
        "interfaces": {
            "eth2": {"ip": "192.168.1.12", "subnet": "192.168.1.0/24"}
        },
        "is_virtual": true,
        "site": "lab-a",
        "rack": 1,
        "shelf": 3
    },
    "test3": {
        "ip": "10.10.200.13",
        "interfaces": {
            "eth2": {"ip": "192.168.1.13", "subnet": "192.168.1.0/24"}
        },
        "is_virtual": true,
        "site": "lab-a",
        "rack": 1,
        "shelf": 4
    }
}
```

`~/.otto/creds.json` — the creds store, mode `0600`, keyed by the same
keys:

<!-- fixture: tech1-inventory/creds.json -->
```json
{
    "_note": "one home for credentials, whatever the inventory backend",
    "test1": [
        {"login": "vagrant", "password": "vagrant"},
        {"login": "test", "password": "Password1"}
    ],
    "test2": [
        {"login": "vagrant", "password": "vagrant"},
        {"login": "test", "password": "Password1"}
    ],
    "test3": [
        {"login": "vagrant", "password": "vagrant"},
        {"login": "test", "password": "Password1"}
    ]
}
```

`~/.otto/settings.toml` — declared once per user. `supplies` names what this
deployment lets the inventory own; `os_version`, `sw_version` and the rest stay
lab-file fields here:

<!-- fixture: tech1-inventory/user-settings.toml -->
```toml
[inventory]
backend = "json"
path = "~/lab/inventory.json"
supplies = ["ip", "interfaces", "is_virtual", "site", "rack", "shelf", "board", "os_name"]

[creds]
backend = "json"
path = "~/.otto/creds.json"
```

`lab_data/lab.json` in the project — otto's business only. Every host entry is
a reference plus otto-owned fields; nothing here is an address or a credential:

<!-- fixture: tech1-inventory/lab.json -->
```json
{
    "_note": "every machine fact comes from inventory.json; every otto fact stays here. Declared inline, these three hosts come out identical.",
    "labs": {
        "unix": {
            "resources": ["test1", "test2", "test3"],
            "metadata": {"description": "unix regression bed"}
        },
        "busybox": {
            "resources": ["test1", "bb1161", "bb1211", "bb1281", "bb1310", "bb1350"]
        }
    },
    "elements": [
        {
            "name": "test1",
            "labs": ["unix", "busybox"],
            "resources": ["test1-chassis"],
            "metadata": {"role": "hub"},
            "hosts": [
                {
                    "inventory": "test1",
                    "os_type": "unix",
                    "docker_capable": true,
                    "netem_capable": true,
                    "valid_terms": ["ssh", "telnet"],
                    "valid_transfers": ["scp", "sftp", "ftp", "nc"]
                }
            ]
        },
        {
            "name": "test2",
            "labs": ["unix"],
            "hosts": [
                {
                    "inventory": "test2",
                    "os_type": "unix",
                    "docker_capable": true,
                    "netem_capable": true,
                    "valid_terms": ["telnet", "ssh", "console"],
                    "valid_transfers": ["nc", "scp", "sftp", "ftp"],
                    "console_options": {"server": "test1", "port": 4001},
                    "resources": ["test2-console"]
                }
            ]
        },
        {
            "name": "test3",
            "labs": ["unix"],
            "hosts": [
                {
                    "inventory": "test3",
                    "os_type": "unix",
                    "docker_capable": true,
                    "netem_capable": true,
                    "docker_priority": 10,
                    "valid_terms": ["ssh", "telnet"],
                    "valid_transfers": ["scp", "sftp", "ftp", "nc"]
                }
            ]
        }
    ]
}
```

**How it correlates at load.** Each referenced entry, such as `test2`, is
filled from its record and the creds store, then validated exactly as an inline
entry, and keeps the host id its element gives it
([Two layers, one rule](inventory.md#two-layers-one-rule)).

The `busybox` guests (`bb1161`…) stay inline — they are QEMU guests behind
`test1` with no life outside this bed, which is what the inline form is for.

Moving this deployment to NetBox starts with one file, `~/.otto/settings.toml`:

```toml
[inventory]
backend = "netbox"
url = "https://netbox.example"
token_env = "NETBOX_TOKEN"
filter = { site = "lab-a", status = "active" }

[creds]
backend = "json"
path = "~/.otto/creds.json"
```

NetBox then holds devices named `test1`/`test2`/`test3`, carrying primary IPv4s, site
`lab-a`, rack `1` and positions `3`/`3`/`4`, all of which NetBox models
natively. `supplies` is then the native set — which does **not** include
`interfaces`, so this deployment's test-network interfaces move back into the
lab file at stage 2's step 3. `otto inventory diff ~/lab/inventory.json` is what shows
you that, field by field, before you switch; run it until only the differences
you intend are left.
