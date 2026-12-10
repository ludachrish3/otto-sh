# Elements

*Reference.*

The fields of an `elements` entry: one piece of equipment, the labs it joins
and the host entries that address it. For each host entry's own fields, see
{doc}`host-fields`.

An **element** is one piece of lab equipment: a server, a chassis, a virtual
machine, a development board. It is the smallest unit that joins a lab, so
every host it holds is in every lab it joins. An element carries identity,
membership and your own data, and nothing operational: credentials, hops and
option tables stay on its host entries, and no field passes from an element
down to its hosts.

## An element

A chassis with two boards, in two labs, reserved as one unit:

```json
{
    "name": "chassis7",
    "id": 7,
    "labs": ["unix", "unix\\..*"],
    "resources": ["chassis7"],
    "metadata": {"rack": "B4", "owner": "platform-team"},
    "hosts": [
        {
            "ip": "10.0.7.1",
            "board": "cpu",
            "creds": [{"login": "root", "password": "root"}]
        },
        {
            "ip": "10.0.7.2",
            "board": "io",
            "creds": [{"login": "root", "password": "root"}]
        }
    ]
}
```

Its hosts are `chassis7-cpu` and `chassis7-io` ({ref}`host-identity`). It joins
the lab `unix` and every dotted sub-lab of it, such as `unix.rack-b4`, when
the `labs` table declares them ({doc}`files-and-membership`).

## Element fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `name` | string | required | The equipment's readable name, and the first part of every one of its host ids (`slug(name)`; see {ref}`host-identity`). It must contain at least one letter or digit. |
| `id` | integer | none | A number you assign to the element, reached as `host.element.id`. It is data only: it never enters a host id, a display name or an ordering. Must be `0` or more. |
| `labs` | array of strings | required | Membership patterns, each matched with `re.fullmatch` against a lab name ({ref}`elements-membership`). At least one: an element that joins nothing is a mistake, and "every lab" is written `[".*"]`. |
| `metadata` | object | `{}` | Your own element-level data; otto never reads it. Reached as `host.element.metadata` on every host of the element. A docker use case's {ref}`fact references <docker-fact-references>` can pass its values to a container. |
| `resources` | array of strings | `[]` | Reservation identifiers for the element as one unit: a chassis, where the lab is too coarse and a slot too fine. Combined with the lab's and each host's ({doc}`../../cli/reservation/index`), and reached as `host.element.resources`. Each must be a non-empty string. |
| `hosts` | array of objects | required | The element's host entries: the [per-host fields](host-fields.md#per-host-fields). At least one. |

A key that begins with `_` is a comment. Any other unknown key fails the load.

(elements-membership)=

## Membership is by pattern

Each `labs` entry is a Python regular expression, matched with `re.fullmatch`
against a lab name. `[project] lab_patterns` uses the same rule
({ref}`project-scope`), so there is one matching rule to learn:

| Pattern | Joins | Does not join |
|---------|-------|---------------|
| `"unix"` | `unix` | `unix2`, `unix.rack-b4` |
| `".*"` | every declared lab | |
| `"unix(\\..*)?"` | `unix`, `unix.rack-b4`, `unix.rack-c1` | `unix2` |
| `"bench[0-9]+"` | `bench1`, `bench12` | `bench`, `bench-a` |
| `"lab\\.1"` | `lab.1` | `lab-1` |
| `"lab.1"` | `lab.1`, `lab-1`, `labx1` | |

In JSON, a backslash is doubled, so the regular expression `unix(\..*)?` is
written `"unix(\\..*)?"`. A `.` matches any character, which is why the
unescaped `"lab.1"` also joins `lab-1`.

A pattern that is not a valid regular expression fails the load, naming the
element and the pattern:

```text
element 'chassis7': labs pattern 'unix(' is not a valid regex: missing ), unterminated subpattern at position 4
```

A pattern that matches no declared lab anywhere is *dead*. `otto init`
reports it as a warning rather than an error, because a shared file may serve
projects that declare different labs:

```text
/home/me/bench/lab_data/lab.json: element 'chassis7' labs pattern 'uni' matches no declared lab (declared: ['embedded', 'unix'])
```

## Choosing what an element holds

The element is the smallest unit a lab can hold. A chassis whose boards must
belong to *different* labs is modeled as separate elements with distinct
names. `os_type` stays on each host either way, so a Zephyr board and the Unix
host that manages it can share one element when they share membership:

```json
{
    "name": "zephyr-rig",
    "labs": ["embedded"],
    "hosts": [
        {
            "ip": "10.0.9.1",
            "board": "mgmt",
            "creds": [{"login": "pi", "password": "raspberry"}]
        },
        {
            "ip": "10.0.9.50",
            "board": "dut",
            "os_type": "zephyr",
            "hop": "zephyr-rig-mgmt"
        }
    ]
}
```

## How a later source replaces an element

When two `[[lab.sources]]` entries ({doc}`../host-sources`) hold an element
with the same name, compared by slug, the later source's element replaces the
earlier one **whole**: hosts, metadata, resources and membership, with a
warning naming both sources. Overriding one board of a four-board chassis
means restating the whole element; otto never mixes one source's hosts with
another's metadata. `labs` table entries replace the same way.

Replacement happens each time a lab loads, so it covers exactly the labs
*both* elements match. An override that drops a membership pattern therefore
does not take the element out of a lab the earlier element still matches:
that lab keeps loading the earlier element. To remove an element from a lab,
change it in the source that declares it.
