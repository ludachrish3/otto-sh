# Links & tunnels

otto models a lab's connectivity as two layers that share the same lab data
but answer different questions. The user-facing workflows live in
{doc}`otto link <../../cli/link/index>` and
{doc}`otto tunnel <../../cli/tunnel/index>`. **Static links** are the topology's *underlay*
— the `(host, interface)` edges that already exist, and the place where
traffic impairment (`tc`) actually attaches. **Tunnels** are a *dynamic
overlay* — end-to-end forwarding paths that `otto tunnel add` stands up over
that connectivity as host-resident processes. The two are deliberately
separate subsystems: a tunnel is never impaired directly, but impairing a link
a tunnel happens to ride degrades that tunnel's traffic realistically, for
free, because the degradation lives on the link the tunnel rides, not in otto.

Neither layer keeps a private ledger of live state. A link's impairment *is*
its kernel qdisc; a tunnel *is* its running, tagged processes. Everything
`otto link list` / `otto tunnel list` report is reconstructed by reading the
hosts live — which is why both are honest about a host they could not reach
rather than silently dropping it.

## Static links

**One edge type, two origins.** A `Link` is a single model regardless of where
the edge came from: an explicit route declared in `lab.json`'s `links`, or one
*derived* at lab-load time from a host's management `hop` chain
({mod}`otto.link.derive`) — the SSH/telnet path otto already uses to reach a
host is itself a topology edge. Each end of a link is a `(host, interface)`
pair; that interface is the netdev where a netem qdisc attaches. Declared links
carry a readable identity — an explicit `name`, or an `<a-host>--<b-host>`
handle otto derives — in an id-space disjoint from tunnels, so a live tunnel
and the declared route it realizes never collide.

