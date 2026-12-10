# otto tunnel add

*Reference.*

Create a tunnel: a chain of `socat` processes across lab hosts that carries one
port's traffic end to end. To test whether a path can carry a tunnel
without building one, see {doc}`check`.

## Synopsis

```text
Usage: otto tunnel add [OPTIONS]

Create a bidirectional tunnel along an explicit host path.
```

```text
otto tunnel add --hosts <h0[@if],h1[@if],...> --port <P[,P | LO-HI]...> [--protocol tcp|udp]
                [--dest <host[@if]>] [--carrier <name>] [--idle-timeout <seconds>]
                [--exist-ok] [--ensure]
```

`add` resolves every host on the path, checks the new tunnel against every
live one, makes sure each host has the tools it needs, starts the processes,
and confirms every one of them came up before it reports success. On success
it prints one line per tunnel, in this shape:

```text
added tun-48d9158aca92-6001 (test1 <-> test2, via -, carriers <fwd>/<rev>)
```

The id is what `otto tunnel remove` takes; `via` lists the hops between the
two ends; the carrier ports are the ports the hops pass traffic on, forward
then reverse.

## Examples

A direct tunnel for TCP port 6001 between two hosts:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001
```

The same port as UDP, over another interface:

```console
$ otto --lab unix tunnel add --hosts test1@eth1,test2@eth1 --port 6001 --protocol udp
```

Through `test3` as an explicit middle hop:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test3,test2 --port 6001
```

Deliver the far end's traffic to a third host, `test3`, instead of `test2`'s
own loopback:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001 --dest test3
```

Eleven tunnels, for ports 10000 through 10010, in one call:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 10000-10010
```

A setup script that may run twice, and should rebuild a broken tunnel:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001 --ensure
```

A UDP tunnel whose idle flows end after 30 seconds:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 53 --protocol udp --idle-timeout 30
```

