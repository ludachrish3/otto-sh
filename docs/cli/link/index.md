# otto link

*Reference.*

`otto link` lists the lab's **static links**, degrades their traffic and clears
it again. To carry traffic across hosts instead, see {doc}`../tunnel/index`.
The rules and walkthroughs for `otto link` are under `otto link` in
{doc}`../topics`.

A link is declared in `lab.json`'s `links` section or derived from each
host's management `hop` (see {ref}`lab-links`). A link is where `tc qdisc`
actually attaches; tunnels (see {doc}`../tunnel/index`) ride *over* links but
are never impaired directly — impairing a link a tunnel happens to ride
affects that tunnel realistically, for free. For why links and tunnels are
modelled as separate underlay and overlay layers, see
{doc}`../../architecture/subsystems/network`.

Every capability below is a plain callable first — `otto link` is a thin CLI
wrapper over `otto.link.impair_link` / `repair_link` / `repair_all` /
`read_link_states`. See
[the link Python API](../../extend/network-api.md#the-link-python-api)
and the {doc}`API reference <../../api/link>` to call them directly.

```{note}
Impairment state lives in the kernel, not in otto (see
{doc}`../../architecture/subsystems/network`) — `otto link list` reads it back
live from `tc`. Both directions of a link are impaired by default; `--from`
narrows to one.
```

You can impair the interface otto logs in to a host through. otto keeps its
own login traffic unimpaired there with a guard; see {doc}`safety`.

```{raw} html
:file: ../../_static/generated/termynal/help-link.html
```

Inspect and impair the lab's static links (the topology edges `otto tunnel`
rides). Units and merge semantics are on {doc}`impair`; see also
{doc}`in-path`, {doc}`port-scoped` and {doc}`safety`. To find out which
features work on your hosts before you rely on them, run {doc}`check`; the
versions otto has been proven on are listed on {doc}`../known-good`.

```text
otto link impair <link> [--delay <time>] [--jitter <time>] [--loss <percent>] [--rate <rate>]
                         [--corrupt <percent>] [--duplicate <percent>] [--reorder <percent>]
                         [--from <host>] [--expire <seconds>]
otto link repair [<link>] [--all]
otto link list
otto link check <link> [--live] [--feature <name>[,<name>...]] [--from <host>]
                        [--report <path>] [--verbose]
```

## Subcommands

| Subcommand | Description |
| ---------- | ----------- |
| `impair` | Merge-apply netem parameters to a link's resolved placement(s) |
| `repair` | Clear a link's impairments and cancel its timers, or every impairment of otto's with `--all` |
| `list` | List every static link's impairment state, and otto's impairments that no link places |
| `check` | Survey which netem features work on the hosts that would impair a link |

## Options

