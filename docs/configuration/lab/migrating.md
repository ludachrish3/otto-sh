# Migrating from the hosts array

*How-to guide.*

Rewrite an older `lab.json`, one with a top-level `hosts` array, into
elements. For the current shape of a lab file, see {doc}`files-and-membership`.

Older lab files carried a top-level `hosts` array, and each host entry
declared its own `element`, `element_id` and `labs` (and, then as now, its
own `resources`). That shape is gone. A top-level `hosts` key now fails the
load with a message that names the file and points here:

```text
error: Lab file '/home/me/proj/lab_data/lab.json': top-level 'hosts' has moved: hosts are grouped under 'elements' (each with 'name', optional 'id', 'labs' membership patterns, optional 'metadata', and 'hosts'), and per-host 'labs' moved to the element (a host's 'resources' may stay on the host — a slot — or move to the element or the 'labs' table). See https://otto-sh.readthedocs.io/en/stable/configuration/lab/migrating.html#migrating-from-the-hosts-array
```

There is no migration tool: the change is mechanical, and this page is the
whole of it.

## An example

Before, one Unix host and a two-board device:

```json
{
    "hosts": [
        {
            "ip": "10.10.200.11",
            "element": "test1",
            "creds": [{"login": "vagrant", "password": "vagrant"}],
            "resources": ["test1"],
            "labs": ["unix"]
        },
        {
            "ip": "10.0.0.5",
            "element": "dut",
            "element_id": 3,
            "board": "cpu",
            "creds": [{"login": "admin", "password": "admin"}],
            "labs": ["embedded"]
        },
        {
            "ip": "10.0.0.6",
            "element": "dut",
            "element_id": 3,
            "board": "mgmt",
            "creds": [{"login": "root", "password": "root"}],
            "labs": ["embedded"]
        }
    ],
    "links": []
}
```

After, the same hosts as two elements:

```json
{
    "labs": {
        "unix": {"resources": ["test1"]},
        "embedded": {}
    },
    "elements": [
        {
            "name": "test1",
            "labs": ["unix"],
            "hosts": [
                {
                    "ip": "10.10.200.11",
                    "creds": [{"login": "vagrant", "password": "vagrant"}]
                }
            ]
        },
        {
            "name": "dut",
            "id": 3,
            "labs": ["embedded"],
            "hosts": [
                {
                    "ip": "10.0.0.5",
                    "board": "cpu",
                    "creds": [{"login": "admin", "password": "admin"}]
                },
                {
                    "ip": "10.0.0.6",
                    "board": "mgmt",
                    "creds": [{"login": "root", "password": "root"}]
                }
            ]
        }
    ],
    "links": []
}
```

## The three steps

Work through them in order:

1. **Group the `hosts` array by `element`.** Each group becomes one
   `elements` entry: `element` becomes its `name`, and an `element_id` the
   group carried becomes its `id`. The `id` is data now
   ({ref}`host-identity`), so it no longer tells elements apart: two groups
   that shared an `element` and differed only in `element_id` need distinct
   names. Delete both keys from the host entries, where they are now errors.
2. **Move each group's `labs` up to the element.** The hosts of one element
   must have carried the same `labs`. Where they did not, they were never one
   element: split them into elements with distinct names.
3. **Move each lab's host `resources` into that lab's `labs` entry, or keep
   them on the host entries.** Both are valid: the lab, the element and the
   host can each hold resources. Move them up when the hosts all stood for one
   shared thing; keep them per host when each really is its own slot. Either
   way, every lab name any element joins must appear in some source's `labs`
   table: a lab exists only once it is declared, and a lab that reserves
   nothing is written `{}`.

Then load each lab to check the result:

```console
$ otto --lab unix --list-hosts
• test1
• local
$ otto --lab embedded --list-hosts
• dut-cpu
• dut-mgmt
• local
```

## Ids that change

Every operational host field stays where it was. Host ids do change, though,
wherever the old id included an `element_id`: it is no longer part of the id
({ref}`host-identity`), so `dut3_cpu` becomes `dut-cpu` once `element_id: 3`
moves to the element's `id`. Update every place that named the old id:

- declared-link endpoints;
- `[project] host_patterns`;
- `[host_preferences]` selectors, which match by host id;
- reservation identifiers that include a host id;
- live tunnel markers;
- any scripted `get_host(...)` call.

## Profiles and `log`

Check your {doc}`OS profile <../os-profiles>` defaults for `element_id` as
well. A profile's defaults merge into every host entry it applies to, so one
that still sets `element_id` now fails that entry's validation with
`extra_forbidden` on `element_id`: the key is gone from the host entry, not
just moved. Remove it from the profile.

One host field changed at the same time: `log` no longer accepts `true` or
`false`. Write the mode name: `"normal"`, `"quiet"` or `"never"`.