**State lives in the kernel.** There is no impairment ledger. The `tc qdisc`
configuration on a placement's netdev *is* the impairment state; `otto link
list` reconstructs every link's condition from live `tc qdisc show` (plus `tc
filter show` for scoped trees). This is also why otto is conservative about
what it touches: it only ever mutates qdisc trees whose shape it recognizes as
its own, and reports a root qdisc it did not generate as *foreign* rather than
clobbering it.

**Placements: two directions, resolved independently.** A link's two
directions are separate *placements*, each with its own netem qdisc, so they
can be impaired asymmetrically. Where a direction's placement lands is resolved
at impair time ({mod}`otto.link.placement`). In the default **endpoint mode**
each direction lands on its own physical endpoint interface, or, when only one
end is marked `netem_capable`, both land on that end's interface: one on what it
sends and one on what it receives. A placement therefore names a host, a netdev
and a **way**, `out` or `in`. A link may instead
name an in-path middlebox in its `impair` field, in which case both directions
place on that host — and the *facing* interface is never declared: otto
resolves it by matching each endpoint's IP against the middlebox's live
interface subnets (`ip -o addr show`), so a middlebox with no interface on an
endpoint's subnet fails loud, and that failure doubles as the "is this host
actually in the path" check. The link-level `impair` field names only *where*
the impairment is serviced; a host's separate `impairer` pin names *which*
implementation services it — one field per concern, so adding an impairer never
has to touch a link's placement.

**Whole-interface versus port-scoped.** A placement is impaired one of two
ways, and never both at once. The default degrades the entire netdev — one root
netem qdisc, every packet treated alike. Port scoping instead builds a classful
`prio` tree: the kernel-default three bands carry unmatched traffic exactly as
an unshaped interface would, and each port selector adds one more band with its
own netem leaf and one or more `u32` filters — one entry per mask-aligned port
block of the selector's range — steering that service's traffic into it. The
two shapes are mutually exclusive on one placement because they are different
qdisc roots; here too the only state is the kernel's, and `list` rebuilds the
whole scoped tree from `tc qdisc show` + `tc filter show`.

Each selector's band is reached through one **pref** per (side, protocol) slot
it covers — 1, 2, or 4 prefs, each holding every one of that slot's port-block
entries — computed as `pref = 1000·side + 200·tier + 10·band + proto` (side:
0 = dst, 1 = src; tier: how many of protocol/side this selector leaves
*un*-narrowed, 0-2; band: 4-11, the selector's own band; proto: 0 = tcp, 1 =
udp). The kernel walks filters in ascending pref and steers a packet into the
first one that matches, so that walk order *is* the precedence: every
destination-side pref precedes every source-side one, and within a side a
strictly narrower (lower-tier) selector's pref always precedes a wider one's.
No otto-side ordering state exists — the pref arithmetic alone fixes which
selector a packet lands in, independent of the order selectors were applied
in.

**Never sever otto's own path.** A link's netdev may be the very interface otto
reaches a host *through*, or the path to a host behind it. One function,
`otto.link.protect.protected_traffic`, works out for each placement which of
otto's connections the netdev carries. Such a netdev is impaired behind a
guard: a `prio` root whose first band carries otto's login ports, ARP, DHCP,
ICMP destination-unreachable and IPv4 packets with options unimpaired, with
the impairment on the band behind it. When a guard cannot be trusted (an IPv6
leg, an unknown port or address, a lower device, an impairer without a guard)
the placement is refused before any host is mutated, as is any link touching
the local host. The invariant is simple: impairing the lab must never lock
otto out of the lab. `repair` does not work out a guard, because clearing a
qdisc cannot degrade a path. The local-host refusal still applies to it:
otto runs no `tc` on its own machine. The user-facing rules are in
{doc}`../../cli/link/safety`.

**Received traffic is impaired on a device of otto's.** Linux queues only what
an interface sends, so for the `in` way otto creates an `ifb` device, puts the
usual tree on it, and redirects what the interface receives to it
({mod}`otto.link.receive`). Everything above that is shared with the `out` way:
the same impairer writes and reads the tree, with another device name. The
order of the steps keeps a killed otto harmless. The tree is built before the
redirect, so no packet meets a half-built one. An impairment is taken down in
one order everywhere, for a repair, an expiry, an undo and a check: the tree,
the redirect, the device. After the first step nothing is impaired, so whatever
fails later is a leftover. The redirect goes before the device, because a redirect to a device that is gone drops every
packet. An ingress hook otto did not create is never changed, so the `in` way
is refused beside one.

**The device says by itself whose it is.** Its name holds the index of the
interface it serves, `ottoifb<index>`, and it is created with an address only
otto uses. Both are there from the first moment, so no device is ever without
an owner, and two runs on different interfaces never want the same name. The
mark is the only record: `list` and `repair --all` find what an earlier run
left, also when the link is no longer in the lab data. A device belongs to its
interface as long as that exists, and only work on that interface touches it.
When no interface has the index any more, a sweep removes the device, unless
somebody else put something on it. The device that `impair` first tries the host
out on is named `ottotry<index>` and carries the same address.

**A tree on what an interface sends carries otto's mark as well.** So `list` and
`repair --all` also find such a tree where no link places one. One `tc qdisc show`
per host only names candidates, by the roots the impairer says it writes
({attr}`~otto.link.params.LinkImpairer.own_roots`). Each candidate is then read by
itself and judged by its mark alone, and a clear judges it once more right before
it deletes. Where a link places, a netem root without the mark still counts as
otto's; here it never does.

**A host can be impaired by itself.** `otto host <id> impair` and `repair`
({mod}`otto.link.host_form`) go through the functions that change a site for a link.
What a link knows and a host does not is an owner ({class}`~otto.link.site.Owner`): the
words of a refusal, the command that repairs, the tag of a timer. The owner decides
nothing. Two things differ, and are said when the change is made: only the mark says what
is otto's, because no link says what to expect there, and an answer of the host that was
cut off never counts as clean. A parity test drives both forms with the same input.

**A host can be asked by itself.** Because the marks are enough,
{meth}`UnixHost.impairments() <otto.host.impair_verbs.ImpairVerbs.impairments>` needs no lab and no
link. The command `otto host <id> impairments` uses the lab only to find the host.
The method uses the same two readers as the lab-wide sweep
({mod}`otto.link.host_reads`), so both see the same trees and devices. They return what
each read gave, a failure too. What a failure means is for the caller: the sweep looks
over a host without `tc`, and the host's own verb reports it. The verb is also stricter:
an answer that does not say what is there is a failed read, and so is a connection that
ends in the middle. And it calls something an impairment of what an interface receives
only when otto's own redirect comes first in the hook. The host classes sit below
`otto.link`, so the verb goes through a slot ({mod}`otto.link.host_slot`) that
`otto.link` fills when it is imported, and the link code loads when the verb first runs.

Everything otto decides about a receiving side comes from one reading of it
({func}`~otto.link.sitecore.view_site`). The `--expire` timer judges by the same
patterns, written as shell text.

**Mutations are verified, never half-applied.** Applying an impairment is
merge-read-modify-verify ({mod}`otto.link.sitecore`): otto reads a placement's
current netem, overlays only the parameters this call changed, writes the
result, then re-reads to confirm it matches. If any placement in a
multi-placement call fails, every placement already touched is rolled back to
its prior state before the error surfaces, so a partly-applied impairment is
never left behind ({func}`~otto.link.sitecore.impair_sites` owns that rollback).

**An expire timer never acts on a tree that is being changed.** An `--expire`
timer is a detached process on the host, so it can come due at any moment of a
change. otto therefore stops its process group before it reads the tree, and
waits until the host's process list shows it stopped. A change that succeeds
kills it. A change that fails lets it run on, which is why a rolled-back
impairment still clears itself at its original end time. Three rules decide
what happens to a timer ({mod}`otto.link.sitecore`; {mod}`otto.link.timers` does
the stopping and starting):

- otto signals only the timers of the impairment it changes, never the timer
  of another port selector on the same interface.
- A timer may run on only while the tree still holds what the timer clears. Its
  own command line says what that is. Any other timer could only remove
  somebody else's impairment, so it is killed.
- A timer that was already stopped when otto found it is never continued:
  another otto holds it, or was killed while it did.

Every step waits for a state read back from the host. The time limits only turn
a wait that would never end into an error.

## Tunnels

**A tunnel is a chain of tagged processes.** `otto tunnel add` builds exactly
one tunnel: an ordered path of hosts realized as processes spawned directly on
each host in the chain. otto builds only the path named — it never auto-routes
from the lab topology. Each host in the chain carries **two** tagged processes,
one per direction; an endpoint's pair terminates the tunneled protocol
(ingress and egress), an intermediate hop's pair only relays the carrier
onward — a stream for a TCP tunnel, individual datagrams for a UDP one. What
actually runs at each role is a pluggable `TunnelCarrier` — socat by default,
or ssh — applied chain-wide. A carrier may also prepare the hops before the
launch (`TunnelCarrier.prepare`): the ssh carrier gives each hop a key and
admits it on the hops that hop logs in to, since each of its processes is an
`ssh -L` master logged in to the next hop ({doc}`../../cli/tunnel/carriers`).

**Bidirectional by construction.** Every tunnel is two mirrored chains. A
single chain is already two-way for an in-flight exchange — socat relays
replies back over the same connection that carried the request — so the
mirrored second chain exists to let a *new* flow originate at the far endpoint,
not just the first-listed one. That symmetry is why delivery defaults to
loopback rather than an endpoint's own data-plane IP: that IP is already bound
by the reverse chain's ingress listener, and delivering there would loop a
datagram straight back into the tunnel. `--dest` overrides delivery on the far
endpoint only, relaying onward so the packet arrives sourced from that
endpoint's own interface.

**Identity is the ordered path.** A tunnel's id is `tun-<hex>-<port>` — twelve
hex characters hashed from the ordered chain (every hop, in order, plus
protocol) with the port appended readably. The path is deliberately *not*
normalized: `a,c,b` and `b,c,a` hash differently, and the reverse is rejected
as a bind conflict rather than treated as a new tunnel, because the same two
hosts cannot hold two ingress binds on the same port. `--dest` is excluded from
the id on purpose — the same route, port, and protocol with a different
destination is the same ingress claim, so it is a conflict, not a sibling.
These ids share no space with declared links.

**Building atomically.** `add` resolves every hop, computes the id, and checks
it against the live tunnels discovered right now — declared links make no port
claims, so they never enter this check. It then spawns the processes
downstream-first per direction, so a listener always exists before anything
upstream connects to it, and **verifies** every expected process actually came
up before reporting success. If any is missing, `add` tears down everything it
already started and raises — no half-built tunnel survives a failed `add`.

**Discovery reconstructs from a single survivor.** Tunnels keep no ledger
either: discovery ({mod}`otto.tunnel.discovery`) is a `(command, pure parser)`
pair — one portable `ps` run on every eligible host, plus a pure function
turning its output into observations, the same shape the monitor's parser
contract expects — a resemblance that is now WIRED, not just structural (see
"Tunnels in the monitor" below). Every tagged process carries an
`otto-tunnel:v2:` sentinel (`v1` before 0.22, still read; see
[Labs shared by two otto versions](../../cli/tunnel/identity.md#labs-shared-by-two-otto-versions)) in
its `argv[0]` that self-describes that process's role, direction, and the
tunnel's full path, so *any one* surviving process is enough to reconstruct the
whole intended tunnel. Discovery therefore survives every other chain host
being down, and reports a tunnel as `degraded` or uncertain (`?`) rather than
silently dropping a host it could not scan.

**Processes outlive the command that made them.** So a tunnel persists past the
`otto tunnel add` invocation and the SSH session that launched it, each process
is started detached and owner-agnostic — `systemd-run --user --collect` where a
user systemd manager exists, falling back to a plain `setsid`-detached process
where it does not (older distros, and inside Docker containers). The socat
address forms, the `exec -a` argv-tagging trick, and the discovery `ps` command
all stay within an old-stable portability floor, so the same mechanism works on
long-lived lab hardware as on a current distro. The docker-endpoint e2e suite
exercises that floor against a `centos:7` (arm64) container — no systemd, so
the `setsid` launch path, old-procps `etime` parsing, and old-bash `exec -a`
are what actually run there. True CentOS-6/2.6.32 validation remains a
documented manual check.

**Tunnels in the monitor.** The live tunnel set rides the monitor's own
session wire as `TunnelRecord` rows ({mod}`otto.models.monitor`) — id,
protocol, service port, ordered hop path, `ok`/`degraded`/`uncertain`
status, carrier counts, and age. `SessionRecord.tunnels` carries the current
set; on the live stream, `MonitorSessionFragment.tunnels` is a
REPLACE-semantics field — `None` means no tunnel update in that fragment, a
list (including `[]`) replaces the session's set wholesale, the same
last-known-state contract the `meta` field already follows. A collector-side
loop drives this: `MetricCollector._tunnel_loop`, a sibling of the metric
bucket loops, runs on the collector's own collection interval and is fed an
injected `discover_tunnel_records` callable rather than importing
`otto.tunnel` directly — the monitor package stays tunnel-blind, and the
adapter from `DiscoveredTunnel` to `TunnelRecord` lives tunnel-side, in
{mod}`otto.tunnel.discovery`'s sibling module `otto/tunnel/records.py`;
{func}`otto.monitor.live.run_live` composes the callable over the *whole lab*, not the
monitored host subset, since a tunnel can traverse hosts otto isn't
otherwise polling. On the monitor side, persistence is last-known-state
only, not a timeline: the `sessions` table's `tunnels_json` column (added to
the v2 schema in place, the `chart_map_json` precedent — no migration) holds
the current set as JSON, overwritten on change, with no per-tick history. A
scan that reaches none of the lab's scannable hosts is a *failed* scan, not
an empty lab:
`discover_tunnel_records` raises rather than returning `[]`, so the
collector's tunnel loop keeps the last known set — never blanks it — and
logs a warning, the same "guard what you emit" rule the metric-collection
paths already follow. A scan that was never *issued* — `otto -n`, where
`otto.tunnel`'s read funnel refuses before any host is contacted and
`TunnelDiscovery.not_measured` comes back `True` — is the second way to reach
that raise, and it needs its own arm: the discovery is empty with an **empty**
`unreachable` list, so the all-unreachable count can never fire for it. It
raises `TunnelNotMeasuredError` rather than `TunnelScanFailedError`, because
the warning the collector logs is the whole product there and "reached none of
the lab's N scannable hosts" would accuse a bed nobody spoke to. The monitor's
topology view renders this set as an overlay along the links each tunnel's hop
path traverses; see
[Topology view](../../cli/monitor/dashboard.md#topology-view) for what that
looks like.

## Where the code lives

Static links — `otto.link`:

- {mod}`otto.link.model` — the `Link` edge type, shared by declared and derived
  routes
- {mod}`otto.link.derive` — resolves hop-derived edges at lab-load time
- {mod}`otto.link.placement` — endpoint-versus-middlebox placement resolution
  and the facing-interface match
- {mod}`otto.link.params` — `ImpairmentParams`, the unit and merge rules, and
  the impairer contract: `LinkImpairer`, `ScopedState` and the selector bands
- {mod}`otto.link.options` — the impairment options, declared once, and what
  their spellings mean
- {mod}`otto.link.impairer` — the `IMPAIRERS` registry; names the stock netem
  impairer by reference, so reading it never imports netem
- {mod}`otto.link.netem` — the `tc`/netem impairer: whole-interface and the
  scoped `prio` tree
- {mod}`otto.link.receive` — the `ifb` device and the redirect that let the same
  tree impair what an interface receives
- {mod}`otto.link.roots` — what is at the root of an interface, and whether otto may
  write to it
- {mod}`otto.link.hostio` — how a read or a privileged command reaches a host,
  and the three errors a link's host work raises
- {mod}`otto.link.commands` — the order of every `tc` command that changes an
  interface, and the scripts and command line an expire timer runs
- {mod}`otto.link.site` — what an interface-and-way is: the place an
  impairment lives and what was verified there
- {mod}`otto.link.sitecore` — impair, clear, read and restore on one site,
  with the merge-read-modify-verify of each mutation, what undoes it, and which
  expire timers are kept
- {mod}`otto.link.rollback` — what of the earlier impairment is as it was after a
  change was put back, and what the warning tells a person to do
- {mod}`otto.link.timers` — an expire timer's life on a host: confirmed, paused,
  continued, discarded
- {mod}`otto.link.resolve` — which placements lab data alone gives a link
- {mod}`otto.link.manage` — the orchestration behind `impair`/`repair`/`list`:
  resolving a link to placements, and the reports
- {mod}`otto.link.host_reads` — what one host has of otto's on its interfaces, read
  without asking the lab: one reader for each way
- {mod}`otto.link.host_form` — what `otto host <id> impair`, `repair` and `impairments` do
- {mod}`otto.link.host_slot` — how a host's own verb reaches the link code above it,
  and the reports it returns
- {mod}`otto.link.sentinel` — tags the detached `--expire` timer processes

Tunnels — `otto.tunnel`:

- {mod}`otto.tunnel.model` — `Tunnel`/`TunnelHop` and the ordered-chain id
- {mod}`otto.tunnel.socat` — the socat carrier and the pure command-builder
  layer it wraps
- {mod}`otto.tunnel.ssh` — the ssh carrier: one `ssh -L` master per process,
  and the hop-to-hop login its `prepare` sets up
- {mod}`otto.tunnel.manage` — `add`/`remove` orchestration, the post-launch
  verify and teardown
- {mod}`otto.tunnel.discovery` — the `(command, pure parser)` live scan
- `otto/tunnel/records.py` — the discovery-to-`TunnelRecord` adapter that
  feeds the collector's tunnel loop, keeping `otto.monitor` free of any
  import on `otto.tunnel`
- {mod}`otto.tunnel.sentinel` — the `argv[0]` sentinel codec that makes every
  process self-describing
