(lab-links)=

# Links

*Reference.*

The `links` array of a lab file: data-plane routes between two hosts, the
fields each entry takes, and which hosts otto may impair a link through. For
the management path otto logs in through, see {doc}`hops-and-embedded`.

A **link** is a route that carries test traffic between two hosts, such as a
cable between two routers' line cards. It is not how otto reaches a host: that
is the host's `hop` field, a management path. otto turns each declared link
into a runtime `Link` object (`otto.link`) when it loads the lab. That object
is the route `otto tunnel add` ({doc}`../../cli/tunnel/index`) carries
traffic over, and the route `otto link impair` ({doc}`../../cli/link/index`)
adds delay, loss or rate limits to.

## A first link

Two hosts, each with a data-plane interface, joined by one link:

```json
{
    "labs": {"bench": {}},
    "elements": [
        {
            "name": "test1",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "10.10.200.11",
                    "creds": [{"login": "vagrant", "password": "vagrant"}],
                    "netem_capable": true,
                    "interfaces": {
                        "eth0": "10.10.200.11",
                        "eth1": {"ip": "192.168.1.11", "subnet": "192.168.1.0/24"}
                    }
                }
            ]
        },
        {
            "name": "test2",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "10.10.200.12",
                    "creds": [{"login": "vagrant", "password": "vagrant"}],
                    "netem_capable": true,
                    "interfaces": {
                        "eth0": "10.10.200.12",
                        "eth1": {"ip": "192.168.1.12", "subnet": "192.168.1.0/24"}
                    }
                }
            ]
        }
    ],
    "links": [
        {
            "name": "data-plane-a",
            "endpoints": [
                {"host": "test1", "interface": "eth1"},
                {"host": "test2", "interface": "eth1"}
            ],
            "protocol": "udp"
        }
    ]
}
```

Each host has two interfaces, so each endpoint names the one the link uses.
Both hosts set `netem_capable`, so `otto link impair data-plane-a` may place
an impairment in either direction ({ref}`lab-links-impairment`).

