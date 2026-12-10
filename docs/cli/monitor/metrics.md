# Metrics & data sources

*Reference.*

What otto samples, and where the numbers come from: the built-in metrics every
Unix host reports, values read from files a host already writes, and SNMP. To
add a metric of your own, write a parser
([Custom parsers](../../extend/custom-parsers.md#custom-parsers)).

otto collects a host's metrics in one of two ways, chosen per host:

| Host | How otto collects | What it charts |
| --- | --- | --- |
| A Unix host | Runs a command for each parser over the host's shell on every tick, and parses the output | The [built-in metrics](#built-in-metrics), plus any parsers your project registers, including [log-sourced data](#log-sourced-data) |
| A host whose lab entry has an `snmp` block | Sends one SNMP GET for all its OIDs on every tick | The OIDs the `snmp` block lists ([SNMP monitoring](#snmp-monitoring)) |

A project's own parsers name their series themselves: each series is named by a
key of the dictionary the parser's `parse()` returns, and otto lists those
names nowhere else. To see the names a project produces, run `--live` and read
the dashboard's charts, or query a `--db` archive's `metrics` table
({ref}`monitor-headless`):

```console
$ sqlite3 metrics.db "SELECT DISTINCT host, label FROM metrics"
```

## Built-in metrics

Every monitored Unix host runs otto's default parsers, `DEFAULT_PARSERS`,
unless a project registers parsers for it. Each row is one command, run once
per tick:

| Command | Series | Chart | Tab | Notes |
| --- | --- | --- | --- | --- |
| `cat /proc/stat` | `Overall CPU`; `core <N>` (%) for each CPU core | CPU | CPU | One read gives both: the total `cpu` line becomes `Overall CPU`, and each `cpuN` line becomes `core N`. Every core is charted, however many the host has: the CPU chart opts out of the series cap. |
| `free -b` | `Memory Usage`; `Swap` | Memory Usage | Memory | The `Swap` series appears only when the host has swap configured; it is left out, not charted as a flat 0. |
| `df -h` | one series per mounted filesystem, named by its mount point | Disk Usage | Disk | |
| `cat /proc/loadavg` | `Load (1m)`, `Load (5m)`, `Load (15m)` | Load | CPU | |
| `cat /proc/net/dev` | `rx <iface>`, `tx <iface>` (B/s) for each interface | Network I/O | Network | Loopback (`lo`) is skipped. Packet counts and error and drop rates appear in each series' hover details rather than as charts of their own. |
| `ss -s` | `Established`, `Time-wait` | Sockets | Network | A host without `ss` has no Sockets series; see [Parser health](../../extend/custom-parsers.md#parser-health). |
| `cat /proc/diskstats` | `read <device>`, `write <device>` (B/s) for each device | Disk I/O | Disk | Whole devices only: partitions (`sda1`, `nvme0n1p2`, …) and virtual devices (`loop*`, `ram*`, `dm-*`, `zram*`, `sr*`) are skipped. |
| `cat /proc/loadavg /proc/stat` | `Runnable`, `Total procs`, `Blocked` | Processes | CPU | |

**The series cap.** Each chart draws at most `MetricParser.max_series` series
at once, 8 by default. Beyond that, the dashboard shows the first
`max_series` and notes how many were hidden. A parser can raise the cap, or
set `max_series = None` to remove it, as the CPU parser does.

**Rates.** Network I/O and Disk I/O are rates, worked out from the change in a
counter that only grows. They need two samples before they can chart
anything, so the first tick for an interface or device draws no point. A host
reboot resets those counters: otto sees the counter go backwards, skips one
tick and starts again from the new value, so a reboot never shows up as a
spike.

```{note}
{doc}`otto tunnel <../tunnel/index>` needs no monitor to work:
`otto tunnel list` is the command line's own live view. When `otto monitor`
*is* running, the collector also scans the whole lab for tunnels on each
collection interval and draws them on the topology view; see
[Topology view](dashboard.md#topology-view).
```

## Log-sourced data

Some systems do not offer live values through a command you can poll. A cron
job may digest performance counters into a timestamped file every few
minutes, or the interesting record may be the stream of lines in a log file
rather than a number. otto reads both the same way it runs every other parser:
over the host's shell, with a command that does the reduction on the host
(`cat`, `tail`, `awk`, `grep`, `jq`) so only the lines otto needs come back.
The difference is that each row or line carries its own timestamp, instead of
being one untimed value per tick.

The data must be text that a command can reduce on the host. Binary formats,
and other formats a command cannot reduce, are not supported.

### CSV metric files

{class}`~otto.monitor.log_sourced.CsvMetricParser` charts a CSV file that a
cron job keeps up to date. Register it like any other parser (see
[Custom parsers](../../extend/custom-parsers.md#custom-parsers)), typically in
one of your project's `init` modules:

```python
from otto.monitor.log_sourced import CsvMetricParser
from otto.monitor.parsers import register_parsers

register_parsers(
    [
        CsvMetricParser(
            "cat /var/log/perf/net.csv",
            columns=["rx_kbps", "tx_kbps"],
            chart="Cron net digest",
            tab="network",
            tab_label="Network",
            unit="kb/s",
            interval=60,
        ),
    ]
)
```

| Argument | Default | Description |
| --- | --- | --- |
| `command` (first, positional) | required | The command that prints the file. It is also the parser's key: one instance per file. |
| `columns` | required | The names of the value columns, in file order. Each becomes a series. At least one. |
| `chart` | required | The chart the series are drawn on. |
| `tab`, `tab_label` | `"metrics"`, `"Metrics"` | The dashboard tab the chart sits on. |
| `y_title`, `unit` | `""` | The chart's y-axis title and unit. |
| `interval` | the run's interval | Seconds between reads of this file. |

**Line format.** The first column is a timestamp, either ISO-8601 or epoch
seconds; a value with no time zone is treated as UTC. The remaining columns
are the numeric values named in `columns`, comma-separated, in file order. A
header line, and any other line that does not fit, is skipped.

```text
1765101600,48211.5,10233.0
1765101900,48900.2,10301.7
```

**The last line waits one read.** A read that catches the file mid-write can
cut the last line short in a way that still parses. So the last line of each
read is provisional: it is charted only once a later read shows it unchanged.
At worst this delays the newest row by one poll interval, and a cut-off line
is never charted (see [Timestamps](#timestamps) below for why this matters).

**History fills in at once.** Because each point carries the timestamp from
the file rather than the time of the tick, a file that already holds the last
hour of digests fills the dashboard and the archive with a full hour of real
history the moment the monitor starts.

**One instance per file.** The command string is the parser's key, so
monitoring two CSV files means registering two instances. Give a slow file its
own `interval` (seconds; see
[Per-parser collection intervals](../../extend/custom-parsers.md#per-parser-collection-intervals))
so otto does not read an unchanged file on every tick.

A cron job that keeps such a file might look like this:

```sh
#!/bin/sh
# Example cron digest: append "epoch,val1,val2", keep the last hour.
# Cron entry (every 5 minutes):  */5 * * * *  root  /usr/local/bin/perf_digest.sh
FILE=/var/log/perf/net.csv
printf '%s,%s,%s\n' "$(date -u +%s)" "$(cat /sys/class/net/eth0/statistics/rx_bytes)" \
    "$(cat /sys/class/net/eth0/statistics/tx_bytes)" >> "$FILE"
tail -n 12 "$FILE" > "$FILE.tmp" && mv "$FILE.tmp" "$FILE"   # 12 lines = 1 h at 5-minute cadence
```

### Log-event tables

{class}`~otto.monitor.log_sourced.RegexLogEventParser` turns matching log
lines into the rows of a table instead of chart points. A syslog example:

```python
from otto.monitor.log_sourced import RegexLogEventParser
from otto.monitor.parsers import register_parsers

SYSLOG_PATTERN = r"^(?P<ts>\S+) (?P<loghost>\S+) (?P<proc>[^:\[]+)(?:\[\d+\])?: (?P<message>.*)$"

register_parsers(
    [
        RegexLogEventParser(
            "tail -n 200 /var/log/syslog",
            pattern=SYSLOG_PATTERN,
            tab="syslog",
            tab_label="Syslog",
        ),
    ]
)
```

| Argument | Default | Description |
| --- | --- | --- |
| `command` (first, positional) | required | The command that prints the lines, usually a `tail -n N`. |
| `pattern` | required | A regular expression with named groups: the timestamp group, and at least one more. |
| `tab`, `tab_label` | required | The table's own dashboard tab. |
| `ts_group` | `"ts"` | The named group that holds the timestamp. The pattern must have it. |
| `ts_format` | `"iso"` | How to read the timestamp: `"iso"` for ISO-8601, `"epoch"` for Unix epoch seconds, or any other string as a `strptime` format. |
| `interval` | the run's interval | Seconds between reads. |

Every named group besides the timestamp becomes a table column, in pattern
order: `loghost`, `proc` and `message` above. A line that does not match is
skipped entirely, so a wrong pattern produces no rows at all; the
[Parser health](../../extend/custom-parsers.md#parser-health) warning for a
silent parser points that out by the third tick.

**Classic syslog timestamps** (`Jan  2 15:04:05`, with no year) need a
`strptime` format, such as `ts_format="%b %d %H:%M:%S"`. otto adds the current
UTC year before parsing such a timestamp. If that would put the row more than
2 days in the future, as for a `Dec 31` line read just after New Year, otto
uses the previous year instead, so a New Year boundary cannot push the
[high-water mark](#timestamps) a year ahead of every real row.

**On the dashboard**, each `RegexLogEventParser` adds one table tab and no
chart. Rows show newest first, with a filter box that matches any part of a
row, ignoring case. The browser keeps about the last 500 rows on screen, while
the archive keeps every row collected. Open that archive with
`otto monitor <path>` (see [Reviewing a capture](review.md#reviewing-a-capture))
and the full history appears as a table too, not just as charts.

**Tab ids must be unique.** A table parser declares its own `tab` id, and it
cannot share it with a chart tab or with another table tab (see
{class}`~otto.models.monitor.TabSpec`). Registering a tab id that collides is a
configuration error, raised at once rather than resolved by silently picking
one.

**Log events are not chart events.** {class}`~otto.monitor.parsers.LogEvent`
rows and {class}`~otto.monitor.events.MonitorEvent` markers are separate.
Log events are per host, numerous, columnar table data. A `MonitorEvent` is a
lab-wide annotation that marks a moment on the charts' timeline (see
[Monitoring from a test](../../setup/test-recipes.md#monitoring-from-a-test)).

### Timestamps

Every log-sourced row carries its own timestamp, read from the data, instead
of the time of the tick. A value with no time zone is treated as UTC, whether
it comes from a CSV file's first column or from a pattern's timestamp group, as
everywhere a timestamp enters otto. A row with no timestamp otto can parse is
dropped: log-sourced parsers never fall back to the tick's time, so an empty
or unrecognised timestamp means that row never appears.

Each parser instance keeps a **high-water mark**: the newest row timestamp it
has emitted so far. Reading a rolling window again (the usual `tail -n N`)
drops every row at or below the mark, so reads that overlap the previous one
are never counted twice. The mark is the row's own timestamp, not a file
offset or a byte count, so log rotation and truncation need no special
handling: a rotated file's new rows are still newer than the mark and come
straight through.

### Large files

An append-only log works at any size. A fixed `tail -n N` window bounds what
one tick reads, and the high-water mark discards whatever overlaps the
previous read, so `N` only needs to cover comfortably one poll interval's
worth of new lines, not the whole file.

A parser's `command` is a fixed key, so one parser cannot change its command
from tick to tick: reading from a byte offset that grows over time, for
example, is not supported. Size `tail -n N` to the interval instead.

A large file that is *rewritten* whole on every run, rather than appended to,
works the way any verbose command output does: reduce it on the host with
`awk`, `jq` or the product's own tool, and give the parser its own slower
`interval` if the file changes rarely. Each parser runs on its own schedule,
so a slow file never holds up faster ones.

## SNMP monitoring

Some targets offer performance metrics over SNMP rather than over a shell.
otto polls any standards-compliant SNMP v2c (or v1) agent: a Linux machine
running net-snmp, network equipment, or an embedded board with an SNMP agent
in its firmware. SNMP runs on its own channel, separate from the commands otto
runs on a host.

### When to use it

Use SNMP when a host has no shell (embedded Zephyr targets, for example), or
when you prefer to read metrics over a dedicated management channel rather
than with shell commands. {doc}`../host/embedded` covers setting up an
embedded host, and {doc}`../../configuration/lab/snmp` is the reference for
the `snmp` block.

A host is polled over SNMP as soon as its lab entry has an `snmp` block:

```json
{
    "snmp": {
        "address": "10.10.200.14",
        "port": 16101,
        "oids": ["otto-core", "otto-net:2", "otto-fs:1"]
    }
}
```

### How otto reads SNMP data

On each tick, otto sends one SNMP GET request for all of the host's OIDs and
turns each answer into a number. A value that is not numeric, or that the
agent returns as an error, is skipped for that tick. When the whole request
fails (no answer, or an error from the agent), otto logs a warning naming the
agent's address and port, and the tick is skipped; the monitor carries on.

### Built-in metric descriptors

A **descriptor** says how one OID's value is labelled and charted: its label,
chart, y-axis title, unit and tab, and a `scale` factor that turns the raw
integer into a real value. otto ships descriptors for this set of OIDs:

| OID | Label | Chart | Unit | Notes |
| --- | ----- | ----- | ---- | ----- |
| `1.3.6.1.2.1.1.3.0` | Uptime | Uptime | s | Standard `sysUpTime` (hundredths of a second, scaled by 0.01). Works with any compliant agent. |
| `1.3.6.1.4.1.63245.1.1.0` | Overall CPU | CPU | % | otto enterprise OID (hundredths of a percent, scaled by 0.01). |
| `1.3.6.1.4.1.63245.1.2.0` | Heap Used | Memory Usage | B | otto enterprise OID. |
| `1.3.6.1.4.1.63245.1.3.0` | Heap Free | Memory Usage | B | otto enterprise OID. |
| `1.3.6.1.4.1.63245.1.4.0` | Threads | Threads | — | otto enterprise OID. |

The enterprise base is `1.3.6.1.4.1.63245` (private enterprise number 63245, a
placeholder: no IANA number has been assigned yet). The four `.1` values above
are served only by the SNMP agent in the Zephyr firmware of otto's own test
bed, which is not part of the otto package. The indexed OIDs below are served
only by firmware written to their layout. A stock board needs an SNMP agent of
its own.

`sysUpTime` works with any compliant agent. For any other value, list the OID
the board's agent serves in the host's `snmp.oids`. It is charted under its
OID string (see the end of this page), or under the name a descriptor gives it
([registering custom descriptors](../../extend/custom-parsers.md#extending-registering-custom-descriptors)).

A descriptor's `kind` decides how a raw value becomes a chart point:

- `gauge`, the default (Heap Used above, for example), charts `raw * scale`
  directly.
- `counter` treats the value as a counter that only grows, and charts its rate
  per second. The first reading, and the first reading after a reboot, chart
  nothing, the same rule the Unix Network I/O and Disk I/O parsers follow (see
  [Built-in metrics](#built-in-metrics)).

### Per-interface and per-filesystem OIDs

Network and filesystem metrics live in an **indexed** subtree rather than in a
few fixed values. A small agent has a known, fixed set of interfaces and
filesystems, numbered from 0 by the firmware, and otto reads one value per
OID with a plain GET, never a table walk. This layout is a contract between
the firmware and otto: both sides must agree on it exactly, as they do on the
core `.1` values above.

| OID | Value | Kind | Notes |
| --- | ---- | ---- | ----- |
| `1.3.6.1.4.1.63245.2.<i>.1.0` | rx bytes | counter | Charted as `rx if<i>` (B/s) on the Network tab. |
| `1.3.6.1.4.1.63245.2.<i>.2.0` | tx bytes | counter | Charted as `tx if<i>` (B/s) on the Network tab. |
| `1.3.6.1.4.1.63245.2.<i>.3.0` | rx packets | counter | Shown in the rx bytes series' hover details, not charted on its own. |
| `1.3.6.1.4.1.63245.2.<i>.4.0` | tx packets | counter | Shown in the tx bytes series' hover details. |
| `1.3.6.1.4.1.63245.2.<i>.5.0` | rx and tx errors, combined | counter | Charted as `errors if<i>` on the "Net errors" chart. |
| `1.3.6.1.4.1.63245.2.<i>.6.0` | drops | counter | Charted as `drops if<i>` on the "Net errors" chart. |
| `1.3.6.1.4.1.63245.3.<i>.1.0` | filesystem bytes used | gauge | Charted as `fs<i> used` on the Storage tab. |
| `1.3.6.1.4.1.63245.3.<i>.2.0` | filesystem bytes total | gauge | Shown in the used bytes series' hover details as a readable total, not charted on its own. |

`<i>` is the interface or filesystem number (`0`, `1`, …). The generated
labels (`rx if0`, `fs1 used`, …) come from the same descriptor registry as the
core values, so you can rename them for a device; see
[registering custom descriptors](../../extend/custom-parsers.md#extending-registering-custom-descriptors).

Lab data never spells out these OIDs. The `otto-net:N` and `otto-fs:N` bundles
in `snmp.oids` (see {doc}`../../configuration/lab/snmp`) expand to them and
register their descriptors together.

### OIDs without a descriptor

An OID listed in `oids` with no registered descriptor still gets a chart, with
default styling: its OID string is the label and the chart name, on a generic
`metrics` tab. So a host can poll a bare OID with no code at all:

```json
{
    "snmp": {
        "address": "10.10.200.14",
        "oids": ["1.3.6.1.2.1.1.3.0", "1.3.6.1.4.1.99999.1.5.0"]
    }
}
```

## See also

- {doc}`../../extend/custom-parsers`: write a parser, register descriptors,
  and read parser health warnings.
- {doc}`../../configuration/lab/snmp`: the `snmp` block.
- {doc}`live`: collecting metrics.
