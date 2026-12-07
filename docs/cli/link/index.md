# otto link

*Reference.*

`otto link` lists the lab's static links, degrades their traffic with netem
and clears it again. To carry a service's traffic across hosts instead, see
{doc}`../tunnel/index`; the rules and walkthroughs for `otto link` are under
`otto link` in {doc}`../topics`.

A **link** is a route between two lab hosts. You declare one in the `links`
section of `lab.json`, and otto also derives one from each host's management
`hop` (see {ref}`lab-links`). A link is where otto attaches a `tc` queueing
discipline (a **qdisc**): netem, the Linux kernel's network emulator, adds
delay, loss and the other impairments on the interface each direction of the
link leaves from.

Tunnels (see {doc}`../tunnel/index`) ride over links and are never impaired
directly. Impair the link a tunnel rides, and the tunnel's traffic sees the
same delay or loss, the way real traffic would.

You can impair the interface otto logs in to a host through. otto keeps its
own login traffic unimpaired there with a guard; see {doc}`safety`.

```{raw} html
:file: ../../_static/generated/termynal/help-link.html
```

## Synopsis

```text
Usage: otto link [OPTIONS] COMMAND [ARGS]...

Inspect and impair the lab's static links.
```

```text
otto link impair <link> [--delay <time>] [--jitter <time>] [--loss <percent>] [--rate <rate>]
                        [--corrupt <percent>] [--duplicate <percent>] [--reorder <percent>]
                        [--from <host>] [--expire <seconds>]
                        [--port <N|START:END>] [--proto tcp|udp] [--side dst|src]
otto link repair <link> [--port <N|START:END>] [--proto tcp|udp] [--side dst|src]
otto link repair --all
otto link list
otto link check <link> [--live] [--feature <name>[,<name>...]] [--from <host>]
                       [--report <path>] [--verbose]
```

