# Live mode

*Reference.*

Collect metrics from a lab's hosts with `otto monitor --live`: which hosts,
how often, how to save the run as a session, and how to run it for a fixed
time with no browser ({ref}`monitor-headless`). To open a saved capture
without touching any host, see {doc}`review`.

`--live` is the explicit opt-in that touches hardware; it is never the
default. By default it polls every real host in the lab:

```bash
otto --lab my_lab monitor --live
```

The dashboard's keyed URL and its bind address are covered in {doc}`serving`.
What each host reports is listed in {doc}`metrics`; to chart a value otto has
no built-in metric for, add a parser ({doc}`../../extend/custom-parsers`).

Docker container hosts are excluded — they aren't operated on as part of
the host fleet. Embedded targets without an `snmp` block are also
excluded: the monitored set is Unix hosts (shell metrics) plus any host
that declares `snmp` (polled over SNMP — see
[SNMP monitoring](metrics.md#snmp-monitoring)).

## Selecting hosts

Pass a regex to `--hosts` to narrow the live host set. It is a FULL match
against each host ID (`re.fullmatch`), never a substring search: `router`
selects the host whose ID is exactly `router`, and nothing else. To match by
prefix, append a wildcard — wrapping any alternation first:

```bash
otto --lab my_lab monitor --live --hosts '(router|switch).*'
otto --lab my_lab monitor --live --hosts router1
```

A pattern that matches none of the hosts the run may walk is an error, not an
empty run: `otto monitor` prints the pattern, how many hosts it was matched
against, and the wildcard to add. A pattern that is not a valid regex at all
is a usage error naming `--hosts` (exit 2).

Omit the option to monitor every real host in the lab (Docker containers
excluded).

(monitor-not-monitoring)=
When some selected hosts cannot be sampled, the run monitors the rest and
names the ones it leaves out, with the reason, in one line at start:

```text
not monitoring 1 of 3 selected host(s): z1 (not a Unix host and has no `snmp` block)
```

Nothing is printed when every selected host is sampled.

"The hosts the run may walk" is the run's **fleet of interest**, not
necessarily every host in the lab: when a project declares a `[project]` table in
its `.otto/settings.toml`, `--hosts` selects a subset of what that declaration
admits. See {ref}`project-scope`.

If the **driving** project's own declaration admits no host here — no loaded lab
applies to it, or none of their hosts match its `host_patterns` — `--live`
refuses before it builds a fleet at all, naming the project and the file to edit.
A dependency's declaration never refuses: a lab that another project narrowed
out is still this one's to watch.

`--live` also refuses, as `otto run` does, when an active project declares a
Python requirement this environment lacks
([the dependency preflight](../env/index.md#the-dependency-preflight)); reviewing
a saved source never loads a lab and is not checked.

### When nothing gets monitored

Four different emptinesses, four different messages, each pointing at a
different fix:

- **The pattern matched nothing.** You get the pattern, the size of the set it
  was matched against, and the wildcard form to try. Fix the regex.
- **The pattern matched, but every match is a container host or the built-in
  `local` host**, which `--live` does not walk. The message says
  `this command does not walk container hosts` (or `the built-in 'local' host`).
  For a container it adds `The regex is correct — do not widen it`: widening
  the regex changes nothing, and `otto host <id> <verb>` reaches the container
  directly. For `local`, the machine otto runs on, it says to name a lab host
  in the pattern instead.
- **Nothing was selected at all.** `No hosts available in the active lab.` —
  the message does not mention `--hosts`.
- **Hosts were selected, but none can be sampled.** You get the count and the
  ids (up to five, then a summary), and the reason: each is not a Unix host
  and has no `snmp` block. Give the host an `snmp` block, or point `--hosts` at a
  Unix host — widening the selection will not help.

All four exit 1 with a one-line message on stderr.

## Who is connected

The dashboard logs each browser IP that connects, and each IP that arrives
without a valid key, once per run; see [Connection log](serving.md#connection-log).

## Collection interval

Control how often metrics are collected with `--interval` (default: 5
seconds, minimum: 1 second):

```bash
otto --lab my_lab monitor --live --interval 2.0
```

The 1-second floor is enforced at every human-facing boundary that names an
interval — `otto monitor --interval` above, `otto test --monitor-interval`
(see [Monitoring a
run](../test/index.md#monitoring-a-run)), and
a test's `monitor.start()` (see [Monitoring from a
test](../../setup/test-recipes.md#monitoring-from-a-test)) all
reject anything lower. On `otto monitor`, a lower value is a usage error
naming `--interval` (exit 2). `MetricCollector` itself has no floor.

## Persisting data — sessions

Add `--db` to persist the run as a **session** — this run's lab snapshot,
chart/tab layout, and every collected point — into a SQLite archive:

```bash
otto --lab my_lab monitor --live --db metrics.db
```

Reusing the same `--db` path on a later run doesn't overwrite it: each
`--live --db metrics.db` invocation appends one more session, so a single
archive can accumulate a whole day's worth of separately-labeled runs. Tag a
session for later review with `--label` (short, shown in the dashboard's
session picker) and `--note` (free-form, shown as that picker entry's
tooltip):

```bash
otto --lab my_lab monitor --live --db metrics.db \
    --label "fan fix" --note "post-repair burn-in, rack 3"
```

Review a captured archive later with `otto monitor metrics.db` — see
[Reviewing a capture](review.md#reviewing-a-capture).

(monitor-headless)=
## From a script

To capture for a fixed time with no browser, give `--live` a duration, turn the
dashboard off and name what to keep. This run collects for 10 minutes, archives
every point and writes a JSON export when it ends:

```bash
otto --lab my_lab monitor --live --duration 600 --no-dashboard \
    --db metrics.db --export run.json --label nightly
```

- `--duration SECONDS` stops the run by itself. It takes a finite number above 0,
  at most one year (a longer or invalid value exits 2, naming `--duration`).
  Without it the run lasts until it is stopped. `--duration` works with the
  dashboard too.
- `--no-dashboard` serves no dashboard and opens no port. The run ends at
  `--duration`, when stopped, or when collection dies (exit 1).
- `--export PATH` writes the JSON document when the run ends. Its fields are in
  {doc}`export-format`. A relative path is relative to the current directory,
  a missing folder is created, and an existing file is replaced (unlike `--db`,
  which appends a session).

`--db` and `--export` are independent: give either, both or neither. Keep a
`--db` archive when you want the complete run, since it is also what a
later `otto monitor metrics.db` reviews.

### What it prints

At the default `--log-level` (`INFO`) a headless run prints, on standard output
with otto's other log lines, one start line when collection begins
(`until stopped` replaces `for 10m` when there is no `--duration`), and one end
line, also when a signal stopped the run:

```text
Monitor: collecting from 3 host(s) every 5s for 10m → metrics.db, run.json
Monitor: wrote run.json; archived to metrics.db (session 2026-12-07T10-15-00Z)
```

The start line prints after the archive opened, so a bad `--db` fails before
it. When neither `--db` nor `--export` is given, the start line ends in
`→ nothing kept` and a warning follows it, because nothing from the run will
survive:

```text
Monitor: nothing from this run will be kept (no archive and no export)
```

A timed run with the dashboard prints that warning too when it keeps neither,
since it ends by itself before anyone can use the dashboard's Export.

### When the clock starts

The duration counts from the moment collection starts. That is once the hosts are
selected and the archive is open, and it ends when otto stops collecting. Setup
(the reservation check, selecting hosts, opening the archive) comes before it and
cleanup (stamping the archive, writing the export, closing connections) comes
after it, so the command takes longer than `--duration`. Logging in to the hosts
happens inside the timed window, not before it.

When the duration runs out, otto stops collecting, stamps the archive's end and
writes the export, however long that takes. Only then does the rest of the
cleanup (stopping the dashboard and any command still running on a host, closing
the archive and the connections) start its bound, `OTTO_TEARDOWN_DEADLINE` (10
seconds by default,
[Environment variables](../environment-variables.md)). If that rest overruns
it, otto stops it, prints a warning naming `OTTO_TEARDOWN_DEADLINE`, and exits 1.
The export is complete either way.

A short run may hold no points. A parser needs one tick to produce a value, and
a rate (network throughput, for example) needs two, so a duration under a few
intervals can give an empty export. A short `--duration` can also end before any
host has answered, so the export may hold no points at all. Choose a duration of
several intervals at least, and more on a slow login.

### Exit codes

```{list-table}
:header-rows: 1

* - Code
  - Meaning
* - 0
  - The duration ran out, collection never died, and cleanup succeeded
* - 129, 130, 143
  - The terminal was closed, Ctrl-C (SIGINT) or SIGTERM, even after the duration ran out. The export
    and the archive's end are still written
* - 2
  - A flag value was refused. The message names the flag
* - 1
  - Collection died, the cleanup after the duration overran the teardown
    deadline and was stopped, or any other error
```

When collection dies, otto logs the error at once and still writes the export
and the archive's end. With `--no-dashboard` the run ends there. With the
dashboard it serves on until the duration runs out, so the charts stop moving
while the page stays up. Either way the run then exits 1 and prints:

```text
collection stopped before the run ended (see the error above)
```

A signal that stops the run first still decides the code: 129, 130 or 143. A
dashboard run with no `--duration` ends only that way.

To stop a headless run that has no `--duration`, send it one SIGINT (Ctrl-C) or
SIGTERM. Send it once: a further SIGINT or SIGTERM, or a cleanup that outlives the teardown
deadline, abandons the stop, which may leave the session's `end` empty. The
points collected up to then are still in the archive.

### Where the export comes from

With `--db`, a live export is read back from the archive, so it holds every
point, without the per-point hover details (`meta`), which the archive does not
store.
Without `--db` it comes from memory, which keeps at most 50,000 points per
series and drops the oldest first. The end line then says how many were lost:

```text
Monitor: wrote run.json (120 oldest points dropped; keep a db for a complete export)
```

A live export holds one session, this run. Converting a `.db` archive instead
holds every session in it ({doc}`review`).

`--export` refuses, before anything is collected, a directory, a folder otto
cannot write to, a name ending in `.db` in any case (a SQLite archive is written
by `--db`; use a `.json` name), and the `--db` file itself under any name (the same path, a symlink
or a hard link). Other names are allowed, and `.json` is the one this page teaches.

### Reservations

With a reservation backend configured, a timed run checks each needed resource's
booking against the run's length. If a booking ends at or before about now plus
the duration, otto warns and goes on, never refusing:

```text
⚠  Reservation for 'rack-3' ends 14:00; this 10m run will go on until about 14:09.
Extend the booking to keep the hardware.
```

The warning is one line; it is wrapped here to fit the page.

There is no warning under `-R` (the reservation check is skipped) or when no
backend is configured.

### Reading the archive

Open the archive with `otto monitor metrics.db` ({doc}`review`), read it with
any SQLite client, or use the JSON export for a script. The tables otto writes
today:

```{list-table}
:header-rows: 1

* - Table
  - Columns to read
* - `sessions`
  - `id`, `label`, `note`, `start`, `end` (empty while running, and may be
    empty after an abandoned stop)
* - `metrics`
  - `session_id`, `ts`, `host` (host id), `label` (the series name the
    dashboard shows), `value`
* - `events`
  - `session_id`, `ts`, `end_ts`, `label`, `source`: the event markers on the
    charts
* - `log_events`
  - `session_id`, `ts`, `host`, `tab`, `fields` (a JSON object): rows of a
    log-event table
```

Timestamps are ISO-8601 text. otto stamps `end` before it closes the
collectors and the archive, so a value there shows the stop reached that
point, not that everything after it finished. To see the last session's
`end` and which series it holds:

```bash
sqlite3 metrics.db "SELECT id, start, end FROM sessions ORDER BY start DESC LIMIT 1"
sqlite3 metrics.db "SELECT DISTINCT host, label FROM metrics WHERE session_id = \
    (SELECT id FROM sessions ORDER BY start DESC LIMIT 1)"
```

## Parser warnings

```text
Monitor: parser <parser class> ('<command>') has produced no data on <host> after 3 ticks
```

This warning means the command exited 0 on three ticks and its parser has not
produced a single point since the run started. otto logs it once per host and
command. On an SNMP host it reads `parser SNMP OID ('<oid>')`: the agent
returned no value for that OID. Usually what it measures is not there yet: a
module not loaded, a product not installed or not running, a file nothing has
written. Run the command on that shell host (`otto host <id> exec '<command>'`) and compare its
output with what the parser expects. That warning and the two others, for a
failing command and a parser that raises, are explained under [Parser
health](../../extend/custom-parsers.md#parser-health).

## Running otto on shared/NFS storage

otto is safe to run with its log/artifact root (`OTTO_XDIR`) on a shared mount
(NFS, CIFS/SMB, sshfs, …):

- **Monitor database.** SQLite's WAL journaling is not supported over a network
  filesystem, so when the `--db` path is on one otto automatically uses the
  `DELETE` journal mode instead (logged at debug level). This is transparent and
  lossless for monitoring's write pattern.
- **Multi-machine, one shared database.** The "another instance is already
  writing" guard relies on `flock`, whose semantics on network filesystems are
  same-host only. If several machines may write to the *same* database file,
  put that database on **local disk** (or give each machine its own `--db`
  path).
- **Logs and artifacts.** Per-run log directories are fine on shared storage.
  Old-log rotation is wall-clock budgeted, so even a very large log tree cannot
  stall a run — any backlog is pruned across subsequent runs.
- **Lab data and settings** (`lab.json`, `.otto/settings.toml`) are read once
  per run and are unaffected.

If otto cannot determine the filesystem type, it assumes local disk and keeps
its default behaviour.

