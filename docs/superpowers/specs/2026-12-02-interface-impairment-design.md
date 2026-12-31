# Impairing an interface on a host, and links through it (#596)

Approved by the maintainer on 2026-12-03, after three rounds of design
review. The structure (interface-first) has not changed since the first
draft.

## Why

otto can degrade a link (delay, jitter, loss, rate, corruption, duplication,
reordering), but only when the lab spells the link out: both ends declared,
each end naming its interface, and neither interface being the one otto logs
in through. A user with ordinary hosts, each with one interface and nothing
declared but an `ip`, cannot impair anything:

- a link end that names no interface is refused ("has no named interface");
- the interface otto reaches a host through is refused outright, and on a
  one-interface host that is the only interface;
- there is no way to say "impair this interface on this host" without a link;
- only what a host sends is shaped, so a link with one unix end and one
  device that cannot be impaired can only ever be impaired in one direction.

## Goal

With minimal configuration, a user can impair what a unix host sends and
receives on one of its interfaces, from the command line or from a test or
instruction in Python, and every link impairment is that same operation
applied at the link's ends.

- A host with one interface needs nothing named.
- A host with several declares them, and the user picks one
  (`--interface` / `-i`).
- The host form has exact parity with the link form: every impairment, every
  option, the same merge and clear rules.
- otto's own session traffic is never impaired.

Decided by the maintainer on 2026-12-02: the interface is the primitive
(approach 1 below); on the interface otto logs in through, everything is
impaired except otto's own session; an `async with` block restores what was
there before it, not merely clears; the host verbs are `@cli_exposed`
methods; unix hosts first, containers as a later task of this same issue.

Decided by the maintainer on 2026-12-03:

- Every host gains a `netem_capable` flag, off by default. otto impairs,
  reads and sweeps only hosts whose lab entry turns it on, and runs no `tc`
  or related command on any other host (§1). Labs that impair links today
  must add the flag to those hosts: a breaking change, accepted.
- A link with otto's own machine at one end (`local--test1`, which otto
  derives from its login path) stays refused; the host form serves that
  case.
- `otto run status` keeps showing all impairment state, and `otto link
  list` shows every impairment too, host-level ones included. One function
  gathers the state into one report; the two commands only render it (§9).

## Non-goals

- Host families without an impairer (embedded, Zephyr): setting
  `netem_capable` on one is a load error naming the family. BusyBox is a
  unix profile with the netem impairer: it gets everything here that its
  tools support, and `--expire` still needs bash, as today.
- IPv6 filters. Port-scoped impairment and the session guard match IPv4.
- A new impairer kind. `register_impairer` is unchanged and stays; what an
  impairer may be asked for grows by optional capabilities (§11).
- Precision. The bed judges stay ballpark judges. Receive-side impairment is
  the same configuration at a different point, not the same physics (§6).
- Undeclared interfaces. An interface is one the lab declares, or the one
  otto's session arrives on.
- A lock between two otto processes changing one interface at once.
- Labs whose management path is asymmetric (replies leave by a different
  interface than requests arrive on, by policy routing or multipath). The
  guard's evidence assumes symmetric paths, and the docs say so.

## Anti-goals

- A link that can be impaired today keeps the same effect on traffic,
  wherever otto can show the interface carries neither its session nor its
  path to another host. State and timers written by an older otto still
  read back and clear.
- No second owner of an interface's state. The kernel stays the only record:
  qdiscs, filters, otto's own ifb devices, and timer processes.
- otto never makes up an interface name, and never removes state it cannot
  recognise as its own.
- Receive-side shaping is never silently skipped, and never silently
  substituted with send-side shaping.
- No impairment is ever active, even for one command, on a path the next
  command needs.

## Approaches

1. **Interface-first (chosen).** One primitive: an interface on a host,
   impaired on what it sends, what it receives, or both. `host.impair` calls
   it; `otto link impair` applies it at a link's ends. Interface lookup,
   safety, timers, sweeps and restore exist once. Cost: the inside of today's
   link impairment is reworked, under its existing tests.
2. **Host form as a one-ended link.** Less rework, but a link's identity and
   directions are defined by two ends, and receive-side shaping is still
   needed underneath.
3. **A separate host subsystem.** Two owners of one interface's state, and
   every rule written twice. Ruled out.

## Design

### 1. The primitive: a site