| Option | Applies to | Description |
| ------ | ---------- | ----------- |
| `<link>` (argument) | `impair`, `repair`, `check` | Link id or name |
| `--delay` | `impair` | Delay; bare number = ms, or an explicit `us`/`ms`/`s` suffix |
| `--jitter` | `impair` | Jitter; requires a delay (given now or already applied) |
| `--loss` | `impair` | Packet loss; bare number = percent, or a `%` suffix |
| `--rate` | `impair` | Rate limit; an explicit tc unit is required (e.g. `10mbit`) |
| `--corrupt` | `impair` | Corruption; bare number = percent, or a `%` suffix |
| `--duplicate` | `impair` | Duplication; bare number = percent, or a `%` suffix |
| `--reorder` | `impair` | Reorder; requires a delay (given now or already applied) |
| `--from` | `impair`, `check` | Narrow to the direction originating at this host (both by default) |
| `--expire` | `impair` | Auto-clear this impairment after N seconds |
| `--all` | `repair` | Repair every static link, and clear [every impairment with otto's mark](repair.md#impairments-somebody-left-behind) on the lab's `netem_capable` hosts, also one no link places |
| `--live` | `check` | Also run a short real impair, measure, repair cycle on the link |
| `--feature` | `check` | Check only these features (`read-back` always runs) |
| `--report` | `check` | Also write the full result as JSON to this path |
| `--verbose`, `-v` | `check` | Also print every probe's raw output |

To impair one interface of a host without a link, use `otto host <id> impair`.
`otto host <id> impairments` lists the impairments on one host, whichever link they belong
to, and `otto host <id> repair` clears them. See
{doc}`../host/capabilities/impairments`.

## Which hosts otto impairs

otto impairs a link only through hosts marked `netem_capable` in `lab.json`.
The field is off by default. Add it to each host entry that may carry an
impairment:

```json
{ "ip": "10.10.200.11", "netem_capable": true }
```

An endpoint link needs the flag on at least one of its two hosts. With both
flagged, each direction is impaired on the host it leaves from. With one
flagged, that host carries both directions: what it sends, and what it receives
from the other end (see
[Where each direction is placed](impair.md#where-each-direction-is-placed)). So
you can impair a link to a device otto cannot log in to. An in-path link needs
the flag on the middlebox only. otto sends no command to a host without the
flag: no `tc`, no `ip`, no probe. `impair`, `repair` and `check` refuse a link
with no flagged host with one line that names the fix:

```text
host 'test2' is not marked netem_capable; add "netem_capable": true to its entry in lab 'unix'
```

`check --live` is the exception: it runs commands on both ends, so it needs
every host it uses flagged. `list`, `repair --all`, `otto run cleanup` and
`otto run status --full` treat a link with no flagged host as not impairable
and never contact its hosts. See {doc}`../../configuration/lab/host-fields` for the field.

:::{note}
The flag decides where a direction is placed. Repair a link before you add or
remove `netem_capable` on one of its hosts. If you did not,
`otto link repair --all` still finds and clears otto's impairments on a flagged
host. It does not look at a host that lost the flag.
:::

(link-end-interface)=

## Which interface otto impairs

Each direction of an endpoint link is impaired on the interface of the end
it is placed on. otto picks that interface in this order:

1. The interface the link's end names in `lab.json`.
2. The host's one interface, when its `interfaces` map declares exactly one.
3. When the host declares no interfaces, the netdev that
   `ip route get <the other end's address>` names on that host.

So a link to a host that lists no interfaces can still be impaired. The
links otto derives from `hop` name no interface, so a `hop` connection
between two `netem_capable` hosts is impairable too.

When the other end's address is not on a network the host is directly
connected to, the route usually names the host's default-route interface.
That is often the interface otto logs in through, so otto impairs it behind
the guard (see {doc}`safety`). To pick the interface yourself, declare
`interfaces` on the link's hosts.

A netdev found by the route is marked `(resolved)`. The report shows it as
`host/netdev (resolved)`:

```text
impaired lnk-abc a->b on test1/eth2 (resolved): delay 50ms
```

`otto link list` shows the end as `host@netdev (resolved)`:

```text
edge  test1@eth2 (resolved) <-> test2@eth2 (resolved)  via -  a->b: delay 50ms  b->a: -
```

A resolved interface follows the same rules as a named one. If otto
depends on it, for example because the route to the other end is the
host's management interface, otto impairs it behind a guard or refuses (see
{doc}`safety`). A `hop` connection carries otto's own path to the host
behind it, so otto guards it.

The route is read when the command runs, not stored. A route that changes
between `impair` and `repair` can leave an impairment that `repair` does not
find; see [When the route moves](repair.md#when-the-route-moves). To avoid
this, declare `interfaces` on the host (see
{doc}`../../configuration/lab/network-interfaces`).

### When otto cannot pick

otto never guesses. When it cannot tell which netdev to use, it refuses
and says to declare `interfaces` on the host. Each refusal is one sentence:

- The other end's `ip` is a hostname. otto asks the host for no lookup.

  ```text
  'h1' declares no interface and otto cannot look up the route to 'h2' at h2.lab.example: it is a hostname; declare interfaces on 'h1'
  ```

- The other end's `ip` is an IPv6 address. The guard reads IPv4 only, so
  otto does not place an end by an IPv6 route.

  ```text
  'h1' declares no interface and the address of 'h2', 2001:db8::2, is IPv6, which otto does not place by route; declare interfaces on 'h1'
  ```

- The lookup named no device. It failed, or it named several devices
  for one route, and otto does not pick one of them.

  ```text
  'h1' declares no interface and 'ip route get 10.0.0.2' gave no device there; declare interfaces on 'h1'
  ```

- The route is loopback: the other end's address is on this host.

  ```text
  'h1' declares no interface and the route to 'h2' at 10.0.0.2 is loopback; declare interfaces on 'h1'
  ```

- The other end has no `ip`, or a loopback one (a port-forwarded host), and
  otto cannot learn the address its session on that host arrives at, for
  example because that host is not `netem_capable`. If that host does not
  answer, otto reports it as unreachable instead.

  ```text
  'test1' declares no interface and 'test2' has no address otto can route to; declare interfaces on 'test1'
  ```

- A `hop` connection's end is on a host that declares several interfaces.
  otto cannot tell which one the connection uses. Declare the link in
  `lab.json`'s `links` section with the interface it uses (see
  {ref}`lab-links`). `impair` and a dry run refuse it. `repair` reports
  that end as not placed and still clears the other end, and `otto link
  list` shows it as `unknown`.

  ```text
  host 'test1': ambiguous interface, specify one of: eth1, eth2; declare the link with the interface it uses
  ```

## Project scope

`impair` and `check` are scoped ({ref}`project-scope-hosts`): a link with an
endpoint or in-path middlebox outside the scope is refused before any device
is contacted, and the command exits 1.  `list` shows only the links in scope.
`repair` is not scoped ({ref}`project-scope-exceptions`).  So `otto link
repair` and `otto run status` see impairments on links that `link list` does
not show: when an impairment you expect is missing from `link list`, look
there.

## Previewing: `--dry-run`

`--dry-run` (`-n`) is a **global** option — `otto -n --lab unix link impair
edge --delay 50ms`. **A dry run contacts no device at all**, not even for the
read-only commands. So every answer it gives comes from lab data and the
options you typed, and it says plainly what it could not check.

`otto link` is one of the commands that opts into a deeper preview instead of
stopping at the CLI seam — see {doc}`../dry-run` for the contract every command
follows, what the opt-in buys, and `--probe`.

```console
$ otto -n --lab unix link impair edge --delay 50ms
dry run edge: no device was contacted — nothing was read and nothing was changed
  would: a->b on test1/eth1.100: tc qdisc replace dev eth1.100 root handle 6f74: netem delay 50ms
  would: b->a on test2/eth1.200: tc qdisc replace dev eth1.200 root handle 6f74: netem delay 50ms
  not checked: what is CURRENTLY applied to the netdev. A real run merges the given
    parameters over it per-param, so any command line above is the one a CLEAN netdev
    would get and nothing else …
  not checked: which traffic each placement must keep unimpaired …
  not checked: the netdev's current SHAPE …
  not checked: live expire timers … and the post-apply verify …
```

Read both halves. The `would:` lines are exact command strings, but they are
built as though the netdev were clean — a re-impair [merges](impair.md#re-impairing-merge-per-param-last-one-wins)
over what is already applied and produces a different command. The
`not checked:` lines are the ones that change what you should conclude:

:::{warning}
**A dry run cannot tell you which traffic stays unimpaired.** otto works
that out from the placement host's session, addresses and routes, and a dry
run reads none of them. On an interface otto depends on, a real run builds
a [guarded tree](safety.md#an-interface-otto-depends-on-is-impaired-behind-a-guard)
instead of the `tc` line shown, or refuses for one of the reasons in
[Refusals](safety.md#refusals). The dry run shows the plain `tc` line with
a `not checked:` note beside it.
:::

What each command shows:

- **`impair`** — the placement (host and netdev) per direction and the exact
  `tc` line, for an *endpoint-mode* link. Refusals that need no device are
  still made, and made *early*: the local-host refusal, an unknown host, a
  `--port` against an impairer that has no selector support, and the
  `--expire` [bash refusal](impair.md#--expire-auto-clearing) — which in a real run only
  fires *after* that placement's qdisc mutation has been applied and rolled
  back. An end placed by the route has no netdev yet, so it reads
  `<route netdev>`, and a `not checked:` line says the lookup was not run:

  ```text
    would: a->b on test1/<route netdev>: tc qdisc replace dev '<route netdev>' root handle 6f74: netem delay 50ms
    not checked: a->b on test1: interface not checked: it is resolved from 'ip route get 10.10.210.12' on the host, which a dry run does not run
  ```
- **`repair`** — the same placements, with each clear marked `only if`: whether
  a netdev carries anything to clear is a device read. It never prints
  `cleared …, timers cancelled N`; that line is three measurements.
- **`list`** — every row, with both direction cells reading `not read`. This is
  a distinct state from `-` (clean), `?` (host unreachable) and `!` (host
  answered, read failed): nothing was asked.

**In-path links preview much less.** A middlebox's facing netdev per direction
is resolved by subnet-matching its live address table, so a dry run cannot name
a single placement — and therefore has no command line, no current state and no
refusal to show for the link. It says so rather than guessing:

```console
$ otto -n --lab unix link impair dataplane --delay 50ms
dry run dataplane: no device was contacted — nothing was read and nothing was changed
  not checked: every placement. 'test3' is this link's in-path middlebox, and which
    of its interfaces faces each endpoint is resolved by subnet-matching the middlebox's
    live `ip -o addr show`, which was not run …
```

Programmatically, a dry run is visible on the return value:
`ImpairReport.plan` / `RepairReport.plan` is a `DryRunPlan` (with `.would` and
`.unchecked`) and `applied` / `cleared` are empty; `LinkState.not_measured` is
`True`; and `repair_all` files previews under `RepairAllReport.planned` rather
than `repaired`, with `RepairAllReport.dry_run` recording the run itself —
check that rather than `planned`, since a lab whose links are all refused
previews nothing.

```{toctree}
:caption: Subcommands
:hidden:

impair
repair
list
check
```
