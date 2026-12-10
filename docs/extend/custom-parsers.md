# Custom monitor parsers

*How-to guide.*

Teach `otto monitor` to collect a value it has no built-in metric for: write a
parser, register it for some hosts or for every host, poll it on its own
interval, add an SNMP descriptor for a private OID, and use custom parsers from
a test. To run the monitor itself, see {doc}`../cli/monitor/index`.

A **parser** pairs one shell command with the code that turns its output into
numbers. On every collection tick, the monitor runs each parser's command on
each host and charts what `parse()` returns. By default every host uses the
built-in set, `DEFAULT_PARSERS`, a `dict` from each parser's command to the
parser.

## Custom parsers

Subclass {class}`~otto.monitor.parsers.MetricParser`, set the attributes that
say what to run and how to chart it, and implement `parse(self, output, *,
ctx)`, which returns a `dict` from series label to
{class}`~otto.monitor.parsers.MetricDataPoint`:

```python
from otto.monitor.parsers import MetricDataPoint, MetricParser, ParseContext


class NvidiaGpuParser(MetricParser):
    command = "nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits"
    chart = "GPU"
    y_title = "Usage %"
    unit = "%"

    def parse(self, output: str, *, ctx: ParseContext) -> dict[str, MetricDataPoint]:
        try:
            return {self.chart: MetricDataPoint(value=float(output.strip()))}
        except ValueError:
            return {}  # output we cannot read: no point this tick
```

| Attribute | What it sets |
| --- | --- |
| `command` | The exact shell command to run on each tick. It is also the parser's key: a parser with the same `command` as a built-in replaces it. |
| `chart` | The chart the series are drawn on |
| `y_title` | The chart's y-axis title |
| `unit` | The unit shown with each value |
| `tab`, `tab_label` | The dashboard tab the chart appears on (`"metrics"` and `"Metrics"` by default) |
| `interval` | Seconds between polls of this command; `None` (the default) uses the monitor's `--interval` ([below](#per-parser-collection-intervals)) |

`ctx`, a {class}`~otto.monitor.parsers.ParseContext`, carries input local to
the tick, such as the collection timestamp in `ctx.ts`; most parsers ignore
it. {mod}`otto.monitor.parsers` documents the built-in parsers and the whole
{class}`~otto.monitor.parsers.MetricParser` base class.

`UptimeParser`, in `otto.examples.monitor`, is a complete and tested example
to copy: it charts the first number of `cat /proc/uptime` as a single "Uptime"
series in seconds.

A parser's `command` is one of otto's own commands: no alias of the host's
shell reaches it, within the limits that {ref}`otto-own-exec` lists, and it
runs in a subshell, so a `cd` or a variable it sets is gone by the next
command. A command that relied on an alias needs the remedy given in the same
section.

### Give one host its own parsers

From an init module listed in `.otto/settings.toml`, register a parser `dict`
for one host. Registration matches the host **id** (its key in `lab.hosts`),
not the display name the dashboard shows:

```python
from otto.examples.monitor import UptimeParser
from otto.monitor.parsers import DEFAULT_PARSERS, register_host_parsers

register_host_parsers(
    "router1",
    {**DEFAULT_PARSERS, UptimeParser().command: UptimeParser()},
)
```

Pass a compiled pattern instead of a host id to give the same parsers to every
host whose id matches. This example gives a family of `busybox-*` hosts, whose
`ss` does not support `-s`, a `netstat`-based sockets parser in place of the
default `ss -s` one:

```python
import re

from my_project.parsers import NetstatSocketsParser  # your own parser without ss

from otto.monitor.parsers import DEFAULT_PARSERS, register_host_parsers

parsers = {k: v for k, v in DEFAULT_PARSERS.items() if k != "ss -s"}
parsers[NetstatSocketsParser.command] = NetstatSocketsParser()
register_host_parsers(re.compile(r"busybox-.*"), parsers)
```

A pattern must match the whole host id (`re.fullmatch`). When several
registrations could apply to a host, the most specific wins: an exact id, then
a pattern, then the project-level parsers, then `DEFAULT_PARSERS`. A host that
two different patterns match raises an error when its parsers are looked up,
rather than picking a winner that depends on import order.

