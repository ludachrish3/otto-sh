# otto link repair

*Reference.*

Clear a link's impairments, all of them or one port selector's, or every
link's at once. To apply an impairment, see {doc}`impair`.

```bash
otto --lab unix link repair edge
otto --lab unix link repair --all
```

`repair <link>` clears **every** currently-impaired placement of that link
unconditionally (no merge — a placement with anything applied gets a
`tc qdisc del`) and cancels every live `--expire` timer on its interfaces,
whether or not that placement actually had an impairment to clear. A timer
belongs to the interface, not to the link: one that another link started on the
same interface is cancelled too. This bare form clears a
whole-link impairment OR an entire port-scoped tree, whichever the placement
carries. Adding `--port N|START:END [--proto P] [--side S]` narrows `repair` to one
selector instead of the whole placement — see
[Repairing one selector](#repairing-one-selector).

Where a direction is impaired on what an interface receives (see
[Where each direction is placed](impair.md#where-each-direction-is-placed)),
`repair` also removes the redirect and the `ifb` device otto made for it, also
when an interrupted `impair` left them without an impairment. The row names such
a placement with `(in)`:

```text
repaired edge: cleared test1/eth1.100, test1/eth1.100 (in), timers cancelled 0
```

`repair --all` walks every static link in the lab and never raises: a link
that structurally can't be impaired (the local-host refusal, a foreign
qdisc; see [Refusals](safety.md#refusals)) is
skipped and named, since it was never impairable in the first place. The
refusals about the connections otto depends on do not apply to a clear (see
[Clearing is not creating](safety.md#clearing-is-not-creating)). A link
whose repair fails for a *live* reason (host unreachable, command failed) is
collected as a named failure instead of aborting the rest; if any failures
occurred, the command reports them and **exits non-zero** — a script
checking the exit code learns the sweep was incomplete rather than being
told it fully succeeded.

The sweep also removes every `ifb` device of otto's on the lab's
`netem_capable` hosts that no link places any more, for example after a link
was taken out of `lab.json`. It names each one:

```text
repaired 2 link(s)
  removed what otto had left on test1/eth3 (in)
```

So does a device whose interface is gone, and the one an interrupted `impair`
had tried the host out on. These are named by the device, such as
`test1/ottoifb77`.

:::{warning}
Do not run `repair --all` while another otto impairs a link on one of these
hosts. It repairs that link too, and it removes the device that run may be trying
the host out on. On a shared host it also ends an impairment of received traffic
that somebody else's otto made, whether or not your lab has the link. So does
`otto run cleanup`, which runs the same sweep. A sandbox that a running
`otto link check` may be using is left alone.
:::

The sweep asks every `netem_capable` host of the lab, also one that no link uses.
When one of them is down, otto cannot tell what is left there, so `repair --all`
reports it as a failure and exits non-zero.

otto takes an impairment of received traffic down in this order: the impairment,
the redirect, the device. When a step fails, `repair` says what is left and exits
non-zero; run it again.

These stay, and `repair` says so:

- When you added a filter beside otto's redirect, or put a qdisc or a hook on
  the device, `repair` ends the impairment and keeps the redirect and the
  device. The sweep names such a device among the skipped. Remove what you added
  and run it again.
- The device, when the interface has a `clsact` hook. otto does not read the
  filters of such a hook, and one of them may send packets to the device.
- An ingress hook with nothing in it. An `impair` that was killed can leave one,
  and so can you. The message names the `tc` command that removes it.
- A redirect whose device is gone. It drops everything the interface receives,
  so `repair` fails, and the message names the `tc` command that removes the
  redirect. The sweep names the interface among the skipped.

On a host whose `ip` cannot list its devices (`ip -o link show`), otto never made
one. `repair --all` names such a host among the skipped, and still repairs what
it sends. When a link is impaired where that host receives it, or the host did
not answer, this is a failure instead.

## When one end is out of scope

`repair` resolves **both** directions of the link, so it can be asked to clear
a placement on a host the loaded lab does not contain. It clears the
placements it *can* resolve and names the ones it cannot, rather than
aborting:

```text
partially repaired bb1350-wire: cleared test1/bbeth-1350, timers cancelled 0
  could not reach bb1350-qemu/eth0: link references host 'bb1350-qemu' not in the loaded lab
```

Asked for one link by name, the headline reads `partially repaired`, not a
green `repaired`, and the command **exits 1**: you asked about both ends, and
otto could look at only one.

A `--all` sweep is different. It clears every end the loaded lab contains and
lists a link whose other end is on a host outside that lab under its own
heading, without failing the sweep:

```text
repaired 0 link(s)
outside this lab scope 1 link(s):
  bb1350-wire: cleared 1 placement(s); bb1350-qemu/eth0 is outside the loaded lab
```

Here the loaded lab contains `test1` but not `bb1350-qemu`, the host at the
wire's other end, so that end is not a failure of the sweep. `otto run cleanup`
reports the same link as declined when it cleared something on the loaded
end, and says nothing of it when it cleared nothing: the link was never
impaired from this scope.

## When the route moves

An end on a host that declares no interfaces is placed on the netdev its
route names (see
[Which interface otto impairs](index.md#which-interface-otto-impairs)).
`repair` looks the route up again and clears the netdev it names now.

If the route changed between `impair` and `repair`, the earlier impairment
is on a netdev the route no longer names, and `repair` does not find it.
Three things still reach it:

- An `--expire` timer set at `impair` still clears it.
- `otto link list` reports it on its own line, with the command that clears
  it (see [Impairments no link places](list.md#impairments-no-link-places)).
- Declaring `interfaces` on the host avoids the case: the end then always
  lands on the same netdev.

If the lookup gives no device at repair time, that end is reported as not
placed. otto still clears the other end, the headline reads
`partially repaired`, and the command exits 1:

```text
partially repaired half: cleared test1/eth1.100, timers cancelled 0
  not placed: 'test2' declares no interface and 'ip route get 10.10.201.11' gave no device there; declare interfaces on 'test2'
```

An end on a `hop` connection whose host declares several interfaces is
reported the same way (see
[When otto cannot pick](index.md#when-otto-cannot-pick)).

`repair --all` and `otto run cleanup` count such a link as not repaired.

## When one end fails

`repair` tries every end of the link, even when one fails, for example on a
root qdisc otto did not create or a clear that did not take. It reports the
failure after it has tried the other end, and exits 1. When both ends fail,
the message names both:

```text
repair failed on test1/eth1.100: impairment still present; also: repair failed on test2/eth1.200: impairment still present
```

## Repairing one selector

```bash
otto --lab unix link repair edge --port 5201 --proto tcp
otto --lab unix link repair edge --port 5201
otto --lab unix link repair edge --port 5000:5010 --side dst
otto --lab unix link repair edge
```

`repair <link> --port N|START:END [--proto P] [--side S]` clears just that
one selector — deleting the whole classful tree if it was the last selector
standing — and cancels only that selector's own timer, leaving every other
selector on the placement untouched. A bare `repair` (no `--port`) still clears
**everything**, as described above. `--port` and `--all` don't compose:
`--port` repairs one selector on one link, `--all` sweeps every static link,
and passing both is a usage error.

The timers are {ref}`paused while repair works <expire-auto-clearing>`. If
a repair fails, the timer of an impairment that is still there runs on with its
original end time.

The flags must name the selector exactly as it was impaired — `5000:5000`
and `5000` are the same selector, but a narrower `--port` never carves a
piece out of a wider one, so `--port 5205` cannot partially clear a
`5200:5220` selector. See
[Overlapping selectors: nest or collide](port-scoped.md#overlapping-selectors-nest-or-collide)
for how selectors compose and how impairing gives `--port` its target.

