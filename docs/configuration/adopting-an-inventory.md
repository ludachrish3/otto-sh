# Adopting an inventory

*How-to guide.*

Move a lab's machine facts out of its lab files into an inventory: a JSON file
first, then NetBox. For every inventory field and setting, see {doc}`inventory`.

You start with a lab file whose hosts carry their own addresses and
passwords, and you finish with three files that each have one owner: a lab
file with otto's settings only, an inventory file with the machine facts, and
a creds store with the passwords. Later, if your team runs NetBox, you point
otto at NetBox instead of the JSON file, and the lab files do not change.

The move happens in three stages, and each has a command that proves it
worked:

| Stage | What changes | How you check it |
| ----- | ------------ | ---------------- |
| 1. A JSON inventory | Facts move from `lab.json` to `inventory.json`; passwords move to `creds.json`. | `otto inventory list`, `otto init`, `otto --lab <lab> --list-hosts` |
| 2. NetBox | `[inventory]` points at NetBox; the lab files stay as they are, apart from fields NetBox does not supply. | `otto inventory diff`, `otto init` |
| 3. Keeping NetBox healthy | Nothing in otto; habits in NetBox. | `otto init` in CI, `otto inventory diff` against an export |

This page uses the terms defined in {doc}`inventory`: a **referenced** host
(one that says `"inventory": "<key>"`) and an **inline** host, the
**inventory key**, `supplies`, and the `[creds]` store.

## Before you begin

You need:

- an otto project with a lab file whose hosts are declared inline, with their
  own `ip` and `creds` (`otto init --lab --inline-hosts` writes one);
- the project listed in `OTTOPATH`, so `otto --lab <lab> --list-hosts` works
  today;
- a place for the inventory file that your lab team can review changes to,
  such as a small repository of its own.

The worked example below moves three virtual hosts of a `unix` lab, `test1`,
`test2` and `test3`. One of them, `test1`, is also a member of a second lab,
`busybox`.

## Stage 1: a JSON inventory

### Step 1: Decide how you name keys