A **site** is `(host, netdev, way)`: what the host sends on that netdev
(`out`, today's only case) or receives on it (`in`). It is the physical key.
Reading state, refusing foreign state, merging, applying, verifying by
read-back, timers, rollback and restore are all per site, and exist once, in
`otto.link`. Work on a list of sites is deduplicated by site first.

A **site record** is the public, per-site result: host, netdev, way, the
parameters, the selector, and the exempt traffic (§3). `Placement` stays the
link-side type (host, netdev, the link's flow direction) and gains `way` at
the end, defaulting to `out`. A site is not a `Placement`: the host form has
no link direction and invents none.

Naming: users see `--direction in|out` on the host form. In the model the
field is `way`, because `direction` already means a link's flow.

State on a site belongs to the site, not to whoever asked. A host impairment
and a link impairment on one site merge into one state, either `repair`
clears all of it, and an impairment without `--expire` merged onto one with
a timer cancels the timer, as impairing a link twice does today.

**The `netem_capable` flag.** A field on every host's lab entry, false by
default. It is declared on the base host spec and the base host, unlike
`docker_capable`, which is unix-only, so every family and otto's own
machine answer it (false unless set). A host class or profile default may
turn it on, by the rule `docker_capable` follows. One predicate,
`is_netem_capable(host)`, is the answer to "may otto impair this host",
asked from lab data alone:

- `impair`, `repair`, `impairments`, the listing's live read, `otto link
  check` and every sweep act only on hosts with the flag. On any other host
  otto sends nothing: no `tc`, no `ip`, no probe.
- The gate sits in the lab-data half of the one resolver (§2), ahead of
  every host command, so "sends nothing" holds by construction. Every site
  that decides this today moves onto it: `_impairer_for` and its callers,
  `_resolve_placements` (which reads addresses before any impairer check),
  `impairment_refusal`, `_clearable_directions`, `otto link check` (which
  hard-codes the netem impairer), the timer scan and `cancel_all_timers`,
  and cleanup and status through `repair_all` and `read_link_states`.
- Asking to impair, repair or read a host without it is refused with one
  sentence, the same from every entry point, saying what to add and where:
  `host 'test1' is not marked netem_capable; add "netem_capable": true to
  its entry in lab '<lab>'`. Repair refuses this way too; it never answers
  "nothing to clear" for a host it did not look at.
- A link end on such a host counts as "cannot be impaired" (§6). An in-path
  link needs the flag on its middlebox, and only there.
- The flag gates; the existing `impairer` and `valid_impairers` fields still
  choose the backend (every unix host has `impairer = "netem"` by default,
  so that field cannot mean "can be impaired"). The flag on a host whose
  family has no impairer menu is a load error naming the family.
- Where a container carries the flag is settled with containers (step 5).
- A flagged host that turns out to lack the tool is a lab error, reported
  as one by `otto link check`, by `impair`, and by the sweeps (§9).

The name follows the maintainer's wording; it gates a custom registered
impairer too.

**otto's mark.** Today a whole-interface impairment is a bare netem root
with nothing saying it is otto's; it is taken as otto's because a link names
the interface. With a host form and host-wide sweeps that is no longer
enough. From this work on, every tree otto writes is recognisable by itself:
a whole impairment's netem root carries a fixed otto handle (a nonzero
major below `8000:`, the range the kernel never assigns by itself, and
distinct from otto's other handles), read back by the parser, and the scoped
and guarded trees keep their exact otto layout. A bare netem root without
the handle is the legacy form: otto's only on a site a link resolves to, as
today, and never elsewhere.

### 2. Which interface

One resolver. Its lab-data half is today's `_resolve_endpoint` in
`otto.link.derive` (a declared name must exist; exactly one declared is
picked; several without a choice is an error) and is reused by the host
form, with one function wording the "several interfaces" error. Its live
half is new and is the only place a host is asked.

| Asked for | The lab says | The interface is |
|---|---|---|
| a link end | names it, or the host declares exactly one | that one (today) |
| a link end | host declares none | the netdev `ip route get <the other end's address>` names on that host |
| a link end | host declares several, none named | load error (today) |
| the host form | `-i <name>` | that one; it must be declared on the host, or be the management interface |
| the host form | no `-i`, exactly one declared | that one |
| the host form | no `-i`, none declared | the netdev carrying the host's management address (§3) |
| the host form | no `-i`, several declared | error listing them |

Where the live half cannot answer, it refuses and says what to declare; it
never picks:

- the management address sits on several netdevs: error listing them;
- there is no answer (the other end's address is a hostname, the route
  lookup fails, the management address is unknown): error saying to declare
  `interfaces` on the host;
- the answer is loopback: the same error. A port-forwarded host
  (`ip: 127.0.0.1`) is resolved through its session's real address (§3),
  never to `lo`.

The route lookup is the one function for "which netdev reaches this
address", used here and for a hop's dependents (§3). In-path links keep
today's facing-subnet lookup, so their placements do not move.

`repair` and `impairments` on the host form need no `-i`: without it they
act on everything of otto's on the host, on any netdev, through the
per-host read of §9 (so a marked impairment a link placed there is
included: state belongs to the site). The host form never claims a legacy
unmarked netem root, with or without `-i`: `impairments` does not list it,
and `repair -i <netdev>` on one is refused as foreign state, saying that
`otto link repair <link>` clears it when a link placed it. With `-i` they act on that interface only. A
recovery verb and a read never ask for disambiguation.

`LinkEndpoint.interface` is not rewritten: the resolved netdev travels on
the placement, the site record and the reports. Under a dry run a
live-resolved interface is listed as not checked.

A link with otto's own machine at an end stays refused, declared or derived,
as today. The refusal, from `impair` and in `otto link list`, now says to
use `otto host <h> impair`.

A host's `interfaces` entries hold an address and an optional subnet, as
today. That form stands.

### 3. otto's session: what an interface must keep unimpaired

Today a placement on the netdev that carries a host's `ip`, or the path to a
host behind it, is refused, and only when the lab's `ip` textually matches
the host's address table. A hostname, a NAT-fronted host and an IPv6 address
never match, and are impaired unprotected. Both the refusal and its blind
spots are replaced by one function, `protected_traffic(lab, host, netdev)`,
which every tree builder, the dry run, `otto link check` and the reports
call.

**The management address** of a host is where otto's session arrives, as
the host sees it. A term backend may report its session's two ends (server
address and port, client address); that is a new optional capability of the
registered term seam, default absent.

- ssh reports them from `SSH_CONNECTION`. This is right behind NAT, a
  port-forward and a hop, where the lab's `ip` and `port` are not what the
  host sees.
- telnet, a custom term without the capability, and an ssh session whose
  `SSH_CONNECTION` is empty fall back to the lab's `ip` when it is an IPv4
  literal found in the host's address table, with the lab's port.
- Otherwise the management address is unknown.

**Protected legs.** Each connection otto depends on is a leg. Legs are
enumerated from the rules otto connects by (hop chains and console-server
chains, not only each host's `hop` field), and each carries the host it is
observed at, its next destination, its address family and the port that
applies there:

| Leg | Seen at | Port that applies | Port field exempted |
|---|---|---|---|
| otto's session on H | H | the session's server port | source on `out`, destination on `in` |
| H's default term, only when the session runs under another (`--term`), so a later repair under the default gets in | H | the lab's port for that term | the same |
| H's ssh listener when H is a hop for another host, and H's session is not ssh | H | the lab's ssh port for H | the same |
| a console port H serves for a host that dials it directly | H | the lab's console port | the same |
| otto's connection from hop H to a host D behind it | H | the port H dials: the lab's port for D | destination on `out`, source on `in` |
| otto's connection from hop H to a console server C behind it | H | the port H dials: the lab's console port on C | the same |

Legs with the same endpoint are one leg: a session under the host's default
term is that term's leg, and its observed port is the answer, behind NAT
too. A listener port that can only be taken from the lab (the three rows
after the first) is trusted when nothing translates it: the lab's `ip` for
H must be an address on H. Otherwise that leg's port is unknown.

**The rule is "when in doubt, guard".** A leg's traffic is protected on
netdev N of host H unless otto can show the leg does not use N:

- for H's own listeners: the server address sits on a different netdev that
  is not stacked with N, and, when the session reports the client's address,
  `ip route get <client> from <server>` leaves by a netdev other than N and
  not stacked with it;
- for a leg H dials: `ip route get <its destination>` on H names a netdev
  other than N and not stacked with it. A destination given as a hostname is
  resolved on H first; without an IPv4 answer the leg's family is unknown.

"Stacked" is the lower-device relation of the refusals below: a route
through `eth0.100` says nothing about `eth0`, which is refused, not left
unguarded.

On any netdev with a protected leg, also exempt: ARP, DHCP (UDP 67 and 68),
ICMP destination-unreachable (the path-MTU signal a protected connection
needs; echo stays impaired), and IPv4 packets carrying IP options (their
ports are not at the fixed offset).

A netdev with no protected leg gets today's trees. A netdev with some gets
the guarded form of the same tree (§4). The exemption is by port, not by
otto's source address: it must survive a reconnect from a different address,
and safety is worth more here than narrowness. What the user sees, and what
the docs and every report say: on an interface otto depends on, TCP on the
login port is unimpaired for every client; everything else is impaired,
including otto's own transfers on other ports. Every report and listing
names the resolved netdev and its exempt traffic.

**Refused instead of guarded**, each a one-line error naming the reason:

- a protected leg on N is IPv6, or its address family or port is unknown;
- N is a lower device of the one carrying a protected leg (a bond slave, a
  bridge port, the parent of a VLAN device): the guard cannot be trusted
  beneath it;
- the host's impairer cannot build a guard (§11).

A host built in Python outside a lab has no hop-chain to walk: its own
session is protected, and that is documented.

**What is promised, and its limits, stated in the docs.** The promise is
that otto's session traffic is not impaired. It is not that the host stays
usable whatever it depends on:

- If logging in to the host, or `sudo` on it, needs a network service
  reached through the impaired interface (DNS with `UseDNS`, LDAP, an NFS
  home), commands can be slow or never complete. `--expire` is the safety
  net.
- The filters read ports at the fixed IPv4 offset, as port-scoped
  impairment does today. A fragment is not recognised as login traffic. otto
  supports hosts whose login connections use path-MTU discovery (the Linux
  default), which do not fragment.
- A process that sets a socket priority naming otto's qdisc classes (root
  only) chooses its own band.

Kept: the refusal to place anything on otto's own machine, the
incomplete-lab-scope refusal, and the foreign-state refusal, which repair
keeps too. Repair skips only the session rules above, as today.

### 4. The guarded tree, and the order of commands

A guarded netdev uses a `prio` root whose first band is never impaired:

- **guard filters first**, at higher precedence than anything a user's
  selector creates, sending the exempt traffic to the unimpaired band;
- **whole impairment:** the root is created with every one of its sixteen
  priority-map entries pointing at one band, whose leaf becomes the netem
  qdisc, so no unmatched traffic escapes;
- **port-scoped impairment:** today's bands and selector filters, behind the
  guard filters. A selector therefore cannot capture login traffic whatever
  port it names (the client's port included). A selector that names a
  protected TCP port is still refused, as a clear message, not as the
  safety mechanism;
- rate limiting lives only on the netem leaf, and `prio` serves the
  unimpaired band first.

The guard filters are plain `u32`, in forms old iproute2 has: `protocol arp`
with a match-all; protocol plus a port at the fixed offset for TCP and UDP;
`match ip icmp_type 3 0xff`; one `match ip ihl N 0x0f` per header length 6
to 15. The read-back parser, which today expects exactly two matches per
selector block, learns these forms as otto's own; any other shape is
foreign.

**Order is part of the design, not the builder's choice.** One function
yields the ordered commands that take a site from its current state to a
target state; apply, re-impair, rollback, restore, timers and the bed reap
all use it, and nothing else builds a `tc` command (today `_restore_state`
and `scripts/bed_reap.py` build their own).

- Precondition for a guarded tree and for an ifb device: the device's
  transmit queue length, as `ip link show` reports it, is positive (the
  bands' default queues are sized from it). Otherwise refused, naming the
  device.
- Install: the root, every band passing traffic untouched; then the guard
  filters; then the netem leaf; then selector filters. Impairment begins
  only at the leaf, with the guards already in place.
- Change: only the leaf or a selector band is replaced; guards stay.
- Change of shape (a legacy root to a marked one, a plain tree to a guarded
  one because a protected leg now exists): the root is replaced in one
  command and the install order runs again from there. For a moment the
  site is unimpaired; it is never impaired without its guard.
- Remove: one `tc qdisc del … root`, atomic.

Each command is verified by read-back as today.

### 5. Receive side

netem shapes what leaves a device, so `in` uses an `ifb` device: the
netdev's incoming traffic is redirected to it, and the site's tree (plain or
guarded, whole or scoped) is built on that device's send side by the same
builder and read by the same parser. Packet fields do not change on the way,
so a selector's `--side` and the guard's port fields keep their meaning.

- One ifb device per impaired netdev, kept, with its redirect, while any
  impairment of that site survives. Its name comes from a fixed otto prefix
  and the first free index (15-character limit; creation is exclusive, so
  two starters cannot share one). It carries a kernel alias naming otto and
  the source netdev. The alias is otto's mark on the device: only otto
  writes it.
- Install: create the device, set its alias, bring it up, build and verify
  its tree; only then add the netdev's ingress qdisc, then one redirect
  filter (`protocol all`, `mirred egress redirect`). Remove: the ingress
  qdisc first, then the device.
- **Recognised states** of a netdev's receive hook:

  | What is there | It is |
  |---|---|
  | an ingress qdisc whose only filter redirects to an ifb device aliased for this netdev | otto's |
  | an ingress qdisc with no filter, and an ifb device aliased for this netdev | otto's, interrupted mid-install: removed by repair and the sweep |
  | no ingress qdisc, and an ifb device aliased for this netdev (or for a netdev that no longer exists) | otto's orphan: removed by repair and the sweep |
  | any other ingress or `clsact` qdisc | foreign: `in` on this netdev is refused, nothing is removed |

  A foreign receive hook does not affect `out` on that netdev: the two hooks
  are parsed and judged separately, which also keeps an otto ingress qdisc
  from making today's send-side tree read as foreign.
- A timer deletes an ifb device only after re-checking its alias.
- otto does not change offload settings. With receive offload on, netem
  sees merged packets, so percentages apply per merged packet. Stated in
  the docs; the judges are ballpark.
- A request that includes `in` on a host that lacks any needed piece (§12)
  fails before any change, naming it and offering `--direction out`. That
  includes the host form's default of both ways: it is refused whole, never
  applied one way.

### 6. Which way, for a link

Decided from lab data only, never from whether a host answered:

- **Both ends are netem-capable** (endpoint mode): A→B is A's `out`, B→A is
  B's `out`. Unchanged.
- **Exactly one end is** (the other is a device, or a host the lab does not
  flag): both directions at that end. If A is the usable end, A→B is A's `out` and B→A
  is A's `in`; if B is, A→B is B's `in` and B→A is B's `out`. New. Today
  such a link is refused unless `--from` names the usable end.
- **In-path** (`impair` names a middlebox): unchanged.
- A netem-capable end that is unreachable is an error, as today.
- Neither end netem-capable: refused, naming the field.
- `--from` keeps its meaning (the direction originating at that host), in
  every mode: on a single-end link `--from <the usable end>` is that end's
  `out` alone, as today, and `--from <the other end>` is its `in` alone.
- `otto link repair L` without options clears every site the link resolves
  to, both ways, the ifb arrangement included.

The same parameters at a different point are not the same network: a rate
limit on the receive side acts after the traffic crossed the wire, loss
there has already used the link, duplication does not load it. The docs
carry that table; reports and `otto link list` say where each direction is
placed.

### 7. The host form

On unix hosts, three coroutine methods exposed with `@cli_exposed`
(`dry_run_preview=True`, `output_dir=False`, as `otto link`), and one
context manager, which `@cli_exposed` does not collect:

```python
await host.impair(delay="50ms", interface="eth1", direction="in", expire=300)
await host.repair(interface="eth1")
state = await host.impairments()

async with host.impaired(rate="10mbit"):
    ...
```

```text
otto host test1 impair --delay 50
otto host test1 impair -i eth1 --loss 2 --direction in
otto host test1 impair -i eth1 --port 5201 --delay 200 --expire 60
otto host test1 repair [-i eth1] [--direction in|out] [--port …]
otto host test1 impairments [-i eth1]
```

- Options: the seven impairments, `--expire`, `--port`/`--proto`/`--side`,
  as on `otto link impair`, plus `--interface`/`-i` and `--direction in|out`
  (omitted: both, so a delay is added each way).
- Values are the CLI's spellings in both forms (`"50ms"`, `50`, `"2%"`,
  `"10mbit"`). `host.impair` takes no `params=` object.
- Returns: host report types of their own, each a list of site records,
  printed through the exposed-verb report protocol. The link reports keep
  their `placement` fields and gain the site records at the end, so
  `applied.placement.host_id`, as the docs teach it, keeps working.
  `impairments` returns the site records of the host's interfaces, with
  what the host supports (`out`, `in`, guard, `--expire`), which is the
  check for a host no impairable link names. It is a read: probes that
  change nothing and need no sudo.
- Errors: every refusal in `otto.link` becomes an `OttoError` that is also a
  `ValueError` (the existing pattern), so both CLIs print one line and
  existing `except ValueError` callers keep working. Host-form messages are
  worded for a host, not a link.
- A value that does not parse, or a combination that is not allowed, is a
  usage error: one named error class (an `OttoError` and a `ValueError`)
  that the exposed-verb command turns into exit code 2 with its one line.
  That is a new, documented part of the exposed-verb contract
  (`docs/extend/cli-exposed-verbs.md`), and gives the host form the exit
  code the link form has today.
- A custom unix host class overrides these like any other verb.

### 8. One definition of the options

The impairment options are declared once, as annotated parameters
(`Annotated[…, Opt(help=…, …)]`, carrying today's `otto link` help text) in
a light module of `otto.link`. `UnixHost.impair`/`repair` use them in their
signatures. The `otto link impair`/`repair` commands are built from the same
parameters through `build_cli_binding`, with their hand-built link argument
(which keeps its completer) and `--from` spliced in at today's position, the
way `make_method_command` splices its own, and without `--interface` and
`--direction`. `repair --port` keeps its own help text: two parameters, one
type. Importing the link CLI must not import the host classes.

One function in `otto.link` turns the spellings into
`(ImpairmentParams, Selector | None, expire)`: value parsing, "at least one
impairment", "`--proto` and `--side` need `--port`", expiry bounds, raising
the usage error of §7. The link CLI, `impair_link` callers who want
spellings, the host CLI and `host.impair` all call it (today these checks
sit in the CLI module, twice). `impair_link(params=ImpairmentParams(…))`
keeps working.

### 9. Sweeps, listing, status

**One gatherer per host, one report per lab.** Two functions, and nothing
else, read impairment state:

- `read_host_sites(host)` asks one netem-capable host, through its
  impairer's host-wide read (an optional capability, §11), for every
  device's root as read, the filters of each device whose root has otto's
  shape, every device's receive hook (its ingress or `clsact` qdisc and
  that hook's filters, whatever the device's root is: an `in` site's tree
  sits on the ifb device, and the netdev itself carries only the hook),
  the ifb devices and the timers. It classifies otto's marked state
  into site entries and keeps the per-device roots, so a caller can judge
  any device of that host (clean, legacy unmarked, foreign) without asking
  again. It needs no lab, so `host.impairments()` calls it directly, for a
  host built outside a lab too.
- `read_impairments(lab)` walks the lab view it is given: it resolves every
  link's sites, calls `read_host_sites` once for each netem-capable host in
  that view, judges each link-resolved site from what that returned, and
  returns one **impairment report**. Only a host whose impairer lacks the
  host-wide read is asked per site, as today. Hosts are read concurrently,
  as coroutines, through the one fan-out the tunnel sweep already uses
  (moved to the module `otto.link` and `otto.tunnel` share, if it is not
  there).

`otto link list`, `otto run status --full`, `otto link repair --all` and
`otto run cleanup` take that report and only render it or act on it. The
single-link readers (`read_link_state`, which `otto link check --live`
uses) call the same per-site read for that link's sites alone and make no
host-wide read. `read_link_states` stays public and returns the report's
link part, read the same way.

A read evaluates no session rule. The "not impairable" reason a link
carries in the report is the lab-data half of the resolver and nothing
more: no flagged end, otto's own machine at an end, an end the view does
not load. The refusals that need a host (§3's "refused instead of
guarded") are raised by `impair` and reported by `otto link check`, which
calls `protected_traffic` itself; `otto link check --live` takes them from
there, not from the link's state.

**What otto may have on a host**, deduplicated by site:

- every site a link resolves to through the one resolver, **resolved the
  way a clear resolves it**: per direction, without the session rules
  (§3), and for the ends the lab view loads. So the report reads exactly
  the sites a sweep would act on, and a link `impair` refuses can still
  show what one of its ends carries. Here a legacy unmarked netem root
  counts as otto's;
- on every netem-capable host, from the host-wide read: everything carrying
  otto's mark on any device, every ifb device carrying otto's alias, and
  every otto timer.

**A site entry** is the site record of §1 plus two things a record of a
live impairment does not need: the time left on its timer, if any, and a
**leftover**, a short phrase for otto state that is not an impairment: an
aliased ifb device with no tree; a receive hook with no redirect; a guarded
root whose leaf was never installed; a timer whose impairment is gone. An
ifb device aliased for a netdev that no longer exists is an entry named for
that netdev, marked gone. A leftover is state: status judges it not clean,
the sweeps remove it, the listing names it.

**The report** has four parts:

1. one `LinkState` per static link of the view. `LinkState` gains, at the
   end, the site entry behind each direction (so a renderer can name the
   resolved netdev, the way and the exempt traffic), and `DirectionState`
   gains the leftover at the end. A link that is not impairable may now
   hold a direction that was read (`by_direction` is no longer empty for
   it; `docs/extend/network-api.md` says so);
2. the site entries no link's read reached: a host-form impairment on an
   interface no link uses, or on a link's interface in a way that link does
   not read there; marked state on a site whose link could not be resolved
   or read; leftovers anywhere no link row shows them;
3. one entry per host that was not read: the host, which of three things
   happened (did not answer; answered and the read failed; nothing was
   asked), the message, and the error, of the class the link reads raise
   today;
4. a flag, taken from the run's context, saying the whole report was built
   under a dry run and nothing was read.

Every site of otto's that was read is shown once: on a link's row when that
link's read reached it, otherwise in part 2. Nothing a sweep would clear is
in neither.

**Which lab view.** `otto run status --full`, `otto link repair --all` and
`otto run cleanup` pass the whole lab, as today. `otto link list` passes the
scoped view, as today: under a project scope it shows every marked
impairment on the hosts in scope, and one on an in-scope host that belongs
to a link the scope hides appears as an interface row (part 2). A legacy
unmarked root shows only through a link of the view. The whole-lab
answer under a scope remains `otto run status --full`; the passage in
`docs/cli/link/index.md` that says so is reworded, not removed.

**Outcomes of the host-wide read:**

- A host whose impairer has no host-wide read: only its link-resolved
  sites, as today.
- A host without the flag is never contacted, whatever links name it. A
  lab that flags no host is swept without touching any host.
- A flagged host where the impairer's tool is not installed, or that cannot
  be reached, is a part 3 entry. Cleanup fails naming it, as its tunnel
  sweep already does; `repair --all` names it and exits 1; status shows an
  unknown row for the host; the listing names it and still exits 0, as it
  does for a link it cannot read today.
- Foreign state on a link-resolved site is declined and reported, as today;
  elsewhere it is not otto's and is not mentioned.

**The two renderings.**

- **`otto link list`** prints the report in full detail.
  - Link rows keep today's form. What changes in them comes from §2, §3
    and §6, not from this section: a resolved netdev where the lab names
    none, where each direction is placed, and the exempt traffic of a
    guarded site. A direction whose site carries a leftover prints
    `leftover: <phrase>` in its cell, in place of any parameters: a
    leftover wins in the cell and in the verdict, and the live check's
    "occupied" and "healed" judgements count it. A link that is not
    impairable keeps its "not impairable" row; a direction of it that was
    read shows what is there, and one that was not keeps `n/a`.
  - The time left on a timer is not printed. The site entry carries it for
    the Python API and for restore (§10).
  - After the link rows, only when part 2 is not empty, one heading line
    (`interfaces:`) and one row per interface, listing only the ways that
    are in part 2: `test1@eth1  in: delay 50ms`, or
    `test1@eth1  out: loss 10%  in: loss 10%`, with selector rows beneath
    as `  in  5201/tcp  <parameters>`. A way that a link row already shows
    is not repeated. An ifb device whose netdev is gone prints as
    `test1@eth9 (gone)  in: leftover: ifb device <name>`. A link row always contains ` <-> `; an interface row
    never does, and the docs say to tell them apart by that.
  - Part 3 prints as its own lines, by outcome, naming hosts: it does not
    join the existing link-id lists, since a link's name may equal a host
    id.
  - The "dry run" line prints when part 4 says so, so a lab whose links are
    all refused still says nothing was read.
  - When parts 2 and 3 are empty the listing prints its link rows and
    summary lines and nothing more.
- **`otto run status --full`** prints the same report as verdicts, in its
  existing row shape: one impairment row per link that is impairable or
  has a direction read (today a link that is not impairable has no row).
  The row is unknown, as today, when a direction the link resolves to was
  not read or could not be resolved; otherwise not clean when any of its
  sites carries an impairment or a leftover. Then one row per interface in
  part 2, named `host@netdev`, with the ways as its detail;
  one unknown row per part 3 host, carrying that entry's error. `is_clean`
  judges the same rows with today's precedence: a row that is not clean (a
  leftover counts) answers "not clean" even beside an unknown row, and an
  unknown row raises only when no row is dirty. So a flagged host that
  cannot be read is treated as an unreadable link is today.

**Cost.** The host-wide read is one session and a fixed handful of read
commands per flagged host (qdiscs for all devices, filters for the devices
whose root has otto's shape and for every receive hook, the link table,
the timer scan). It replaces
the per-site reads on that host, clean sites included, so a host is read
once however many links name it. Resolution adds what it adds today and
one thing more: the address table of an in-path middlebox, and one route
lookup per link end that names no interface (§2). `is_clean`, which a
converge asks before every test, pays all of it for every flagged host,
including one no link names; hosts are read concurrently.

**Shapes.**

- `RepairAllReport` gains, at the end, the site entries cleared outside any
  link and the hosts not read. A site reached through a link is reported
  under that link's entry, as today, including a link with an end outside
  the loaded lab. `otto link repair --all` prints its "repaired N link(s)"
  line as today, then one line for the host interfaces cleared, when there
  are any.
- Cleanup's "declined" list (`_live_refusals`) drops a link's decline only
  when the lab-data refusal kept the sweep from acting on any site of that
  link. Today the two are the same links; now a link that is "not
  impairable" for an end the view does not load still has its loaded end
  read and cleared, and a decline from that end (a foreign root) is kept
  and reported. Part 2 entries need no filter, since only otto's own state
  is listed.
- `read_impairments`, the report type and the site entry are public API,
  exported from `otto.link`.
- `impairment_refusal`, the pure predicate behind the listing, `otto link
  check` and cleanup's "declined" list, becomes the lab-data half of the one
  resolver. It now needs the lab (to know which ends are netem-capable), so its
  signature changes; it is exported from `otto.link` and is not in the
  public API list. Completion already offers every declared link id and does
  not change.
- `otto link check` and its dry-run plan resolve through the same resolver.

### 10. `async with`, and timers

`host.impaired(…)` and `otto.link.impaired_link(…)`, which takes exactly
`impair_link`'s parameters. Both yield the impair report.

A block's **footprint** on a site is the whole site for a whole impairment,
or its one selector for a port-scoped one.

- **Entry** is an impair. Its steps pause the footprint's timers, read when
  they end and what is there, and discard them once every site is changed. If
  a site fails, all are rolled back, and the timers run on. Entry is
  refused where `impair` is refused (foreign state, whole over scoped), and,
  before any timer of that site is signalled, when one could not be started
  again: its end or its clear cannot be read, it was found paused, or the host
  cannot launch one. It is refused too when an impairment there has something that
  otto cannot write again, or a qdisc of somebody else's under it. On a
  second site that can come after the first one was changed, which is rolled
  back then. An earlier timer that
  cannot be shown to be gone after its discard fails the entry: the sites are
  put back, and the error says what is there after that.
- **Exit**, also when the body raises or is cancelled (shielded, as the
  rollback is), is an impair of the same footprint for each site by itself:
  - the footprint is what the block applied, or it is clear and the block's
    own `expire=` has run out since its launch: put back exactly what was
    read at entry (clean, or the earlier impairment), and launch a new timer
    until about the moment the earlier one was to end. If that moment has
    passed, leave the footprint as that timer would have: cleared, which for a
    port-scoped footprint clears only that selector. What otto has to keep
    unimpaired is asked again first, because its session may have moved. The
    same holds for every rollback that impairs something again. A failed exit
    aims at a footprint without the block's impairment, and never at the state
    before the exit. So when no guard would do, when the host does not say what
    to keep unimpaired, or when a command or the launch of the timer fails, the
    footprint is left clear: the block's impairment goes, the earlier one and
    its timer do not come back, and the error says so, with the host's command
    that sets it again. When the tree itself cannot be read, nothing is known
    and nothing is changed;
  - anything else, also a footprint that somebody cleared: something other
    than the block changed it. The block changes nothing and raises an error
    naming the site. The block's own timer, if it is still there, runs on while
    there is something for it to clear, and it can then clear what somebody else
    set.
- The conflict check is best-effort: it compares state, so a second writer
  that leaves the same parameters, or writes after the check, is not seen.
  One writer per footprint at a time is the documented rule; port-scoped
  blocks on different selectors compose.
- A change undoes only what is its own. For each site it keeps the states that
  its own commands can have produced: what it read at the start, and what each
  command it sent leaves. A destructive step goes ahead only when the last read
  is one of these for its footprint, and touches nothing else. Otherwise it
  stops, and says what is there. In the same way it ends only the timer that it
  started: one it saw running, by its process group, and a launch that was never
  confirmed only when script and start show that it is the one.
- The body's exception wins; a restore failure is reported, and raised when
  the body did not raise. A cancellation during the exit supersedes both.
  Blocks nest. An inner one with the same footprint ends the outer one's timer
  and starts it again at its end. A killed process leaves the
  impairment in place: pass `expire=` as the safety net.

**Timers.**

- Found and cancelled by site and selector, whoever launched them. The link
  id in a sentinel becomes a label. This also fixes today's case of two
  links sharing a netdev, where one link's timer clears the other's
  impairment.
- Legacy bytes stay: a link's `out` timers are written as v1 and v3, as
  pinned by tests, and `parse_impair_sentinel` keeps its result shape. One
  new version, with its own decoder, carries the way and an owner label, and
  is written for `in` sites and the host form. Readers read all versions;
  the old ones mean `out`.
- Remaining time is the sleep length in the timer's command line less the
  process age the shared daemon parser already reads.
- Cancelling is: kill the timer's process group, then wait, through the
  existing daemon rescan, until the group has no member left (the timer's
  shell and any `tc` it had already started). State is read only after
  that, so a timer cannot fire into a snapshot or a restore.
- An `in` timer runs the removal order of §5.

### 11. Custom impairers and terms

Orchestration never issues netem commands behind a registered impairer.
Optional capabilities are added to the impairer surface, all absent by
default, next to `supports_selectors`:

- **guard:** builds and reads the guarded trees. Without it, a site with a
  protected leg is refused, as the management interface is today.
- **ingress:** otto may redirect a netdev's incoming traffic to an ifb
  device and ask the impairer for a send-side tree there. Without it, `in`
  is refused.
- **host-wide read:** returns every device's root as read, the filters of
  the devices whose root has the impairer's shape, every device's receive
  hook with its filters, and everything of the impairer's own on the host
  (§9). Without it, sweeps see only
  link-resolved sites, read one by one, as today.

Existing methods and their signatures are unchanged. The stock netem
impairer has all three. The term capability of §3 is likewise optional.

### 12. Requirements, and the dry run

`tc` with `netem`, `prio` and `u32` as today; for `in`, the `ifb` device,
the ingress qdisc and the `mirred` action; bash for `--expire` as today;
root through sudo for every change, now including `ip link` for the ifb
device (a sudoers rule naming only `tc` supports `out` only; documented).
Each is probed on the host, never assumed from the distribution.
`otto link check` and `otto host <h> impairments` report them per host with
the management interface and its exempt traffic.

Both forms plan under a dry run without touching a host: the commands in
order, and under "not checked" whatever needs the host (a live-resolved
interface, protected legs and so which tree, ifb support).

## Order of work

Each step is reviewable alone, leaves the tree green, and carries its own
docs changes.

1. Refactor only: the site and its record, the per-site core, the one
   ordered command builder (restore, rollback and the reap moved onto it),
   the one resolver over today's rules. No visible change; today's command
   and read-back goldens are the proof.
2. The `netem_capable` flag as the breaking commit, alone. It carries the
   bed and example lab data, the lab and link goldens, the generated JSON
   schema, the `host-fields` row, the link and lab-links docs examples, and
   the release note, which also says to repair before upgrading or to flag
   first, since state on an unflagged host is no longer looked at. Until
   step 3 brings the receive side, a link with exactly one flagged end is
   refused unless `--from` names that end, as an unnamed end is today. Then,
   in the same step: otto's mark, unnamed link ends, the management address,
   `protected_traffic` and the guarded trees replacing the two refusals,
   timers by site.
3. The capabilities, receive side with its recognised states and orphan
   removal, single-end links.
4. The host verbs, `impaired` for hosts and links, the single option
   definition, the usage-error contract, the one report behind the
   listing, status and the sweeps, the parity tests.
5. Containers.

Steps 1 to 4 reference the issue; it closes with step 5.

## Containers (step 5)

Approach picked by the maintainer on 2026-12-30: otto works from the docker
host, inside the container's network (C below).

**Why.** The common test is a client and a server on one docker bridge, with
only the client on a bad network. Its neighbours and the docker host must not
notice.

**Approaches.**

- A, `tc` inside the container: needs `tc` and `NET_ADMIN` there. Stock images
  have neither.
- B, on the docker host's end of the veth: nothing to enter, but `out` and `in`
  swap, and the end has to be found.
- **C, from the docker host with `nsenter --net=<file>`**: the docker host's
  own `tc`, the container's own interface. Ways keep their meaning.

### What the user gets

First pull request, the host form:

- `impairments`, `impair`, `impaired` and `repair` on a container host, with
  the options of the unix host. The verbs move to one mixin that both host
  classes inherit. What is a container's own, asking docker and the target its
  commands go to, is code of the host form, for the container class only.
- `-i` takes the docker network's name as docker reports it, or the
  interface's name. Without `-i`, `impair` and `impaired` need a container
  with one docker network; `impairments` and `repair` take them all.
- A port is the port inside the container, not the published one. A paused
  container can be impaired.
- `otto link list` and the sweeps include the declared containers that run,
  and start none. The listing calls a device of otto's that serves no
  interface a thing to clear only when the sweep would remove it: both ask
  the one question that the sweep of a host asks. The sweep reads a container
  first and changes only what there is to clear. A docker host that lets
  otto into no container's network (its login may not run `nsenter` as root, or
  otto's session there refuses it) is asked once and gives one remark, with
  what it needs, and the lab counts as clean: such a login has impaired no
  container, and the lab may use that host for links only. A password that was
  refused is a failure: it can have been right before. Where one network
  was entered, another that cannot be read is a failure, and the sweep and the
  listing go on. `otto run status` does not enter containers, and a row of
  each docker host says so.
- No expiry on a container yet (decided by the maintainer on 2026-12-31). An
  impair with `--expire` or `expire=` on a container is refused by name before
  anything is sent, with what to use instead: a block of `impaired`, which puts
  back what was there when it ends, or `otto host <id> repair`. The refusal
  reads a fact of the host's class, `_leaves_expiry_timers` (true on any host;
  the container class says false), never which class it is. The fact is otto's
  own and is not offered to a project. Its words are about the
  host: that it keeps no expire timer. Its advice is the repair of what was
  asked: for a host, the interface, way and port of the impair; for a link,
  `otto link repair <link>` with its port, which clears both ends. The same
  holds for a link whose placement is on such a host.

Second pull request, links (the issue closes with it):

- A link end can name a container (`test3.app.client`), with a docker network
  as its interface. `--from` and both ways work as for any host.

### Rules

1. **Two hosts, kept apart.** The container is the host that messages, turns
   and reports name. Its parent runs the commands and elevates, and its
   `netem_capable` and impairer decide what is possible, before any
   contact. The refusal names the parent's lab entry, because a container has
   none. That a host's interfaces are changed from its parent is a fact that
   the host's class states, `_interfaces_changed_from_parent` (false on any
   host; the container class says true). It is otto's own and is not offered to
   a project: the code behind it asks docker. A host of a project's that
   keeps a `compose_project` of its own is impaired as any host. The verbs then
   make a target of the container, and only what is for that target is sent to
   the parent (`_commands_enter_network`, true on nothing else). A command for
   the container itself runs in it, as before.
