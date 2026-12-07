# Port-scoped impairments

*Reference.*

Impair only the traffic on some ports of a link with `--port`, and combine
several port selectors. To impair a link's whole interface, see {doc}`impair`.

A plain {doc}`impair` degrades every packet that crosses the placement's
interface. `--port` narrows one `impair` to one port or a range of ports, a
**selector**, and leaves the rest of the link's traffic clean:

```console
$ otto --lab unix link impair edge --port 5201 --delay 200
$ otto --lab unix link impair edge --port 53 --proto udp --loss 5
$ otto --lab unix link impair edge --port 5000:5010 --side dst --delay 50
```

The first delays TCP and UDP traffic on port 5201 by 200 ms each way; the
second drops 5% of DNS traffic; the third delays only packets sent to ports
5000 through 5010.

A dry run shows the selector each direction would get:

```console
$ otto -n --lab unix link impair edge --port 5201 --proto tcp --delay 200
dry run edge: no device was contacted — nothing was read and nothing was changed
  would: a->b on test1/eth1.100: 5201/tcp delay 200ms
  would: b->a on test2/eth1.200: 5201/tcp delay 200ms
  not checked: the prio band this selector would land in. …
  not checked: whether this selector collides with one already on the netdev. …
  …
```

## Options

| Option | Values | Default | Description |
| ------ | ------ | ------- | ----------- |
| `--port` | `N` or `START:END`, ports 1 to 65535 | whole interface | Scope the impairment to one port or an inclusive range. Matches the source or the destination port unless `--side` narrows it. |
| `--proto` | `tcp` or `udp` | both | Match only this protocol. Needs `--port`. |
| `--side` | `dst` or `src` | either | Match only the destination or only the source port. Needs `--port`. |

The same three options on {doc}`repair` name a selector to clear.

## Selector semantics

- **Port.** `--port N` matches one port. `--port START:END` matches an
  inclusive range: `5000:5010` covers ports 5000 through 5010, and `N:N` is
  the same selector as `N`.
- **Side.** By default a selector matches a packet whose source or
  destination port is in range. otto never needs to know which end of the
  link runs the server, so one flag covers both directions of a service's
  traffic. `--side dst` or `--side src` matches only that side.
- **Protocol.** By default both TCP and UDP match. `--proto tcp` or `--proto
  udp` matches one.

Side matters for how much delay a connection sees. Under `--side dst`, only
packets sent to the port are delayed: the requests, not the replies. With
either side, the replies are delayed too. For a delay impairment on both
directions of the link, a fresh connection plus one echo sees roughly twice
the configured delay with `--side dst` and four times it with either side.

`--proto` or `--side` without `--port` is a usage error (exit 2, `--proto
needs --port.` or `--side needs --port.`): there is nothing for either to
narrow. Without `--port`, `impair` is the ordinary whole-interface
impairment.

## Exclusivity: whole-link and port-scoped never mix

A placement's interface carries either a whole-link impairment (a root netem
qdisc) or port-scoped impairments (a tree with one band per selector), never
both. otto refuses to mix the two on one placement, and the error names the
remedy:

```console
$ otto --lab unix link impair edge --delay 50
$ otto --lab unix link impair edge --port 5201 --delay 200
link edge has a whole-link impairment — repair it first
```

```console
$ otto --lab unix link impair edge --port 5201 --delay 200
$ otto --lab unix link impair edge --delay 50
link edge has port-scoped impairments — repair them first or impair with --port
```

`repair` holds the same rule from the other side: `otto link repair edge
--port 5201` against a whole-link impairment is refused with `link edge has a
whole-link impairment — repair it without --port`. Run a bare `otto link
repair edge` instead.

## Multiple selectors: independent params, per-selector merge, cap 8

