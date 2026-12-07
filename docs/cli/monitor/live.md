# Live mode

*Reference.*

Collect metrics from a lab's hosts with `otto monitor --live`: which hosts,
how often, how to keep the run as a session, and how to run it for a fixed
time with no browser ({ref}`monitor-headless`). To open a saved capture
without touching any host, see {doc}`review`.

`--live` is the explicit opt-in that contacts hosts; it is never the default.
With no other option, it samples every host in the lab that otto can sample,
every 5 seconds, until you press Ctrl+C (or for `--duration` seconds, see
{ref}`monitor-headless`):

```console
$ otto --lab my_lab monitor --live
```

The address the dashboard is served at, and its access key, are covered in
{doc}`serving`. What each host reports is listed in {doc}`metrics`. To chart a
value otto has no built-in metric for, add a parser
({doc}`../../extend/custom-parsers`).

## Which hosts are monitored

otto samples a host in one of two ways:

- **Over a shell**, for a Unix host. otto runs a small set of commands on
  each tick and parses their output.
- **Over SNMP**, for any host whose lab entry declares an `snmp` block
  ([SNMP monitoring](metrics.md#snmp-monitoring)). Embedded targets with no
  shell are monitored this way.

Three kinds of host are never monitored:

- Docker container hosts, which are not part of the host fleet.
- The built-in `local` host, the machine otto runs on.
- A host that is neither a Unix host nor declares an `snmp` block, such as an
  embedded target with no `snmp` block.

## Selecting hosts

Pass a regular expression to `--hosts` to narrow the set. It is a **full
match** against each host id (as `re.fullmatch` does), never a substring
search: `router` selects only the host whose id is exactly `router`. To match
by prefix, add a wildcard, wrapping any alternation first:

```console
$ otto --lab my_lab monitor --live --hosts '(router|switch).*'
$ otto --lab my_lab monitor --live --hosts router1
$ otto --lab my_lab monitor --live --hosts 'sensor-[0-9]+'
```

Without `--hosts`, every host otto can sample is monitored.

The set `--hosts` selects from is the run's **fleet of interest**, which is
not always every host in the lab. When a project declares a `[project]` table
in its `.otto/settings.toml`, `--hosts` selects a subset of the hosts that
declaration admits ({ref}`project-scope`).

A pattern that is not a valid regular expression is a usage error naming
`--hosts` (exit 2):

```console
$ otto --lab my_lab monitor --live --hosts '['
Usage: otto monitor [OPTIONS] [source]
Try 'otto monitor -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for --hosts: host pattern '[' is not a valid regex: unterminated       │
│ character set at position 0                                                          │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

A valid pattern that matches none of the hosts the run may walk is an error,
not an empty run: otto prints the pattern, how many hosts it was matched
against, and the wildcard to add.

(monitor-not-monitoring)=
When some of the selected hosts cannot be sampled, the run monitors the rest
and names the ones it leaves out, with the reason, in one line at start:

```text
not monitoring 1 of 3 selected host(s): z1 (not a Unix host and has no `snmp` block)
```

Nothing is printed when every selected host is sampled.

### When the project's own scope admits no host

If the **driving** project's own declaration admits no host here, `--live`
refuses before it builds a fleet. The driving project is the first entry of
`OTTOPATH`, whose run this is. It admits no host when no loaded lab applies
to it, or when none of the lab's hosts match its `host_patterns`. The error
names the project and the settings file to edit.

A dependency's declaration never refuses this way: a lab that another project
narrowed out is still this project's to watch.

### When a Python requirement is missing

`--live` also refuses, as `otto run` does, when an active project declares a
Python requirement this environment lacks
([the dependency preflight](../env/index.md#the-dependency-preflight)). The
message names the requirement and the fix, `otto env sync`. Review mode never
loads a lab and is not checked.

### When nothing gets monitored

A live run can come up empty in four ways. Each prints its own message,
pointing at its own fix:

**The pattern matched nothing.**
: You get the pattern, the size of the set it was matched against, and the
  wildcard form to try. Fix the regular expression.

  ```text
  pattern 'nope' fullmatches none of the 2 host(s) this run may walk,
  so the selection is empty and nothing would be contacted.

  Host patterns are FULL matches, never substring searches. To match by prefix,
  append a wildcard — 'nope.*' — wrapping any alternation first, as
  '(nope).*'.
  ```

**The pattern matched only container hosts or the built-in `local` host.**
: `--live` does not walk either, and the message says so:
  `this command does not walk container hosts`, or
  `this command does not walk the built-in 'local' host`. For a container it
  adds `The regex is correct — do not widen it`: widening the pattern changes
  nothing, and `otto host <id> <verb>` reaches the container directly. For
  `local`, it tells you to name a lab host in the pattern instead:

  ```text
  pattern 'local' fullmatches 1 of the 2 host(s) this run may walk,
  but this command does not walk the built-in 'local' host, so nothing would be contacted.

  The built-in 'local' host is the machine otto runs on, never a lab host:
  name a lab host in the pattern instead.
  ```

**Nothing was selected at all.**
: The lab holds no host to walk. The message is
  `No hosts available in the active lab.`, and it does not mention `--hosts`.

**Hosts were selected, but none can be sampled.**
: You get the count, the ids (up to five, then a count of the rest) and the
  reason: each is not a Unix host and has no `snmp` block. Give the host an
  `snmp` block, or point `--hosts` at a Unix host; widening the selection will
  not help.

  ```text
  2 host(s) selected, but none of them can be monitored: zephyr1, zephyr2. Each is not a Unix host and has no `snmp` block. The selection is not the problem, so widening it will not help: give the host(s) you want monitored an `snmp` block, or select a Unix host.
  ```

All four print a one-line error with no traceback and exit 1.

## Collection interval

`--interval` (or `-i`) sets how often metrics are collected, in seconds. The
default is 5 seconds and the minimum is 1 second:

```console
$ otto --lab my_lab monitor --live --interval 2
$ otto --lab my_lab monitor --live -i 30 --hosts 'bench.*'
```

The 1-second floor holds everywhere you name an interval: `otto monitor
--interval`, `otto test --monitor-interval` (see
[Monitoring a run](../test/index.md#monitoring-a-run)) and a test's
`monitor.start()` (see
[Monitoring from a test](../../setup/test-recipes.md#monitoring-from-a-test)).
On `otto monitor`, a lower value is a usage error naming `--interval`
(exit 2). The collector class itself, `MetricCollector`, enforces no floor.

A parser can collect less often than the run's interval; see
[Per-parser collection intervals](../../extend/custom-parsers.md#per-parser-collection-intervals).

## Persisting data — sessions

Without `--db`, a live run keeps its data in memory only, and nothing is left
when it stops unless you gave `--export` ({ref}`monitor-headless`). Add `--db` to keep the run as a **session**: the lab as it was,
the chart and tab layout, and every collected point, in a SQLite archive:

```console
$ otto --lab my_lab monitor --live --db metrics.db
```

A relative `--db` path is relative to the current directory. Each point is
written as it is collected.

Reusing the same `--db` path on a later run does not overwrite it: each
`--live --db metrics.db` adds one more session, so one archive can collect a
whole day of separately labelled runs. Tag a session with `--label` (short,
shown in the dashboard's session picker) and `--note` (free-form, shown as
that picker entry's tooltip):

```console
$ otto --lab my_lab monitor --live --db metrics.db \
    --label "fan fix" --note "post-repair burn-in, rack 3"
```

Only one `otto monitor --live` may write to an archive at a time. A second one
pointed at the same file is refused with
`Another otto monitor instance is already writing to '<path>'. Use a different --db path, or stop the other instance.`

Review an archive later with `otto monitor metrics.db`; see
[Reviewing a capture](review.md#reviewing-a-capture).

(monitor-headless)=
## From a script

To capture for a fixed time with no browser, give `--live` a duration, turn
the dashboard off and name what to keep. This run collects for 10 minutes,
archives every point and writes a JSON export when it ends:

```console
$ otto --lab my_lab monitor --live --duration 600 --no-dashboard \
    --db metrics.db --export run.json --label nightly
```

`--duration SECONDS`
: Stops the run by itself. It takes a finite number above 0, at most one
  year; a longer or invalid value exits 2, naming `--duration`. Without it the
  run lasts until it is stopped. `--duration` works with the dashboard too.

`--no-dashboard`
: Serves no dashboard and opens no port. The run ends at `--duration`, when
  it is stopped, or when collection dies (exit 1).

`--export PATH`
: Writes the JSON document when the run ends. Its fields are in
  {doc}`export-format`. A relative path is relative to the current directory,
  a missing folder is created, and an existing file is replaced. (`--db`
  instead appends a session.)

`--db` and `--export` are independent: give either, both or neither. Keep a
`--db` archive when you want the complete run. It is also what a later
`otto monitor metrics.db` reviews.

### What it prints

At the default `--log-level` (`INFO`), a headless run prints two lines on
standard output, with otto's other log lines. The first prints when collection
begins. The second prints when the run ends, also when a signal stopped it:

```text
Monitor: collecting from 3 host(s) every 5s for 10m → metrics.db, run.json
Monitor: wrote run.json; archived to metrics.db (session 2026-12-07T10-15-00Z)
```

With no `--duration`, the start line says `until stopped` instead of
`for 10m`. It prints after the archive is open, so a bad `--db` fails before
it. When neither `--db` nor `--export` is given, the start line ends in
`→ nothing kept`, and a warning follows, because nothing from the run will
survive:

```text
Monitor: nothing from this run will be kept (no archive and no export)
```

A timed run with the dashboard prints that warning too when it keeps neither.
It ends by itself, perhaps before anyone can use the dashboard's Export.

### When the clock starts

The duration counts from the moment collection starts: once the hosts are
selected and the archive is open. It ends when otto stops collecting. Setup
(the reservation check, selecting hosts, opening the archive) comes before
it. Cleanup (stamping the archive, writing the export, closing connections)
comes after it. So the command takes longer than `--duration`. Logging in to
the hosts happens inside the timed window, not before it.

When the duration runs out, otto stops collecting, stamps the archive's end
and writes the export, however long that takes. Only then does the rest of
the cleanup (stopping the dashboard, closing the archive and the connections)
start its bound, `OTTO_TEARDOWN_DEADLINE` (10 seconds by default, see
[Environment variables](../environment-variables.md)). If the rest overruns
it, otto stops it, prints a warning naming `OTTO_TEARDOWN_DEADLINE`, and exits
1. The export is complete either way.

A short run may hold no points. A parser needs one tick to produce a value,
and a rate (network throughput, for example) needs two, so a duration of only
a few intervals can give an empty export. A short `--duration` can also end
before any host has answered. Choose a duration of several intervals at
least, and more when logging in is slow.

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | The duration ran out, collection never died, and cleanup succeeded |
| 130, 143 | Ctrl+C (SIGINT) or SIGTERM, even after the duration ran out. The export and the archive's end are still written |
| 2 | A flag value was refused. The message names the flag |
| 1 | Collection died, the cleanup after the duration overran the teardown deadline and was stopped, or any other error |

When collection dies, otto logs the error at once and still writes the export
and the archive's end. With `--no-dashboard` the run ends there. With the
dashboard it serves on until the duration runs out, so the charts stop moving
while the page stays up. Either way the run then exits 1 and prints:

```text
collection stopped before the run ended (see the error above)
```

A signal that stops the run first still decides the code: 130 or 143. A
dashboard run with no `--duration` ends only that way.

To stop a run that has no `--duration`, send it one SIGINT (Ctrl+C) or
SIGTERM. Send it **once**. A second signal, or a cleanup that takes longer
than the teardown deadline, abandons the stop, which can leave the session's
`end` empty. The points collected up to then are still in the archive.

### Where the export comes from

With `--db`, a live export is read back from the archive, so it holds every
point. It lacks the per-point hover details (`meta`), which the archive does
not store. Without `--db`, the export comes from memory, which keeps at most
50,000 points per series and drops the oldest first. The end line then says
how many were lost:

```text
Monitor: wrote run.json (120 oldest points dropped; keep a db for a complete export)
```

A live export holds one session: this run. Converting a `.db` archive instead
holds every session in it ({ref}`monitor-convert`).

Before anything is collected, `--export` refuses a directory, a folder otto
cannot write to, a name ending in `.db` in any case (a SQLite archive is
written by `--db`; use a `.json` name), and the `--db` file itself under any
name (the same path, a symlink or a hard link). Other names are allowed;
`.json` is the one this page uses.

### Reservations

With a reservation backend configured, a timed run checks each resource it
needs against the run's length. If a booking ends at or before about now plus
the duration, otto warns and goes on. It never refuses:

```text
⚠  Reservation for 'rack-3' ends 14:00; this 10m run will go on until about 14:09.
Extend the booking to keep the hardware.
```

The warning is one line, wrapped here to fit the page. There is no warning
under `-R` (the reservation check is skipped) or when no backend is
configured.

### Reading the archive

Open the archive with `otto monitor metrics.db` ({doc}`review`), read it with
any SQLite client, or use the JSON export for a script. These are the tables
and columns to read:

| Table | Columns to read |
| --- | --- |
| `sessions` | `id`, `label`, `note`, `start`, `end` (empty while running, and possibly empty after an abandoned stop) |
| `metrics` | `session_id`, `ts`, `host` (the host id), `label` (the series name the dashboard shows), `value` |
| `events` | `session_id`, `ts`, `end_ts`, `label`, `source`: the event markers on the charts |
| `log_events` | `session_id`, `ts`, `host`, `tab`, `fields` (a JSON object): the rows of a log-event table |

Timestamps are ISO-8601 text. otto stamps `end` before it closes the
collectors and the archive, so a value there shows the stop got that far, not
that everything after it finished.

The last session's times:

```console
$ sqlite3 metrics.db "SELECT id, start, end FROM sessions ORDER BY start DESC LIMIT 1"
```

Which series the last session holds:

```console
$ sqlite3 metrics.db "SELECT DISTINCT host, label FROM metrics WHERE session_id = (SELECT id FROM sessions ORDER BY start DESC LIMIT 1)"
```

The average CPU of one host over that session:

```console
$ sqlite3 metrics.db "SELECT avg(value) FROM metrics WHERE host = 'router1' AND label = 'Overall CPU' AND session_id = (SELECT id FROM sessions ORDER BY start DESC LIMIT 1)"
```

## Who is connected

The dashboard logs each browser address that connects, and each address that
arrives without a valid key, once per run; see
[Connection log](serving.md#connection-log).

## Parser warnings

```text
Monitor: parser <parser> ('<command>') has produced no data on <host> after 3 ticks
```

This warning means the command exited 0 on three ticks and its parser has not
produced a single point since the run started. otto logs it once per host and
command. On an SNMP host it reads `parser SNMP OID ('<oid>')`: the agent
returned no value for that OID.

Usually what it measures is not there yet: a module not loaded, a product not
installed or not running, a file nothing has written. Run the command on that
host and compare its output with what the parser expects:

```console
$ otto --lab my_lab host router1 exec 'ss -s'
```

That warning, and the two others for a failing command and for a parser that
raises, are explained under
[Parser health](../../extend/custom-parsers.md#parser-health).

## Running otto on shared or network storage

otto is safe to run with its log and artifact root (`OTTO_XDIR`) on a shared
mount such as NFS, CIFS/SMB or sshfs:

- **The monitor archive.** SQLite's write-ahead log (WAL) is not supported
  over a network filesystem, so when the `--db` path is on one, otto uses
  SQLite's `DELETE` journal mode instead and logs that at debug level. This is
  transparent and loses nothing for monitoring's write pattern.
- **Several machines, one archive.** The guard against two writers relies on
  `flock`, which on a network filesystem only works between processes on the
  same machine. If several machines may write to the *same* archive, put it on
  **local disk**, or give each machine its own `--db` path.
- **Logs and artifacts.** Per-run log directories are fine on shared storage.
  Old-log rotation has a wall-clock budget, so even a very large log tree
  cannot stall a run; any backlog is pruned over later runs.
- **Lab data and settings** (`lab.json`, `.otto/settings.toml`) are read once
  per run and are unaffected.

If otto cannot tell the filesystem type, it assumes local disk and keeps its
default behaviour.

## See also

- {doc}`index`: every `otto monitor` option and exit code.
- {doc}`review`: opening a saved capture, and converting it to JSON.
- {doc}`export-format`: the fields of a JSON export.
- {doc}`metrics`: what each host reports.
- {ref}`project-scope`: how a project narrows the hosts a run may reach.