2. **Every command enters whole.** `hostio` sends each text as one argument of
   one `nsenter --net=<file> sh -c`, a read too, and elevates it. No part of a
   compound command runs outside, where the same name or index is the docker
   host's own interface. An empty file name is refused before anything is sent.
3. **An interface is identified, not named.** docker's report gives the
   network file (`NetworkSettings.SandboxKey`) and each network's MAC; the MAC
   gives the interface and its index, and has to fit exactly one. `tc` gets the
   index (`if4`). A restart makes a new file, and an index is never used twice
   in one (measured, see below), so a late command fails and never reaches a successor. Reports,
   parsing, turns and advice keep the real name. The ifb keeps its name, which
   holds the index already.
   `tc` prefers a device that is really named `if4`. Anyone with docker access
   can make one (`ifname=if4`). The read of rule 4 lists the names with the
   indexes, and `impair` and `impaired` refuse at entry when one has that form.
   For another index, `repair`, a rollback and the exit of a block go on. When
   the name is exactly that of the index in use, no command reaches the interface.
   Each listing of the devices that a change reads anyway is checked for it, and
   from there on `impair` stops and rolls back, and nothing sends a `tc` command to
   that name: the state stays, and one sentence says so. A device that gets
   exactly that name between two reads is not covered, because `tc` has no other
   way to give an index.
