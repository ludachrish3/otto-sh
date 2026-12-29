# Network impairments

*Reference.*

List every delay, packet loss or other impairment that otto has on one Unix
host's network interfaces, with its parameters, whoever placed it. No link has
to name the interface. To add or clear an impairment, see
{doc}`../../link/index`.

The host has to be marked `netem_capable` in `lab.json`:

```json
{ "ip": "10.10.200.11", "netem_capable": true }
```

otto sends no command to a host without the flag, and the verb refuses it (exit
status 1). See {doc}`../../../configuration/lab/host-fields`.

## List them

```bash
otto host test1 impairments
```

```text
test1@eth1  out: delay 50ms (timer seen)  in: loss 2%
test1@eth2  out: port-scoped (1)
  out  5201/tcp  delay 200ms
```

There is one row for each interface. `out` is what the host sends on it, and `in`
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

`otto link repair --all` clears impairments and leftover devices on every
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

`await host.impairments()` returns the same report, and `str()` of it is what the
command prints. It works for a host you build in Python, with no lab:

```python
report = await host.impairments(interface="eth1")
for found in report.entries:
    if found.params is not None:
        print(found.netdev, found.way, found.selector, found.params.describe())
assert not report.unread, report.unread
```

Each entry is a {class}`~otto.link.HostImpairment`. The report is a
{class}`~otto.link.HostImpairments`. On a host that is not marked
`netem_capable`, or whose [custom impairer](../../../extend/network-api.md#custom-impairers-and-leftover-impairments)
does not support being looked for, the call raises
{class}`~otto.link.ImpairmentRefusedError`, which is a `ValueError`.