Each host id and each pattern takes one registration. Registering the same one
again raises {class}`~otto.registry.DuplicateRegistration`, naming both
registering modules, unless the second call passes `overwrite=True`, which
replaces the whole parser `dict`:

```python
register_host_parsers("router1", DEFAULT_PARSERS, overwrite=True)
```

A pattern is identified by its flags as well as its text, so
`re.compile(r"box-.*")` and `re.compile(r"box-.*", re.IGNORECASE)` are two
separate registrations. The `dict` is copied when you register it, so changing
it afterwards does not change what the host uses.

### Add parsers for every host

To add parsers to every monitored host, register them from an init module
with `register_parsers`:

```python
from my_project.parsers import SocketParser

from otto.monitor.parsers import register_parsers

register_parsers([SocketParser()])
```

A parser whose `command` matches a built-in one replaces it; a new command
adds to the set. `register_parsers` accepts any iterable, a generator
included.

Per-host registrations still take full precedence for their host: a per-host
`dict` *replaces* the whole set, so no project-level parser applies to that
host. A per-host `dict` that should keep one names it itself, the way the
per-host example above names `UptimeParser` next to `DEFAULT_PARSERS`.

A command that is already registered raises
{class}`~otto.registry.DuplicateRegistration` unless the call passes
`overwrite=True`. One call registers its parsers as a single batch: a command
repeated within the call raises, and a call that is refused registers none of
its parsers
([the registries' duplicate rule](../architecture/subsystems/registries.md#the-engine)).

### Hand parsers to a collector directly

Code that builds its own collector gives each host its parsers through a
{class}`~otto.monitor.MonitorTarget`:

```python
from otto.lab import get_host
from otto.monitor import MonitorTarget
from otto.monitor.parsers import DEFAULT_PARSERS

target = MonitorTarget(
    host=get_host("gpu1"),
    parsers={**DEFAULT_PARSERS, NvidiaGpuParser.command: NvidiaGpuParser()},
)
```

A `MonitorTarget` built without `parsers=` starts from a copy of
`DEFAULT_PARSERS`.

## Per-parser collection intervals

Set `interval`, in seconds, on a parser class to poll its command on its own
schedule. Parsers without one use the monitor's `--interval`:

```python
from otto.monitor.parsers import MetricParser


class SocketParser(MetricParser):
    command = "ss -s"
    interval = 30.0  # poll sockets every 30 seconds, whatever --interval says
    ...
```

## Parser health

The collector watches each parser's command for three kinds of trouble and
logs a warning when one starts and when it ends. A command that keeps failing
logs once; a command that flips between failing and working logs every change.

**A failing command.** The first tick a command exits with a non-zero status
logs a warning naming the metrics that will be missing. When the command
starts succeeding again, one more line says so:

```text
Monitor: 'ss -s' failed on test1 (exit 127): ss: command not found — Sockets metrics will be missing
Monitor: 'ss -s' recovered on test1 after 4 failed tick(s)
```

**A silent command.** A command that keeps exiting 0 but never yields a data
point (a wrong regular expression, an unfamiliar output format, nothing to
report) gets a single warning after three successful ticks with no data:

```text
Monitor: parser SocketsParser ('ss -s') has produced no data on test1 after 3 ticks
```

Only successful ticks count toward those three; a failing command is already
covered by the warning above and is not counted twice. The same check watches
SNMP OIDs that never return a value.

**A parser that raises.** A `parse()` that raises (a `float()` on output it
did not expect, for example) loses only its own series on that host. The
host's other commands, and every other host, keep collecting. The first tick
it raises logs a warning with the exception, and recovery logs once more:

```text
Monitor: parser DockerCountParser ('docker ps -q | wc -l') raised on zephyr: ValueError("could not convert string to float: 'sh: docker: not found'") — Containers metrics will be missing
Monitor: parser DockerCountParser ('docker ps -q | wc -l') recovered on zephyr after 12 raising tick(s)
```

Returning an empty `dict` for output you cannot read is still the better
habit: it is quiet, and the silent-command check above still notices a parser
that never produces anything.

In every case, a missing tool or an unreachable metric is not an error otto
tries to recover from: the affected series is absent from the dashboard, as on
any other tick that produced no data.

## Extending: registering custom descriptors

The monitor reads SNMP values through **descriptors**: one
{class}`~otto.monitor.snmp.SnmpMetric` per OID, saying how to label and chart
it. Register a descriptor for a private or device-specific OID from an init
module listed in `.otto/settings.toml`:

```python
from otto.monitor.snmp import SnmpMetric, register_snmp_metric

register_snmp_metric(
    SnmpMetric(
        oid="1.3.6.1.4.1.99999.1.5.0",
        label="Fan Speed",
        chart="Fan",
        y_title="RPM",
        unit="rpm",
        tab="fans",
        tab_label="Fans",
        scale=1.0,
    )
)
```

This follows the same registration pattern as `register_host_parsers` and
`register_command_frame`. Only `oid`, `label` and `chart` are required:

| Field | Default | What it sets |
| --- | --- | --- |
| `oid` | (required) | The OID to read |
| `label` | (required) | The series label |
| `chart` | (required) | The chart the series is drawn on |
| `y_title` | `""` | The chart's y-axis title |
| `unit` | `""` | The unit shown with each value |
| `tab`, `tab_label` | `"metrics"`, `"Metrics"` | The dashboard tab |
| `scale` | `1.0` | A factor the value is multiplied by |
| `kind` | `"gauge"` | `"gauge"` charts the scaled value as read. `"counter"` is a count that only grows, charted as a rate per second; a counter that goes backwards, as after a device reboot, starts a new baseline and skips that tick. |
| `meta_of` | `None` | Another OID. The value is then not charted as a series of its own: it appears in the hover details of that OID's series, under this descriptor's `label`, and is left out on a tick when that OID has no value. |

```{doctest}
>>> from otto.monitor.snmp import SnmpMetric
>>> m = SnmpMetric(oid='1.3.6.1.4.1.99999.1.5.0', label='Fan Speed', chart='Fan',
...                y_title='RPM', unit='rpm', tab='fans', tab_label='Fans')
>>> m.tab, m.tab_label, m.scale
('fans', 'Fans', 1.0)
>>> SnmpMetric(oid='1.2.3', label='X', chart='C').tab
'metrics'
>>> SnmpMetric(oid='1.2.3', label='X', chart='C').kind
'gauge'
>>> SnmpMetric(oid='1.3.6.1.4.1.99999.1.6.0', label='Packets', chart='Traffic',
...            unit='pkt/s', kind='counter').kind
'counter'
```

Each OID has one descriptor. Registering a descriptor for an OID that already
has one, a built-in such as `sysUpTime` included, raises
{class}`~otto.registry.DuplicateRegistration` unless the call passes
`overwrite=True`, which replaces it.

To rename one of the labels the monitor generates for each index (`rx if0`,
`fs1 used` and so on, from
[Per-interface and per-filesystem OIDs](../cli/monitor/metrics.md#per-interface-and-per-filesystem-oids)),
register a new `SnmpMetric` for that exact OID with a clearer `label`, such as
`rx wan0`, from your init module. No `overwrite=True` is needed: those
descriptors are registered only when the monitor expands a bundle, after your
init module has run, and a bundle registers only the OIDs that have no
descriptor yet, so yours stays.

## Custom parsers from a test

A test starts a monitor of its own through the `monitor` fixture and hands it
custom parsers the same way the collector takes them: `parsers=` for the
parsers every host uses, or `targets=` for per-host
{class}`~otto.monitor.MonitorTarget` objects when hosts need different ones.
`parsers=` replaces the default set, so list the defaults too to keep them:

```python
from otto.lab import get_host
from otto.monitor.parsers import DEFAULT_PARSERS


async def test_load(monitor) -> None:
    gpu_host = get_host("gpu1")
    await monitor.start(hosts=[gpu_host], parsers=[*DEFAULT_PARSERS.values(), NvidiaGpuParser()])
    await monitor.event("Load started", color="#2ca02c")
    # ... run the workload ...
    await monitor.event("Load complete", color="#d62728")
```

The full recipe, with events, the automatic stop and reading the results
back, is [Monitoring from a test](../setup/test-recipes.md#monitoring-from-a-test).
`monitor.event` checks its arguments the same way every other way of marking
an event does: a blank label, or a colour that is not `#rrggbb` or `#rgb`,
raises at once ([Marking events](../cli/monitor/dashboard.md#marking-events)).