4. **The target is read once per change, after the turn is taken**, and stays
   bound for the life of a block. All names of one interface share the turn,
   for both ways. That is among the tasks of one otto (rule 12).
5. **No timer is of a container.** otto starts no expire timer for a container
   (see "What the user gets"), so a change there pauses, ends and restarts none,
   and the timers that its docker host runs are of the docker host's own
   interfaces, whatever they are named. Whether a change starts, looks for,
   pauses or ends timers reads the fact that the refusal reads,
   `_leaves_expiry_timers`, and a dry run predicts no timer where it is false.
   How the ordinary hosts launch, find and end their timers is unchanged.
6. **Only marked state is otto's** in a container, for links too, and only
   when the whole tree could be read. A marked
   root that holds somebody else's qdisc is left alone and reported. What
   otto cannot tell is its own in a container, it names no command that
   removes: the advice says how to look. The advice for an ordinary host is
   the one it had.
7. **Gone is said only when it is confirmed:** docker reports another network
   file or none, or the listing from inside lacks the index of an interface that
   an earlier listing of the change showed. After a failed repair only the
   interfaces whose repair failed are judged: another one that went away
   replaces no failure. A listing of the whole network that failed is replaced
   only when the network itself is gone. A container's report speaks of no
   expire timer: an interface that went during a repair disappeared, and
   otto's device for what it received can be left for `repair`. Anything else is
   the failure it was, and the state is reported as unknown. A block whose
   interface is gone has nothing to restore, says so once, and the exception of
   its body stays.
