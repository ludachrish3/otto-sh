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
- A direction impaired where it is received (see
  [Where each direction is placed](impair.md#where-each-direction-is-placed))
  has an indented row that names the interface. The row is there whether or not
  the direction is impaired:

  ```text
  edge  test1@eth1.100 <-> test2@eth1.200  via -  a->b: delay 50ms  b->a: delay 50ms
    b->a placed on test1/eth1.100 (in)
  ```

  Four texts appear only in such a direction. `foreign ingress hook or qdisc
  — not otto's` means the interface has an ingress hook otto did not create.
  `not impaired, but an ifb device of otto's was left (repair removes it)` is
  what an interrupted `impair` leaves. `everything is lost` means the interface
  receives nothing, because the device its traffic is redirected to is down or
  gone. The indented row says which. `repair` ends the first; for the second the
  row has the `tc` command. `not supported by the host's impairer`
  means a [custom impairer](../../extend/network-api.md#custom-impairers-and-received-traffic)
  that handles only what a host sends.

  A direction can also name otto's device in place of an impairment. The device
  holds an impairment, but the interface has a filter or a hook that is not otto's, so
  otto cannot tell whether traffic goes through it. `repair` ends that impairment too:

  ```text
  b->a: otto's device ottoifb4 with delay 50ms, but whether anything received goes through it could not be determined
  ```

  When `repair` could not remove the device, the indented row ends with the
  reason: `otto's ifb device stays there: <why>`.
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
  it. Pass it the lab as well and it also judges the `netem_capable` flags: a
  link with one marked end is accepted in both directions.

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

An impairment can be on an interface that no link of your lab places one on. For
example, the link was taken out of `lab.json`, somebody else's otto made it, or
the link's [route moved](repair.md#when-the-route-moves). otto marks what it
makes, so it knows such an impairment without a link. `list` reports it on its
own line at the end, with the command that clears it:

```text
test1/eth2 holds an impairment of otto's that no link places there: clear it with 'otto link repair --all'
```

When a link's route on that host could not be looked up, otto cannot rule
that link out, and the line names it:

```text
test1/eth2 holds an impairment of otto's that may belong to 'bare', whose route otto could not resolve: clear it with 'otto link repair --all'
```

When otto could not read all it needs on a host, it says so, so a missing report
does not read as "nothing there". A host can have two such lines, one for what it
receives and one for what it sends. They have this shape:

```text
<host> could not be fully read for impairments no link places (<netdevs>): <why>
```

`list` looks on every `netem_capable` host in your
[project's scope](../../configuration/lab/project-scope.md), with one `tc qdisc show`
for each. It then reads only the interfaces that may hold a tree of otto's. An
in-path link's middlebox placement and the named end of a link with one
`netem_capable` host count as placed, so they are never reported here.

`list` also looks into the [containers](../host/capabilities/impairments.md#impair-a-container) that
your lab declares, when they run on a `netem_capable` docker host. No link ends at a container, so each
impairment there has a line of its own:

```text
test3.store.client/eth0: out: delay 50ms  in: delay 50ms: clear it with 'otto link repair --all'
```

A container that does not run is passed over. When docker cannot say which ones run, `list` says so for
the docker host. A container that your lab does not declare is not looked into.

When otto's login on the docker host may not run `nsenter` as root, `list` has one line for that
docker host: its containers were not entered, and why. Your lab still counts as clean, because such a
login can have impaired none of them.

`repair --all` and `otto run cleanup` clear the whole lab, also outside that scope.
`otto run status --full` checks the whole lab too, except for
[one end of some links](repair.md#when-one-end-is-out-of-scope), and it does not look inside the
networks of containers: for each docker host it says that its containers were not entered.

`list` does not report:

- A qdisc without otto's mark. That includes a netem root without the handle
  `6f74:`, such as one an earlier otto release placed (see
  [How otto knows a tree is its own](safety.md#how-otto-knows-a-tree-is-its-own)).
- Anything on `lo`, or on an interface with a name otto gives its own devices:
  `ottoifb` or `ottotry` and a number, or `ock` and six hexadecimal digits.
- Anything on an interface whose name starts with `if` and a number, such as `if17`.
  `tc` can take such a name for the index of another interface.
- An empty `prio` root with neither a selector nor a guard in it, also when it was
  otto's. It impairs nothing.
- An otto root that somebody hung another qdisc under. Clearing it would delete
  that qdisc too.
- What is left on a host where the `tc` command is not found now (exit status 127),
  for example because it was removed after the impairment was made. A host that
  refuses `tc` in any other way is named as not fully read.
- An `--expire` timer that has no impairment left to clear. `otto host <id> impairments`
  does.
- A port-scoped impairment whose repair was cut off half way. otto cannot tell what
  is left there from somebody else's qdisc.

In a container, an otto root that somebody hung another qdisc under is listed after all: as
left alone, which `repair --all` does.

With a [custom impairer](../../extend/network-api.md#custom-impairers-and-leftover-impairments)
that does not support this, otto looks only on hosts that have a link end with no
interface. The line then names the `tc` command that clears the tree, and
`repair --all` leaves it.

The name of the device otto makes for received traffic says which interface it
serves. `list` looks for it with one `ip -o link show` on every `netem_capable`
host, and `repair --all` removes it:

```text
test1/eth3 (in) holds a device of otto's for the traffic it receives, which no link places there: clear it with 'otto link repair --all'
test1/ottoifb77 is a device of otto's that serves no interface: clear it with 'otto link repair --all'
```

The second line is for a device whose interface is gone, or one that an
interrupted `impair` had tried the host out on. A device that has to stay for
now has the reason in its row, for example `the device stays: an 'otto link
check' that may still be running uses it`. The command is there too while
something is impaired through the device, because `repair --all` ends that. A device
that serves no interface stays while something is on it that is not otto's, and its
row names no command:

```text
test1/ottoifb77 is a device of otto's that serves no interface: the device stays: ottoifb77 has a qdisc otto did not create
```

What counts as otto's there is in
[A device that serves no interface](safety.md#a-device-that-serves-no-interface).

To see one host by itself, with the parameters of every impairment and the timers, use
[`otto host <id> impairments`](../host/capabilities/impairments.md). It needs no link.
`otto host <id> repair` clears what it lists.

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

