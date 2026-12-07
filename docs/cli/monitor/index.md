# otto monitor

*Reference.*

Collect CPU, memory, disk and network metrics from lab hosts, and watch or
review them in a web dashboard. To sample the hosts while a test run runs, see
[Monitoring a run](../test/index.md#monitoring-a-run).

![One host's CPU, memory, and network charts on a shared time axis, each
point event drawn as a dashed marker and each span as a shaded band across
every chart](../../_static/generated/dashboard-metrics.png)

`otto monitor` works in one of two modes, and you choose one each time:

**Live mode**, `otto --lab NAME monitor --live`
: Collects metrics from the lab's hosts and serves a dashboard that updates
  as each sample arrives. It is the only mode that contacts hosts, so it needs
  `--lab` and runs the reservation check first. It runs until you stop it, or
  for `--duration` seconds. Add `--db PATH` to keep the run as a **session**
  in a SQLite archive; each later run with the same `--db` path adds another
  session to that archive. To run it from a script with no dashboard and a
  JSON export, see {ref}`monitor-headless`. See {doc}`live`.

**Review mode**, `otto monitor SOURCE`
: Serves a capture you saved earlier: a `.db` session archive or a `.json`
  export. No host is contacted, no reservation is checked and no `--lab` is
  needed, so a teammate can open an archive you send them on a machine with
  no lab configured at all. The dashboard loads the capture as soon as the
  page opens. With `--no-dashboard --export PATH` it converts the capture to
  JSON and exits instead ({ref}`monitor-convert`). See {doc}`review`.

Either way, `otto monitor` prints the dashboard's address, with a per-run
access key, and serves it until you press Ctrl+C or `--duration` runs out.
With `--no-dashboard` it serves nothing. What the dashboard shows is
in {doc}`dashboard`; reaching it from another machine, and serving it over
TLS, is in {doc}`serving`.

```{raw} html
:file: ../../_static/generated/termynal/help-monitor.html
```

## Synopsis

```text
otto monitor [OPTIONS] [source]
```

In practice you write one of these two forms:

```text
otto [--lab NAME] monitor --live [--hosts REGEX] [--interval SECONDS] [--db PATH] [--label TEXT] [--note TEXT]
    [--duration SECONDS] [--no-dashboard] [--export PATH]
otto monitor SOURCE [--duration SECONDS] [--no-dashboard] [--export PATH]
```

Give exactly one of `--live` or `SOURCE`. Bare `otto monitor` prints its help
and exits 2; `--live` together with a source is refused, also with exit 2.

## Arguments and options

| Argument or option | Value | Default | Description |
| --- | --- | --- | --- |
| `SOURCE` | path | none | Review a saved `.json` export or `.db` session archive instead of collecting live. The file must exist. See {doc}`review`. |
| `--live` | flag | off | Collect from lab hosts. An explicit opt-in, never the default. Needs a lab (the global `--lab`/`-l`, or `OTTO_LAB`) and runs the reservation check. |
| `--hosts REGEX` | regular expression | all hosts | Monitor only the hosts whose whole id matches `REGEX` (a full match, as `re.fullmatch` does): `sensor` does not select `sensor-1`, so write `sensor.*`. A pattern that matches no host is an error, not an empty run. See [Selecting hosts](live.md#selecting-hosts). |
| `--interval`, `-i SECONDS` | number | `5.0` | How often to collect, in seconds. At least `1.0`; a lower value is a usage error. |
| `--db PATH` | path | none | Save this `--live` run as a session in the SQLite archive at `PATH`. An existing archive gets one more session; nothing is overwritten. See [Persisting data](live.md#persisting-data--sessions). |
| `--label TEXT` | text | none | A short, human-readable label stored with this live session, shown in the dashboard's session picker. |
| `--note TEXT` | text | none | A free-form note stored with this live session, shown as the session picker entry's tooltip. |
| `--duration SECONDS` | number | until stopped | End the run by itself after this many seconds, live or reviewing. Above 0 and at most one year; any other value is a usage error. See [When the clock starts](live.md#when-the-clock-starts). |
| `--dashboard` / `--no-dashboard` | flag | dashboard on | `--no-dashboard` serves no dashboard and opens no port. A live run then ends at `--duration`, when stopped, or when collection dies (exit 1). A review loads the source (and converts it, with `--export`) and returns. |
| `--export PATH` | path | none | Write the `format:1` JSON document ({doc}`export-format`): when a live run ends, or converted from `SOURCE` before its dashboard starts. See {ref}`monitor-headless` and {ref}`monitor-convert`. |
| `--help`, `-h` | flag | off | Show the help and exit. |

`--hosts`, `--interval`, `--db`, `--label` and `--note` apply to live mode.
`--duration`, `--no-dashboard` and `--export` apply to both modes.
A project's `[project] host_patterns` setting narrows which hosts live mode
may select from ({ref}`project-scope`), and an optional `[monitor]` settings
table serves the dashboard over TLS ([Enabling TLS](serving.md#enabling-tls)).

## Examples

Watch every host in a lab, sampling every 5 seconds:

```console
$ otto --lab my_lab monitor --live
```

Watch only the routers and switches. The pattern must match each whole id, so
wrap the alternation and add `.*`:

```console
$ otto --lab my_lab monitor --live --hosts '(router|switch).*'
```

Sample one host every 2 seconds:

```console
$ otto --lab my_lab monitor --live --hosts router1 --interval 2
```

Keep the run in an archive, labelled so you can find it later:

```console
$ otto --lab my_lab monitor --live --db metrics.db --label "regression run" --note "pre-release smoke"
```

Capture for ten minutes from a script, with no dashboard, and keep both an
archive and a JSON export ({ref}`monitor-headless`):

```console
$ otto --lab my_lab monitor --live --duration 600 --no-dashboard     --db nightly.db --export nightly.json --label nightly
```

Review the archive later, or a `.json` export, with no lab:

```console
$ otto monitor metrics.db
$ otto monitor monitor.json
```

Convert an archive to JSON and exit, with no dashboard ({ref}`monitor-convert`):

```console
$ otto monitor metrics.db --no-dashboard --export metrics.json
Monitor: wrote metrics.json (3 sessions)
```

When the server is up, it prints one URL per network address of the machine,
each carrying the run's access key, and waits:

```text
Server running at:
  http://10.10.200.5:41827/?key=<access key>
  http://192.168.1.20:41827/?key=<access key>
Press Ctrl+C to stop
```

The port is chosen by the operating system on each run. Open the URL whose
address is on your browser's network ([Which URL to open](serving.md#which-url-to-open)).

## Output directory

Every `otto monitor` run creates an output directory under
`<xdir>/monitor/` and prints its path when it ends
([Output directories](../output-directories.md)). Metrics are written to disk
only by `--live --db` and by `--export`; the output directory holds the run's
logs.

## Exit codes and errors

A run without `--duration` serves until it is stopped, so when it goes as
planned it ends with the code of the signal that stopped it. A timed run, or a
conversion, that goes as planned exits 0.

| Outcome | Exit code |
| --- | --- |
| A timed run whose duration ran out, with collection alive and cleanup done in time, or a review with `--no-dashboard` | 0 |
| Collection died during a live run, or the cleanup after the duration overran `OTTO_TEARDOWN_DEADLINE` | 1 |
| A host selection that monitors nothing, the driving project's scope admitting no host, a missing Python requirement, or a broken `[monitor]` TLS setting | 1 |
| A usage error: neither `--live` nor `SOURCE`, both of them, an invalid `--hosts` regex, an `--interval` below `1.0`, a `--duration` that is not a finite number above 0 or is over one year, an `--export` path otto refuses, a `SOURCE` that does not exist or is not a monitor capture, or `--live` without a lab | 2 |
| Stopped with Ctrl+C (SIGINT), in either mode | 130 |
| Stopped with SIGTERM, in either mode | 143 |

Usage errors name the flag at fault:

```console
$ otto --lab my_lab monitor --live --interval 0.5
Usage: otto monitor [OPTIONS] [source]
Try 'otto monitor -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for --interval: interval must be at least 1.0s, got 0.5s — a   │
│ host needs time to answer every query in the interval without being taxed by │
│ the polling itself.                                                          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

```console
$ otto monitor --live metrics.json
--live and a review source are mutually exclusive.
```

A refusal that is not a usage error prints one line, with no traceback, and
exits 1. For example, a `--hosts` pattern that matches nothing:

```console
$ otto --lab my_lab monitor --live --hosts nope
pattern 'nope' fullmatches none of the 2 host(s) this run may walk,
so the selection is empty and nothing would be contacted.

Host patterns are FULL matches, never substring searches. To match by prefix,
append a wildcard — 'nope.*' — wrapping any alternation first, as
'(nope).*'.
```

The four ways a live run can come up empty, and the fix for each, are under
[When nothing gets monitored](live.md#when-nothing-gets-monitored). The errors
for a bad `SOURCE` are under {doc}`review`.

## See also

- {doc}`live`: selecting hosts, the collection interval, sessions and running
  from a script.
- {doc}`review`: opening a saved capture.
- {doc}`dashboard`: what the dashboard shows and how to mark events.
- {doc}`serving`: the access key, which URL to open, and TLS.
- {doc}`metrics`: what each host reports, and SNMP.
- [Monitoring a run](../test/index.md#monitoring-a-run): `otto test --monitor`.
- [Monitoring from a test](../../setup/test-recipes.md#monitoring-from-a-test):
  the `monitor` fixture.
- {doc}`../../extend/custom-parsers`: charting a value otto has no built-in
  metric for.