Preview the processes without contacting a host (see
[Previewing: `--dry-run`](index.md#previewing---dry-run)):

```console
$ otto -n --lab unix tunnel add --hosts test1@eth2,test3,test2@eth2 --port 8080
```

## Options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--hosts` | `host[@iface],...` | required | The ordered path, two or more entries. The first and last are the tunnel's two ends; anything between is a middle hop. See [Multi-hop chains](#multi-hop-chains). |
| `--port` | ports and `LO-HI` ranges | required | The service port, used at both ends: a client sends to `--port` on either end, and the traffic is delivered to `--port` at the other. Several ports or inclusive ranges, comma-separated (`8080,10000-10010`), add one tunnel per port. Ports run from 1 to 65535. |
| `--protocol` | `tcp` or `udp` | `tcp` | The protocol the service speaks. It must be one the carrier supports; `socat` supports both, and carries each as itself between hops, so a UDP tunnel keeps every datagram whole and separate, up to 65,507 bytes (the IPv4 maximum). |
| `--dest` | `host[@iface]` | the far end's loopback | Deliver the far end's traffic to this third host. See [Relaying with `--dest`](#relaying-with---dest). |
| `--carrier` | carrier name | `socat` | The tunnel transport, a registered `TunnelCarrier` name, used on every hop. See [Custom carriers](../../extend/network-api.md#custom-tunnel-carriers). |
| `--idle-timeout` | integer, 1 or more | never | Drop a TCP connection or UDP flow after this many seconds of silence. See [Idle timeout](#idle-timeout). |
| `--exist-ok` | flag | off | If this tunnel is already up, healthy and the same in every setting, say so and succeed instead of refusing. |
| `--ensure` | flag | off | Like `--exist-ok`, and also rebuild the tunnel if it is up but degraded. Implies `--exist-ok`. |

## Several ports at once

A range on `--port` adds one tunnel per port, all along the same path:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 10000-10010
```

A range includes both ends, so that is eleven tunnels, one `added` line
each. Ports and ranges can be mixed, comma-separated: `--port
8080,8443,10000-10010` is thirteen tunnels, in that order. A port named
twice, including by two ranges that overlap, is refused (`port(s) 10005 named
more than once`), and so is a list of more than 1000 ports (`add them in
parts`).

The tunnels are added in one pass: otto resolves the path, checks for
conflicts and tools, and verifies the result once for all of them, instead
of once per port. Each tunnel still gets carrier ports of its own, and
`otto tunnel list` and `otto tunnel remove` see each one on its own. The ids
of tunnels on one path differ only in their port suffix.

The range is all or nothing. If any port is refused before the launch (held
by another tunnel, say, or a differing tunnel under `--exist-ok`), nothing
is launched or removed. A port another program holds is found only once the
tunnels are running; `add` then removes every tunnel it started, and only
those. A tunnel `--exist-ok` found already up stays up. A degraded tunnel
`--ensure` had already cleared stays removed.

From Python, `add_tunnels(lab, hosts=..., ports=...)` takes the ports as a
list and returns one `AddedTunnel` per port, in order. Python's `range`
leaves out its end, so `--port 10000-10010` is `ports=range(10000, 10011)`
and `--port 8080,10000-10010` is `ports=[8080, *range(10000, 10011)]`:

```python
from otto.lab import get_lab
from otto.tunnel import add_tunnels

added = await add_tunnels(
    get_lab(), hosts=[("test1", "eth2"), ("test2", None)], ports=range(10000, 10011)
)
print([one.tunnel.id for one in added])
```

## UDP limitations

Two UDP flows whose first datagrams arrive at the same instant can be mixed
up by socat's `UDP4-LISTEN,fork`: the second flow's datagrams go to the
process already forked for the first, so the first client receives the
second client's replies and the second client gets none. A flow gets a
process of its own once its first datagram has been answered; from then on
the flows stay separate. The window exists at the tunnel's entry and, with
the default `socat` carrier, at every hop along the chain.

This affects clients that open many flows at once, such as a DNS resolver
that uses a fresh source port per query, or several pollers starting
together. It also affects a flow that resumes after `--idle-timeout` has
ended its processes.

See [Host requirements](endpoints.md#host-requirements) for the other UDP
caveat, the firewall between hops, and the rest of what a chain host must
offer.

## Idle timeout

`--idle-timeout` defaults to never: the tunnel and every flow through it stay
up until `otto tunnel remove`. With it set, a TCP connection idle that long
is closed, and a UDP reply or server-sent datagram to a client that has been
quiet that long is dropped. The tunnel itself never times out: a new
connection, or the flow's next datagram, goes through as usual.

Set it for UDP clients that use a new source port per request (many DNS
resolvers, some SNMP managers). Without it, each such request leaves one
`socat` process per hop running until the tunnel is removed.

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 161 --protocol udp --idle-timeout 60
```

## `@iface` interface pinning

Each `--hosts` entry may pin an interface with `host@iface`, where `iface` is
a key in that host's `interfaces` map in `lab.json` (see
[Network interfaces](../../configuration/lab/network-interfaces.md#network-interfaces)).
The tunnel then uses that interface's address on that host.

The pin is required only when the host defines more than one interface. With
zero or one, otto picks it. Naming an interface the host does not have, or
leaving out `@iface` on a host with more than one, is an error that lists the
interfaces it does have:

```console
$ otto --lab unix tunnel add --hosts test1@eth9,test2@eth2 --port 6001
host 'test1' has no interface 'eth9' (known: eth1.100, eth2)
```

Leaving the pin off `test1`, which has two interfaces, fails the same way
with `host 'test1': ambiguous interface, specify one of: eth1.100, eth2`.

Docker container entries never take `@iface`; see
[Docker container endpoints](endpoints.md#docker-container-endpoints).

## Multi-hop chains

`--hosts` names the exact ordered path. otto builds only the chain you
specify and never routes on its own from the lab's topology: `--hosts a,c,b`
tunnels through `c` as a middle hop, and `--hosts a,b` is direct.

Every host in the chain, middle hop or end, needs a working `bash` and
`socat` (see [Host requirements](endpoints.md#host-requirements)). A middle
hop only passes the traffic on; it never terminates the service's protocol.

Each `add` starts two processes on every host in the chain, one for each
direction, so a new flow can start at either end. How they are laid out is
covered in {doc}`../../architecture/subsystems/network`. A host may not
appear twice in `--hosts` (`host 'test1' appears more than once in the
chain`), and the reverse of an existing tunnel's path (`b,c,a` after `a,c,b`)
is refused as a conflict (see
[Conflicts and preconditions](#conflicts-and-preconditions)) rather than
treated as a new tunnel.

## Relaying with `--dest`

By default a tunnel delivers to loopback (`127.0.0.1`) on both end hosts, so
the service should listen there, or on any address other than the end's own
tunnel address (see the note below).

`--dest C` changes delivery on the far end only. The last `--hosts` entry
keeps its two processes, but instead of handing traffic to its own loopback
it passes it on to `C`. The packet `C` receives comes from the far end's own
interface, an ordinary packet from the far end to `C`, not one sourced from
loopback the way an `ssh -L` forward would deliver it:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001 --dest test3
```

Here `test1` and `test2` are the tunnel's two ends, and `test3` is where the
far side's traffic lands, appearing to `test3` to come straight from
`test2`. The near end (`test1` here) always delivers to its own loopback;
there is no override for it.

`--dest` must be a host outside the path. Naming a host already in
`--hosts` is refused, because delivering to a chain host's own tunnel address
would feed the traffic straight back into the tunnel.

```{note}
The default is loopback, not the end's own address, because that address is
already bound by the reverse direction's entry listener: delivering there
would loop a datagram back into the tunnel (see
{doc}`../../architecture/subsystems/network`). A service that binds a
wildcard address without `SO_REUSEADDR` can still collide with that listener;
the failure is loud, caught by `add`'s check after launch.
```

## Conflicts and preconditions

`add` resolves every hop (and `--dest`), computes the tunnel's id, and
checks it against every live tunnel it finds right now. Declared `lab.json`
links claim no ports, so they play no part in this check:

- **Same id.** An existing tunnel with the same id (the same ordered path,
  protocol and port) is a duplicate, and `add` refuses (`a tunnel
  'tun-48d9158aca92-6001' already exists on this path+port`), unless you pass
  `--exist-ok` or `--ensure` (see
  [When the tunnel is already up](#when-the-tunnel-is-already-up)).
- **Same endpoint port.** No existing tunnel may already listen on the same
  host, port and protocol as either end of the new one (`tunnel '…' already
  binds tcp:6001 on test1`). This is what refuses a reversed path, since both
  need listeners on the same two hosts, and any reuse of the port over a
  different path or `--dest`.

Each hop passes traffic between two carrier ports, picked at random above
every hop's ephemeral port range (see
[Previewing: `--dry-run`](index.md#previewing---dry-run)) rather than the
lowest free one, so two adds racing on shared hosts rarely reach for the same
port.

`add` then starts the processes and confirms each one came up before it
reports success. If any is missing (a port collision, a race, a host that
turned out not to have `socat`), `add` removes everything it started and
reports what failed. No half-built tunnel survives a failed `add`.

## When the tunnel is already up

A script that sets up its tunnels on every run can pass `--exist-ok`, so a
tunnel from an earlier run is not an error:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001 --exist-ok
```

If that tunnel is already up, `add` prints `already up` with its id and
carrier ports, launches nothing, and exits 0:

```text
already up tun-48d9158aca92-6001 (test1 <-> test2, via -, carriers <fwd>/<rev>)
```

Otherwise it adds the tunnel as usual. A tunnel counts as the same one when
its id matches (the same ordered path, protocol and port) and so do its
`--dest` (host and address), `--carrier` and `--idle-timeout`. `add` refuses
instead in these cases:

- **A setting differs.** The refusal names each one, wanted against live.
  Remove the tunnel first, or ask for it as it is. For a tunnel that was
  added with `--idle-timeout 30`:

  ```text
  tunnel 'tun-48d9158aca92-6001' already exists on this path and port, but differs: idle timeout: wanted never, live 30 s; remove it first (otto tunnel remove tun-48d9158aca92-6001), or ask for it as it is
  ```

- **It is degraded.** Some of its processes are gone. `--ensure` removes what
  is left and builds it again; `--exist-ok` refuses, naming its health (for
  example `degraded (4/6)`) and suggesting `--ensure`.
- **A hop did not answer.** Its health is unknown, so even `--ensure`
  refuses; try again once every hop answers.
- **An otto before 0.22 launched it.** Those tunnels did not record their
  carrier, idle timeout or delivery address, so `add` cannot confirm they
  match. Remove it and add it again. (The other way round, an otto before
  0.22 cannot see this version's tunnels at all; see
  [Labs shared by two otto versions](identity.md#labs-shared-by-two-otto-versions).)

`--ensure` clears a degraded tunnel only after every other check has passed.
If its processes cannot all be killed, `add` says so (`could not clear
degraded tunnel(s) …`), builds nothing and exits 1.

From Python, the same flags are `add_tunnel(..., exist_ok=True)` and
`ensure=True`. The returned `AddedTunnel.created` is `False` when the tunnel
was already up.

## Errors

| Message | Cause |
| ------- | ----- |
| `--hosts needs at least 2 hosts (the ordered path)` | Only one host given. |
| `host 'test1' appears more than once in the chain` | A host repeated in `--hosts`. |
| `host 'test1': ambiguous interface, specify one of: eth1.100, eth2` | A host with several interfaces and no `@iface`. |
| `host 'test1' has no interface 'eth9' (known: eth1.100, eth2)` | An unknown `@iface`. |
| `carrier 'socat' does not support protocol 'sctp' (use tcp, udp)` | An unsupported `--protocol`. |
| `--port 'abc': 'abc' is not a port or a LO-HI range (…)` | A malformed `--port`. |
| `port(s) 10003 named more than once` | A port listed twice. |
| `--dest 'test3' names a host already in the tunnel path (…)` | `--dest` inside the path. |

Every error exits 1 and starts nothing.

## See also

- {doc}`check`, to prove a path before you build on it.
- {doc}`list` and {doc}`remove`, to see and take down what `add` built.
- {doc}`endpoints`, for which hosts may carry a tunnel.
- {doc}`identity`, for how tunnel ids are formed.
- [The tunnel Python API](../../extend/network-api.md#the-tunnel-python-api).
