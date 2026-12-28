(lab-links)=

# Links

*Reference.*

The `links` entries in `lab.json` that declare a data-plane route between two
hosts. For the management path otto logs in through, see
{doc}`hops-and-embedded`.

A link is distinct from the `hop` field's SSH/telnet *management* path. It is resolved
into a runtime `Link` object (`otto.link`) at lab-load time: the edge that
`otto tunnel add` (see {doc}`../../cli/tunnel/index`) rides to actually stand up traffic, and
that `otto link impair` (see {doc}`../../cli/link/index`) targets to impair it:

```json
{
    "name": "data-plane-a",
    "endpoints": [
        { "host": "test1", "interface": "eth1" },
        { "host": "test2", "interface": "eth1" }
    ],
    "protocol": "udp"
}
```

| Field | Type | Description |
|-------|------|-------------|
| `endpoints` | array of exactly 2 objects | The two ends of the route, each `{"host": <id>, "interface": <netdev name>}`. |
| `endpoints[].host` | string | Host id (see {ref}`lab-files`) — must resolve to a host of the source that declares the link, a host of the merged lab, or a host another source addresses ({ref}`lab-links-across-sources`). |
| `endpoints[].interface` | string | A key in that host's `interfaces` map (see {doc}`network-interfaces`). **Required only when the host defines more than one interface**. With one interface, otto uses it and its IP. With none, `otto link impair` uses the netdev the route to the other end names (see [Which interface otto impairs](../../cli/link/index.md#which-interface-otto-impairs)). Omitting it on a host with more than one interface is a load-time validation error ("ambiguous interface — specify one of {…}"), since otto can't disambiguate. |
| `protocol` | string | Optional; defaults to `"tcp"`. Informational for a declared link (documents what the route carries — e.g. `"udp"`, `"rtp"`); the analogous `otto tunnel add --protocol` flag is what actually drives socat UDP-vs-TCP when a tunnel is built over this route. |
| `name` | string | Optional friendly handle; the link's id is otherwise derived from its endpoints. |
| `impair` | string | Optional in-path middlebox **host id** — a bare string, validated as a known host reference at lab load. When set, `otto link impair` (see {doc}`../../cli/link/index`) places both directions' netem on that middlebox's live-resolved facing interfaces instead of the link's own endpoints. `None` (the default) is endpoint-anchored impairment. |
| `management` | string | Optional; accepted but currently has no effect. |

otto impairs a link only through hosts whose entry sets `"netem_capable": true`
(see {doc}`host-fields`): at least one of the two endpoints, or the `impair`
middlebox. With one endpoint marked, that host carries both directions, so the
other can be a device otto cannot log in to (see
[Where each direction is placed](../../cli/link/impair.md#where-each-direction-is-placed)).

**Lab membership is derived, not authored** — a link carries no membership of
its own. It belongs to the union of both endpoints' *elements'* labs: loading
lab `unix` surfaces every link with at least one endpoint in `unix`, even one
whose *other* endpoint lives in a different lab (that far endpoint renders as
a stub/dangling node). A link can legitimately span two labs.

A link that touches the lab and does not resolve fails the load, naming the
path of the file that declares it and the link's position in that file's
`links` array:

```text
LabRepositoryError: Invalid link in /home/me/bench/lab/dut.json at index 1: unknown host 'consrv1' (no such host in any lab file)
```

When the lab files do hold the host and its record could not be read (an
unknown field, an `os_type` no loaded project registers), the error says the
record was skipped and why, naming the element and its file:

```text
LabRepositoryError: Invalid link in /home/me/bench/lab/dut.json at index 1: host 'consrv1' was not loaded: the record of element 'consrv1' in /home/me/bench/lab/shared.json was skipped: baud: Extra inputs are not permitted [type=extra_forbidden]
```

A record of another lab that no link names is skipped without a message, so
one lab's mistake does not stop another lab from loading.

(lab-links-across-sources)=

## Links across sources

With several `[[lab.sources]]` entries ({doc}`../host-sources`), an endpoint may
name a host another source declares: a project's DUTs can link to a console
server held in a global source. Otto merges the sources' hosts first, then
resolves every source's links once, over the merged lab. An endpoint resolves
against, in order:

1. the hosts of the source that declares the link, in any of its labs, so a
   link keeps the address its own source gives it, even to a slot that a
   later source's override replaced;
2. the hosts of the merged lab, whichever source they came from;
3. the hosts the other sources address, the last source winning. A `json`
   source addresses its hosts in any of its labs. A custom backend addresses
   them only if it implements the contribution capability
   ({doc}`../../extend/lab-source-backends`); any other backend's hosts are
   endpoints only when they are in the merged lab.

Only a host none of them holds is an unknown host. A source may hold links
alone, with no elements and no `labs` table, and its links join every lab they
touch. Two sources declaring the same link id keep the later source's link.

A source with a **scope** (a `jsonnet` source's `scope`, or a custom
backend's `lab_scope()`; {ref}`source-failure-scope`) contributes only to the
labs inside it, and its links with it: otto admits its contribution, links
included, only when it loads a lab inside the scope. A scoped source's links
therefore never join a lab outside its scope, even when an endpoint is a host
of that lab.
