(host-identity)=

# Host identity & naming

*Reference.*

How otto builds a host's id from its element, board and slot, the display
name it shows, and the rules a name must follow. For the host entry's other
fields, see {doc}`host-fields`.

## How a host id is built

A host entry has no `id` field. otto builds the id from three parts: the
**element's `name`**, then the host's `board` when it is set, then its `slot`
when it is set. Each part is **slugged**: lowercased, with every run of
characters outside `a-z` and `0-9` (spaces, punctuation, `_`) replaced by one
`-`, and the ends trimmed. The parts are joined by `-`. A `slot` never
appears without a `board`, and a slot of `0` is a slot.

| Host | Identity fields | Id |
| --- | --- | --- |
| element only | `name="test1"` | `test1` |
| element and board | `name="test1"`, `board="bb"` | `test1-bb` |
| element, board and slot | `name="test1"`, `board="bb"`, `slot=0` | `test1-bb-0` |
| slot without a board | `name="test1"`, `slot=4` | `test1` |
| spaces and punctuation | `name="Edge Router"`, `board="line.card"`, `slot=3` | `edge-router-line-card-3` |
| underscores | `name="zephyr37_fat"` | `zephyr37-fat` |

An element `name` or a `board` must contain at least one letter or digit, or
it cannot form an id:

```text
'___' slugs to an empty id (needs at least one letter or digit)
```

You type the id wherever the CLI names a host: the `otto host <id>`
argument, `--hop` and docker's `--parent`. Tab completion offers it. A
container host's id is `<host>.<project>.<service>`, after Docker's own names
({doc}`../../cli/docker/index`).

## A worked example

```json
{
  "labs": {"unix": {}},
  "elements": [
    { "name": "Lab X Server", "labs": ["unix"],
      "hosts": [{ "ip": "10.0.0.2", "creds": [{"login": "root", "password": "pw"}] }] },
    { "name": "server1", "id": 47, "labs": ["unix"],
      "hosts": [{ "ip": "10.0.0.3", "creds": [{"login": "root", "password": "pw"}] }] },
    { "name": "Edge Router", "labs": ["unix"],
      "hosts": [{ "ip": "10.0.0.4", "board": "LineCard", "slot": 3,
                  "creds": [{"login": "root", "password": "pw"}] }] },
    { "name": "chassis", "labs": ["unix"],
      "hosts": [
        { "ip": "10.0.0.5", "board": "cpu", "slot": 1, "creds": [{"login": "root", "password": "pw"}] },
        { "ip": "10.0.0.6", "board": "cpu", "slot": 2, "creds": [{"login": "root", "password": "pw"}] },
        { "ip": "10.0.0.7", "board": "io", "slot": 7, "creds": [{"login": "root", "password": "pw"}] }
      ] }
  ]
}
```

| Element `name` / `id` | Host id | Display name | `host.element.id` |
| --- | --- | --- | --- |
| `"Lab X Server"` | `lab-x-server` | `Lab X Server` | `None` |
| `"server1"` / `47` | `server1` | `server1` | `47` |
| `"Edge Router"`, board `LineCard`, slot `3` | `edge-router-linecard-3` | `Edge Router LineCard 3` | `None` |
| `"chassis"`, board `cpu`, slot `1` | `chassis-cpu-1` | `chassis cpu 1` | `None` |
| `"chassis"`, board `cpu`, slot `2` | `chassis-cpu-2` | `chassis cpu 2` | `None` |
| `"chassis"`, board `io`, slot `7` | `chassis-io-7` | `chassis io 7` | `None` |

```console
$ otto --lab unix --list-hosts
• lab-x-server
• server1
• edge-router-linecard-3
• chassis-cpu-1
• chassis-cpu-2
• chassis-io-7
• local
```

One element with several hosts, such as a chassis's boards, is the common
case: one element, several host entries, one id and one display name per
host, all sharing the element's `metadata` and `id`.

## The display name

The display name (`host.name`) is the element `name`, then `board`, then
`slot`, joined by spaces, with absent parts left out. It is **exactly as
written** in the lab entry, with no change of case and no number added. An
explicit `name` on the host entry replaces this label entirely, and leaves
the id unchanged.

## The element's `id` is data

The element's `id` is reached as `host.element.id` and never enters a host
id, a display name or an ordering. **Renaming an element changes its hosts'
ids**, and with them the id of any declared {ref}`link <lab-links>` whose
`endpoints[].host` names one of them.

## Ids that collide

Two different declarations can build the same id: element `a-b` with no
board, and element `a` with board `b`, both build `a-b`. otto refuses that at
load and names both, with their addresses:

```text
host id 'a-b' in lab 'bench': element 'a-b' (10.0.0.1) collides with element 'a' board 'b' (10.0.0.2). Give the elements distinct names, or set board/slot.
```

Rename one; otto never renames anything for you. Two hosts of one element
that build the same id, such as two hosts with no `board`, fail the same way
instead of one silently replacing the other. The same refusal across lab
sources is described in
{ref}`the host-sources troubleshooting entry <host-id-collision>`.

Element names are unique within a source, compared **by slug**: `Server` and
`server` are the same element, and the load fails naming both entries:

```text
elements[0] 'Server' and elements[1] 'server' both slug to 'server' — one element, one entry
```

Name several elements of one type distinctly, such as `server1` and
`server2`, or whatever your site's scheme is: the number is yours, written
once, and the same in every lab that holds the element.

## Ids that a profile changes

An {doc}`os_profile <../os-profiles>` can supply `board` or `slot` as a
default, so a host record that names no `board` may still get one, and an id
other than the record alone suggests. When you write a link endpoint, take
the id from `otto host <TAB>` or `otto --show-lab` rather than composing it by
eye: an endpoint naming an id no host answers to fails the lab load. The
profile is resolved with every selected project's `[os_profiles]` tables, so a
lab in one project may name a table another project declares; a custom lab
backend receives them as `env.profiles` ({doc}`../../extend/lab-source-backends`).
