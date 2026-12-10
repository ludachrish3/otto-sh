# Reviewing a capture

*Reference.*

Open a saved capture, a `.db` archive or a `.json` export, in the dashboard
without touching any host. To collect a new capture, see {doc}`live`.

Pass the capture as the positional `SOURCE` argument:

```console
$ otto monitor metrics.db
$ otto monitor monitor.json
```

Review mode reads a local file and nothing else. It contacts no host, runs no
reservation check, collects nothing and needs no `--lab`. The dashboard loads
the capture as soon as the page opens, and a capture that holds several
sessions gets a session picker.

That matters for an archive someone hands you. A teammate who receives
`metrics.db` can open it with the command above on a machine with no lab
configured anywhere: the capture is a self-contained document, and review mode
never resolves, loads or even looks for a lab.

As in live mode, `otto monitor` prints the dashboard's URLs with their access
key, and serves until you press Ctrl+C ({doc}`serving`). `--duration SECONDS`
ends the review by itself after that many seconds. `--no-dashboard` serves
nothing; with `--export` it converts the capture to JSON and exits
({ref}`monitor-convert`).

## What you can review

`SOURCE` must be one of these:

| Capture | Written by |
| --- | --- |
| A `.db` session archive | `otto monitor --live --db PATH` ([Persisting data](live.md#persisting-data--sessions)), or `otto test --monitor-output PATH.db` |
| A `.json` export | the dashboard's **⋯ → Export** ([Saving a `.json`: export](dashboard.md#saving-a-json-export)), `otto monitor --export PATH` ({ref}`monitor-headless`, {ref}`monitor-convert`), or `otto test --monitor`, which writes `<run dir>/monitor.json` ([Monitoring a run](../test/index.md#monitoring-a-run)) |

The suffix decides how the file is read, case-insensitively. Both kinds hold
the same versioned document, otto's `format:1` monitor export, so both load
the same way. To read a capture without the dashboard, from a script or a SQLite client,
use a `.db` archive, whose tables and columns are listed under
{ref}`monitor-headless`, or convert it to JSON ({ref}`monitor-convert`).

Review a test run's monitor data:

```console
$ otto --lab my_lab test --monitor TestPerformance
$ otto monitor <xdir>/test/<timestamp>/monitor.json
```

Review one archive that several live runs added sessions to, then pick the
session in the dashboard:

```console
$ otto monitor metrics.db
```

(monitor-convert)=
## Converting a capture to JSON

`--no-dashboard` with `--export` converts a capture and exits. It starts no
server, reads no TLS settings, touches no host and needs no lab. otto still
reads each project's logging settings first, as every command does, so a
setting that fails there stops a conversion too.

```console
$ otto monitor metrics.db --no-dashboard --export metrics.json
Monitor: wrote metrics.json (3 sessions)
```

It prints one line naming the file and how many sessions it holds, as a live
run names what it wrote. The fields of the result are in {doc}`export-format`.
Without `--export`, `--no-dashboard` loads the source, which proves it reads,
and returns.

**Every session comes with it.** A converted `.db` holds every session in the
archive. An export from a live run holds only that run's session.

**A `.json` is normalised.** Converting a `.json`, onto itself or onto another
name, rewrites it in the current shape. A field otto does not know, and a
`null` field, is dropped.

**Some destinations are refused.** `--export` may not be a directory, a folder
otto cannot write to, or a name ending in `.db` in any case (use a `.json`
name). When the source is a `.db` archive, `--export` may not be that file
under another name either (a symlink or hard link to it). A `.json` source may
be converted onto itself.

With the dashboard, `--export` writes the file first and then starts the
dashboard, so an edit you make in the dashboard afterwards is not in the file.
Use **⋯ → Export** to save an edited copy.

## Errors

Anything that is not a monitor capture fails at once with a usage error and
exit code 2. There is no silent partial load:

### A path that does not exist

The argument is checked before the command runs, so it fails the way any other
bad invocation does:

```console
$ otto monitor nonexist.db
Usage: otto monitor [OPTIONS] [source]
Try 'otto monitor -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for 'source': path 'nonexist.db' does not exist.                       │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

### A suffix other than `.json` or `.db`

```console
$ otto monitor notes.txt
Usage: otto monitor [OPTIONS] [source]
Try 'otto monitor -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for SOURCE: Unsupported source 'notes.txt' (suffix '.txt'); use a      │
│ .json or .db monitor export.                                                         │
╰──────────────────────────────────────────────────────────────────────────────────────╯
```

### A file that is not a `format:1` capture

The message says what was expected and what is wrong with the file:

```console
$ otto monitor other.json
Usage: otto monitor [OPTIONS] [source]
Try 'otto monitor -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────────────╮
│ Invalid value for SOURCE: 'other.json' is not a valid format:1 monitor export: 2     │
│ validation errors for MonitorExport                                                  │
│ format                                                                               │
│   Field required [type=missing, input_value={}, input_type=dict]                     │
...
```

A `.json` document whose sessions repeat a session id, or whose event ids fall
outside the range a browser can hold exactly, is refused the same way. A `.db`
file that is not a monitor archive is refused with
`'<path>' is not a monitor database`.

### A source together with `--live`

```console
$ otto monitor --live metrics.json
--live and a review source are mutually exclusive.
```

This also exits 2.

## Captures from older otto builds

A `.db` or `.json` capture written by an otto build from before monitor
sessions existed used a different, unversioned shape, and is not readable.
`otto monitor` on one fails, saying the archive uses a pre-session schema and
that otto provides no migration. Converting to JSON does not help either:
capture again with the current build.

Scripts that read the dashboard's `GET /api/export/json` endpoint receive the
same `format:1` document as an export ({doc}`export-format`).

## Editing a capture you review

Both kinds of source take event edits in the dashboard, but they keep them
differently:

- A `.db` archive saves each edit into the file as you make it.
- A `.json` export keeps edits in the running `otto monitor` only. Export
  saves an edited copy; stopping `otto monitor` with unsaved edits loses them,
  and prints a warning such as:

  ```text
  Warning: 3 unsaved changes to monitor.json since the last export are lost.
  ```

Which source saves how, the unsaved-changes badge and switching to another
`.json` file are covered in
[Sources and saving](dashboard.md#sources-and-saving).

## See also

- {doc}`index`: every `otto monitor` option and exit code.
- {doc}`live`: collecting a new capture.
- {doc}`dashboard`: what the dashboard shows, and marking events.
- {doc}`export-format`: the fields of a `format:1` JSON export.