Every referenced host names its machine by an inventory key, and the key must
never change ([The key](inventory.md#the-key)). Decide the naming scheme once,
before the first entry, and write it down beside the inventory file (in its
README, for example).

- Use the machine's canonical name, usually its DNS hostname.
- If you will move to NetBox later, use the names the NetBox devices carry or
  will carry. Then the switch in stage 2 touches no lab file.
- Never use an address, an otto host id, an element name or a location.

The example uses the machines' short names, `test1` to `test3`.

### Step 2: Decide what the inventory owns

The `supplies` setting lists the record fields the inventory owns. Every other
field stays in the lab file. Two kinds of field belong in the inventory:

- **Machine facts**: the management address, test-network interfaces,
  `is_virtual`, the location fields where you know them, and versions as the
  state the machine is meant to be in.
- **Credentials**, which go in a separate creds store (step 4).

Anything that only matters to otto stays in the lab file: `os_type`,
`valid_terms`, `valid_transfers`, option tables, `docker_capable`, a probe
pin, and so on.

Set `supplies` to match what your eventual owner will supply. If you will move
to NetBox, that is NetBox's native set (`ip`, `site`, `rack`, `shelf`,
`board`, `os_name`, `is_virtual`) plus any custom fields you plan to map; then
the lab files are already in their stage 2 shape and `otto inventory diff`
compares like with like. Leaving `supplies` out (the inventory owns every
fillable field) is fine for a future that stays file-based; it just means
moving more fields later.

The example supplies the native NetBox set plus `interfaces`, which this lab
keeps in the inventory for now (stage 2 shows what that costs).

### Step 3: Write the inventory file

Copy each host's machine facts out of the lab file into a record under its
key. A record carries facts only, with nothing otto-specific and no
passwords. Keys that start with `_` are comments.

`~/lab/inventory.json`:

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

Keep the file sorted by key (`otto inventory export` writes it that way), and
keep it to one file: the `json` backend reads one `path`. If you must split
it, split it by who owns which machines, into separate
[named inventories](inventory.md#named-inventories), never by otto lab.

`extra` holds data otto never reads, such as an asset tag. `groups` and
`labels` describe a machine for lab templates and are never otto behavior
either ([Record fields](inventory.md#record-fields)).

### Step 4: Move the passwords into a creds store

Create the creds store, keyed by the same keys, outside every repository and
at mode `0600`. The inventory file then holds no secrets, and stage 2 moves no
credentials at all, because NetBox holds none.

`~/.otto/creds.json`:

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

```console
$ chmod 600 ~/.otto/creds.json
```

The first entry under a key is the host's default login. A host entry in the
lab file can still add or override credentials; the rules are in
{ref}`credentials-layered`.

### Step 5: Declare the inventory in your user settings

An inventory is usually declared once per user, in `~/.otto/settings.toml`
(create the file if it does not exist). `supplies` names what this
deployment lets the inventory own; `os_version`, `sw_version` and the other
fields stay in the lab file here:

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

If the project's `.otto/settings.toml` still has the `[inventory]` and
`[creds]` tables that `otto init` scaffolded, delete them, or they override
your user file for this project
([The scaffolded tables](inventory.md#the-scaffolded-tables)).

Check that otto reads the inventory:

```console
$ otto inventory list
╭───────┬──────────────╮
│ key   │ ip           │
├───────┼──────────────┤
│ test1 │ 10.10.200.11 │
│ test2 │ 10.10.200.12 │
│ test3 │ 10.10.200.13 │
╰───────┴──────────────╯
3 record(s) in json:/home/you/lab/inventory.json
creds:    json:/home/you/.otto/creds.json
```

### Step 6: Replace the facts in the lab file with references

In each host entry, delete every field the inventory now supplies, along with
`creds`, and add `"inventory": "<key>"`. Here is `test3` before and after:

::::{md-tab-set}
:::{md-tab-item} Before (inline)

```json
{
    "name": "test3",
    "labs": ["unix"],
    "hosts": [
        {
            "ip": "10.10.200.13",
            "interfaces": {
                "eth2": {"ip": "192.168.1.13", "subnet": "192.168.1.0/24"}
            },
            "is_virtual": true,
            "site": "lab-a",
            "rack": 1,
            "shelf": 4,
            "creds": [
                {"login": "vagrant", "password": "vagrant"},
                {"login": "test", "password": "Password1"}
            ],
            "os_type": "unix",
            "docker_capable": true,
            "netem_capable": true,
            "docker_priority": 10,
            "valid_terms": ["ssh", "telnet"],
            "valid_transfers": ["scp", "sftp", "ftp", "nc"]
        }
    ]
}
```

:::
:::{md-tab-item} After (referenced)

```json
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
```

:::
::::

The whole lab file after the change holds only otto's business: every host
entry is a reference plus otto-owned fields, and nothing in it is an address
or a password.

`lab_data/lab.json`:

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

When otto loads the lab, each referenced entry, such as `test2`, is filled
from its record and the creds store, then validated exactly as an inline
entry would be, and keeps the host id its element gives it
([Two layers, one rule](inventory.md#two-layers-one-rule)). The three hosts
build exactly as they did when declared inline.

You do not have to move every host. A host that lives and dies with the lab,
such as a QEMU guest running behind `test1`, can stay inline beside the
referenced ones; that is what the inline form is for. A lab file that
repeats one element per inventory record, as this one does, can also be
generated from a template instead of written out: the bed case study's
{doc}`inventory twin <../developing/bed-case-study/defining-hosts/inventory>`
makes one element per record of its inventory ({doc}`lab/templating`).

```{important}
A referenced Unix host's probe pin stays in the lab file, beside `inventory`,
never in the record ({doc}`lab/probing-hosts`).
```

### Step 7: Check the result

Run the doctor in each project that uses the inventory. It loads every host
entry the way a command will, and reports any key the inventory does not
hold, or any inventory-owned field still written inline:

```console
$ otto init
...
inventory: json:/home/you/lab/inventory.json
creds:     json:/home/you/.otto/creds.json
```

Then list the hosts and look up one record to see what a host is built from:

```console
$ otto --lab unix --list-hosts

• test1
• test2
• test3
• local

$ otto inventory lookup test2
key:      test2
backend:  json:/home/you/lab/inventory.json
creds:    json:/home/you/.otto/creds.json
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

`lookup` shows credentials as login names only, never passwords.

When the inventory is shared by several projects, it is normally wider than
any one of them, and `otto init` lists the records no lab file in the project
references. Otto calls the period while projects move over one at a time "the
bridge":

```text
Warnings
  • inventory 'json:/home/you/lab/inventory.json': 1 record(s) referenced by no lab file here: test4
(expected during the bridge, where the inventory is wider than any project)
```

That is information, not an error. In a project that has moved nothing yet,
the list names every record; watch it shrink as you move hosts over.

### If something fails

A field that is both in the inventory and in the lab file
: The lab fails to load, naming the field and the key. Delete the field from
  the host entry (the inventory owns it), or remove it from `supplies` and the
  record if the lab file should own it.

  ```text
  Lab file '/src/tech1/lab_data/lab.json': element 'test2' hosts[0] in lab 'unix':
  'ip' is inventory-owned — it comes from inventory key 'test2'; remove it here,
  or drop 'inventory' and declare the host inline
  ```

A key the inventory does not hold
: The host entry names a key with a typo, or a machine that was retired.

  ```text
  Lab file '/src/tech1/lab_data/lab.json': element 'test2' hosts[0] in lab 'unix':
  inventory key 'test9' not found in inventory 'json:/home/you/lab/inventory.json'
  ```

A record field outside `supplies`
: The inventory file holds a field the deployment says the lab file owns.
  Remove it from the record, or add it to `supplies` (and remove it from every
  lab file).

  ```text
  /home/you/lab/inventory.json: key 'test1': 'sw_version' is not in this
  inventory's supplies ['board', 'interfaces', 'ip', 'is_virtual', 'os_name',
  'rack', 'shelf', 'site'] — the lab file owns it; remove it from the record
  ```

`supplies` without `ip`
: Every inventory must supply the address.

  ```text
  supplies must include 'ip': a reference that yields no address is pointless
  ```

## Stage 2: moving to NetBox

The references in the lab files do not change in this stage. A lab file is
edited only where NetBox turns out not to supply a field the JSON file did
(step 3 below).

1. **Name the devices after the keys.** In NetBox, make sure every device
   that will be referenced exists with its `name` **equal to its inventory
   key**. Rename the NetBox device, never the key.
2. **Decide what NetBox supplies.** The native set costs nothing: an address
   that `ip_source` can read, plus whatever of site, rack, position, device
   type and platform is already filled in. Map a custom field only if NetBox
   already has one you want otto to read, or you have decided to add it.
   Everything unmapped stays in the lab files
   ([The mapping](inventory.md#the-mapping)).
3. **Move the fields NetBox does not supply back into the lab files.** Check
   `interfaces` first: the `netbox` backend reads devices, not their
   interfaces, so a JSON inventory that owned `interfaces` hands them back to
   the lab files at this step. In the example, each host entry gains its
   `interfaces` again:

   ```json
   {
       "inventory": "test3",
       "interfaces": {
           "eth2": {"ip": "192.168.1.13", "subnet": "192.168.1.0/24"}
       },
       "os_type": "unix",
       "valid_terms": ["ssh", "telnet"]
   }
   ```

4. **Pick a `filter`** that selects the lab devices: a site, a role, a
   tenant, a tag, whatever NetBox already distinguishes them by. It bounds the
   fetch; otto attaches no meaning to it.
5. **Fill in any mapped custom fields** from the JSON file. A script over
   `otto inventory export` output works well; otto never writes to NetBox.
6. **Point `[inventory]` at NetBox** and keep `[creds]` exactly as it was.
   While projects move one at a time, one project can do this alone with its
   own `[inventory]` override, while the others stay on the file.

   `~/.otto/settings.toml`, after the change:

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

   Then export a read-only API token in the variable `token_env` names:

   ```console
   $ export NETBOX_TOKEN=<your read-only token>
   ```

7. **Compare NetBox with the file until only intended differences are
   left.** `otto inventory diff` shows, field by field, what is left. It exits
   with status 1 while anything differs:

   ```console
   $ otto inventory diff ~/lab/inventory.json
   ```

   For the example, NetBox holds devices named `test1`, `test2` and `test3`
   with primary IPv4 addresses, site `lab-a`, rack `1` and positions `3`, `3`
   and `4`, all of which NetBox models natively. Among the differences, the
   diff shows each host's `interfaces` stated on the file's side only, because
   NetBox does not supply them: step 3 already moved them into the lab file.
   Iterate in NetBox until the table holds only differences you intend, then
   run `otto init` in every project and confirm it reports no missing keys.
8. **Keep exporting.** Run `otto inventory export` periodically to keep a
   snapshot you can review in a pull request. The offline fallback and fast
   shell completion are handled by the automatic cache without it
   ([Caching remote inventories](inventory.md#caching-remote-inventories)).

   ```console
   $ otto inventory export --force ~/lab/inventory.json
   ```

## Stage 3: keeping NetBox healthy for otto

Otto depends on two things:

- **The device name is the key.** Treat it as permanent. Retiring a device
  (a status outside your `filter`, or a deletion) shows up as a missing key in
  every project's doctor. A rename is a retirement, plus a new device, plus a
  lab-file edit.
- **The address `ip_source` reads stays filled in.** A device that loses it
  is skipped by the fetch and reported by `otto inventory list`; a host that
  references it fails to build.

Practices that help, none of which otto requires:

- A NetBox custom validation rule that refuses to save a device in your
  filter without an address, so the NetBox UI catches what otto would report
  later.
- If you map custom fields, keep them typed as the mapping expects
  (`element_id` and `slot` as integers, versions as text). How you group them
  only affects the NetBox UI.
- **Versions are declarations.** What a device is found to be running is an
  observation; when the two disagree, update NetBox by hand. Otto never writes
  to it.
- **Read-only, per-user API tokens** through `token_env`; never a shared token
  in a file.
- **Review NetBox changes with otto**: `otto inventory diff` against the last
  export shows what moved, and `otto init` in CI catches a missing key before
  a test run does.

## Next steps

- {doc}`inventory` lists every record field, setting and error.
- [Named inventories](inventory.md#named-inventories) shows how to read
  devices from NetBox and virtual machines from a file in the same project.
- {doc}`lab/templating` generates lab files from inventory records instead of
  writing one element per machine.
