# otto link repair

*Reference.*

Clear a link's impairments, all of them or one port selector's, or every
link's at once. To apply an impairment, see {doc}`impair`.

## Synopsis

```text
Usage: otto link repair [OPTIONS] [link]

Clear a link's impairment(s) and cancel its timers, or repair --all.
```

```text
otto link repair <link> [--port <N|START:END>] [--proto tcp|udp] [--side dst|src]
otto link repair --all
```

Give either a link or `--all`, never both and never neither.

## Examples

Clear everything otto applied to the link `edge`, in both directions:

```console
$ otto --lab unix link repair edge
```

Clear every static link in the lab, for example at the end of a test run:

```console
$ otto --lab unix link repair --all
```

Clear only the TCP port 5201 selector and leave any other selectors in place:

```console
$ otto --lab unix link repair edge --port 5201 --proto tcp
```

Preview what a repair would do, without contacting a host:

```console
$ otto -n --lab unix link repair edge
dry run edge: no device was contacted — nothing was read and nothing was changed
  would: test1/eth1.100: tc qdisc del dev eth1.100 root (only if the netdev carries otto impairment)
  would: test1/eth1.100: cancel every live expire timer for this link
  would: test2/eth1.200: tc qdisc del dev eth1.200 root (only if the netdev carries otto impairment)
  would: test2/eth1.200: cancel every live expire timer for this link
  not checked: whether any of these placements carries an impairment at all. …
  not checked: how many expire timers are live. …
  not checked: the refusals. …
```

## Arguments and options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `<link>` | text | none | Link id or name. Tab-completes from the selected lab. Required unless `--all` is given. |
| `--all` | flag | off | Repair every static link in the lab. Cannot be combined with a link or with `--port`. |
| `--port` | `N` or `START:END` | whole placement | Clear only the selector impaired with this port or range. One link only. |
| `--proto` | `tcp` or `udp` | both | With `--port`: the selector's protocol, as it was impaired. |
| `--side` | `dst` or `src` | either | With `--port`: the selector's side, as it was impaired. |

## Repairing one link

`repair <link>` clears every placement of the link that carries anything,
whatever it carries: a whole-link impairment or an entire port-scoped tree.
There is no merge. Each such placement gets one `tc qdisc del`, and otto
reads it back to confirm the clear took. A placement that is already clean is
left alone.

`repair` also cancels every live `--expire` timer on the interfaces it
clears, whether or not the placement had an impairment left to clear. The
one line of output names what it cleared and counts the timers:

```text
repaired edge: cleared test1/eth1.100, test2/eth1.200, timers cancelled 2
repaired edge: cleared (nothing to clear), timers cancelled 0
```

`repair` is not scoped to the project ({ref}`project-scope-exceptions`): it
reads the whole lab, so an impairment otto placed stays clearable after its
hosts leave the run's scope. The refusals about the connections otto depends on do not
apply to a clear (see
[Clearing is not creating](safety.md#clearing-is-not-creating)).

If only one end of a link is marked `netem_capable`, `repair` clears that end
and asks nothing of the other. An end that names no interface is cleared on
the netdev its route names now (see [When the route moves](#when-the-route-moves)).

## Repairing every link: `--all`

`repair --all` walks every static link in the lab and never stops at the
first problem. Each link lands in one of these groups:

- **Repaired.** Counted on the first line, `repaired N link(s)`.
- **Skipped.** A link otto could never have impaired: the local host is an
  endpoint, or a placement carries a qdisc otto did not create (see {doc}`safety`). Each is named under `skipped N
  link(s):`, and a skip is not a failure.
- **Outside this lab scope.** A link with an end on a host the loaded lab
  does not contain. otto clears the end it can see and names the link (see
  [When one end is out of scope](#when-one-end-is-out-of-scope)). Not a
  failure either.
- **Failed.** A live problem: a host that did not answer or a command that
  failed. Each is named under `failures:`, the sweep goes on with the other
  links, and the command exits 1, so a script learns the sweep was
  incomplete.

A link with no host marked `netem_capable` is passed over without contacting
its hosts and is named nowhere: lab data says otto never impairs it.

A dry run of the sweep shows the groups too. Here the lab has two declared
links, and the three links otto derives between the machine it runs on and
each host are skipped:

```console
$ otto -n --lab unix link repair --all
dry run edge: no device was contacted — nothing was read and nothing was changed
  would: test1/eth1.100: tc qdisc del dev eth1.100 root (only if the netdev carries otto impairment)
  …
dry run dataplane: no device was contacted — nothing was read and nothing was changed
  not checked: every placement. 'test3' is this link's in-path middlebox, …
dry run — previewed 2 link(s); nothing was read and nothing was changed
skipped 3 link(s):
  local--test1: link 'local--test1' has the local host as an endpoint — otto's own path to the bed;
refusing to impair it in any placement mode
  local--test2: …
  local--test3: …
```

The `local--…` links are the ones otto derives between the machine it runs on
and each host; otto never impairs them.

## When one end is out of scope

`repair` resolves both directions of the link, so it can be asked to clear a
placement on a host the loaded lab does not contain. It clears the
placements it can resolve and names the ones it cannot, rather than
aborting:

```text
partially repaired bb1350-wire: cleared test1/bbeth-1350, timers cancelled 0
  could not reach bb1350-qemu/eth0: link references host 'bb1350-qemu' not in the loaded lab
```

Asked for one link by name, the headline reads `partially repaired`, not a
green `repaired`, and the command exits 1: you asked about both ends, and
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
wire's other end, so that end is not a failure of the sweep. `otto run
cleanup` reports the same link as declined when it cleared something on the
loaded end, and says nothing of it when it cleared nothing: the link was
never impaired from this scope.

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

```console
$ otto --lab unix link repair edge --port 5201 --proto tcp
$ otto --lab unix link repair edge --port 5201
$ otto --lab unix link repair edge --port 5000:5010 --side dst
```

`repair <link> --port N|START:END [--proto P] [--side S]` clears only that
one selector, deleting the whole port-scoped tree if it was the last selector
standing, and cancels only that selector's timer. Every other selector on the
placement is left as it was. A bare `repair` with no `--port` still clears
everything.

The flags must name the selector exactly as it was impaired. `5000:5000` and
`5000` are the same selector, but a narrower `--port` never carves a piece
out of a wider one: `--port 5205` cannot partly clear a `5200:5220` selector,
and a selector that is not there clears nothing. See
[Overlapping selectors: nest or collide](port-scoped.md#overlapping-selectors-nest-or-collide)
for how selectors combine.

`--port` against a whole-link impairment is refused with `link edge has a
whole-link impairment — repair it without --port`; run a bare `otto link
repair edge` instead.

## Errors and exit codes

| Message | Exit | Cause |
| ------- | ---- | ----- |
| `give a link id/name, or --all (not both).` | 2 | Neither or both of a link and `--all`. |
| `--port repairs one selector on one link; it cannot combine with --all.` | 2 | `--port` with `--all`. |
| `--proto needs --port.` / `--side needs --port.` | 2 | A selector flag without `--port`. |
| `no link 'nosuch' in the loaded lab (known: …)` | 1 | The link is not in the lab. |
| `partially repaired …` | 1 | One end could not be reached or is outside the loaded lab. |
| `failures:` | 1 | `repair --all` met at least one live failure. |

## See also

- {doc}`impair`, to apply an impairment.
- {doc}`list`, to see what is applied before and after.
- {doc}`safety`, for the refusals that still apply to a repair.
- {doc}`../run/taking-a-lab-down`, for `otto run cleanup`, which sweeps link
  impairments along with the rest.
