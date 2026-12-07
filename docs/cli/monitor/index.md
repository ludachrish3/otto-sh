# otto monitor

*Reference.*

Collect CPU, memory, disk and network metrics from lab hosts, and review them
in a web dashboard. To monitor a test run as it runs, see [Monitoring a
run](../test/index.md#monitoring-a-run). The rules and walkthroughs for `otto
monitor` are under `otto monitor` in {doc}`../topics`.

![One host's CPU, memory, and network charts on a shared time axis, each
point event drawn as a dashed marker and each span as a shaded band across
every chart](../../_static/generated/dashboard-metrics.png)

Two commands live under one binary:

- `otto monitor --live [OPTIONS]` — the only hardware-touching path (it runs
  the reservation gate before touching any host, and needs `--lab` to
  resolve which hosts to poll; a project's `[project] host_patterns` narrows them,
see {ref}`project-scope`). Collects from lab hosts and serves the
  dashboard against that live collector. Add `--db PATH` to persist the run
  as a **session**; reusing the same `--db` path on a later run appends
  another session to the same archive rather than overwriting it. It runs
  until interrupted, or for `--duration` seconds; to run it from a script with
  no dashboard and a JSON export, see {ref}`monitor-headless`.
- `otto monitor <SOURCE>` — review mode. `SOURCE` is a `.json` export or a
  `.db` session archive; no hosts are touched, no reservation gate runs, and
  no `--lab` is needed — `SOURCE` is a self-contained document, so this
  works for a hand-carried archive on a machine with no lab configured at
  all. The dashboard **auto-loads** the document the moment the page opens —
  no Import click needed — and a multi-session archive gets a session
  picker.

Bare `otto monitor` (neither `--live` nor a source) prints usage and exits 2;
`--live` together with a source is a mutually exclusive error, also exit 2.
See [Web dashboard](dashboard.md#web-dashboard) for what the dashboard shows and
how it gets loaded either way — including live streaming straight into an
*open* dashboard tab, watching a running `--live` session's charts grow in
real time rather than requiring a reload.

See {doc}`../../architecture/subsystems/monitoring` for how collection,
sessions, the `format:1` producer, and dashboard hydration fit together.

## `otto monitor --help`

```{raw} html
:file: ../../_static/generated/termynal/help-monitor.html
```

## Synopsis

```text
otto monitor --live [OPTIONS]
otto monitor <SOURCE> [--duration SECONDS] [--no-dashboard] [--export PATH]
```

## Options

| Option | Default | Description |
| ------ | ------- | ----------- |
| `--live` | off | Collect from lab hosts (explicit opt-in; reservation-gated) |
| `--hosts REGEX` | all hosts | Regex FULLY matched against host IDs (`re.fullmatch`) — `sensor` does not select `sensor-1`; write `sensor.*`. Matching nothing is a loud error, not an empty run |
| `--interval, -i SECS` | `5.0` | Collection interval (minimum 1.0) |
| `--db PATH` | | Persist this `--live` run as a session in a SQLite archive; reusing a path appends another session |
| `--label TEXT` | | Human-readable label stored with this session |
| `--note TEXT` | | Free-form note stored with this session (shown as the dashboard's session-picker tooltip) |
| `--duration SECONDS` | until stopped | End the run by itself after this many seconds, live or reviewing (above 0, at most one year) |
| `--no-dashboard` | off | Serve no dashboard. A live run ends at `--duration`, when stopped, or when collection dies (exit 1); a review loads (and converts) and returns |
| `--export PATH` | | Write the `format:1` JSON document ({doc}`export-format`) when a live run ends, or converted from a `SOURCE` |
| `SOURCE` (argument) | | Review a saved `.json` export or `.db` session archive instead of collecting live |

Which hosts `--hosts` selects from, and what each of the four ways a live run
can come up empty tells you, are on {doc}`live`.
