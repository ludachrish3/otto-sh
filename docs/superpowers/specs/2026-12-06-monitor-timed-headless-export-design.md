# `otto monitor`: timed and headless runs, and a JSON export (#682)

**Status:** approved by Chris, 2026-12-06. Reviewed by Astra and Fable (two rounds each).

## Why

Two naive-user docs studies (#594, rounds 1 and 2; round 2 hit it in all 10 trials)
found that a script cannot run `otto monitor --live` unattended. Every agent wrapped
it in `timeout`, then read the SQLite `--db` by hand, guessing at its schema.

Success: a CI job captures for a fixed time without a browser and reads the result
from a documented file:

```bash
otto --lab my_lab monitor --live --duration 600 --no-dashboard --export run.json
```

## Goals

- `--duration SECONDS` ends the whole run.
- `--dashboard/--no-dashboard` makes the dashboard optional.
- `--export PATH` writes the documented JSON document, from a live run or from a
  saved capture.

## Non-goals

- No change to `otto test --monitor*`.
- A listing of the series a capture holds is a follow-up issue.
- No change to the format:1 schema.
- Live-only flags given with a review source stay silently ignored, as today. Refusing
  them is a follow-up issue.

## Anti-goals

- A flag whose meaning depends on another flag. Every flag is valid on its own.
- A timed run that exits 0 after a failure.
- An export that destroys the archive or the source it was asked to read.

## Decisions (Chris)

1. **`--dashboard/--no-dashboard`**: one switch, default on. `--dashboard` restates the
   default.
2. **`--duration SECONDS`**: default unlimited. When it runs out, everything stops:
   collection ends, the session's end is stamped, the archive closes, the dashboard
   shuts down and otto exits.
3. **Results**: keep `--db` (SQLite) and add `--export PATH` (format:1 JSON). On `--live`
   it is written when the run ends. With a review source it converts that file:
   `otto monitor metrics.db --export out.json --no-dashboard`.
4. **No refusal for a run that keeps nothing.** Every flag is independently valid.
5. **A long live export is complete when `--db` is given**: the export is read from the
   archive. Without `--db` it comes from memory, which holds at most 50,000 points per
   series (`otto.monitor.store`), and the docs and the end line say so.
6. **format:1 is a published contract.** The user docs gain a field reference and a
   stability statement. `review.md`'s "a `.json` is for loading into the dashboard" goes.
7. **Warn at start when a headless live run keeps nothing** (no `--db`, no `--export`).
   A warning, not a refusal.
8. **Warn when the run would outlast the user's reservation.** When a reservation
   backend is configured, `--duration` is given, and a booking the run needs ends before
   the run's planned end, log a warning once, after the gate passes and before
   collection starts. Never refuse: the user may extend the booking outside otto once
   they see the warning.

## Approaches considered

- **Dashboard and timing.** Considered: always serve; `--duration` implies headless; a
  separate switch. Chris chose the separate switch, so timing and headless are
  independent.
- **Where the duration lives.** Considered: the collector's existing
  `MetricCollector.run(duration=)`; one external deadline. The external deadline is
  chosen. The collector's loop checks a wall clock between batches, can overrun by a
  bucket's work and sleep, and cannot bound a review dashboard. It stays unset by this
  feature.
- **Results.** Considered: one `--output` dispatched by suffix (like
  `otto test --monitor-output`); `--db` plus `--export`. Chris chose the second, because a
  run can want both outputs at once.

## Design

### Flags (`src/otto/cli/monitor.py`)

| Flag | Type | Default | Help |
| --- | --- | --- | --- |
| `--duration` | float, `SECONDS` | unlimited | Stop the run after this many seconds. |
| `--dashboard/--no-dashboard` | bool | on | Serve the dashboard. |
| `--export` | path | none | Write the format:1 JSON document: when a live run ends, or converted from a review source before its dashboard starts. |

The leaf passes these to the library unchanged. `_FLAGS` gains `duration`, `dashboard`
(spelled `--no-dashboard`) and `export`. The module and command docstrings gain the
headless examples.

### Validation (library, before any file exists)

- `--duration` must be finite, greater than zero, and no larger than a bound that keeps
  `now + duration` a valid `datetime` and `timedelta` (the builder picks the bound, at
  least a year). One validator sits beside
  `validate_interval` in `otto.utils`. The library wraps it once as
  `MonitorInputError(field="duration")`, which exits 2. It is validated in every mode,
  and on a headless review it has no further effect. No unit suffixes and no `-d`.
- `--export` is refused (`MonitorInputError(field="export")`, exit 2) when it:
  - is a directory, or its parent cannot be created or written;
  - ends in `.db` (in any case): "a `.db` name reopens as an archive; use `--db` for
    SQLite";
  - is the same file as `--db` or as a `.db` review source. The check covers both the
    resolved path and an existing file's identity (`os.path.samefile`), which catches
    hard links.

  Other names are allowed, and the docs teach `.json`. The check is best effort and
  non-destructive. A later write failure is still reported.
- `MonitorInputError`'s docstring lists the new fields.

### The run (`otto.monitor.live.run_live`)

`run_live` gains three keyword-only parameters, each defaulting to today's behaviour:

```python
run_live(..., duration: float | None = None, dashboard: bool = True, export: Path | None = None)
```

- **`export`** goes to the existing `MonitorSession.build(export_path=)`. It is
  written by `finish()`, so there is no new live writer.
- **`dashboard=False`** builds no `MonitorServer` and skips `resolve_monitor_tls`: no
  port opens and no TLS is checked. As a consequence, a broken TLS declaration is not
  reported on a headless run.
- **One deadline, shared by live and review.** A small runner waits on the collection
  task and, when there is a dashboard, the serve task:
  `asyncio.wait(..., timeout=duration, return_when=FIRST_COMPLETED)`. This works on
  Python 3.10, which has no `asyncio.timeout`. The runner inspects any finished task,
  so a failure that races the expiry is not reported as success.
  - **Clock start**: when collection and serving begin, after the selection, TLS and the
    archive open. Setup and cleanup come on top of the duration, and the docs say so.
  - **At expiry**: cancel and gather the collection task, then stamp the end, finalize
    the archive and write the export (`MonitorSession.conclude()`, the first half of
    `finish()`). Then cancel serving (cancelling `serve()` runs its graceful drain), and
    `finish()` closes, as on Ctrl-C.
  - **Bounded cleanup** (Chris, 2026-12-07): the export is written before the bound is
    armed, so a finished export never turns the run into a forced exit 1. After the
    export, the rest of cleanup (stopping the dashboard, closing the archive and the
    hosts) is bounded by the lifecycle's teardown deadline. `otto.lifecycle` gains a
    non-signal stop entry that arms the same watchdog, and a forced stop logs one
    warning naming `OTTO_TEARDOWN_DEADLINE`. Monitor does not copy that state machine.
- **Exit codes**:

  | Code | When |
  | --- | --- |
  | 0 | The duration ran out, collection never died, and cleanup succeeded. |
  | 130 / 143 | A signal arrived, even after the duration ran out. |
  | 2 | An input refusal. |
  | 1 | Collection died. The export and archive are still written. |

  A headless run whose collection dies ends there. A dashboard run whose collection
  dies keeps today's behaviour while it runs: it logs and keeps serving until it
  expires or a signal arrives. It still exits 1 at the end (Chris, 2026-12-07), so no
  timed run exits 0 after a failure. A signal still wins (130/143).
- **No guaranteed sample.** A short run may hold no points: the first tick may be cut,
  and a rate needs two. The docs say so.
- **Headless output.** One start line (hosts, interval, duration, destinations). Then
  the "nothing will be kept" warning when there is neither `--db` nor `--export`. Then
  one end line naming what was written. A memory-only export also says how many points
  were dropped, if any.
- `LiveReport` gains `export: Path | None = None`.

### Reservation warning (decision 8)

**One shared decision.** "Which of the user's own needed bookings end within a window"
is today computed once, filtered to five minutes, into `ReservationReport.expiring`
(`src/otto/reservations/report.py`). The report keeps no other rows. So:

- The report gains a field holding all of the user's own needed bookings.
- It gains a method `ending_within(*, delta, now)` that reuses
  `Reservation.expires_within`. That method is inclusive (`<=`), so a booking that
  ends *at or before* the run's end warns.
- `build_report` fills `expiring` through that method with the existing
  `EXPIRY_WARNING_WINDOW`. Five minutes is never restated.
- Each resource is judged by its latest end.

**Where it lives.** `otto.monitor` may not import `otto.reservations`
(`tach.toml`). The announcer therefore sits in `src/otto/reservations/check.py`, beside
`announce_expiring`, and the CLI calls it.

**Getting the report to the warning.**

- `present_reservation_gate` and `open_live_lab` return the `ReservationGateResult`
  (today they drop it), and the monitor leaf reads `.report`.
- No second backend query: under `-R`, with no backend, or with the `none` backend
  there is no report and no warning. The docs say so.

**Scope.**

- Only for bookings with an `end`. An open-ended booking never warns.
- "Needed" means the gate's requirement, not the narrower `--hosts` selection (my call:
  one requirement decision, which the gate owns). The cost if that is wrong: an extra
  warning for a booking the run holds but does not sample.