## Link fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `endpoints` | array of exactly 2 objects | required | The two ends of the route. The ends must differ: the same host and interface on both ends is refused. |
| `endpoints[].host` | string | required | A host id ({ref}`host-identity`). It must resolve to a host of the source that declares the link, a host of the merged lab, or a host another source addresses ({ref}`lab-links-across-sources`). |
| `endpoints[].interface` | string | none | A key in that host's `interfaces` map ({doc}`network-interfaces`). Required only when the host defines more than one interface. With one interface, otto uses it and its address; with none, otto uses the host's management `ip`, and `otto link impair` uses the netdev that the route to the other end names ([Which interface otto impairs](../../cli/link/index.md#which-interface-otto-impairs)). |
| `protocol` | string | `"tcp"` | What the route carries, such as `"udp"` or `"rtp"`. Lowercased on load. On a declared link it is informational: the `--protocol` option of `otto tunnel add` decides whether a tunnel over this route carries TCP or UDP. |
| `name` | string | none | A readable handle for the link. Without one, the link's id is its two host ids, sorted and joined by `--`, such as `test1--test2`. |
| `impair` | string | none | The host id of an in-path middlebox: a third host the traffic passes through. With it, `otto link impair` places both directions' impairment on that middlebox, on the interfaces that face each endpoint, found when the impairment is placed, instead of on the endpoints. It must name a known host that is not one of the link's endpoints. |
| `management` | string | none | Accepted and kept, but otto does not use it yet. |

A key beginning with `_` is a comment, as everywhere in a lab file
({ref}`lab-files`). Any other unknown key fails the load.

(lab-links-impairment)=

## Which hosts otto impairs a link through

otto impairs a link only through hosts whose entry sets
`"netem_capable": true` ({doc}`host-fields`). The field defaults to `false`,
and on a host without it otto sends no impairment command of any kind: no
`tc`, no `ip`, no probe. Which hosts need it depends on how the link is
impaired:

- **An endpoint link** (no `impair`) is impaired on the host each direction
  leaves from: `test1` for `a->b` traffic and `test2` for `b->a` in the
  example above. To impair both directions, flag both ends.
- **A link with one flagged end** can still be impaired from that end:
  `otto link impair <link> --from <that end>`.
- **An in-path link** (`impair` set) is impaired on its middlebox alone, so
  only the middlebox needs the flag.
- **`otto link check --live`** runs commands on both ends, so every host it
  uses needs the flag.

A refused command says what to add, and where:

```text
host 'test1' is not marked netem_capable; add "netem_capable": true to its entry in lab 'bench'
```

The sweeps (`otto link repair --all`, `otto run cleanup`,
`otto run status --full` and the live read of `otto link list`) pass over a
host not marked `netem_capable` without contacting it, and list its links as
not impairable for that reason. `impairer` and `valid_impairers` still choose *which*
impairment backend a host uses; `netem_capable` decides whether otto may use
one at all ({doc}`host-preferences`).

An in-path link, with a middlebox that does the impairing:

```json
{
    "name": "wan-emulated",
    "endpoints": [
        {"host": "client", "interface": "eth1"},
        {"host": "server", "interface": "eth1"}
    ],
    "impair": "wanem"
}
```

Here only the `wanem` host's entry needs `"netem_capable": true`.

## Which labs a link belongs to

A link has no membership of its own: it belongs to every lab either
endpoint's *element* joins. Loading lab `unix` shows every link with at least
one endpoint in `unix`, even one whose other endpoint is in another lab. That
far endpoint shows as a stub. A link can span two labs.

## When a link does not resolve

A link that touches the loaded lab and does not resolve fails the load. otto
prints an error that names the file declaring the link and the link's position
in that file's `links` array (from Python, the same text is a
`LabRepositoryError`):

```text
error: Invalid link in /home/me/bench/lab/dut.json at index 1: unknown host 'consrv1' (no such host in any lab file)
```

When an id is close to a real one, the error suggests it. An element name
typed where the full host id belongs is the usual slip:

```text
error: Invalid link in /home/me/bench/lab/dut.json at index 0: unknown host 'chassis' (no such host in any lab file) — did you mean 'chassis-cpu-1', 'chassis-cpu-2'?
```

The interface and middlebox checks follow the same prefix:

```text
host 'test1' has no interface 'eth9' (known: eth0, eth1)
host 'test1': ambiguous interface, specify one of: eth0, eth1
impair host 'test1' is an endpoint of the link — an in-path middlebox must be a third host
```

When the lab files do hold the host but its record could not be read (an
unknown field, an `os_type` no loaded project registers), the error says the
record was skipped and why, naming the element and its file:

```text
error: Invalid link in /home/me/bench/lab/dut.json at index 1: host 'consrv1' was not loaded: the record of element 'consrv1' in /home/me/bench/lab/shared.json was skipped: baud: Extra inputs are not permitted [type=extra_forbidden]
```

A record of another lab that no link names is skipped without a message, so
one lab's mistake does not stop another lab from loading.

(lab-links-across-sources)=

## Links across sources

With several `[[lab.sources]]` entries ({doc}`../host-sources`), an endpoint
may name a host another source declares: a project's devices under test can
link to a console server held in a shared source. otto merges every source's
hosts first, then resolves every source's links once, over the merged lab. An
endpoint resolves against, in order:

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
alone, with no elements and no `labs` table, and its links join every lab
they touch. When two sources declare the same link id, the later source's
link is kept.

A links-only lab file, read as a later source:

```json
{
    "links": [
        {
            "endpoints": [
                {"host": "dut1", "interface": "eth2"},
                {"host": "consrv1"}
            ]
        }
    ]
}
```

A source with a **scope** (a `jsonnet` source's `scope`, or a custom
backend's `lab_scope()`; {ref}`source-failure-scope`) contributes only to the
labs inside it, and its links with it: otto admits its contribution, links
included, only when it loads a lab inside the scope. A scoped source's links
therefore never join a lab outside its scope, even when an endpoint is a host
of that lab.