Each selector carries its own parameters. Re-impairing a selector merges over
that selector's own state, not the whole interface's, by the same rules as a
whole-link impairment: the last value given for a parameter wins, and an
explicit zero clears it (see
[Re-impairing](impair.md#re-impairing-merge-per-param-last-one-wins) and
[Zero clears](impair.md#zero-clears)):

```console
$ otto --lab unix link impair edge --port 5201 --proto tcp --delay 20
# 5201/tcp now: delay 20ms
$ otto --lab unix link impair edge --port 5201 --proto tcp --loss 2 --delay 10
# 5201/tcp now: delay 10ms loss 2% (other selectors untouched)
```

A placement holds at most eight selectors at once. Another one is refused
with an error that names the link, host and interface, rather than dropping
or overwriting a selector:

```text
link edge already has 8 port-scoped impairments on test1/eth1.100 (limit 8) — repair one first
```

`--expire <seconds>` works as it does for a whole-link impairment (see
{ref}`auto-clearing <expire-auto-clearing>`), but per selector: it clears
only that selector, and repeating `--expire` on it restarts only its own
countdown. Every other selector's timer is left alone.

## Overlapping selectors: nest or collide

A selector's **scope** is its protocol and side; the width of its port range
is not part of it. Two selectors whose port ranges overlap may both stay on a
placement only if one's scope is strictly narrower than the other's: a
narrower protocol, a narrower side, or both. A selector on port 5201 (both
protocols, either side) and one on `5201/tcp` combine this way: the second is
strictly narrower, so it carves TCP traffic on 5201 out of the first. An
overlap where neither is narrower is refused rather than left to whichever
was applied first:

| Existing | New | Result |
| --- | --- | --- |
| `5200:5220` | `5200:5210` | collision (same scope) |
| `5200:5220` | `5200:5210/tcp` | combines; TCP in 5200–5210 goes to the new one |
| `5200:5220` | `5205 dst` | combines; destination 5205 goes to the new one |
| `5200:5220/tcp` | `5205/tcp dst` | combines |
| `5200:5220/tcp` | `5200:5220/udp` | combines (no overlap) |
| `5005/tcp` | `5005 dst` | collision (neither is narrower) |
| `5005 dst` | `5005 src` | combines (no overlap) |

A refused overlap names both selectors, the placement and the overlapping
ports:

```text
5205/tcp collides with 5200:5220/tcp on edge a->b (test1/eth1.100): same
scope, overlapping ports 5205. Clear it first (otto link repair edge --port
5200:5220 --proto tcp), narrow it (--proto/--side on the CLI, proto/side on
the API) so it nests inside 5200:5220/tcp, or choose a non-overlapping
range.
```

The "narrow it" option appears only while the new selector leaves `--proto`
or `--side` unset; one that sets both has no narrower scope to take.

**Precedence.** Because every pair of selectors on a placement either nests
or is refused up front, a packet always meets them in one fixed order: otto
checks the destination port first, then the source port, and on each side the
narrowest-scoped matching selector wins. The order the selectors were applied
in does not matter.

**On an interface otto depends on**, the guard comes before every selector
(see {doc}`safety`). The traffic it keeps unimpaired is never matched by a
selector, whatever port the selector names. A selector that matches TCP,
and whose range includes a TCP port that the guard keeps unimpaired, is
refused:

```text
refusing to impair port 22 on 'test2'/'eth0': TCP port 22 carries otto's session (TCP port 22) and is kept unimpaired
```

A selector on any other port works as usual, behind the guard.

Nesting is a rule for `impair` only. `repair --port` matches exactly: it
clears only the selector named as it was impaired and never carves a
sub-range out of a wider one. See
[Repairing one selector](repair.md#repairing-one-selector).

## Cross-side matches

A packet carries two ports, so a destination-side match and a source-side
match can both apply to the same packet even when the port ranges do not
overlap. A selector on `5005` and a wider one on `40000:60000` (both on
either side) both match a packet from port 45000 to port 5005: 5005 on the
destination side, 40000:60000 on the source side. Destination first decides
it, so `5005` applies. The reply, from 5005 to 45000, lands in `40000:60000`
for the same reason, so the two directions of one connection are impaired
differently.

To rule this out, scope every selector on a link to the same `--side`.

## With `--from`

`--side` combines with [`--from`](impair.md#both-directions-and-the-rtt-math)
to single out one leg of one service's traffic:

```console
$ otto --lab unix link impair edge --from test1 --port 5201 --side dst --delay 100
$ otto --lab unix link impair edge --from test2 --port 5201 --side src --delay 100
```

The first delays only `test1`'s requests to the service on `test2`: packets
leaving `test1` for port 5201. The second delays only `test2`'s replies:
packets leaving `test2` from port 5201. No separate ingress mode is needed. On
a static link, traffic arriving at one end is traffic leaving the other, so
`--from` already selects the direction.

## How it works on the host

A port-scoped placement is a `prio` qdisc. Its default bands pass unmatched
traffic through untouched, and each selector gets one `netem` band, steered by
a `u32` filter for each side and protocol it covers. See
{doc}`../../architecture/subsystems/network` for the full tree, the filter
priorities that encode precedence, and why otto caches nothing.

A range is not one filter. otto breaks it into the fewest mask-aligned port
blocks that cover it exactly (a single port is always one block), up to 30
blocks for a full 16-bit range, and adds each as its own filter. The kernel
walks a band's filters in turn for every packet, so a wide, unaligned range on
many selectors adds some per-packet cost.

```{note}
The port filters assume a standard 20-byte IP header (no IP options) on a
packet that is not fragmented, the same assumption `tc`'s own `u32 match ip
dport/sport` shorthand makes. That suits lab traffic. A packet with IP
options, or an IP fragment, matches no selector and passes through clean.
```

## See also

- {doc}`impair` and {doc}`repair`, which take `--port`, `--proto` and `--side`.
- {doc}`list`, which prints one row per active selector.
- [The link Python API](../../extend/network-api.md#the-link-python-api),
  where a selector is `Selector(port=..., proto=..., side=...)`.
