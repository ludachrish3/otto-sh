# otto link list

*Reference.*

List the lab's static links, with each link's middlebox and its impairments in
each direction. For the live tunnels, see {doc}`../tunnel/list`.

```bash
otto --lab unix link list
```

Prints one line per static link:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: delay 10ms  b->a: -
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: -  b->a: -
```

- **via** is the link's `impair` middlebox host id, or `-` for endpoint mode.
- Each direction's text is either a compact parameter summary (`delay 10ms
  loss 2%`) for a whole-link impairment, `port-scoped (N)` for N active
  selectors (each printed on its own indented row below — see
  [Listing: selector rows](#listing-selector-rows)), `foreign qdisc —
  not otto's` for a root qdisc otto did not generate, `-` for a clean
  (unimpaired) placement, or `?` when that placement's host couldn't be
  reached this pass — absence there means "unknown," not "clean."
- A link that can't be impaired shows `n/a` in both direction columns and
  states why on its own indented row:

  ```text
  local--test1  local@- <-> test1@-  via -  a->b: n/a  b->a: n/a
    not impairable: 'local' is otto's own path to the bed
  ```

  The reason is a refusal that needs no device: the local host as an
  endpoint, or a host not marked `netem_capable`. See
  [Refusals](safety.md#refusals).

  The structural half is also available on its own, as
  `otto.link.placement.impairment_refusal(link=link)` — no lab, no `await`, no live
  address fetch; `find_link` resolving a link does not mean `impair` can act on
  it. It takes the directions you mean, and they matter: a link between one
  host marked `netem_capable` and one host without the flag is refused both ways but accepted for
  `--from` the flagged end.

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

A direction whose tree has a guard gets one more indented row. It names the
host, the interface and the traffic that stays unimpaired there (see
{doc}`safety`):

```text
uplink  test2@eth0 <-> test1@eth0  via -  a->b: loss 100%  b->a: -
  a->b exempt on test2/eth0: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

If any link's state came back partial (at least one placement host was
unreachable), `list` still prints every row it *could* read, then adds a
trailing `partial scan — could not fully read: <ids>` warning rather than
silently dropping those links from the picture.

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

`otto link list` prints one indented line per active selector under its
link's normal summary row:

```text
edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: port-scoped (1)  b->a: -
  a->b  5201/tcp  delay 200ms
dataplane  test1@eth1.100 <-> test2@eth1.200  via test3  a->b: foreign qdisc — not otto's  b->a: -
```

A direction's summary column reads `port-scoped (N)` when that placement
carries N active selectors, in place of a parameter summary or `-`. A
placement carrying a root qdisc otto did not create renders `foreign qdisc —
not otto's` instead: `list` reports a foreign tree, but `impair`/`repair`
refuse to mutate **or** clear it — otto only touches trees whose shape it
recognizes as its own — so clear it manually with `tc` if it's expendable.

