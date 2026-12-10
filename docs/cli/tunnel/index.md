# otto tunnel

*Reference.*

`otto tunnel` creates, lists, and removes **host-resident bidirectional
tunnels** that carry a service's traffic across one or more lab hosts. To
degrade a link's traffic instead, see {doc}`../link/index`. The rules and
walkthroughs for `otto tunnel` are under `otto tunnel` in {doc}`../topics`.

A tunnel is an ordered chain of tagged processes (`socat` by default, or
`ssh`; see {doc}`carriers`), spawned directly on lab hosts, that carries the traffic end-to-end across
one or more hops. A tunnel rides one or more **links**: the topology edges
declared in `lab.json`, or derived from each host's management `hop` (see
{ref}`lab-links`). Links document routes that exist;
`otto tunnel add` is what actually stands traffic up over them — one `add`
builds one tunnel per port it is given
([Several ports at once](add.md#several-ports-at-once)), and tunnels on the
same route with different ports coexist. Links are the static
underlay, tunnels the dynamic overlay riding it (see
{doc}`../../architecture/subsystems/network` for the model).

Every capability is a plain callable first — `otto tunnel` is a thin CLI
wrapper over `otto.tunnel.add_tunnel` / `add_tunnels` / `remove_tunnel` /
`remove_all_tunnels` / `discover_tunnels` / `check_tunnel`. See the
{doc}`API reference <../../api/tunnel>` to call them directly from an
instruction, a test, or your own script.

```{note}
Every tunnel is **bidirectional** — a new flow can originate from either
end, each served by its own mirrored chain of processes. There is no
`--one-way` flag.
```

```{raw} html
:file: ../../_static/generated/termynal/help-tunnel.html
```

Create, list, and remove host-resident bidirectional tunnels. Multi-hop
chains are on {doc}`add`; see also {doc}`endpoints`, {doc}`carriers`,
{doc}`identity` and {doc}`portability`. To find out whether a path works before you build a
tunnel on it, run {doc}`check`; the versions otto has been proven on are
listed on {doc}`../known-good`.

```text
otto tunnel add    --hosts <h0[@if],h1[@if],...,hn-1[@if]> --port <P[,P | LO-HI]...> [--protocol tcp|udp] [--dest <host[@if]>] [--carrier <name>] [--idle-timeout <seconds>] [--exist-ok | --ensure]
otto tunnel list
otto tunnel remove [<id>] [--all] [-y]
otto tunnel check  --hosts <h0[@if],h1[@if],...,hn-1[@if]> --port <P> [--protocol tcp|udp|both] [--dest <host[@if]>] [--carrier <name>] [--report <path>] [-v]
```

## Subcommands

| Subcommand | Description |
| ---------- | ----------- |
| `add` | Create a bidirectional tunnel along an explicit host path (two or more hosts) |
| `list` | List every live tunnel discovery finds right now |
| `remove` | Remove a tunnel by id, or every tunnel with `--all` |
| `check` | Build a throwaway tunnel on a path and prove TCP and UDP payloads flow through it, both ways |

## Options

| Option | Applies to | Description |
| ------ | ---------- | ----------- |
| `--hosts` | `add`, `check` | Ordered `host[@iface]` path, two or more entries; `@iface` only needed when a host has more than one interface |
| `--port` | `add`, `check` | Service port, used at both endpoints; `check` only looks at it, and builds on a scratch port. `add` also takes a list and `LO-HI` ranges, one tunnel per port; see [Several ports at once](add.md#several-ports-at-once) |
| `--protocol` | `add`, `check` | `tcp` (default for `add`) or `udp`; `check` also takes `both`, its default |
| `--dest` | `add`, `check` | Far-end delivery override; defaults to loopback on the last `--hosts` entry |
| `--carrier` | `add`, `check` | Tunnel transport, applied chain-wide: `socat` (the default), `ssh`, or a registered custom carrier. See {doc}`carriers` |
| `--idle-timeout` | `add` | Drop a TCP connection or UDP flow idle this many seconds; default never, and refused with `--carrier ssh`. See [Idle timeout](add.md#idle-timeout) |
| `--exist-ok` | `add` | Succeed with a tunnel already up when it matches in every setting. See [When the tunnel is already up](add.md#when-the-tunnel-is-already-up) |
| `--ensure` | `add` | Like `--exist-ok`, and rebuild a degraded match. See [When the tunnel is already up](add.md#when-the-tunnel-is-already-up) |
| `--report` | `check` | Also write the full result as JSON to this path |
| `-v, --verbose` | `check` | Also print every probe's raw output |
| `--all` | `remove` | Reap every otto tunnel |
| `-y, --yes` | `remove` | Skip the `--all` confirmation prompt |
| `<id>` (argument) | `remove` | Id of the tunnel to remove |

## Project scope

`add` and `check` are scoped ({ref}`project-scope-hosts`): when a `--hosts`
entry or the `--dest` is outside the scope, the command refuses before any
device is contacted.  `add` exits 1 with the refusal; `check` prints
`cannot check tunnel …: <refusal>`, puts the refusal in its `--report`, and
exits 1.  `list`, `remove` and `add`'s conflict check are not scoped
({ref}`project-scope-exceptions`).

## Previewing: `--dry-run`

`--dry-run` (`-n`) is a **global** option — `otto -n --lab unix tunnel add
…`. **A dry run contacts no device at all**, not even for the read-only probes
and not even for docker's container-liveness check. So every answer it gives
comes from `lab.json` and the options you typed, and it says plainly what it
could not check.

`otto tunnel` is one of the commands that opts into a deeper preview instead of
stopping at the CLI seam — see {doc}`../dry-run` for the contract every command
follows, what the opt-in buys, and `--probe`.

```console
$ otto -n --lab unix tunnel add --hosts test1@eth2,test3@eth2,test2@eth2 --port 8080
dry run test1 <-> test2: no device was contacted — nothing was read and nothing was changed
  would: build tun-f68934aae535-8080: test1@eth2 -> test3@eth2 -> test2@eth2,
    tcp:8080, delivering to 127.0.0.1 on test2
  would: carry fwd traffic on port 49152 and rev on 49153 — PROVISIONAL, see the first
    `not checked` line
  would: start each process below detached, with its argv[0] replaced by an `otto-tunnel:v2`
    sentinel …
  would: test2 fwd/egress: socat TCP4-LISTEN:49152,fork,reuseaddr TCP4:127.0.0.1:8080
  would: test3 fwd/relay: socat TCP4-LISTEN:49152,fork,reuseaddr TCP4:192.168.1.12:49152
  would: test1 fwd/ingress: socat TCP4-LISTEN:8080,bind=192.168.1.11,fork,reuseaddr
    TCP4:192.168.1.13:49152
  … (2n lines: one per process, fwd then rev)
  not checked: which ports are already bound anywhere on the chain …
  not checked: whether this tunnel already exists …
  not checked: whether the chain hosts actually have socat and/or bash …
  not checked: the 6 launches themselves and the post-add verify …
```

Read both halves. The `would:` lines are the exact argv, but:

:::{warning}
**The two carrier ports are provisional, and every argv above names them.** A
real `add` first probes every hop for both TCP and UDP listeners
(`ss -Htln`/`ss -Huln`, falling back to `netstat -tln`/`-uln`) and skips every
port either protocol already holds, then draws two at random from above the
highest ephemeral ceiling the chain reports (so no hop's kernel can hand the
same port to an outgoing connection). Each is drawn from every free port
between that floor and 65535, thousands of candidates, so it can land
anywhere in that span: 61000–65535 on the unix bed. This preview instead
shows the lowest free one above the `[49152, 65535]` floor, since it has
only your `--port` to go on and contacts nothing. Expect the real pair to differ every time —
not just from this preview, but from the last real `add` too; if a real run
also finds one taken, all 2n command lines change again.
`AddedTunnel.carrier_fwd` / `carrier_rev` are `None` under a dry run for
exactly this reason — the provisional pair is in the plan, labelled, and
nowhere else.
:::

What each command shows:

- **`add`** — the resolved chain with its addresses, the tunnel id (which
  hashes path + protocol + port, none of it read off a device), the 2n argv,
  and the provisional carrier pair. Refusals that need no device are still
  made: an unknown host, an ambiguous or unknown `@iface`, a chain shorter
  than two hops, a repeated host, a container in an illegal position, a
  `--dest` inside the path, an unsupported protocol, and the
  [`has_bash=False` refusal](endpoints.md#host-requirements). A list or
  range of ports prints one plan per port, each with its own provisional
  pair. With `--exist-ok` or `--ensure`, each plan first says what `add`
  would look for among the live tunnels.
- **`remove`** — the *scope* of the reap: which `has_bash` hosts would be
  scanned, and what the kill would match. It never prints
  `removed (none found)`; that line is a claim about live processes.
- **`check`** — every step a real check would take, with the scratch port
  left as `<scratch>`; see [its dry run](check.md#previewing---dry-run).
- **`list`** — one line saying no host was scanned. Every row of that table is
  an observed process, so there is nothing left to show; a dry run also leaves
  the `remove <TAB>` completion cache alone rather than emptying it from a scan
  that never ran. The exception is a lab that declares no `has_bash` host:
  there is nothing to scan, so `list -n` gives the same complete, empty answer
  a real run gives — banner and all — including the cache write.

**A container endpoint previews much less.** A container's tunnel address is
its docker bridge ip, read with `docker inspect` on the parent, and the hops
either side of it connect *to* that address — so a dry run has no argv to show
for any hop, not just for the container. It says so rather than guessing:

```console
$ otto -n --lab unix tunnel add --hosts test1.project1.api,test1@eth2,test2@eth2 --port 8080
dry run test1.project1.api <-> test2: no device was contacted — nothing was read and nothing was changed
  would: build tun-6e3f6629afc2-8080: test1.project1.api -> test1@eth2 -> test2@eth2,
    tcp:8080, delivering to 127.0.0.1 on test2
  would: carry fwd traffic on port 49152 and rev on 49153 — PROVISIONAL …
  not checked: every process argv, because 'test1.project1.api' is a container endpoint …
```

Programmatically, a dry run is visible on the return value:
`AddedTunnel.plan` / `RemovedReport.plan` is a `DryRunPlan` (with `.would` and
`.unchecked`), and `TunnelDiscovery.not_measured` is `True` whenever a scan was
declined — a third state, distinct from "reachable and empty" and from
`unreachable`, because nothing was asked. `discover_tunnel_records` (the monitor's source) raises
`TunnelNotMeasuredError` rather than returning `[]`, so the dashboard keeps its
last known tunnel set instead of blanking the overlay.

## Shell completion

`--hosts` tab-completes lab host ids; once a host and a comma are typed,
the remaining candidates narrow to hosts on the same `/24` as the
last-entered one — a simple heuristic with no per-interface subnet or
container parent-adjacency awareness.

`remove <id>` tab-completes from a short-lived cache (2-minute TTL) of
tunnel ids. `otto tunnel list` populates it with a fresh live scan on its
way out; `otto tunnel add` does not touch it. `otto tunnel remove` empties
it rather than repopulating it, so a `list` right after a `remove` is what
re-warms completion for what's left. A cold or emptied cache simply offers
no suggestions until the next `list`.

```{toctree}
:caption: Subcommands
:hidden:

add
list
remove
check
```
