# Tunnel identity & discovery

*Reference.*

How a tunnel's id is formed, and how otto finds the live tunnels with no
ledger to read. To list them, see {doc}`list`.

## Tunnel identity

Every tunnel gets an id of the form `tun-<hex>-<port>`:

```console
$ otto --lab unix tunnel add --hosts test1@eth2,test2 --port 6001
```

gives the tunnel `tun-48d9158aca92-6001`. The id is what `otto tunnel list`
shows and `otto tunnel remove <id>` takes.

- **The hex part** is a hash of the protocol and the ordered path, host by
  host, as you typed it in `--hosts`. The same path and protocol always give
  the same id, so running the same `add` twice finds the first tunnel (see
  [When the tunnel is already up](add.md#when-the-tunnel-is-already-up)).
- **The port suffix** is the service port, kept readable rather than hashed.
  Tunnels on one path with different ports share the hex part and differ only
  in the suffix, and the port stays visible in `list`, in `remove <id>` and in
  every process's name.

Because the path is hashed in order and as typed, a few things give different
ids:

- the reverse path: `a,c,b` and `b,c,a` are different tunnels, although
  `add` refuses the second while the first is up, since both would listen on
  the same port on the same two hosts;
- a pin on one path and not the other: `test2` and `test2@eth2` hash
  differently even when `eth2` is the only interface `test2` has;
- the protocol: a TCP and a UDP tunnel on the same path and port.

`--dest` is not part of the id. Ownership is not either: `remove --all`
removes every otto tunnel it finds, whoever created it. Tunnel ids never
collide with the ids of declared `lab.json` links. See
{doc}`../../architecture/subsystems/network` for the design.

## Live discovery

otto finds tunnels by scanning live processes; there is no record anywhere
else. Discovery runs one portable `ps` on every `has_bash` host in the lab
and reads each process's name.

Each tunnel process runs under a tagged name that describes the whole tunnel:
its id, protocol, ports, direction, role, place in the chain, the full path,
the `--dest`, the carrier, the idle timeout and the delivery address. So any
one surviving process is enough to rebuild the tunnel's description, and
discovery still works when every other host in the chain is down. A process
with the tag shows in `ps` on the host:

```text
otto-tunnel:v2:tun-48d9158aca92-6001:tcp:6001:…
```

From the processes it finds, discovery works out each tunnel's health: `ok`
when every expected process is running, `degraded` when some are missing on
hosts that answered, and uncertain when a host in the chain did not answer
(see {doc}`list`).

Discovery uses the same command-and-parser shape as the monitor's collectors
(see [Custom parsers](../../extend/custom-parsers.md#custom-parsers) in
{doc}`../monitor/index`). Tunnels appear live in the monitor's topology
view, riding the links their path crosses; see
[Topology view](../monitor/dashboard.md#topology-view) in
{doc}`../monitor/index`.

From Python, `discover_tunnels(lab)` returns a `TunnelDiscovery` with the
tunnels found and the hosts that did not answer:

```python
from otto.lab import get_lab
from otto.tunnel import discover_tunnels

found = await discover_tunnels(get_lab())
for d in found.tunnels:
    print(d.tunnel.id, d.status, d.age_seconds)
print("unreachable:", sorted(found.unreachable))
```

### Labs shared by two otto versions

The process tag changed in 0.22: otto 0.22 and later tag their tunnel
processes `otto-tunnel:v2`, and read both those and the `otto-tunnel:v1` tags
earlier versions wrote. An otto before 0.22 cannot read `v2` tags, so it does
not see the tunnels a newer otto launched:

- `otto tunnel list` leaves them out;
- `otto tunnel remove` (`<id>` or `--all`) leaves them running;
- `otto tunnel add` does not check them for conflicts.

Upgrade every otto that shares a lab together. Upgrading one first breaks
nothing for it: a newer otto still lists, removes and conflict-checks the
tunnels an older one launched.

## See also

- {doc}`list` and {doc}`remove`, which run discovery.
- {doc}`portability`, for what discovery does when a host is down.
