# otto tunnel

*Reference.*

`otto tunnel` creates, lists, checks and removes two-way tunnels that carry a
service's traffic across one or more lab hosts. To degrade a link's traffic
instead, see {doc}`../link/index`; the rules and walkthroughs for `otto
tunnel` are under `otto tunnel` in {doc}`../topics`.

A **tunnel** is a chain of `socat` processes that otto starts directly on lab
hosts. A client sends to the service port on one end, and the traffic comes
out on the same port at the other end, after passing through every host you
name in between. Every tunnel works both ways: a new connection or UDP flow
can start at either end.

Tunnels ride **links**, the routes declared in `lab.json` or derived from each
host's management `hop` (see {ref}`lab-links`). A link documents a route that
exists; `otto tunnel add` is what puts traffic on it. One `add` builds one
tunnel per port it is given ([Several ports at once](add.md#several-ports-at-once)),
and tunnels on the same path with different ports exist side by side.

otto keeps no ledger of its tunnels. The running processes are the record:
each one's process name says which tunnel it belongs to, so `list` and
`remove` find tunnels by scanning the hosts (see {doc}`identity`).

```{raw} html
:file: ../../_static/generated/termynal/help-tunnel.html
```

## Synopsis

```text
Usage: otto tunnel [OPTIONS] COMMAND [ARGS]...

Create, list, and remove host-resident bidirectional tunnels.
```

```text
otto tunnel add    --hosts <h0[@if],h1[@if],...> --port <P[,P | LO-HI]...> [--protocol tcp|udp]
                   [--dest <host[@if]>] [--carrier <name>] [--idle-timeout <seconds>]
                   [--exist-ok] [--ensure]
otto tunnel list
otto tunnel remove <id> | --all [--yes]
otto tunnel check  --hosts <h0[@if],h1[@if],...> --port <P> [--protocol tcp|udp|both]
                   [--dest <host[@if]>] [--carrier <name>] [--report <path>] [--verbose]
```

Every subcommand also reads the global options: `--lab` picks the lab,
`-n`/`--dry-run` previews without contacting a device (see
[Previewing: `--dry-run`](#previewing---dry-run)), and `--holder` and `-R`
act on the reservation gate (see {doc}`../reservation/index`).

## Subcommands

| Subcommand | What it does |
| ---------- | ------------ |
| {doc}`add` | Build a two-way tunnel along an explicit path of two or more hosts, and confirm it came up. |
| {doc}`list` | Show every live tunnel otto finds on the hosts right now. |
| {doc}`remove` | Remove one tunnel by id, or every otto tunnel with `--all`, and confirm its processes are gone. |
| {doc}`check` | Build a throwaway tunnel on a path and prove TCP and UDP payloads cross it intact, both ways. |

The topic pages explain the rules the subcommands share:
{doc}`endpoints` (which hosts may carry a tunnel, Docker containers
included), {doc}`identity` (tunnel ids and how otto finds live tunnels) and
{doc}`portability` (host-down behavior and old operating systems). The
versions otto has been proven on are listed on {doc}`../known-good`.

## Options

| Option | Applies to | Description |
| ------ | ---------- | ----------- |
| `--hosts` | `add`, `check` | Ordered, comma-separated `host[@iface]` path, two or more entries. `@iface` is needed only when a host has more than one interface. |
| `--port` | `add`, `check` | The service port, used at both ends. `add` also takes a list and `LO-HI` ranges, one tunnel per port. `check` only looks at it and builds on a scratch port. |
| `--protocol` | `add`, `check` | `tcp` or `udp`. `add` defaults to `tcp`; `check` also takes `both`, its default. |
| `--dest` | `add`, `check` | Deliver the far end's traffic to this host instead of the far end's loopback. |
| `--carrier` | `add`, `check` | The tunnel transport, a registered carrier name. Default `socat`. See [Custom carriers](../../extend/network-api.md#custom-tunnel-carriers). |
| `--idle-timeout` | `add` | Drop a TCP connection or UDP flow idle for this many seconds. Default never. See [Idle timeout](add.md#idle-timeout). |
| `--exist-ok` | `add` | Succeed with a tunnel that is already up and the same in every setting. See [When the tunnel is already up](add.md#when-the-tunnel-is-already-up). |
| `--ensure` | `add` | Like `--exist-ok`, and rebuild a match that is degraded. See [When the tunnel is already up](add.md#when-the-tunnel-is-already-up). |
| `--report` | `check` | Also write the full result as JSON to this path. |
| `--verbose`, `-v` | `check` | Also print every probe's raw output. |
| `<id>` (argument) | `remove` | The id of the tunnel to remove. |
| `--all` | `remove` | Remove every otto tunnel, whoever started it. |
| `--yes`, `-y` | `remove` | Skip the confirmation `--all` asks for. |

Each subcommand page lists the defaults, the accepted values and the errors
in full.

## Quick tour

```console
$ otto --lab unix tunnel check --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080
$ otto --lab unix tunnel add --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080
$ otto --lab unix tunnel list
$ otto --lab unix tunnel remove tun-f68934aae535-8080
```

`check` proves the path from `test1` through `test3` to `test2` can carry
port 8080, `add` builds the tunnel, `list` shows it with its id, and `remove`
takes it down again. A client on `test1` that connects to port 8080 on
`test1`'s `eth2` address now reaches the service listening on `test2`'s
loopback, and the reverse.

From Python, the same operations are `add_tunnel`, `add_tunnels`,
`discover_tunnels`, `remove_tunnel`, `remove_all_tunnels` and `check_tunnel`
in `otto.tunnel`:

```python
from otto.lab import get_lab
from otto.tunnel import add_tunnel, remove_tunnel

lab = get_lab()
added = await add_tunnel(lab, hosts=[("test1", "eth2"), ("test2", "eth2")], port=6001)
print(added.tunnel.id, added.created, added.carrier_fwd, added.carrier_rev)
await remove_tunnel(lab, tunnel_id=added.tunnel.id)
```

See [the tunnel Python API](../../extend/network-api.md#the-tunnel-python-api)
and the {doc}`API reference <../../api/tunnel>`.

## Project scope

`add` and `check` are scoped ({ref}`project-scope-hosts`): when a `--hosts`
entry or the `--dest` is outside the scope, the command refuses before any
device is contacted. `add` exits 1 with the refusal; `check` prints `cannot
check tunnel …: <refusal>`, puts the refusal in its `--report`, and exits 1.
`list`, `remove` and `add`'s conflict check are not scoped
({ref}`project-scope-exceptions`): they read the whole lab, so a tunnel stays
visible and removable after its hosts leave the run's scope.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | The command did what it was asked. For `check`, nothing failed (see {doc}`../check-verdicts`). |
| `1` | otto refused the request or a host failed: an unknown host or interface, a path `add` refuses, a conflict with a live tunnel, a malformed `--port` for `add`, a tunnel that did not come up, a `remove` that left a survivor or could not reach a host, a declined `--all` confirmation, or a `check` with a failing row. |
| `2` | A usage error: `remove` with neither an id nor `--all`, or an unknown `--protocol` for `check`. |

## Previewing: `--dry-run`

`--dry-run` (`-n`) is a global option, given before the subcommand. A dry
run contacts no device at all, not even for the read-only probes or Docker's
container check. Every answer it gives comes from `lab.json` and the options
you typed, and it says plainly what it could not check. `otto tunnel` builds a
deeper preview than most commands; see {doc}`../dry-run` for the contract
every command follows and for `--probe`.

```console
$ otto -n --lab unix tunnel add --hosts test1@eth2,test2@eth2 --port 6001
dry run test1 <-> test2: no device was contacted — nothing was read and nothing was changed
  would: build tun-098f8a7e38f8-6001: test1@eth2 -> test2@eth2, tcp:6001, delivering to 127.0.0.1 on test2
  would: carry fwd traffic on port 49152 and rev on 49153 — PROVISIONAL, see the first `not checked` line
  would: start each process below detached, with its argv[0] replaced by an `otto-tunnel:v2` sentinel …
  would: test2 fwd/egress: socat TCP4-LISTEN:49152,fork,reuseaddr TCP4:127.0.0.1:6001
  would: test1 fwd/ingress: socat TCP4-LISTEN:6001,bind=192.168.1.11,fork,reuseaddr TCP4:192.168.1.12:49152
  would: test1 rev/egress: socat TCP4-LISTEN:49153,fork,reuseaddr TCP4:127.0.0.1:6001
  would: test2 rev/ingress: socat TCP4-LISTEN:6001,bind=192.168.1.12,fork,reuseaddr TCP4:192.168.1.11:49153
  not checked: which ports are already bound anywhere on the chain, …
  not checked: whether this tunnel already exists. …
  not checked: whether the chain hosts actually have socat and/or bash. …
  not checked: the 4 launches themselves and the post-add verify. …
```

Read both halves. The `would:` lines are the exact commands, but:

:::{warning}
The two **carrier ports**, the ports the hops pass traffic on, are
provisional, and every command above names them. A real `add` first lists
the TCP and UDP listeners on every hop (`ss -Htln` and `ss -Huln`, or
`netstat -tln` and `-uln` where there is no `ss`), skips every port either
protocol holds, and draws two at random from above the highest ephemeral
port ceiling the hops report, so no hop's kernel can hand the same port to an
outgoing connection. The draw can land anywhere from that floor to 65535
(61000 to 65535 on a typical Linux host). The preview, which reads nothing,
shows the lowest ports above 49152 instead. Expect the real pair to differ
from the preview and from one real `add` to the next. `AddedTunnel.carrier_fwd`
and `carrier_rev` are `None` under a dry run for this reason.
:::

What each subcommand previews:

- **`add`** shows the resolved chain with its addresses, the tunnel id (a hash
  of the path and protocol, with the port as a suffix; nothing read off a
  device), one command per process, and the provisional carrier pair. The
  refusals that need no device are still made: an unknown host, an ambiguous
  or unknown `@iface`, a chain shorter than two hosts, a repeated host, a
  container in a position it cannot take, a `--dest` inside the path, an
  unsupported protocol, and a host declared `"has_bash": false` (see
  [Host requirements](endpoints.md#host-requirements)). A list or range of
  ports prints one plan per port. With `--exist-ok` or `--ensure`, each plan
  first says what `add` would look for among the live tunnels.
- **`remove`** shows what the reap would cover: which `has_bash` hosts it
  would scan and what it would kill. It never prints `removed (none found)`,
  which is a claim about live processes. `remove --all` still asks for
  confirmation unless you pass `--yes`.
- **`check`** shows every step a real check would take, with the scratch port
  left as `<scratch>`; see [its dry run](check.md#previewing---dry-run).
- **`list`** prints one line saying no host was scanned, since every row of
  its table is an observed process. It also leaves the `remove <TAB>`
  completion cache alone rather than emptying it from a scan that never ran.

```console
$ otto -n --lab unix tunnel list
dry run — no device was contacted, so no host was scanned; otto cannot say which tunnels are live, which are degraded, or which hosts are unreachable
```

The exception is a lab that declares no `has_bash` host: there is nothing to
scan, so a dry run gives the same complete, empty answer a real run gives.

A container endpoint previews much less. Its tunnel address is its Docker
bridge address, read with `docker inspect` on its parent, and the hops on
either side connect to that address. So a dry run has no command to show for
any hop, and says so:

```console
$ otto -n --lab unix tunnel add --hosts test1.project1.api,test1@eth2,test2@eth2 --port 8080
dry run test1.project1.api <-> test2: no device was contacted — nothing was read and nothing was changed
  would: build tun-6e3f6629afc2-8080: test1.project1.api -> test1@eth2 -> test2@eth2,
    tcp:8080, delivering to 127.0.0.1 on test2
  would: carry fwd traffic on port 49152 and rev on 49153 — PROVISIONAL …
  not checked: every process argv, because 'test1.project1.api' is a container endpoint …
```

From Python, a dry run shows on the return value: `AddedTunnel.plan` and
`RemovedReport.plan` hold a `DryRunPlan` (with `.would` and `.unchecked`),
and `TunnelDiscovery.not_measured` is `True` when a scan was declined. That
is a third state, distinct from "reachable and empty" and from
`unreachable`, because nothing was asked.

## Shell completion

`--hosts` tab-completes lab host ids. Once a host and a comma are typed, the
candidates narrow to hosts on the same `/24` as the last one entered. This is
a simple guess: it knows nothing of other interfaces' subnets or of container
parents.

`remove <id>` tab-completes from a short-lived cache of tunnel ids, kept for
two minutes. `otto tunnel list` fills it with a fresh scan on its way out;
`otto tunnel add` does not touch it; `otto tunnel remove` empties it. So a
`list` after a `remove` is what brings back completion for what is left. A
cold or emptied cache offers no suggestions until the next `list`.

## See also

- {ref}`lab-links` and
  [Network interfaces](../../configuration/lab/network-interfaces.md#network-interfaces),
  for the links and interfaces a tunnel uses.
- {doc}`../link/index`, to impair the links a tunnel rides.
- {doc}`../check-verdicts`, for the verdicts `otto tunnel check` reports.
- {doc}`../../architecture/subsystems/network`, for how tunnels are laid out
  on the hosts.

```{toctree}
:caption: Subcommands
:hidden:

add
list
remove
check
```
