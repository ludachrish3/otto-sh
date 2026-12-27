# otto link impair

*Reference.*

Degrade a link's traffic with delay, jitter, loss, a rate limit, corruption,
duplication or reordering, in both directions or one. To impair only some
ports, see {doc}`port-scoped`.

```text
otto link impair <link> [--delay <time>] [--jitter <time>] [--loss <percent>] [--rate <rate>]
                         [--corrupt <percent>] [--duplicate <percent>] [--reorder <percent>]
                         [--from <host>] [--expire <seconds>]
```

```bash
otto --lab unix link impair edge --delay 50
otto --lab unix link impair edge --loss 2 --delay 10
otto --lab unix link impair edge --rate 10mbit --from test1
otto --lab unix link impair edge --expire 300 --loss 5
```

otto impairs a link only through hosts whose lab entry sets
`"netem_capable": true`; without it `impair` is refused with a line naming
the host and the field. See [Which hosts otto impairs](index.md#which-hosts-otto-impairs).

`<link>` accepts a link's id or its `name` (the same value when a `name` is
declared — see {ref}`lab-links`); both tab-complete
from the loaded lab.

| Option | Description |
| ------ | ----------- |
| `<link>` (argument) | Link id or name. |
| `--delay` | Delay: **bare number = milliseconds**, or an explicit `us`/`ms`/`s` suffix. |
| `--jitter` | Jitter, same units as `--delay`. Requires a delay — given now, or already applied to this placement. |
| `--loss` | Packet loss: **bare number = percent**, or a `%` suffix. |
| `--rate` | Rate limit. **No bare-number form** — an explicit tc unit is required (`kbit`, `mbit`, `gbit`, `bps`, `kbps`, `mbps`, `gbps`, …); there is no natural default for bandwidth, so an unsuffixed value is a usage error. |
| `--corrupt` | Corruption: bare number = percent, or a `%` suffix. |
| `--duplicate` | Duplication: bare number = percent, or a `%` suffix. |
| `--reorder` | Reorder: bare number = percent, or a `%` suffix. Requires a delay (given now, or already applied). |
| `--from` | Narrow to the direction *originating* at this host. Omitted, **both directions** are impaired. Must name one of the link's two endpoint hosts (never the in-path middlebox — see [In-path impairment](in-path.md#in-path-impairment)); naming anything else is rejected with an error that names the link's real endpoints. |
| `--expire` | Auto-clear this impairment after N seconds (integer, ≥ 1). Opt-in — see {ref}`auto-clearing <expire-auto-clearing>` below. |

At least one of the seven parameter options is required — `impair` with none
of them (only `--from`/`--expire`) is a usage error, since there would be
nothing to apply.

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

By default `impair` places the **same** merged parameters independently on
both directions' placements — A→B and B→A each get their own netem qdisc.
That means `--delay 50` doesn't add 50 ms to a round trip, it adds 50 ms to
*each leg*: a client on one end sees 50 ms out and 50 ms back, i.e. **100 ms
of added RTT**. `--from test1` restricts to the one direction
originating at `test1`, leaving the other leg — and the far end's view
of RTT — untouched.

## Re-impairing: merge, per-param last-one-wins

Impairing an already-impaired placement **merges** rather than replaces:
otto reads the placement's current netem state, overlays only the
parameters given on *this* call, and replaces the qdisc with the result.
Worked example:

```bash
otto --lab unix link impair edge --delay 20
# placement is now: delay 20ms

otto --lab unix link impair edge --loss 2 --delay 10
# placement is now: delay 10ms loss 2%  — delay overridden, loss added
```

## Zero clears

Passing a parameter its **zero value** — `--loss 0`, `--delay 0`, `--rate 0`
— clears just that one parameter on the merge, rather than "setting" it to
zero:

```bash
otto --lab unix link impair edge --loss 0
# placement is now: delay 10ms  — loss cleared, delay untouched
```

Clearing the *last* remaining parameter this way removes the qdisc entirely
(`tc qdisc del`) — the same end state as `otto link repair` for that one
placement.

Every mutation is **verified**: after applying, otto re-reads the placement
and compares it against what was just merged in. A mismatch — or any
placement failing mid-way across a multi-placement `impair` (e.g. the far
endpoint is unreachable) — rolls every placement already touched in *this*
call back to its prior state before raising. There is never a half-applied
impairment left behind.

(expire-auto-clearing)=

## `--expire`: auto-clearing

`--expire` is opt-in; **the default is indefinite** — an impairment applied
without `--expire` stays until `otto link repair` clears it, which matters
for long-running tests. Given, `--expire <seconds>` launches a detached,
sentinel-tagged timer process on each impaired placement's host (`sleep N`
then clear the qdisc) that survives otto exiting. A change that leaves nothing
applied starts no timer. otto then checks that the timer is running, or that
it is already done and has cleared the impairment. If neither is true, the
command fails and otto restores the link to how it was before, as far as the
host still accepts the commands. If otto cannot tell whether the timer started,
a warning says so and names the `otto link repair` command that removes it.

While `impair` or `repair` changes an impairment, that impairment's own timer is
paused, so it cannot clear the interface halfway through the change:

- When the change succeeds, the old timer is removed. A later indefinite
  re-impair is never wiped out by it, and a repeated `--expire` restarts the
  countdown rather than stacking timers.
- When the change fails, otto puts the old impairment back if it can, and the
  timer runs on. Its end time does not move. If that time passed during the
  change, the timer clears the impairment at once.

A timer whose impairment is no longer on the interface, because something else
replaced it, is removed. If the change succeeds but the old timer cannot be
removed, otto says so: as a warning when the timer is paused and can do
nothing, or as an error when it may still clear the interface.

(expire-paused-timer)=

:::{warning}
If otto is killed, or loses the host, in the middle of a change, the timer can
stay paused. A paused timer clears nothing, so the impairment stays after its
end time. Run `otto link repair <link>`: it clears the impairment and removes
the timer.
:::

