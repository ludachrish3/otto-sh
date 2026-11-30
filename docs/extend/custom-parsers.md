# Custom monitor parsers

*How-to guide.*

Teaching `otto monitor` to collect values it has no built-in metric for:
per-host and project-level parsers, their health reporting, custom SNMP
descriptors, and using custom parsers from a test. For running the
monitor, see {doc}`../cli/monitor/index`.

## Custom parsers

The monitor uses parsers to extract metrics from command output.  By default,
all hosts use `DEFAULT_PARSERS`.  Subclass `MetricParser` and implement
`parse(self, output, *, ctx)` to extract one or more data points from a
command's raw output, then register it for specific hosts:

```python
from otto.monitor import MonitorTarget
from otto.monitor.parsers import DEFAULT_PARSERS, MetricDataPoint, MetricParser, ParseContext


class NvidiaGpuParser(MetricParser):
    y_title = "Usage %"
    unit = "%"
    chart = "GPU"
    command = "nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits"

    def parse(self, output: str, *, ctx: ParseContext) -> dict[str, MetricDataPoint]:
        return {self.chart: MetricDataPoint(value=float(output.strip()))}


MonitorTarget(
    host=gpu_host,
    parsers={
        **DEFAULT_PARSERS,
        NvidiaGpuParser.command: NvidiaGpuParser(),
    },
)
```

`ctx` (a {class}`~otto.monitor.parsers.ParseContext`) carries tick-local
input such as the current collection timestamp; most parsers ignore it.  See
{mod}`otto.monitor.parsers` for the built-in parsers and the
{class}`~otto.monitor.parsers.MetricParser` abstract base class.

A parser's `command` is one of otto's own commands: no alias of the host's
shell reaches it, within the limits that {ref}`otto-own-exec` lists, and it
runs in a subshell, so a `cd` or a variable it sets is gone by the next
command. A command that relied on an alias needs the remedy given in the
same section.

### Per-host parsers

Register a custom parser dict for one host — or a family of hosts matched by
a compiled regex — from an init module listed in `.otto/settings.toml`.
Registration matches on the host **id** (the unique key, as in `lab.hosts`),
not the human-readable display name shown in the dashboard:

```python
from otto.examples.monitor import UptimeParser
from otto.monitor.parsers import DEFAULT_PARSERS, register_host_parsers

register_host_parsers(
    "router1",
    {**DEFAULT_PARSERS, UptimeParser().command: UptimeParser()},
)
```

`UptimeParser` (in `otto.examples.monitor`) is a complete, runnable example:
it charts `cat /proc/uptime` as a single "Uptime" series in seconds.

