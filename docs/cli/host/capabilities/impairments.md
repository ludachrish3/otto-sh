# Network impairments

*Reference.*

Make the network of one Unix host slow or lossy, make it normal again, and see
what otto impairs there. You name the host and one of its network interfaces. You
do not need a [link](../../link/index.md), which is how otto impairs the
connection between two hosts of your lab.

This adds 50 ms to everything `test1` sends and receives on one interface, for five
minutes:

```bash
otto host test1 impair --delay 50 --expire 300
```

This clears it earlier:

```bash
otto host test1 repair
```

The host has to be marked `netem_capable` in `lab.json`:

```json
{ "ip": "10.10.200.11", "netem_capable": true }
```

otto sends no command to a host without the flag, and all three verbs refuse it (exit
status 1). See {doc}`../../../configuration/lab/host-fields`.

:::{warning}
Only one otto may change an interface at a time. That holds for these verbs and for
`otto link`. Two at once can undo each other's work. Inside one Python program you can call
them from several tasks: a change waits until an earlier one on the same interface is done.
:::

## Impair an interface

```bash
otto host test1 impair -i eth1 --loss 2 --direction in
otto host test1 impair --rate 10mbit --port 5201 --proto tcp
```

| Option | Description |
| ------ | ----------- |
| `--interface`, `-i` | The interface to impair. Without it, see [Which interface otto takes](#which-interface-otto-takes). |
| `--direction` | `out` impairs only what the interface sends, `in` only what it receives. Without it, both are impaired. |
| `--delay`, `--jitter`, `--loss`, `--rate`, `--corrupt`, `--duplicate`, `--reorder` | What to do to the traffic. Give at least one. They mean the same as for [`otto link impair`](../../link/impair.md). |
| `--port`, `--proto`, `--side` | Impair only the traffic of one port, or of a range `START:END`. See {doc}`../../link/port-scoped`. |
| `--expire` | Clear the impairment by itself after this many seconds. See [auto-clearing](../../link/impair.md#--expire-auto-clearing). |

With both directions, `--delay 50` adds 50 ms to each, so a round trip takes 100 ms
longer.

A second `impair` changes only the parameters you give, and a zero clears one:
`--delay 0`. The report shows what is impaired after the call:

```console
$ otto host test1 impair --delay 50 --expire 60
impaired test1/eth1  out: delay 50ms (timer seen)  in: delay 50ms (timer seen)
$ otto host test1 impair --delay 0 --direction out
impaired test1/eth1  out: cleared
```

`timer seen` means that otto saw the `--expire` timer run on the host. `expired already`
means that the timer had come due before otto looked for it.

The timer is not kept: a second `impair` without `--expire` removes the earlier timer, and
what is impaired then stays until you clear it. With `--expire`, the time starts again
from zero.

With `--port`, the report is about that port only. Other ports of the interface can be
impaired too, and `otto host test1 impairments` lists them all:

```console
$ otto host test1 impair --rate 10mbit --port 5201 --proto tcp
impaired test1/eth1 5201/tcp  out: rate 10mbit  in: rate 10mbit
```

otto reads the interface again after each change. When the change fails, otto puts back
what was there. If that does not work, a warning names the interface and the command to
run (see [When an impair fails](../../link/impair.md#when-an-impair-fails)).

When the change worked and an earlier timer could not be removed, the new impairment
stays, and otto names the timer. The exit status is 1 when that timer may still clear the
interface. When it is paused, it can clear nothing, and otto only warns.

### Which interface otto takes

Without `-i`, otto takes:

1. the interface the host declares under
   [`interfaces`](../../../configuration/lab/network-interfaces.md) in `lab.json`, when it
   is the only one there
2. the interface otto logs in through, when the host declares none

A host that declares several needs `-i`:

```text
host 'test1' declares several interfaces: eth1, eth2; name one with -i
```

With `-i`, name an interface the host declares, or the one otto logs in through. otto
refuses any other, because it cannot know who depends on it. To allow it, declare it in
`lab.json`. For a host you build in Python, pass `interfaces`.

### otto keeps its own login

You can impair the interface that otto logs in through, also with `--loss 100`. otto
then leaves its own login traffic unimpaired, and the report names what is exempt:

```console
$ otto host test1 impair --loss 100 --expire 300
impaired test1/eth0  out: loss 100% (timer seen)  in: loss 100% (timer seen)
  out exempt: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
  in exempt: TCP destination port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

Pass `--expire` there. If otto loses the host later, the timer clears the impairment
without it. It cannot help when the session is lost before the timer starts (see
[What the guard promises](../../link/safety.md#what-the-guard-promises)). The refusals in
{doc}`../../link/safety` hold here too.

## Clear impairments

```bash
otto host test1 repair                 # everything of otto's on the host
otto host test1 repair -i eth1         # one interface
otto host test1 repair -i eth1 --port 5201 --proto tcp
```

```text
repaired test1: cleared test1/eth1, test1/eth1 (in), timers cancelled 2
```

| Option | Description |
| ------ | ----------- |
| `--interface`, `-i` | Clear only this interface. The lab does not have to declare it. |
| `--direction` | `out` clears only what the interface sends, `in` only what it receives. |
| `--port`, `--proto`, `--side` | Clear only the impairment of this port or range. Give them as you gave them to `impair`. |

`repair` clears what carries [otto's mark](../../link/safety.md#how-otto-knows-a-tree-is-its-own),
whoever placed it, and ends its `--expire` timers. That includes an impairment
`otto link impair` placed, and what an interrupted `impair` left. Without options it
also removes the devices of otto's that serve no interface.

Somebody else's qdisc stays. When you name its interface with `-i`, otto refuses to
clear it and exits with status 1. Without `-i`, otto passes over it without a word.

A tree that has otto's mark and is not complete, for example after an interrupted
`otto link repair`, stays too, with or without `-i`. otto says how to look at it and how to
remove it, and the exit status is 1. otto removes such a tree itself only on a device of its
own that nothing is redirected to, when the tree holds only parts otto recognizes, and in a
repair without `--port`.

When there is nothing to clear, the command says so:

```text
nothing of otto's was found on test1
```

### What the repair says

One interface that fails does not stop the others. The report then begins with
`partially repaired`, or `could not repair` when nothing was done. Each problem has a
line, and the exit status is 1:

```text
partially repaired test1: cleared test1/eth2, timers cancelled 1
  test1/eth1 has part of a tree with otto's mark, and otto cannot tell whether the rest is somebody else's, so it does not touch it. 'tc qdisc show dev eth1' and 'tc filter show dev eth1' show what is there. If all of it can go, run 'tc qdisc del dev eth1 root' as root, and then 'otto host test1 repair -i eth1 --direction out', which ends the expire timers
```

These lines are no failure, and the exit status stays 0:

- `otto's device stays` names what keeps a device that nothing impairs any more. See
  [When something stays](../../link/repair.md#when-something-stays).
- `is gone` is about an interface that the host does not have any more. Its timers were
  still there, and otto ended them:

  ```text
  repaired test1: cleared (nothing to clear), timers cancelled 1
    test1/eth9 is gone; only its expire timers were left to end
  ```

When the repair of an interface cannot begin, for example because otto cannot read what is
there, the timers of impairments that are still there go on as before, unless a warning
says otherwise.

## List them

```bash
otto host test1 impairments
```

```text
test1@eth1  out: delay 50ms (timer seen)  in: loss 2%
test1@eth2  out: port-scoped (1)
  out  5201/tcp  delay 200ms
```

This lists every impairment that otto has on the host, whoever placed it. There is one
row for each interface. `out` is what the host sends on it, and `in`
is what it receives. An impairment of one port has a row of its own beneath.

| Option | Description |
| ------ | ----------- |
| `--interface`, `-i` | Show only this interface, or this [device of otto's](#what-otto-left). otto does not check that the host has it. |

With nothing to show, the command says so:

```text
no impairments of otto's were found
```

It is a read: it changes nothing and needs no `sudo`. With `--dry-run` it sends the
host no command and says that nothing was read.

otto knows its own impairments by the marks on them (see
[How otto knows a tree is its own](../../link/safety.md#how-otto-knows-a-tree-is-its-own)).
Somebody else's qdisc is not mentioned. What otto cannot recognize is described
in [Impairments no link places](../../link/list.md#impairments-no-link-places).

## What the rows say

**`timer seen`** means that the host lists a process with the tag of an
[`--expire` timer](../../link/impair.md#--expire-auto-clearing) for that
impairment. When it is missing, otto saw no such process. That does not prove that
there is none.

**`exempt`** names the traffic that the installed
[guard](../../link/safety.md) lets past the impairment. It does not say that this
traffic arrives: when a `warning` says that everything the interface receives is
lost, the exempt traffic is lost too.

```text
test1@eth0  out: loss 100%
  out exempt: TCP source port 22, ARP, DHCP (UDP 67, 68), ICMP destination-unreachable, IPv4 packets with options
```

**`warning`** is about what the interface receives. Either all of it is lost, or
the device that otto uses there cannot be removed for now. The row says why:

```text
test1@eth1  in: delay 50ms
  in warning: everything it receives is lost, because otto's device ottoifb3 is down
```

### What otto left

**`leftover`** is something of otto's that otto does not count as an impairment,
for example after an interrupted `impair`:

```text
test1@eth1  in: leftover: otto's device ottoifb3, which impairs nothing
test1@eth2  out: leftover: an expire timer for which no impairment with otto's mark was found (timer seen)
test1@ottoifb77  leftover: a device of otto's that serves no interface
```

- otto makes a device named `ottoifb` and a number for what an interface
  receives. While it serves an interface, it is listed under that interface.
  Otherwise it has a row of its own, and so has a device named `ottotry` and a
  number, on which otto tries out what the host can do. A running `otto link check`
  has such devices too, until it ends.
- A device can hold an impairment without proof that what the interface receives
  goes through it. That is so when something else is in the way: another filter
  before otto's redirect, a filter that only copies packets there, or a hook otto
  did not create. The row names the impairment and says that its effect could not be determined:

  ```text
  test1@eth1  in: leftover: otto's device ottoifb3 with delay 50ms, but whether anything received goes through it could not be determined
    in warning: eth1 has a clsact hook otto does not recognize as its own, which may send packets to it
  ```

- `whose qdisc otto does not recognize as its own` can be somebody else's qdisc,
  or one of otto's that was half cleared.
- `whose parameters could not be read` is an impairment with otto's mark for which
  `tc` prints no parameters. The host's `tc` may not know `netem`, as the one of
  BusyBox. The interface is probably impaired:

  ```text
  test1@eth2  out: leftover: an impairment with otto's mark, whose parameters could not be read: tc shows none
  ```

- A timer without a matching impairment does not mean that the interface is
  clean. The impairment may be there without otto's mark, or be half cleared.
  When the timer comes due, it looks for a root qdisc of the kind it was started for. If
  there is none, it changes nothing, and ends. It does not check that the impairment is
  the same one. The timers of otto 0.23 and earlier do not look first (see
  [What an expire timer clears](../../link/safety.md#what-an-expire-timer-clears)).

`otto host <id> repair` clears the impairments and the leftovers of this host. A device or a
tree with something of somebody else's stays, and otto says so.
`otto link repair --all` does the same on every
`netem_capable` host of the lab (see
[Impairments somebody left behind](../../link/repair.md#impairments-somebody-left-behind)).

## When something cannot be read

One failed read does not hide the rest. An answer that is visibly cut off, or that
says nothing about what is there, counts as a failed read too. The rows are followed by a
sentence for each read that failed, and the exit status is 0:

```text
test1@eth2  out: delay 50ms
test1/eth1 could not be read: 'tc qdisc show dev eth1' failed on 'test1': RTNETLINK answers: Operation not permitted
```

A device of otto's whose own read failed keeps its row, which says that its use
could not be determined.

A missing row never proves that an interface is unimpaired. With such a sentence,
something may be missing. Without one, otto found nothing that it recognizes as its
own: an impairment without its mark, or one that is half cleared, can have no row. To
see all that an interface has, run `tc qdisc show` on the host.

A `netem` setting that otto does not use, for example one somebody added by hand, is
left out of the parameters.

When the host can neither say what it sends nor list otto's devices, or does not
answer, the command fails with exit status 1.

## From Python

The three verbs are methods of the host. They take the options of the command line, as
text or as numbers. They work for a host you build in Python, with no lab:

```python
await host.impair(delay=50, loss="2%", interface="eth1", expire=60)
try:
    ...  # what you want to see on a slow network
finally:
    await host.repair(interface="eth1")
```

The example is for an interface whose impairments can all go: `repair` clears every one on it,
also those from before.

Each returns a report, and `str()` of it is what the command prints. Without a lab, otto
cannot know which other hosts it reaches through this one, so it keeps only its own login
to this host unimpaired.

| Method | Returns |
| ------ | ------- |
| `impair` | {class}`~otto.link.HostImpairReport` |
| `repair` | {class}`~otto.link.HostRepairReport` |
| `impairments` | {class}`~otto.link.HostImpairments` |

```python
report = await host.impairments(interface="eth1")
for found in report.entries:
    if found.params is not None:
        print(found.netdev, found.way, found.selector, found.params.describe())
assert not report.unread, report.unread
```

Each entry is a {class}`~otto.link.HostImpairment`.

What goes wrong is raised:

- {class}`~otto.errors.InvalidOptionError`: a value that otto cannot read, such as a rate
  without a unit.
- {class}`~otto.link.ImpairmentRefusedError`: otto declines. The host is not marked
  `netem_capable`, somebody else shapes the interface, or the host has a
  [custom impairer](../../../extend/network-api.md#custom-impairers-and-leftover-impairments)
  that does not support being looked for. It is a `ValueError`.
- {class}`~otto.link.LinkCommandFailedError`: a command failed on the host, or the host
  does not have the interface. It is a `RuntimeError`.
- {class}`~otto.link.LinkHostUnreachableError`: the host did not answer. It is a
  `RuntimeError`.
- {class}`~otto.host.errors.UnsupportedOnUserlandError`: `expire` was given, and the host has
  no `bash` to run the timer. It is a `RuntimeError`.
- {class}`~otto.link.HostRepairError`: a repair did something, and something else failed.
  Its `report` has both. It is a `RuntimeError`.

Each of them is an {class}`~otto.errors.OttoError`.

`impair` can raise `LinkCommandFailedError` in two cases. Usually otto has put back what was
there, or a warning names what it could not put back. If the error says that the interface is
impaired and only the clean-up of an older timer failed, the impairment stands, and `repair`
removes it. After an `ImpairmentRefusedError`, a warning names it if the first direction could
not be put back.