- A backend that reports only active rows (`reservations/base.py`) can make a
  back-to-back extension look like an end. The message says "ends at", which stays true
  for the row seen.

**When the warning is computed.**

- `--duration` is validated before the warning is computed: the warning moves after
  the library's validation, or the leaf calls the same validator first.
- The planned end is the time of the warning plus the duration, worded "about". The
  clock itself starts after setup, so this is a lower bound (my call over "from
  collection start"): the warning must come before collection, while the user can still
  act. The cost if that is wrong: a booking that ends inside the setup gap is not
  warned.

**Interaction with the five-minute nudge.**

- A booking inside the five-minute window gets both the gate's nudge and this warning.
  The new line is worded around the run, not the booking.
- It does not share `_warned_expiring` and adds no module state: it is called once per
  run.

**The message.**

- It names the resource, the booking's end and the run's planned end.
- Times are compared in UTC and shown in the reader's local time, with a date when it is
  not today. One local-time formatter is shared with `_announce_expiry` and the
  holder line in `check.py`.
- It says the run will carry on past the end and suggests extending the booking.

**Placement.** It is logged once, after the gate's pass and before collection starts.
In headless output it comes before the start line.

### Review (`otto.monitor.review`)

- **`export_review(*, path, export) -> MonitorExport`** loads the source once
  (`load_review_document`) and writes the export. It needs no TLS, server or project
  composition.
- **The serve function** gains keyword-only `duration`, `dashboard` and `export`:
  - it calls `export_review` first when `export` is given;
  - it returns there when `dashboard=False` (a headless review with no export only loads
    and checks the source);
  - otherwise it serves, bounded by the same deadline runner.
- **The CLI branches before project bootstrap** for a headless review, so a conversion
  needs no projects. This rests on the shared preamble: if a broken ambient project
  still blocks it, that is stated in the docs, not worked around.
- **A JSON source is normalised.** Re-exporting a `.json` drops unknown and null fields,
  and the docs say so. An edit made in the review dashboard is not in an export written
  at start, and the existing unsaved-changes warning still fires.

### One export writer (`otto.monitor.export`)

- **`write_document(path, document)`**: `document_json`, then UTF-8 bytes, then the
  parent is created, then `otto.utils.atomic_write_bytes`. Both
  `MonitorSession.finish` and `export_review` call it.
- **`MonitorSession.finish`** gives export and archive finalisation independent
  attempts, so an export failure no longer skips the archive's `end`. A failure still
  exits non-zero, and close stays in `finally`.
- **The source of a live export** is the archive when `--db` is given (decision 5): this
  session, read back through the archive reader that review uses. Without `--db` it is
  the in-memory collector, as today.

### Docs

- **`docs/cli/monitor/live.md`, "From a script"**: rewritten around `--duration`,
  `--no-dashboard` and `--export`, and the `timeout` recipe goes. It covers:
  - exit codes;
  - when the clock starts;
  - one session per live export, against every session in a converted archive;
  - the memory cap without `--db`;
  - the reservation warning;
  - stopping an unbounded headless run with a signal.

  The SQLite table stays as the `--db` reference.
- **`docs/cli/monitor/review.md`**: the conversion, normalisation, and an export written
  before the dashboard starts.
- **A format:1 field reference** for scripts (decision 6), with a short read example over
  `sessions[].metrics[]` and a stability statement.
- **Findability tasks**:
  - "capture for 10 minutes without a browser";
  - "get the monitor data as JSON from a script";
  - "convert a .db capture to JSON".
- `src/otto/monitor/__init__.py`'s library example.

## Not breaking

New flags and keyword-only parameters all have defaults that keep today's behaviour.
`LiveReport`'s new field has a default. The API snapshot and the keyword manifests move.

## Tests the builder owes

- duration below one tick;
- expiry before server startup completes;
- a signal after expiry (exit 130, export complete);
- an export write failure with `--db` (the `end` stamp is present);
- `--export` equal to `--db`, and a hard link to it;
- a `.db` source exported onto itself;
- a `.json` source exported to itself;
- `--export x.db`;
- headless collection death (exit 1);
- headless review with no export;
- `--duration` invalid in each mode;
- no TLS and no server built in either headless mode;
- live and review driven through the one deadline runner with the same input;
- the reservation warning: fires before a booking's end, silent for an open-ended
  booking and with no backend, and sharing one window decision with the five-minute
  nudge.

## Follow-ups (GitHub issues)

- Series listing for a capture.
- Refuse live-only flags given with a review source.