Every subcommand also reads the global options: `--lab` picks the lab,
`-n`/`--dry-run` previews without contacting a device (see
[Previewing: `--dry-run`](#previewing---dry-run)), and `--holder` and `-R`
act on the reservation gate (see {doc}`../reservation/index`).

## Subcommands

| Subcommand | What it does |
| ---------- | ------------ |
| {doc}`impair` | Apply netem parameters to a link, merged over what is already applied, and verify the result. |
| {doc}`repair` | Clear a link's impairments and cancel its timers, or every link's with `--all`. |
| {doc}`list` | Show every static link and what is applied in each direction right now. |
| {doc}`check` | Find out which netem features work on the hosts that would impair a link. |

The topic pages explain the rules the subcommands share:
{doc}`port-scoped` (impair only some ports), {doc}`in-path` (impair on a
middlebox host), and {doc}`safety` (what otto refuses to impair, and why).
The versions otto has been proven on are listed on {doc}`../known-good`.

## Options

| Option | Applies to | Description |
| ------ | ---------- | ----------- |
| `<link>` (argument) | `impair`, `repair`, `check` | Link id or name. Tab-completes from the selected lab. |
| `--delay` | `impair` | Delay. A bare number is milliseconds; `us`, `ms` and `s` suffixes are accepted. |
| `--jitter` | `impair` | Jitter, in the same units as `--delay`. Needs a delay, given now or already applied. |
| `--loss` | `impair` | Packet loss. A bare number is a percent; a `%` suffix is accepted. |
| `--rate` | `impair` | Rate limit. Needs an explicit `tc` unit, for example `10mbit`. |
| `--corrupt` | `impair` | Corruption, as a percent. |
| `--duplicate` | `impair` | Duplication, as a percent. |
| `--reorder` | `impair` | Reordering, as a percent. Needs a delay, given now or already applied. |
| `--from` | `impair`, `check` | Act only on the direction that starts at this host. Both directions by default. |
| `--expire` | `impair` | Clear the impairment by itself after this many seconds (1 or more). |
| `--port` | `impair`, `repair` | Scope to one port or an inclusive `START:END` range. See {doc}`port-scoped`. |
| `--proto` | `impair`, `repair` | With `--port`: `tcp` or `udp`. Both by default. |
| `--side` | `impair`, `repair` | With `--port`: match only the `dst` or `src` port. Either by default. |
| `--all` | `repair` | Repair every static link in the lab. |
| `--live` | `check` | After the sandbox pass, impair, measure and repair the real link. |
| `--feature` | `check` | Check only these features, comma-separated. `read-back` always runs. |
| `--report` | `check` | Also write the full result as JSON to this path. |
| `--verbose`, `-v` | `check` | Also print every probe's raw output. |

Each subcommand page lists the defaults, the accepted values and the errors
in full.

## Quick tour

```console
$ otto --lab unix link list
$ otto --lab unix link impair edge --delay 50 --loss 1
$ otto --lab unix link impair edge --port 5201 --proto tcp --delay 200 --expire 600
$ otto --lab unix link repair edge
$ otto --lab unix link check edge --report check.json
```

The first command shows every link and its state. The next two impair the
link named `edge`: the first impairs its whole interface, the second only TCP
port 5201, for ten minutes. otto refuses to mix the two kinds on one
interface, so in practice you run one or the other (see {doc}`port-scoped`).
`repair` clears everything on the link, and `check` surveys whether netem
works on its hosts.

From Python, the same operations are `impair_link`, `repair_link`,
`read_link_states` and `check_link` in `otto.link`:

```python
from otto.lab import get_lab
from otto.link import ImpairmentParams, impair_link, repair_link

lab = get_lab()
report = await impair_link(lab, ident="edge", params=ImpairmentParams(delay_ms=50.0))
for applied in report.applied:
    print(applied.placement.host_id, applied.placement.netdev, applied.params.describe())
await repair_link(lab, ident="edge")
```

See [the link Python API](../../extend/network-api.md#the-link-python-api)
and the {doc}`API reference <../../api/link>`.

```{note}
otto keeps no record of what it applied. The impairment lives in the kernel,
and `otto link list` reads it back from `tc` every time. Both directions of a
link are impaired by default; `--from` narrows to one.
```

## Which hosts otto impairs

otto impairs a link only through hosts marked `netem_capable` in `lab.json`.
The field is off by default. Add it to each host entry that may carry an
impairment:

```json
{ "ip": "10.10.200.11", "os_type": "unix", "netem_capable": true }
```

Which hosts need it depends on the kind of link:

- **An endpoint link** impairs each direction on the host that direction
  leaves from, so each direction needs the flag on its own starting host.
- **An in-path link** (one with an `impair` middlebox, see {doc}`in-path`)
  impairs both directions on the middlebox, so only the middlebox needs it.

otto sends no command to a host without the flag: no `tc`, no `ip`, no probe.
`impair`, `repair <link>` and `check` refuse such a link with one line that
names the fix, and exit 1:

```console
$ otto --lab unix link impair edge --delay 50
host 'test2' is not marked netem_capable; add "netem_capable": true to its entry in lab 'unix'
```

If only one end of a link is flagged, `--from` that end still works for
`impair` and `check`, and `repair` clears that end alone. `check --live` is
the exception: it runs commands on both ends, so every host it uses must be
flagged. `list`, `repair --all`, `otto run cleanup` and `otto run status
--full` treat a link with no flagged host as not impairable and never contact
its hosts; `list` prints the same sentence as the reason. See
{doc}`../../configuration/lab/host-fields` for the field.

(link-end-interface)=

## Which interface otto impairs

Each direction of an endpoint link is impaired on the interface of the end
it leaves from. otto picks that interface in this order:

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
is contacted, and the command exits 1. `list` shows only the links in scope.
`repair` is not scoped ({ref}`project-scope-exceptions`), so an impairment
otto placed stays clearable after its hosts leave the scope. That also means
`otto link repair` and `otto run status` can see impairments on links that
`link list` does not show: when an impairment you expect is missing from
`link list`, look there.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | The command did what it was asked. For `check`, no row found a fault (see {doc}`../check-verdicts`). |
| `1` | otto refused the request or a host failed: an unknown link, a host not marked `netem_capable`, a safety refusal, an unreachable host, a `repair` that could not look at one end, a `repair --all` with failures, or a `check` with a failing row. |
| `2` | A usage error, caught before anything is contacted: a malformed value, no parameter given to `impair`, `--proto` or `--side` without `--port`, or an unknown `--feature`. |

## Previewing: `--dry-run`

`--dry-run` (`-n`) is a global option, given before the subcommand. A dry
run contacts no device at all, not even for the read-only commands. Every
answer it gives comes from lab data and the options you typed, and it says
plainly what it could not check. `otto link` builds a deeper preview than most
commands; see {doc}`../dry-run` for the contract every command follows and
for `--probe`.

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

Read both halves. The `would:` lines are exact command strings, built as
though the interface were clean. A real impair
[merges](impair.md#re-impairing-merge-per-param-last-one-wins) over what is
already applied, so on an impaired interface it sends a different command.
The `not checked:` lines say what that changes:

:::{warning}
**A dry run cannot tell you which traffic stays unimpaired.** otto works
that out from the placement host's session, addresses and routes, and a dry
run reads none of them. On an interface otto depends on, a real run builds
a [guarded tree](safety.md#an-interface-otto-depends-on-is-impaired-behind-a-guard)
instead of the `tc` line shown, or refuses for one of the reasons in
[Refusals](safety.md#refusals). The dry run shows the plain `tc` line with
a `not checked:` note beside it.
:::

What each subcommand previews:

- **`impair`** shows the placement (host and interface) of each direction and
  the exact `tc` command, for an endpoint link. A port-scoped impair names the
  selector instead, since the band it lands in depends on what the interface
  already carries. The refusals that need no device are still made, and made
  early: the local-host refusal, an unknown host, a host not marked
  `netem_capable`, a `--port` against an impairer without selector support,
  and the `--expire` [bash refusal](impair.md#--expire-auto-clearing), which a
  real run reaches only after it has applied and rolled back the change. An
  end placed by its route has no netdev yet, so it reads `<route netdev>`, and
  a `not checked:` line says the lookup was not run:

  ```text
    would: a->b on test1/<route netdev>: tc qdisc replace dev '<route netdev>' root handle 6f74: netem delay 50ms
    not checked: a->b on test1: interface not checked: it is resolved from 'ip route get 10.10.210.12' on the host, which a dry run does not run
  ```
- **`repair`** shows the same placements, each clear marked `only if the
  netdev carries otto impairment`, because whether there is anything to clear
  is a device read. It never prints `cleared …, timers cancelled N`.
  `repair --all` previews every link and ends with `dry run — previewed N
  link(s)`.
- **`list`** prints every row with both direction cells reading `not read`,
  then a closing line saying no state was read. `not read` is distinct from
  `-` (clean), `?` (host unreachable) and `!` (the host answered but the read
  failed): nothing was asked.
- **`check`** prints the plan of the sandbox and live passes; see
  [its dry run](check.md#previewing---dry-run).

An in-path link previews much less. Which of the middlebox's interfaces faces
each endpoint is found by matching subnets against its live address table, so
a dry run cannot name a placement, and has no command, current state or
refusal to show. It says so rather than guessing:

```console
$ otto -n --lab unix link impair dataplane --delay 50ms
dry run dataplane: no device was contacted — nothing was read and nothing was changed
  not checked: every placement. 'test3' is this link's in-path middlebox, and which of its interfaces faces each endpoint is resolved by subnet-matching the middlebox's live `ip -o addr show`, which was not run. …
```

From Python, a dry run shows on the return value: `ImpairReport.plan` and
`RepairReport.plan` hold a `DryRunPlan` (with `.would` and `.unchecked`) and
`applied` and `cleared` are empty; `LinkState.not_measured` is `True`; and
`repair_all` files previews under `RepairAllReport.planned` rather than
`repaired`. Test `RepairAllReport.dry_run` rather than `planned` to know a run
was a dry run, since a lab whose links are all refused previews nothing.

## See also

- {ref}`lab-links` and {doc}`../../configuration/lab/host-fields`, to declare
  links and mark hosts `netem_capable`.
- {doc}`../check-verdicts`, for the verdicts `otto link check` reports.
- {doc}`../run/index`, whose `cleanup` and `status --full` also sweep link
  impairments.
- {doc}`../../architecture/subsystems/network`, for how links and tunnels
  are modelled.

```{toctree}
:caption: Subcommands
:hidden:

impair
repair
list
check
```
