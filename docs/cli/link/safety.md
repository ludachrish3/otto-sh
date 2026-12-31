# Safety rules

*Reference.*

How `otto link impair` and `otto host <id> impair` keep otto connected to its hosts, and
when they refuse. To apply an impairment, see {doc}`impair`, or
{doc}`../host/capabilities/impairments` for one host without a link.

## An interface otto depends on is impaired behind a guard

otto logs in to a host through one of its interfaces. It can also reach
other hosts through it: a host behind this one (a `hop`), or a console
server. You can still impair that interface. otto then builds a guard in
front of the impairment, so that its own login traffic is not impaired.

When an impairment lands on such an interface, the report has a second row
that says what stays unimpaired:

```console
$ otto --lab unix link impair uplink --loss 100 --from test2 --expire 300
impaired uplink a->b on test2/eth0: loss 100%
  exempt on test2/eth0: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

`otto link list` shows the same row for each direction that has a guard
(see {doc}`list`). An interface that otto does not depend on gets no guard
and no `exempt` row.

The same holds for an interface otto found by route, on a host that
declares no interfaces (see
[Which interface otto impairs](index.md#which-interface-otto-impairs)). When
the route to the other end leaves by the management interface, that
interface is guarded or refused like a named one.

### What stays unimpaired

On an interface with a guard, these packets are not impaired:

- TCP on each login port otto depends on, for every client. In what the host
  sends, the port is the source port for a login that arrives at this host
  (otto's session, or a console port this host serves), and the destination
  port for a login this host makes for otto (to a host behind it). In what the
  host receives (see
  [Where each direction is placed](impair.md#where-each-direction-is-placed)),
  the two are the other way round: the row for `(in)` says
  `TCP destination port 22` for otto's own ssh session.
- ARP.
- DHCP (UDP ports 67 and 68).
- ICMP destination-unreachable. A connection needs it to find the path MTU.
  ICMP echo (ping) is impaired.
- IPv4 packets with IP options. Their ports are not at the fixed place that
  the guard reads.

Everything else is impaired. This includes otto's own file transfers and
other connections on other ports. The guard matches by port, not by
address. So a login from another client on the same port is also not
impaired, and otto can log in again from a new address.

### How otto finds the traffic it depends on

On each host, otto asks where its own session arrives. Over ssh, the
session reports its own two ends, which are correct behind NAT, a port
forward or a hop. Over telnet, or a custom term, otto uses the host's `ip`
from the lab when that address is on the host. otto then lists every
connection it depends on through that host, and the route each one takes.

The rule is "when in doubt, guard". A connection counts as carried by an
interface unless otto can show that it leaves by another interface.

To see this before you impair, run `otto link check` on the link. Its
[otto's session](check.md#ottos-session) section lists what each interface
keeps unimpaired, or why it cannot be impaired.

A host built in Python outside a lab has no lab to read. otto guards only
that host's own session on it, not the hosts that reach otto through it.

### What the guard promises

The promise is that otto's login traffic is not impaired. It is not a
promise that the host stays usable whatever it depends on:

- If logging in to the host, or `sudo` on it, needs a network service that
  is reached through the impaired interface, commands can be slow or never
  finish. Examples are DNS (with `UseDNS` in sshd), LDAP, and an NFS home
  directory.
- The guard reads TCP ports at the fixed IPv4 offset, as a
  [port selector](port-scoped.md) does. A fragment is not recognised as
  login traffic. otto supports hosts whose login connections use path-MTU
  discovery (the Linux default), which do not fragment.
- A process running as root can set a socket priority that names one of the
  classes of otto's tree. That process chooses its own band.

For all three cases, pass `--expire`. The impairment then clears itself
after the time you give, also when otto cannot reach the host any more (see
{ref}`auto-clearing <expire-auto-clearing>`). There are two limits:

- A later `impair` or `repair` pauses that timer while it changes the
  interface. If the connection is lost at that moment, the timer can stay
  paused, and then nothing clears the impairment until you run
  `otto link repair <link>`.
- otto starts the timer after the impairment is in place. Over telnet, or a
  custom term, otto may not notice that a host with several interfaces answers
  it through another one than the one with its address. If you impair that one,
  the session can end before the timer starts, and nothing clears the
  impairment.

### The guard only grows

When you impair an interface that already has a guarded tree, otto adds any
port the new impairment needs to the guard. It does not remove a port from
a live tree. A port that otto no longer depends on stays unimpaired, which
is safe. The guard goes when the tree goes: when you repair the interface,
when an `--expire` timer clears it, or when the last parameter is cleared.

## Refusals

otto refuses to impair in these cases, and the CLI exits 1. The interface that otto
refuses is not changed, and a timer that still has its impairment runs on.

Most refusals come before otto changes anything. Those that depend on what is on an
interface now come when otto gets to that interface. If it has already impaired the
other end of the link, it puts that end back. A warning says so if that did not work
(see [When an impair fails](impair.md#when-an-impair-fails)).

On the link, from lab data alone (a dry run makes these too):

- The local host is an endpoint or the in-path middlebox. otto does not run
  `tc` on its own machine.

  ```text
  link 'uplink' has the local host as an endpoint — otto's own path to the bed; refusing to impair it in any placement mode; to impair one interface of 'test2' alone, use for example 'otto host test2 impair --delay 50'
  ```

  The end of the line is an example of how to impair one interface of the
  other end by itself (see {doc}`../host/capabilities/impairments`). It is
  there when that end is a Unix host marked `netem_capable`, and otto knows
  nothing else that speaks against it. For a host that declares several
  interfaces, for example, the link has to name one of them.

- The loaded lab does not contain every endpoint. The guard reads the
  loaded lab to find the hosts that depend on an interface, so a
  narrow `--lab` scope cannot answer that. Load a lab that contains every
  endpoint and impair from there.

  ```text
  link 'uplink' names 'test5', which the loaded lab does not contain — the guard otto builds reads the loaded lab, so it cannot tell whether that host depends on this placement, and repair could not reach it afterwards. Load a lab containing it and impair from there.
  ```

On the interface, from what otto reads on the host:

- An end names no interface, its host declares none, and otto cannot tell
  which netdev the route to the other end uses. Each case and its sentence
  are in [When otto cannot pick](index.md#when-otto-cannot-pick).

- A root qdisc that otto did not create:

  ```text
  test2/eth0 has a foreign qdisc otto did not create — refusing to modify it (clear it manually with tc if it is expendable)
  ```

- The interface has an `ingress` or `clsact` hook that otto did not create,
  and the direction is one it receives. A redirect there would take the traffic
  away from that hook. What the interface sends can still be impaired.

  ```text
  test1/eth1.100 has an ingress hook otto did not create — refusing to modify it; what test1 sends on eth1.100 can still be impaired with --from test1
  ```

  A hook with nothing in it is refused as well, because otto cannot tell who made
  it. The line then ends with the command that removes it.

- The direction is one the host receives, and the host has a device with the name
  otto needs for it that otto did not create.

  ```text
  test1 has a device ottoifb4 otto did not create — otto needs that name for what eth1.100 receives
  ```

- The direction is one the interface receives, and otto's device for it was set
  down. Everything the interface receives is lost until you repair the link.

- The host cannot redirect what an interface receives: a kernel module is
  missing, otto may not run `ip link` as root there, or its `tc` prints a
  redirect in a form otto doesn't know. otto tries this out on a device of its
  own before it changes anything. The line names the command that failed, or
  shows what `tc` printed.

- otto cannot tell which address its own session arrives on. The usual
  case is a telnet host whose `ip` in the lab is a hostname. A host whose
  term is `console` has no network session of its own, so this refusal does
  not apply to it.

  ```text
  refusing to impair 'eth0' on 'test2': otto cannot tell which address its own session arrives on, so it cannot guard it; give the host's "ip" as an IPv4 address
  ```

- A connection otto depends on through the interface uses IPv6. The guard
  reads IPv4 headers only.

  ```text
  refusing to impair 'eth0' on 'test2': otto's session (TCP port 22) arrives over IPv6, which the guard cannot exempt
  ```

- otto cannot tell the address family or the port of a connection it
  depends on there. For example, a host behind this one is given by a
  hostname that does not resolve to an IPv4 address on this host.

  ```text
  refusing to impair 'eth0' on 'test4': otto cannot tell the address family of otto's path to 'dut', so it cannot guard it
  ```

- The interface is a lower device of one that carries a connection otto
  depends on: a bond slave, a bridge port, or the parent of a VLAN device.
  A guard on the lower device cannot be trusted.

  ```text
  refusing to impair 'eth1' on 'test2': it is a lower device of 'eth1.100', which carries otto's session (TCP port 22); a guard cannot be trusted beneath it
  ```

- The host's impairer cannot build a guard. See
  [custom impairers](../../extend/network-api.md#custom-impairers-and-the-guard).

  ```text
  refusing to impair 'eth0' on 'test2': it carries otto's session (TCP port 22), and the host's impairer 'my_impairer' cannot build a guard
  ```

- The interface's transmit queue length is 0. The bands of a guarded tree
  are sized from it.

  ```text
  refusing to impair 'eth0' on 'test2': its transmit queue length is 0, and a guarded tree's bands are sized from it
  ```

- A [port selector](port-scoped.md) names a TCP port that the guard keeps
  unimpaired. The selector could not change that traffic, so otto says so
  instead of accepting it.

  ```text
  refusing to impair port 22 on 'test2'/'eth0': TCP port 22 carries otto's session (TCP port 22) and is kept unimpaired
  ```

`otto link check --live` skips a refused interface and gives the refusal
as its hint.

## Clearing is not creating

`repair` does not work out a guard, and none of the refusals about
connections otto depends on apply to it. Clearing a qdisc cannot cut otto
off from a host. A bare repair removes the whole tree, the guard with it,
in one `tc qdisc del` command. A repair of one selector leaves the guard
until the last selector goes.

So an impairment that otto applied can always be cleared after the lab data
changes. For example: you impair an interface today, and tomorrow you
declare a host that is reached through it. `repair` still clears it.

Two refusals still apply to `repair`. otto does not run `tc` on its own
machine, and it does not delete a root qdisc that it did not create.

## One otto at a time

Nothing locks an interface, of a host or of a container, so only one otto may change it at a
time. Two at once can undo each other's work. When a command takes longer than otto waits for it,
or the connection breaks, that command can still change something after otto has put the rest
back. `otto link repair <link>` or `otto host <id> repair` cleans up.

## How otto knows a tree is its own

otto writes three kinds of tree, and reads each one back as its own:

- A whole-link impairment without a guard is a netem root qdisc with the
  handle `6f74:`. The kernel never picks that handle by itself.
- A whole-link impairment behind a guard is a `prio` root with the handle
  `1:`, three bands, and every priority-map entry on band 2. The netem
  qdisc is the leaf of band 2, with the handle `20:`. The guard is a set of
  `u32` filters at preferences 1 to 6 that send the exempt traffic to
  band 1, which has no impairment.
- A port-scoped impairment is otto's exact `prio` tree (see
  {doc}`port-scoped`). With a guard, the same guard filters come before
  every selector filter.

`tc qdisc show` and `tc filter show dev <netdev> parent 1:` on the host show
these. A tree that differs from them in any detail is foreign, and otto does
not change it. An `ingress` or `clsact` qdisc of your own (`ffff:`) is not part
of the tree: otto leaves it alone, and what the interface sends is impaired
beside it. A netem root without the handle, such as one an earlier otto
release placed, still counts as otto's on an interface that a link places
on, and the next `impair` rewrites it with the handle. On any other interface it
is foreign. An empty `prio` root with neither a selector nor a guard in it
impairs nothing and is not reported there, also when it was otto's.

For what an interface receives, the same trees sit on an `ifb` device of otto's.
Its name is `ottoifb` and the interface's index, which is the first number in
`ip link show dev <netdev>`: for `4: eth1.100@eth1`, the device is `ottoifb4`.
Before otto first creates it, it tries the host out on `ottotry4`, and removes
that one again. Both have the address `02:6f:74:74:6f:01`, and otto never changes
or deletes a device of such a name without it.

On the interface, otto's hook is an `ingress` qdisc whose only filter redirects
every packet to that device. Any hook that is not exactly this one is foreign. On
otto's device a netem root without the handle is foreign too.

otto keeps the device of an interface in two cases: while the device holds a qdisc
or a hook otto did not create, and while the interface has a foreign hook. otto
cannot tell for every filter where it sends packets, and a filter that sends them to
a device that is gone loses them. What `repair` removes then, and what it leaves, is in
[When something stays](repair.md#when-something-stays).

Two things otto does not check. A filter of your own on another interface that
sends packets to otto's device loses its target when the device goes. And like on
the sending side, a change you make between otto's read and its next command is
not seen.

`otto link repair --all` and `otto run cleanup` go by these marks alone where no
link places an impairment, so they also end one that somebody else's otto made
(see [Impairments somebody left behind](repair.md#impairments-somebody-left-behind)).

### A device that serves no interface

Two devices of otto's serve no interface: one whose interface is gone, and an
`ottotry` device that an interrupted `impair` or `otto link check` left. otto
looks at what is on such a device before it removes it:

- What otto put there goes with the device. That is its impairment, also a half-built
  one when the host's impairer recognizes every part of it. A
  [custom impairer](../../extend/network-api.md#custom-impairers-and-a-half-built-tree)
  may not, and then the device stays. On an `ottotry` device, otto's own things also
  include an `ingress` hook that is empty or only redirects to that device.
- With anything else on it, such as a root qdisc of your own, the device stays.
  `otto link list`, `otto link repair --all` and `otto run status --full` say why.
  [`otto host <id> impairments`](../host/capabilities/impairments.md) lists the device
  and does not look at what is on it.
- When otto cannot read what is on it, the device stays too, and `repair --all` fails.

While an `ottotry` device has to stay, otto cannot try the host out for that interface.
So `impair` refuses to impair what the interface receives, unless otto's redirect is
already there:

```text
test1 has a device ottotry4 of an earlier trial, which has to stay: ottotry4 has a qdisc otto did not create
```

Remove what you added, and otto can remove the device, as long as the host's impairer
recognizes all that is left on it. To remove the device with all that is on it, run
`sudo ip link del dev <device>` on the host.

## What an expire timer clears

An [`--expire`](impair.md#--expire-auto-clearing) timer waits on the host, and otto
is not there when it comes due. So the timer looks at the interface itself before it
deletes anything:

- If the interface still has the kind of impairment that the timer was started for,
  the timer clears it.
- If something else is there, the timer ends and changes nothing. This is so when
  somebody put another root qdisc there, and when one port was impaired and the whole
  interface is now.
- If the timer cannot read what is there, it stops, and leaves what is still there.
  The impairment then stays until you run `otto link repair <link>`.

The timer of one port removes that port's impairment. It removes the root qdisc only
when no other port is impaired.

The timer looks at the root qdisc, and not at all that hangs on it. It does not notice:

- A filter or a qdisc of your own that you added to otto's tree. When the timer deletes
  otto's root, yours goes with it.
- Another port in the place of the first one. If you delete the impairment of a port
  with `tc`, its timer keeps running. When you then impair another port, the old timer
  can remove part of the new impairment.

So while a timer is running, do not add anything to otto's tree. And to end an
impairment, run `otto link repair <link>`, which ends its timer too.

Two kinds of timer do not look at the root qdisc first:

- One that an otto release up to 0.23 started, also after you upgrade.
  `otto link repair <link>` ends it.
- One for a [custom impairer](../../extend/network-api.md#custom-impairers-and-the-expire-timer)
  that does not say what its root qdiscs look like.

For a whole link, such a timer deletes the root qdisc whatever it is. For a port, it
deletes the filters and the band of that port, and then the root qdisc if its test
finds nothing impaired there.

An otto release up to 0.23 does not know the timers of a newer one. When it changes the
same impairment, it ends them, and that impairment stays until somebody repairs the link.

## Elevation

`tc qdisc` needs root, and so does `ip link`, which otto runs to make and
remove an `ifb` device for received traffic. A sudoers rule that names only `tc`
is enough for the directions a host sends, and not for those it receives.
`impair` and `repair` run their changes through the
placement host's elevation mechanism (`sudo`, unless the connected user is
already `root`). Reads (`list`, and the check of the current state before a
change) need no privilege. A placement host with no elevation configured
fails with an error that names the host.
