# otto tunnel add

*Reference.*

Create a tunnel: a chain of processes across lab hosts that carries one
port's traffic end to end. To test whether a path can carry a tunnel
without building one, see {doc}`check`.

```text
otto tunnel add --hosts <h0[@if0],h1[@if1],...,hn-1[@ifn-1]> --port <P[,P | LO-HI]...> [--protocol tcp|udp] [--dest <host[@if]>] [--carrier <name>] [--idle-timeout <seconds>] [--exist-ok | --ensure]
```

```bash
otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001
otto --lab unix tunnel add --hosts test1@eth1,test2@eth1 --port 6001 --protocol udp
otto --lab unix tunnel add --hosts test1@eth2,test3,test2 --port 6001
```

| Option | Required | Description |
| ------ | -------- | ----------- |
| `--hosts` | yes | Ordered, comma-separated `host[@iface]` path — **two or more entries**. The first and last entries are the tunnel's two endpoints; anything between is an explicit intermediate hop. |
| `--port` | yes | The service port, used at **both** endpoints — a client sends to `--port` on either endpoint host, and (absent `--dest`) it's delivered to `--port` on the other. One value keeps the tunnel traceable by port at every hop. Several ports or inclusive `LO-HI` ranges, comma-separated (`8080,10000-10010`), add one tunnel per port; see [Several ports at once](#several-ports-at-once). |
| `--protocol` | no (default `tcp`) | The service protocol the endpoints speak, validated against the selected carrier's supported protocols. The default `socat` carrier supports `tcp` and `udp`, and carries each as itself between hops: a UDP tunnel keeps every datagram whole and separate, up to 65,507 bytes (the IPv4 maximum). The `ssh` carrier supports `tcp` only. |
| `--dest` | no (default: loopback on the far endpoint) | Deliver the far endpoint's traffic on to a **third** host instead of terminating on that host's loopback — see *Relaying with `--dest`*, next. |
| `--carrier` | no (default `socat`) | Tunnel transport, applied chain-wide: `socat`, `ssh` (encrypted between hops, TCP only), or a registered custom carrier. See {doc}`carriers`; to write one, see [Custom carriers](../../extend/network-api.md#custom-tunnel-carriers). |
| `--idle-timeout` | no (default: never) | Seconds of silence after which a connection (TCP) or flow (UDP) is dropped; default never. Refused with `--carrier ssh`. See [Idle timeout](#idle-timeout). |
| `--exist-ok` | no | If this tunnel is already up, healthy and the same in every setting, say so and succeed instead of refusing. See [When the tunnel is already up](#when-the-tunnel-is-already-up). |
| `--ensure` | no | Like `--exist-ok`, and rebuild the tunnel if it is up but degraded. |

## Several ports at once

A range on `--port` adds one tunnel per port, all along the same path:

```bash
otto --lab unix tunnel add --hosts test1@eth2,test2 --port 10000-10010
```

A range includes both ends, so that is eleven tunnels, one `added` line
each. Ports and ranges can be mixed, comma-separated:
`--port 8080,8443,10000-10010` is thirteen tunnels, in that order. A port
named twice, including by two ranges that overlap, is refused
(`port(s) 10005 named more than once`), and so is a list of more ports than
the carrier takes in one add: 1000 with `socat`, 32 with `ssh`
(`33 ports is more than one add takes with carrier 'ssh' (32); add them in
parts`). The limit is on one add, not on the path: further adds along the
same path take more.

The tunnels are added in one pass: otto resolves the path, checks for
conflicts and tools, and verifies the result once for all of them, instead
of once per port. Each tunnel still gets carrier ports of its own, and
`otto tunnel list` and `otto tunnel remove` see each one on its own.

The range is all or nothing. If any port is refused before the launch (held
by another tunnel, say, or a differing tunnel under `--exist-ok`), nothing
is launched or removed. A port another program holds is found only once the
tunnels are running; `add` then removes every tunnel it started, and only
those. A tunnel `--exist-ok` found already up stays up. A degraded tunnel
`--ensure` had already cleared stays removed.

From Python, `add_tunnels(lab, hosts=..., ports=...)` takes the same ports as
a list, and returns one `AddedTunnel` per port, in order. Python's `range`
leaves out its end, so `--port 10000-10010` is `ports=range(10000, 10011)`;
`--port 8080,10000-10010` is `ports=[8080, *range(10000, 10011)]`.

## UDP limitations

Two UDP flows that both start at the same instant — their first datagrams
arriving together — can be mixed up by socat's `UDP4-LISTEN,fork`: the second
flow's datagrams are handed to the first flow's already-forked process, so the
first client receives the second client's replies and the second client gets
none. A flow gets a process of its own once its first datagram has been
answered; from then on the flows stay separate. The window exists at the
tunnel's ingress and, with the default `socat` carrier, at every hop along the
chain. This hits clients that open many flows at once — a DNS resolver using a
fresh source port per query, or several pollers starting together — and it
also hits a flow resuming after `--idle-timeout` has ended its processes.

See [Host requirements](endpoints.md#host-requirements) for the other UDP
caveat — the firewall requirement between hops — and the rest of what a chain
host must offer.

## Idle timeout

`--idle-timeout` defaults to never: the tunnel and every flow through it stay
up until `otto tunnel remove`. The tunnel itself never times out: a new
connection, or the flow's next datagram, goes through as usual. Two
consequences, both only when you set it: a TCP client whose connection was
idle that long finds it closed, and a UDP reply or server-initiated datagram
to a client that has been quiet that long is dropped. Set it for UDP clients
that use a new source port per request (many DNS resolvers, some SNMP
managers): without it, each such request leaves one socat process per hop
until the tunnel is removed.

The `ssh` carrier cannot drop an idle connection, so `--idle-timeout` with
`--carrier ssh` is refused before any host is contacted ({doc}`carriers`).

## `@iface` interface pinning

Each `--hosts` entry may pin a specific interface with `host@iface`, where
`iface` is a key in that host's `interfaces` map in `lab.json` (see
[Network interfaces](../../configuration/lab/network-interfaces.md#network-interfaces)). The pin is only
**required** when the host defines more than one interface — with zero or
one interface, otto resolves it automatically. Naming an interface the host
doesn't have, or omitting `@iface` on a host with more than one, is a
load-time error that lists the interfaces it does have. Docker container
entries never take `@iface` — see
[Docker container endpoints](endpoints.md#docker-container-endpoints).

## Multi-hop chains

`--hosts` names the *exact* ordered path — otto builds only the chain you
specify; it never auto-routes from the lab's topology. `--hosts a,c,b`
tunnels through `c` as an explicit intermediate hop; `--hosts a,b` is
direct. Every hop in the chain — intermediate or endpoint — needs a working
`bash` and the carrier's tools, `socat` by default (see
[Host requirements](endpoints.md#host-requirements)); an
intermediate hop only relays the carrier onward, it never terminates
the tunneled protocol itself.

Each `add` places tagged processes on every host in the chain; how they are
laid out — two per host, mirrored so a brand-new flow can start at either
endpoint — is covered in {doc}`../../architecture/subsystems/network`. A chain
host may not appear twice in `--hosts`, and the reverse of an existing tunnel's
path (`b,c,a` after `a,c,b`) is rejected as a conflict (see *Conflicts and
preconditions* below) rather than treated as a new tunnel.

## Relaying with `--dest`

By default a tunnel delivers to loopback (`127.0.0.1`) on both endpoint
hosts — the local service is expected to listen there, or on any address
other than the endpoint's own tunnel bind (see the loop-hazard note below).
Passing `--dest C` overrides delivery on the **far** endpoint only: the last
`--hosts` entry keeps its own two processes, but instead of handing
traffic to its own loopback it relays onward to `C`, so the packet `C`
receives is sourced from the far endpoint's own interface — an ordinary
`far-endpoint → C` packet, not a loopback- or SSH-sourced one the way an
`ssh -L` forward would deliver it:

```bash
otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001 --dest test3
```

Here `test1` and `test2` are the tunnel's two endpoints and `test3` is where
the far side's traffic actually lands — appearing to `test3` as if it came
directly from `test2`. There is currently no symmetric override for the near
endpoint (`test1` here) — it always delivers to its own loopback.

```{note}
**Loopback, not the endpoint's own IP:** that IP is already bound by the
reverse chain's ingress listener, so delivering there by default would loop a
datagram straight back into the tunnel (see
{doc}`../../architecture/subsystems/network`). A service that insists on binding
a wildcard address without `SO_REUSEADDR` can still collide with the ingress
bind; that failure is loud, surfaced by `add`'s post-launch verify.
```

## Conflicts and preconditions

`add` resolves every hop (and `--dest`), computes the tunnel's id, and
checks it against every **live** tunnel discovered right now — declared
`lab.json` links make no port claims, so they play no part in this check:

- **Id idempotency** — an existing tunnel with the exact same id (same
  ordered path, protocol, and port) is a duplicate: `add` refuses, unless
  `--exist-ok` or `--ensure` is given
  ([When the tunnel is already up](#when-the-tunnel-is-already-up)).
- **Endpoint-bind conflict** — no existing tunnel may already hold an
  ingress bind on the same `(host, port, protocol)` as either endpoint of
  the new one. This is what rejects a reversed path (`b,c,a` after
  `a,c,b` — both need ingress binds on the same two hosts) and any
  same-port re-plumbing over a different path or `--dest`.

Each hop's traffic travels between two **carrier ports**, picked at random
above every hop's ephemeral range (see **Previewing: `--dry-run`** in
{doc}`index`) rather than the lowest free one, so two adds racing on shared
hosts rarely reach for the same port.

`add` then spawns the tagged processes and **verifies** every one of them
actually came up before reporting success. If any is missing (a bind collision,
a port race, a process that exited at once), `add` tears down
everything it already started and raises, naming exactly what failed — no
half-built tunnel survives a failed `add`. How the spawn is ordered to make that
safe is covered in {doc}`../../architecture/subsystems/network`.

## When the tunnel is already up

A script that sets up its tunnels every run can pass `--exist-ok`, so a
tunnel from an earlier run is not an error:

```bash
otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001 --exist-ok
```

If that tunnel is already up, `add` prints `already up` with its id and
carrier ports, launches nothing, and exits 0. Otherwise it adds the tunnel as
usual.

The tunnel is the same one when its id matches (the same ordered path,
protocol and port) and so do its `--dest` (host and address), `--carrier` and
`--idle-timeout`.
`add` refuses instead in these cases:

- **A setting differs.** The refusal names each one, wanted against live.
  Remove the tunnel first, or ask for it as it is. For a tunnel that was
  added with `--idle-timeout 30`:

  ```text
  tunnel 'tun-48d9158aca92-6001' already exists on this path and port, but differs: idle timeout: wanted never, live 30 s; remove it first (otto tunnel remove tun-48d9158aca92-6001), or ask for it as it is
  ```

- **It is degraded.** Some of its processes are gone. `--ensure` removes
  what is left and builds it again; `--exist-ok` refuses, naming its health
  (`degraded (4/6)`, say).
- **A hop did not answer.** Its health is unknown, so even `--ensure` refuses.
- **An otto before 0.22 launched it.** Those tunnels did not record their
  carrier, idle timeout or delivery address, so `add` cannot confirm they
  match. Remove it and add it again. (The other way round, an otto before
  0.22 cannot see this version's tunnels at all; see
  [Labs shared by two otto versions](identity.md#labs-shared-by-two-otto-versions).)

`--ensure` clears a degraded tunnel only after every other check has
passed. If its processes cannot all be killed, `add` says so
(`could not clear degraded tunnel(s) …`), builds nothing and exits 1.

From Python, the same flags are `add_tunnel(..., exist_ok=True)` and
`ensure=True`. The returned `AddedTunnel.created` is `False` when the tunnel
was already up.
