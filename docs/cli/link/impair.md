# otto link impair

*Reference.*

Degrade a link's traffic with delay, jitter, loss, a rate limit, corruption,
duplication or reordering, in both directions or one. One end of the link is
enough: the other can be a device otto cannot log in to. To impair only some
ports, see {doc}`port-scoped`.

This adds 50 ms to what goes to the other end of the link `edge`, and 50 ms to
what comes back:

```bash
otto --lab unix link impair edge --delay 50
```

With `--from`, only what that end sends is impaired. The end can be the device
otto cannot log in to. This delays only what comes back from `test2`:

```bash
otto --lab unix link impair edge --delay 50 --from test2
```

```text
otto link impair <link> [--delay <time>] [--jitter <time>] [--loss <percent>] [--rate <rate>]
                         [--corrupt <percent>] [--duplicate <percent>] [--reorder <percent>]
                         [--from <host>] [--expire <seconds>]
```

```bash
otto --lab unix link impair edge --loss 2 --delay 10
otto --lab unix link impair edge --rate 10mbit --from test1
otto --lab unix link impair edge --expire 300 --loss 5
```

otto impairs a link only through hosts whose lab entry sets
`"netem_capable": true`. One end is enough; with neither, `impair` is refused
with a line naming the host and the field. See
[Which hosts otto impairs](index.md#which-hosts-otto-impairs).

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

## Where each direction is placed

| Hosts marked `netem_capable` | a->b is impaired on | b->a is impaired on |
| --- | --- | --- |
| both ends | what `a` sends | what `b` sends |
| only `a` | what `a` sends | what `a` receives |
| only `b` | what `b` receives | what `b` sends |

The report marks a direction impaired where it is received with `(in)`. Here
only `test1` is marked:

```console
$ otto --lab unix link impair edge --delay 50
impaired edge a->b on test1/eth1.100: delay 50ms
impaired edge b->a on test1/eth1.100 (in): delay 50ms
```

`--from` still names the end the traffic starts from, marked or not. For this
link, `--from test2` impairs only what `test1` receives.

Linux can queue only what an interface sends. So for received traffic otto
creates an `ifb` device on the host, redirects what the interface receives to
it, and puts the impairment there. `repair`, or the `--expire` timer, removes
the redirect and the device. If you added a filter or a hook of your own, the
redirect and the device can stay after the impairment has ended (see
[When something stays](repair.md#when-something-stays)). The host needs a few more
kernel modules for this (see
[Prerequisites](../../installation.md#system-tools)). Before otto first
creates the device it tries the whole thing out on a spare one, and refuses
with the reason when the host cannot do it.

Delay, jitter, corruption and reordering act the same on both sides. These
differ, because received traffic has already crossed the wire:

| Impairment | On what an interface receives |
| --- | --- |
| `--rate` | The limit applies after the wire. The sender still fills the link, and packets that come in faster than the limit wait or are dropped on the receiving host. |
| `--loss` | A dropped packet has already used the link's bandwidth. |
| `--duplicate` | The copies are made on the receiving host, so they do not load the link. |
| any percentage | It applies to each packet the host's kernel sees. With receive offload (GRO or LRO) on, that is several packets of the wire merged into one. `ethtool -K <interface> gro off lro off` turns it off. |

## Both directions and the RTT math

By default `impair` places the **same** merged parameters independently on
both directions' placements — A→B and B→A each get their own netem qdisc, on
one host or on two.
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
placement. If nothing is impaired there, there is nothing to clear. For received
traffic, otto still removes a device of its own that an interrupted `impair` left.

## When an impair fails

otto **verifies** every change: it reads the interface again and compares it with
what you asked for. If that differs, or if another interface of the same `impair`
fails, otto puts back every interface it changed in this call. Then it reports the
error.

otto also checks what it put back. If that did not work, a warning names the
interface, says what otto found there, and says what to do:

- **A port is not impaired any more.** The host refused to restore what was there, and
  otto removed what was left of it. That can include ports you did not change in this call.
  Impair them again if you still need them.
- **Only a part of a port range is impaired.** The warning names that part and the command
  that clears it.
- **Somebody else changed it.** Something is there that no command of this call can have
  left, such as a qdisc or an impairment of another otto. otto leaves it alone, and what was
  there before does not come back. Remove it yourself if you do not need it.
- **otto does not know what is there.** The host did not answer, or its answer was cut
  off. otto removes nothing more then, so part of the impairment can be left. When the
  host answers again, look with `otto link list`, and repair what is still impaired.
- **A device of otto's is left.** Run `otto link repair <link>`. That also clears every
  other impairment of the link.

A repair acts on both directions of the link. If the other direction is still impaired as
you want it, impair it again afterwards.

(expire-auto-clearing)=

## `--expire`: auto-clearing

`--expire` is opt-in; **the default is indefinite** — an impairment applied
without `--expire` stays until `otto link repair` clears it, which matters
for long-running tests. A test can also impair a link only while it runs, with
[`impaired_link`](../../extend/network-api.md#the-link-python-api). Given, `--expire <seconds>` launches a detached,
sentinel-tagged timer process on each impaired placement's host (`sleep N`
then clear the qdisc) that survives otto exiting. For received traffic it also removes
the redirect and otto's device, unless
[they have to stay](repair.md#when-something-stays). The timer clears only an
impairment of the kind it was started for (see
[What an expire timer clears](safety.md#what-an-expire-timer-clears)). A change that
leaves nothing applied starts no timer. otto then checks that the timer is running, or that
it is already done and has cleared the impairment. If neither is true, the
command fails and otto restores the link to how it was before. It cannot when the
host does not accept the commands, when somebody else has changed the impairment since,
or when otto's own login has come to the interface and cannot be kept unimpaired. A
warning says so then. If otto cannot tell whether the timer started,
a warning says so and names the command that removes it: the `otto host <id> repair` of the
interface, or `otto link repair` where the host has no such command.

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

