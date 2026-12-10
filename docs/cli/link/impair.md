# otto link impair

*Reference.*

Degrade a link's traffic with delay, jitter, loss, a rate limit, corruption,
duplication or reordering, in both directions or one. To impair only some
ports, see {doc}`port-scoped`.

## Synopsis

```text
Usage: otto link impair [OPTIONS] {link}

Impair a static link (merge-read-modify-replace, verified).
```

```text
otto link impair <link> [--delay <time>] [--jitter <time>] [--loss <percent>] [--rate <rate>]
                        [--corrupt <percent>] [--duplicate <percent>] [--reorder <percent>]
                        [--from <host>] [--expire <seconds>]
                        [--port <N|START:END>] [--proto tcp|udp] [--side dst|src]
```

`impair` reads what the link's interfaces already carry, merges the
parameters you give over it, applies the result with `tc`, and reads it back
to confirm the kernel took it. The link's hosts must be marked
`"netem_capable": true` in `lab.json`; see
[Which hosts otto impairs](index.md#which-hosts-otto-impairs).

## Examples

Add 50 ms of delay to each direction of the link `edge`:

```console
$ otto --lab unix link impair edge --delay 50
```

Add 2% loss and change the delay to 10 ms, in one call:

```console
$ otto --lab unix link impair edge --loss 2 --delay 10
```

Limit only the traffic leaving `test1` to 10 Mbit/s:

```console
$ otto --lab unix link impair edge --rate 10mbit --from test1
```

Add jitter and reordering, which both need a delay to act on:

```console
$ otto --lab unix link impair edge --delay 100ms --jitter 20ms --reorder 25
```

Impair for five minutes only, then let otto clear it by itself:

```console
$ otto --lab unix link impair edge --loss 5 --expire 300
```

Delay only TCP port 5201 (see {doc}`port-scoped`):

```console
$ otto --lab unix link impair edge --port 5201 --proto tcp --delay 200
```

Preview the exact `tc` command without contacting a host:

```console
$ otto -n --lab unix link impair edge --from test1 --rate 10mbit --expire 300
dry run edge: no device was contacted — nothing was read and nothing was changed
  would: a->b on test1/eth1.100: tc qdisc replace dev eth1.100 root handle 6f74: netem rate 10mbit
  would: a->b on test1/eth1.100: launch an expire timer that clears it after 300s
  not checked: what is CURRENTLY applied to the netdev. …
  not checked: which traffic each placement must keep unimpaired. …
  not checked: the netdev's current SHAPE, which carries two more refusals …
  not checked: live expire timers … and the post-apply verify …
```

A real run prints one line for each placement it changed, in this shape:

```text
impaired edge a->b on test1/eth1.100: delay 50ms
impaired edge b->a on test2/eth1.200: delay 50ms
```

## Arguments and options

`<link>` is the link's id or its `name` (the same value when the link
declares a `name`; see {ref}`lab-links`). Both tab-complete from the selected
lab. At least one of the seven parameter options is required.

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `<link>` | text | required | Link id or name. |
| `--delay` | time | none | Added delay. A bare number is milliseconds; `us`, `ms` and `s` suffixes are accepted (`250us`, `50`, `50ms`, `1.5s`). |
| `--jitter` | time | none | Delay variation, in the same units as `--delay`. Needs a delay, given now or already applied to this placement. |
| `--loss` | percent | none | Packet loss. A bare number is a percent, and a `%` suffix is accepted (`2`, `2%`, `0.5`). At most 100. |
| `--rate` | rate | none | Rate limit. There is no bare-number form: give an explicit `tc` unit, in bits (`bit`, `kbit`, `mbit`, `gbit`, `tbit`, `kibit`, `mibit`, …) or bytes per second (`bps`, `kbps`, `mbps`, `gbps`, `kibps`, …). `--rate 0` clears the rate. |
| `--corrupt` | percent | none | Corrupt this share of packets. |
| `--duplicate` | percent | none | Duplicate this share of packets. |
| `--reorder` | percent | none | Send this share of packets out of order. Needs a delay, given now or already applied. |
| `--from` | host id | both directions | Act only on the direction that starts at this host. It must be one of the link's two endpoints, never an in-path middlebox (see {doc}`in-path`). |
| `--expire` | integer, 1 or more | never | Clear this impairment by itself after this many seconds. See [`--expire`: auto-clearing](#--expire-auto-clearing). |
| `--port` | `N` or `START:END` | whole interface | Impair only traffic on this port or inclusive range. See {doc}`port-scoped`. |
| `--proto` | `tcp` or `udp` | both | With `--port`: match only this protocol. |
| `--side` | `dst` or `src` | either | With `--port`: match only the destination or only the source port. |

`impair` prints one row per placement it changed. On an interface otto
depends on, such as the one it logs in to the host through, a second row
names the traffic that the guard keeps unimpaired (see {doc}`safety`):

```console
$ otto --lab unix link impair uplink --loss 100 --from test2 --expire 300
impaired uplink a->b on test2/eth0: loss 100%
  exempt on test2/eth0: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

An end on a host that declares no interfaces is placed on the netdev the
route to the other end names, and its row says `(resolved)`. See
[Which interface otto impairs](index.md#which-interface-otto-impairs).

## Both directions and the RTT math

By default `impair` places the same merged parameters on both directions:
A→B and B→A each get their own netem qdisc. So `--delay 50` does not add
50 ms to a round trip. It adds 50 ms to each leg, and a client on one end
sees 50 ms out and 50 ms back, 100 ms of added round-trip time (RTT).

`--from test1` restricts the change to the direction that starts at `test1`,
and leaves the other leg, and with it the far end's view of the RTT,
untouched:

```console
$ otto --lab unix link impair edge --delay 50 --from test1
```

## Re-impairing: merge, per-param last-one-wins

Impairing a placement that is already impaired merges rather than replaces.
otto reads the placement's current netem parameters, overlays only the ones
you give on this call, and replaces the qdisc with the result:

```console
$ otto --lab unix link impair edge --delay 20
# each direction now: delay 20ms
$ otto --lab unix link impair edge --loss 2 --delay 10
# each direction now: delay 10ms loss 2% (delay overridden, loss added)
```

A `--jitter` or `--reorder` on a placement that already carries a delay needs
no new `--delay`: the merge keeps the delay that is there.

## Zero clears

Giving a parameter its zero value (`--loss 0`, `--delay 0`, `--rate 0`)
clears that one parameter in the merge rather than setting it to zero:

```console
$ otto --lab unix link impair edge --loss 0
# each direction now: delay 10ms (loss cleared, delay untouched)
```

Clearing the last remaining parameter this way removes the qdisc (`tc qdisc
del`), the same end state as `otto link repair` gives that placement.

## Every change is verified

After applying, otto reads each placement back and compares it with what it
just merged. If the read-back differs, or a placement fails partway through a
two-direction impair (the far endpoint is unreachable, say), otto rolls every
placement it already touched in this call back to its earlier state, then
reports the error. An `impair` never leaves an impairment half applied.

(expire-auto-clearing)=

## `--expire`: auto-clearing

Without `--expire`, an impairment stays until `otto link repair` clears it,
however long that is, which is what a long test run wants. With `--expire
<seconds>`, otto starts a detached timer process on each impaired placement's
host that waits, then clears the impairment. The timer outlives otto, so the
impairment ends on time even if your session does not.

```console
$ otto --lab unix link impair edge --delay 200 --expire 120
```

A timer belongs to the interface it clears, not to the call that started it:

- Every `impair` cancels the existing timer on each interface it places on
  before it changes anything. A later impair without `--expire` is therefore
  never wiped out by an earlier timer, and a repeated `--expire` restarts the
  countdown rather than stacking a second timer.
- Every `repair` cancels the timers on the interfaces it clears.
- On a port-scoped impairment, `--expire` times only that one selector; see
  {doc}`port-scoped`.

otto launches the timer through `bash`, so a placement host declared with
`"has_bash": false` refuses `--expire`. The impairment itself needs no bash:
impair without `--expire` on such a host, and repair the link when you are
done.

## Errors

| Message | Exit | Cause |
| ------- | ---- | ----- |
| `impair needs at least one parameter option (--delay/--loss/--rate/...).` | 2 | Only `--from`, `--expire` or `--port` was given. |
| `--delay '5x' is not a time value (bare number = ms; us/ms/s suffixes)` | 2 | A time with an unknown unit. |
| `--loss 120 is over 100%` | 2 | A percentage above 100. |
| `--rate '10' needs an explicit unit (kbit/mbit/gbit/...) — there is no natural default for bandwidth` | 2 | A rate with no unit. |
| `--proto needs --port.` | 2 | `--proto` or `--side` without `--port`. |
| `no link 'nosuch' in the loaded lab (known: …)` | 1 | The link id or name is not in the selected lab. |
| `--from 'test3' is not an endpoint of link 'edge' (a='test1', b='test2')` | 1 | `--from` named a host that is not one of the link's endpoints. |
| `host 'test2' is not marked netem_capable; add "netem_capable": true to its entry in lab 'unix'` | 1 | A placement host lacks the flag. |
| `link edge has port-scoped impairments — repair them first or impair with --port` | 1 | A whole-link impair on an interface with port selectors; see {doc}`port-scoped`. |

The safety refusals (management interface, hop transit, the local host and
an incomplete lab scope) are on {doc}`safety`. Each exits 1 before any host
is changed.

## See also

- {doc}`repair`, to clear what `impair` applied.
- {doc}`list`, to see what each direction carries now.
- {doc}`check`, to find out which features work on your hosts first.
- {doc}`port-scoped`, {doc}`in-path` and {doc}`safety`.
- [The link Python API](../../extend/network-api.md#the-link-python-api),
  for `impair_link`.
