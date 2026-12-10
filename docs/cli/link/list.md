# otto link list

*Reference.*

List the lab's static links, with each link's middlebox and its impairments in
each direction. For the live tunnels, see {doc}`../tunnel/list`.

## Synopsis

```text
Usage: otto link list [OPTIONS]

List every static link's current impairment state.
```

`list` takes no options of its own. It reads each link's state live from
`tc` on the hosts that would impair it; otto keeps no record of its own.

## Examples

List every link in the lab `unix`:

```console
$ otto --lab unix link list
```

See what a list would cover without contacting a host:

```console
$ otto -n --lab unix link list
local--test1  local@- <-> test1@-  via -  a->b: n/a  b->a: n/a
  not impairable: 'local' is otto's own path to the bed
local--test2  local@- <-> test2@-  via -  a->b: n/a  b->a: n/a
  not impairable: 'local' is otto's own path to the bed
local--test3  local@- <-> test3@-  via -  a->b: n/a  b->a: n/a
  not impairable: 'local' is otto's own path to the bed
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: not read  b->a: not read
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: not read  b->a: not read
dry run — no device was contacted, so no link's impairment state was read; which traffic each interface keeps unimpaired was not worked out either
```

## Reading a row

Each static link gets one row:

```text
<link id>  <host a>@<interface> <-> <host b>@<interface>  via <middlebox>  a->b: <state>  b->a: <state>
```

On a lab where `edge` carries 10 ms of delay from `test1` and nothing else is
impaired, the two declared links read:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: delay 10ms  b->a: -
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: -  b->a: -
```

- **The endpoints** show each host with the interface the link names on it,
  or `-` when it names none.
- **via** is the link's `impair` middlebox (see {doc}`in-path`), or `-` for a
  link impaired on its endpoints.
- **a->b** and **b->a** are the two directions. `a` is the link's first
  endpoint, `b` its second.

Each direction's state is one of these:

| State | Meaning |
| ----- | ------- |
| `delay 10ms loss 2%` | A whole-link impairment, as a summary of its parameters. |
| `port-scoped (N)` | N port selectors are active. Each prints on its own indented row below; see [Listing: selector rows](#listing-selector-rows). |
| `foreign qdisc — not otto's` | The interface carries a root qdisc otto did not create. |
| `-` | Clean: nothing is applied. |
| `?` | The host did not answer this pass, so the state is unknown, not clean. |
| `!` | The host answered, but reading the state failed. The reason prints on a `read failed` row below. |
| `not read` | A dry run: nothing was asked. |
| `unknown` | otto could not place this end: its route named no netdev. An indented `not placed` row says why. Not the same as clean. |
| `n/a` | otto cannot impair this link. The reason prints on a `not impairable` row below. |

## Links otto cannot impair

A link otto cannot impair shows `n/a` in both columns, and the reason on its
own indented row:

```text
local--test1  local@- <-> test1@-  via -  a->b: n/a  b->a: n/a
  not impairable: 'local' is otto's own path to the bed
```

Every link otto derives between the machine it runs on and a host lands here.
The reason comes from lab data: the local host as an endpoint, or a placement
host not marked `netem_capable`:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: n/a  b->a: n/a
  not impairable: host 'test2' is not marked netem_capable; add "netem_capable": true to its entry in lab 'unix'
```

See [Refusals](safety.md#refusals) for every reason.

From Python, `otto.link.impairment_refusal(lab=lab, link=link)` asks the
lab-data half of that question on its own, with no `await` and no host
command. It returns the reason as text, or `None` when the link can be
impaired. Being found by `find_link` does not mean a command can act on a
link. Pass `directions=` to ask about one direction: a link between one host
marked `netem_capable` and one without the flag is refused for both
directions but accepted for `--from` the flagged end.

## Ends placed by route

An end that names no interface, on a host that declares none, is shown on
the netdev its route names, marked `(resolved)` (see
[Which interface otto impairs](index.md#which-interface-otto-impairs)):

```text
edge  test1@eth2 (resolved) <-> test2@eth2 (resolved)  via -  a->b: delay 50ms  b->a: -
```

When the route names no netdev, the end reads `host@-`, its direction reads
`unknown`, and an indented row says why. `unknown` means otto could not
look. It does not mean the direction is clean:

```text
edge  test1@- <-> test2@eth2 (resolved)  via -  a->b: unknown  b->a: -
  not placed (a->b): 'test1' declares no interface and 'ip route get 10.10.210.12' gave no device there; declare interfaces on 'test1'
```

## Guarded directions

A direction whose tree has a guard gets one more indented row. It names the
host, the interface and the traffic that stays unimpaired there (see
{doc}`safety`):

```text
uplink  test2@eth0 <-> test1@eth0  via -  a->b: loss 100%  b->a: -
  a->b exempt on test2/eth0: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

## Partial scans

If a host could not be read, `list` still prints every row it could read,
then adds a closing line naming the links it could not fully see. There are
two, because they send you to different places:

```text
partial scan — could not fully read: dataplane
read failed — host reachable, read command failed: edge
```

`partial scan` means a host did not answer: check that it is up and
reachable. `read failed` means the host answered and the read command
failed: check `tc` on that host. The `read failed` row under the link names
the host and the command.

## Impairments no link places

An end with no interface lands where its route points when you impair it.
If the route changes before you repair, the impairment stays on the old
netdev and `repair` does not find it (see
[When the route moves](repair.md#when-the-route-moves)). `list` reports
such a tree on its own line at the end, with the command that clears it:

```text
test1/eth2 holds an impairment of otto's that no link places there: clear it with 'sudo tc qdisc del dev eth2 root' on test1, or declare interfaces on the link's hosts
```

When a link's route on that host could not be looked up, otto cannot rule
that link out, and the line names it:

```text
test1/eth2 holds an impairment of otto's that may belong to 'bare', whose route otto could not resolve: clear it with 'sudo tc qdisc del dev eth2 root' on test1, or declare interfaces on the link's hosts
```

When otto could not read every netdev of such a host, it says so on one
line, so a missing report does not read as "nothing there". The line has
this shape:

```text
<host> could not be fully read for impairments no link places (<netdevs>): <why>
```

`list` looks for these only on `netem_capable` hosts that have a link end
with no interface. A lab whose links all name their interfaces sends no
extra command. An in-path link's middlebox placement and the named end of a
link with one `netem_capable` host count as placed, so they are never
reported here.

## Listing: selector rows

A port-scoped direction prints one indented row per active selector under its
link's row, `a->b` first, sorted by port:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: port-scoped (1)  b->a: -
  a->b  5201/tcp  delay 200ms
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: foreign qdisc — not otto's  b->a: -
```

A direction's column reads `port-scoped (N)` when it carries N selectors.

A placement with a root qdisc otto did not create reads `foreign qdisc — not
otto's`. `list` reports it, but `impair` and `repair` refuse to change or
clear it: otto only touches trees it recognizes as its own (see
[How otto knows a tree is its own](safety.md#clearing-is-not-creating)).
Clear it by hand with `tc` if it is expendable.

## Exit codes

`list` exits 0 whenever it could print the table, partial scans included. It
exits 1 when it never gets that far: the lab cannot be loaded, or the
reservation gate refuses the run (see {doc}`../reservation/index`).

## See also

- {doc}`impair` and {doc}`repair`, to change what `list` shows.
- {doc}`../run/index`, whose `status --full` reports link impairments too.
- {doc}`../tunnel/list`, for the tunnels that ride these links.