8. **`/sys` is not the container's** (`nsenter --net` changes the network and
   not the mounts). An interface is there when a line of `ip -o link show`
   starts with its index. The ifb and its address are asked for by name.
9. **Refused, each with what to do instead:** network mode `host` (impair the
   docker host's interface); a container that joins another's network (impair
   that one); not running; a login that may not run `nsenter` as
   root. More than one replica of a service refuses `impair` and `impaired`
   only: `impairments` and `repair` take every replica. A container without a
   network refuses the same two; the others find nothing there.
10. **Nothing is kept free of the impairment.** A host keeps otto's own login
    free, because otto could not clear the impairment otherwise. A container is
    cleared through the docker daemon, so it can always be repaired. A lab host
    that is reached at a port this container publishes gets as slow as asked,
    and the documentation says so.
11. **A dry run contacts nobody:** no docker, no `nsenter`. Its preview says
    that the interface was not looked up.
12. **One change at a time within one otto.** The turn of rule 4 does that, and
    no lock keeps another otto out (decided by the maintainer on 2026-12-31).
    - Every command of a change is a run of its own on the docker host, elevated
      as any other, exactly as the reads are. So a change needs what a listing
      needs and no more, and a docker host behind a console works too.
    - Two ottos on one container can disturb each other as on any host (#2461,
      #2405).
    - A command that outlives otto's limit, or a connection that was lost, can
      still act after the rollback. `otto host <container> repair` cleans up.
    - When the host rejects a command of a change that impairs, otto stops
      there. One that removes goes on with the rest of its commands, as on a
      host, and the read after them judges it. The error names the command
      that was rejected, says that the port may be partly removed, and names
      the command that shows what is left. It advises nothing that deletes.
    - What `sudo` or `su` prints to ask for the password is no part of what the
      command said. The one function that runs otto's own elevated commands
      takes it off, for a host as for a container.

A sweep asks docker with one command per docker host that is `netem_capable`,
and reads each declared container that runs as it reads a host. `otto run
status` does not enter containers, and says so in a row of the docker host.
"Not running" is skipped; "could not ask" is reported and the sweep goes on.

What otto advises to run by hand for a container's network is a command that
enters it, never a bare `tc` line.

For the second pull request: links are resolved when the lab loads, before
containers are registered. The declared services are therefore known to the
link check first, by the same rule that registers them. The network of an end
stays unresolved until docker can be asked.

### Not in this step

- an expiry on a container: refused by name for now
- podman and rootless docker: not measured
- the docker host's bridges (`docker0`): queue length 0, still refused
- `otto link check` for a container
- one neighbour only: the port selector chooses ports, not peers
- the inert ifb that stays when only the network of a received impairment was
  disconnected: `impairments` reports it, and it goes at the next restart
- an impairment without expiry in a container that left the lab and still runs:
  its restart clears it

### Testing

- **Unit:** the model host gets container networks next to its own, with the
  same interface names, indexes and ports. The parity cases run on both. After
  every command of a change and of a block there is one run with
  a restart, one with a reconnected network and one with a failed inspection;
  the docker host and the successor must stay untouched. Every text that is
  sent is one whole entry. A restart while a change waits for its turn, a device
  named `if4`, a container that runs but left the lab. A dry run that contacts
  nobody. An expiry refused by name from each entry point before anything is
  sent. A docker host with expiring impairments of its own beside a container:
  neither disturbs the other.
- **Real containers on `test3`:** both ways, two networks, a sibling that
  stays fast, the refused expiry, a restart and a reconnect while impaired,
  `host` mode.
- **Documentation:** one compose example with a client and a server; what the
  docker host must allow (`nsenter` as root is close to full root there); that
  `netem_capable` also makes the docker host's own interfaces eligible; that a
  restart, a recreate or a changed `compose up` drops the impairment; that a
  container whose network others joined takes them along.

### Measured on 2026-12-30

Docker 29.1.3, Linux 6.8.0, util-linux 2.39.3, `alpine:3.20` with docker's
default capabilities:

- `tc … netem delay 100ms` on `eth0` through the file: 100 ms from this
  container; a sibling on the same bridge stayed at 0.2 ms.
- The receive side works with an ifb made inside the container's network
  (80 ms). The docker host does not see that ifb.
- The network's MAC in `docker inspect` is the one of the interface, which
  gives the interface of a network.
- `docker restart`: new file, old file gone, entering the old one fails, no
  qdisc in the new network.
- `host` mode reports the file `…/netns/default`; a shared network reports an
  empty file name.
- A timer that slept outside and entered at the end cleared both ways.
- A paused container can be impaired.
- Queue length of `eth0` in the container: 1000.
- `tc` takes `if<index>` for the interface, for the qdisc, the ingress hook and
  as the target of a redirect.
- After a disconnect and a connect the file is the same, the name `eth0` is the
  same, the index went from 2 to 4, and a late delete by the old index failed
  with "No such device" and left the new impairment as it was.
- `ip -o link show dev` answers for a missing interface with status 1 and "does
  not exist", and shows the ifb's address.

- Indexes in one container's network after reconnects and new ifbs: 2, 3, 4, 5,
  6, 7, 8, 10, 11, none twice. `ip -o link show dev if5` does not find an
  existing index; a full listing does.
- A stopped container reports an empty file name, and `nsenter` refuses it.
- `ifname=if5` as a driver option of `docker network connect` makes a device of
  that name, and `tc … dev if5` then takes it before index 5.

The same on `test3` of the bed (Docker 29.1.3, iproute2 6.1.0, util-linux
2.39.3): `if<index>` for each use, the late delete that fails, and index 2 for
the first interface of a new network while the docker host was past 12000. So
this docker does not keep the host's index in the container's network. One that
does could let an ifb reach an old index; none was found.

## Testing

**Unit.** Step 1 under today's goldens, unchanged. From step 2 the whole
impairment's golden changes by the handle only; legacy unmarked state reads
back on a link-resolved site and is foreign elsewhere. The tests that assert
the two replaced refusals are rewritten to the new outcomes. The resolver
table, each refusal included. `protected_traffic`, leg by leg: ssh behind
NAT and a port-forward, an empty `SSH_CONNECTION`, telnet, `--term`
override, a telnet host that is a hop, a console server, a hop with literal,
hostname and IPv6 dependents, an unknown port, a lower device, the reply
route. Guarded and ifb builders: command order asserted, the priority map,
the queue-length precondition, read-back, each altered shape foreign, each
recognised receive-hook state, the two hooks judged separately. A selector
on the client's port cannot capture guarded traffic. Single-end placement
from lab data, for either usable end. Timers across forms and versions,
cancellation waiting for the group. Restore: clean, whole, scoped, with
remaining and expired earlier timers, the block's own timer fired, body
raising, cancellation, entry failing after a cancel, conflict, composing
selectors. The report: its set, each outcome, each leftover, the scoped and the whole
view, a dry run on a lab whose links are all refused; both renderers
driven from one report, with a host-form impairment on an interface no
link uses and one on a link's interface the other way. Dry-run plans.
Capability-less custom impairer and term. The usage error's exit code.

**Parity.** The option sets of the two forms are equal apart from the named
exceptions (`--from`; `--interface`, `--direction`), by construction and by
a test. One table of cases (each impairment, combinations, zero clears,
merges, selectors, `--expire`, repair) is driven through the link CLI,
`impair_link`, the host CLI and `host.impair` with the same input, and must
send the same commands to the host apart from the timer's label. The
equivalences: `link L --from A` is `host A impair -i <A's netdev>
--direction out`; a link placed wholly at A is `host A impair -i <netdev>`.

**Bed.** A one-interface host impaired with nothing declared. Its management
interface at 100% loss both ways: the open session still runs commands, a
fresh login and a `sudo tc` round trip complete inside the host timeout, a
neighbour's ping fails; cleared by `--expire` and by repair; over ssh and
over telnet. A host behind a hop impaired on the hop's inner interface
without losing the host behind it. `in`, `out` and both on a data-plane
interface under the existing judges. A link to a host that is not
netem-capable. A lab with no flagged host: impair refused naming the field,
and cleanup, `repair --all` and status sending nothing to any host.
`async with` restoring an earlier impairment and its timer. The parity
measurement. A differential of otto's reading against `tc qdisc show`,
`tc filter show` and `ip link show` for every tree shape. Cleanup removing
an orphaned ifb device and a host-form impairment no link names, and
leaving an unmarked netem root on such an interface alone.

**Docs.** `docs/cli/link/` (the safety rules become the guard, its promise
and its limits; the "no ingress mode" passage; unnamed link ends; the
netdev-granularity note lifted to the main page; receive-side differences),
a host page for `impair`/`repair`/`impairments` whose first example shows
the flag, the Python forms where
tests and instructions are taught, lab links, the requirements and sudoers
note, the exposed-verb usage error. The naive-reader walk and the
findability step apply.

## Compatibility

**Breaking, accepted by the maintainer:** a lab that impairs links today
must set `netem_capable = true` on the hosts it impairs. Without it
`otto link impair` is refused with one line naming the field, and
`otto link list`, cleanup and status treat the host as not impairable. The
commit carries `!` and the release notes say what to add.

Beyond that, what a user can see change:

- Three refusals become successes: a declared link whose ends name no
  interface; an interface otto depends on (guarded); a link with one
  impairable end, impaired in both directions without `--from`.
- Safety corrections, on purpose: an interface where otto cannot rule out
  its own session or a hop's path gets the guarded tree where today it gets
  a bare one (so the login port is unimpaired there); a lower device of such
  an interface, and one carrying an IPv6 session, are refused where today
  they are impaired and the session lost; a timer is cancelled by any
  impairment of its site.
- The commands a dry run prints for a whole impairment gain otto's handle.
- `otto link list`, `otto link repair --all`, `otto run cleanup` and `otto
  run status --full` read every netem-capable host of the lab view they
  are given and no other. What each prints for it, and what a flagged host
  that is down does to each, is §9.
- The "not impairable" reason text changes, and in `otto link list` it now
  carries only reasons lab data decides. The two reasons a read found on
  the host today (management interface, hop transit) no longer exist: those
  interfaces are guarded. The ones that replace them (§3) are reported by
  `impair` and `otto link check`.
- `otto run status --full` gains a row for a link that is not impairable
  when one of its ends was read.
- Public dataclasses and reports gain fields at the end; one new timer
  sentinel version is written beside the old ones; `impairment_refusal`
  takes the lab.

## Left to the builder

- Names of the core functions, the site types and the new report fields.
- The handle, band numbers, filter preferences, the ifb name prefix and
  alias text, within "recognised by the parser, everything else foreign".
- The new sentinel version's layout.
- Whether `-i` gets completion: only from data the completion cache already
  holds, never by loading the lab.

## Measured on the bed, 2026-12-03

On `test2` (Ubuntu 24.04, kernel 6.8, iproute2 6.1.0), by hand, each
impairment under a host-local timer that would have cleared it:

- `ifb`, `mirred`, the ingress qdisc, `u32`, `prio` and `netem` are all
  present as modules; `ip link add … type ifb` works under sudo; the alias
  shows in `ip -o link show`; a new ifb device has queue length 32.
- `tc qdisc replace … root handle 6f74: netem …` replaces a legacy netem
  root (auto handle `8001:`) in one command, and the handle reads back.
- The guard's filter forms (ARP match-all, protocol plus port, ICMP type 3,
  header length) install on a `prio` root with all sixteen priority-map
  entries on one band, and read back as plain match lines.
- `SSH_CONNECTION` in a direct session gives the server address and port
  (`10.10.200.12 22`), which identified the management netdev (`eth1`).
- **Send side, management interface, 100% loss, guarded:** the open session
  kept running commands, a fresh login with a `sudo tc` round trip took
  0.3 s, a neighbour's ping lost every packet, and the clear restored it.
- **Receive side, same interface, through an ifb device, guarded:** the
  same four results.

Second round, same day, on `test1`, `test2`, `test4` and the chaos guest:

- **Session address through a hop.** `SSH_CONNECTION` names the interface
  the session really arrives on: reached through `test1` over the data
  network, `test2` reported `192.168.1.11 … 192.168.1.12 22` (its `eth2`,
  not its lab `ip`); the guest behind `test4` reported `203.0.113.2 …
  203.0.113.1 22`.
- **`sudo` and `su` drop it.** `sudo sh`, `sudo -i`, `sudo su`, `sudo su -`
  and `su <user>` all give an empty `SSH_CONNECTION`. It is read in the
  session's own shell, never under elevation; a session that has none
  takes the fallback of §3.
- **Telnet gives no address.** No `SSH_CONNECTION`; `REMOTEHOST` and
  `who -m` hold the client's name (`otto.dev`), and nothing names the
  server side. The lab-`ip` fallback of §3 is the only source.
- **Management interface, both ways at once, 100% loss, guarded on ports
  22 and 23:** a neighbour's ping lost every packet; a fresh telnet login
  ran `sudo tc` with no added delay; a fresh ssh login moved 30 MB each
  way in 0.42 s and 0.35 s, against 0.48 s and 0.53 s unimpaired. The
  receive side's ifb device (queue length 32) cost nothing measurable.
- **Process age.** `ps -o etimes=` works on procps-ng 3.3.10 (the
  centos:7 userland) and on the bed's Ubuntu; `/proc/<pid>/stat` field 22
  with `/proc/uptime` gives the same age where `ps` cannot.
- **A VLAN device** (`eth2.999`, made for the measurement) reports queue
  length 1000 before and after a `prio` root is attached, and its guard
  band carried 30 MB at the unimpaired rate (44.7 against 41.5 MB/s) with
  the other band at 100% loss.
- The bed has no VLAN device of its own: its data ports are plain and its
  guest wires are tap devices (queue length 1000). `docker0`, a bridge,
  reports queue length 0, which the precondition of §4 refuses; that is
  revisited with containers (step 5).

Third round, 2026-12-07, on the old userland (iproute2-ss170501 in the
`centos:7` container on the bed) and on iproute2 6.1.0 (a throwaway network
namespace on `test1`):

- **The handled root.** `tc qdisc replace … root handle 6f74: netem …`
  replaces a legacy netem root in one command. A `6f74:` netem root is
  replaced by `root handle 1: prio bands 3 priomap` with sixteen `1`
  entries in one command, and back again in one command.
- **The `prio` root reads back** as `qdisc prio 1: root refcnt 3 bands 3
  priomap  1 1 1 …`. The old `tc` prints two spaces after `priomap`; the
  modern one prints one.
- **The four guard filter forms** install on both userlands and read back
  as these match lines:
  - ARP: `match 00000000/00000000 at 0`;
  - TCP port 22: `match 00060000/00ff0000 at 8` and
    `match 00160000/ffff0000 at 20`;
  - ICMP destination unreachable: `match 00010000/00ff0000 at 8` and
    `match 03000000/ff000000 at 20`;
  - IP options: `match 06000000/0f000000 at 0`.
- **The filter read.** The old `tc filter show` prints two header lines per
  filter before its `fh 80x::800 … flowid 1:1` line, where `x` varies by
  pref. The modern one prints
  `*flowid 1:1` where the old one prints `flowid 1:1`.
- **A second guard filter** added under an existing pref reads back as a
  second `fh 800::801` block of that pref.
- **The leaf alone.** The netem leaf `parent 1:2 handle 20:` is replaced on
  its own, and the guards are untouched.
- **Replacing the root drops its filters.**
- **A filter in another chain.** A filter added with `chain 1` reads back
  exactly like otto's own except for the token `chain 1` on its lines. A
  parser must check the chain, or it takes that filter for one of otto's.
- **Queue length.** A container's veth shows no `qlen`.

## Still to measure

- The ifb device and its alias on the old userland (step 3, with the
  receive side).
- `SSH_CONNECTION` under dropbear (the BusyBox guest did not accept the
  scripted ssh login) and behind a port-forward (the bed has none). Both
  take the fallback of §3 if the variable is empty, so neither blocks.