A compiled pattern instead of a host id scopes the same registration to
every host whose id matches — for example, giving a family of `busybox-*`
hosts (whose `ss` doesn't support `-s`) a `netstat`-based sockets parser in
place of the default `ss -s` one:

```python
import re

from otto.monitor.parsers import DEFAULT_PARSERS, register_host_parsers
from my_project.parsers import NetstatSocketsParser  # your own ss-free implementation

parsers = {k: v for k, v in DEFAULT_PARSERS.items() if k != "ss -s"}
parsers[NetstatSocketsParser.command] = NetstatSocketsParser()
register_host_parsers(re.compile(r"busybox-.*"), parsers)
```

Patterns are matched with `re.fullmatch` against the host id.  Precedence is
exact id > pattern > project-level > `DEFAULT_PARSERS`: an exact-id
registration always wins outright for that host, and a host matched by two
different patterns raises at resolution time rather than picking a silent,
import-order-dependent winner.

Each host id and each pattern takes one registration. Registering the same
one again raises {class}`~otto.registry.DuplicateRegistration`, naming both
registering modules, unless the second call passes `overwrite=True`, which
replaces the whole parser dict:

```python
register_host_parsers("router1", DEFAULT_PARSERS, overwrite=True)
```

A pattern is identified by its flags as well as its source, so
`re.compile(r"box-.*")` and `re.compile(r"box-.*", re.IGNORECASE)` are two
separate registrations. The dict is copied when it is registered, so changing
it afterwards does not change what the host uses.

### Project-level parsers

Register parsers that apply to every monitored host from an init module
(listed in `.otto/settings.toml`):

```python
from otto.monitor.parsers import register_parsers
from my_project.parsers import SocketParser

register_parsers([SocketParser()])
```

A parser whose `command` matches a built-in overrides it; new commands
extend the set.  Per-host registrations (`register_host_parsers`) still take
total precedence for their host: a per-host dict *replaces* the whole set,
so no project-level parser applies to that host. A per-host dict that should
keep one names it itself, the way the per-host example above names
`UptimeParser` next to `DEFAULT_PARSERS`.  `register_parsers` accepts any iterable,
a generator included.

A command that is already registered raises
{class}`~otto.registry.DuplicateRegistration` unless the call passes
`overwrite=True`. One call registers its parsers as a single batch, under the
registries' [duplicate rule](../architecture/subsystems/registries.md#the-engine):
a command repeated within the call raises, and a refused call registers none
of its parsers.

## Per-parser collection intervals

Set `interval` (seconds) on a parser class to poll its command on its own
cadence; parsers without one use the global `--interval`:

```python
class SocketParser(MetricParser):
    command = "ss -s"
    interval = 30.0  # poll sockets every 30s regardless of --interval
    ...
```

## Parser health

The collector watches each parser's command for three kinds of trouble and
logs a warning — edge-triggered, so a flapping command logs every
transition while a steady outage logs only once.

**Failing command.** The first tick a command starts failing (nonzero exit)
logs a warning naming the metrics that will be missing; recovery logs once
more when the command starts succeeding again:

```text
Monitor: 'ss -s' failed on test1 (exit 127): ss: command not found — Sockets metrics will be missing
Monitor: 'ss -s' recovered on test1 after 4 failed tick(s)
```

**Silent command.** A command that keeps exiting 0 but never yields a data
point — a bad regex, an unfamiliar output format, nothing to report — gets a
one-time backstop warning after three succeeding ticks with no output:

```text
Monitor: parser SocketsParser ('ss -s') has produced no data on test1 after 3 ticks
```

Only succeeding ticks count toward those three; a failing command is already
covered by the warning above and isn't double-counted here.  The same
backstop watches SNMP OIDs that never return a value.

**Parser that raises.** A `parse()` that raises (a `float()` on output it
didn't expect, say) loses only its own series on that host. The rest of the
host's commands, and every other host, keep collecting. The first tick it
raises logs a warning with the exception; recovery logs once more:

```text
Monitor: parser DockerCountParser ('docker ps -q | wc -l') raised on zephyr: ValueError("could not convert string to float: 'sh: docker: not found'") — Containers metrics will be missing
Monitor: parser DockerCountParser ('docker ps -q | wc -l') recovered on zephyr after 12 raising tick(s)
```

Returning an empty dict for output you can't read is still the better
habit: it is quiet, and the silent-command backstop above still notices a
parser that never produces anything.

In any case, a missing tool or unreachable metric is not an error otto tries
to recover from: the affected series is simply absent from the dashboard,
same as any other tick that produced no data.

## Extending: registering custom descriptors

Register a descriptor for a private or device-specific OID from an init module
listed in `.otto/settings.toml`:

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

This follows the same extension pattern as `register_host_parsers` and
`register_command_frame`.  The `SnmpMetric` fields are `oid`, `label`,
`chart`, `y_title`, `unit`, `tab`, `tab_label`, `scale`, `kind` and
`meta_of`; everything after `chart` has a default, so a private OID only
needs the first three. Two of the defaults change what the value means:

- `kind` is `"gauge"` (chart the scaled value as read) or `"counter"`: a
  monotonic count that otto charts as a per-second rate. A counter that
  goes backwards, as after a device reboot, starts a new baseline and skips
  that tick.
- `meta_of` names another OID. The value is then not charted as a series of
  its own; it appears in the hover details of that OID's series, under this
  descriptor's `label`. When that OID has no value on a tick, the detail is
  simply left out.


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

Each OID has one descriptor. Registering a descriptor for an OID that
already has one, including a built-in such as `sysUpTime`, raises
{class}`~otto.registry.DuplicateRegistration` unless the call passes
`overwrite=True`, which replaces it.

Renaming one of the auto-generated per-index labels from
[Per-interface and per-filesystem OIDs](../cli/monitor/metrics.md#per-interface-and-per-filesystem-oids)
(`rx if0`, `fs1 used`, …) needs no `overwrite=True`: register a new
`SnmpMetric` for that exact OID with a more meaningful `label` (e.g.
`rx wan0`) from your init module. Those descriptors are registered only when
the monitor expands a bundle, after your init module has run, and a bundle
registers only the OIDs that have no descriptor yet, so yours stays.

## Custom parsers from a test

A test starts a monitor of its own through the `monitor` fixture, and hands
it custom parsers the same way the collector takes them: `parsers=` for the
parsers every host uses, or `targets=` for per-host
{class}`~otto.monitor.collector.MonitorTarget` objects when hosts need
different ones. `parsers=` replaces the default set, so list the defaults too
to keep them:

```python
from otto.monitor.parsers import DEFAULT_PARSERS


async def test_load(monitor) -> None:
    await monitor.start(hosts=[gpu_host], parsers=[*DEFAULT_PARSERS.values(), NvidiaGpuParser()])
    await monitor.event("Load started", color="#2ca02c")
    # ... run workload ...
    await monitor.event("Load complete", color="#d62728")
```

The recipe, with events, the automatic stop and reading the results back, is
[Monitoring from a test](../setup/test-recipes.md#monitoring-from-a-test).
`monitor.event` validates the same way every other marking surface does (see
[Marking events](../cli/monitor/dashboard.md#marking-events)).
