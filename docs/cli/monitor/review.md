# Reviewing a capture

*Reference.*

Open a saved capture, a `.db` archive or a `.json` export, in the dashboard
without touching any host. To collect a new capture, see {doc}`live`.

The positional `<SOURCE>` argument serves a previously captured run without
touching any hosts — no reservation gate, no collection, and no `--lab`:

```bash
otto monitor metrics.db
otto monitor metrics.json
```

That last point matters for a hand-carried archive: a teammate who receives
`metrics.db` can open it with the command above on a machine with no lab
configured anywhere — `SOURCE` is a self-contained document, and review mode
never resolves, loads, or even looks for a lab.

`SOURCE` must be a `.db` session archive written by `--live --db`, or a
`.json` export — either downloaded from a running dashboard's **⋯ →
Export**, or written by `otto test --monitor` (see [Monitoring a
run](../test/index.md#monitoring-a-run)). Anything else is a fast,
clear CLI error — there is no silent partial load:

- An **unrecognized suffix**, or a `.json`/`.db` that **doesn't parse as a
  `format:1` document**, is a usage error: it exits **2** with a usage
  banner and an `Invalid value for SOURCE:` message naming what was
  expected.
- A **path that doesn't exist** also exits **2** with a usage banner — the
  argument is validated before the command body runs, so it fails the same
  way any other bad invocation does.

To read a capture without the dashboard, from a script or a SQLite client,
use a `.db` archive, whose tables and columns {ref}`monitor-headless` lists.
A `.json` document is for loading into the dashboard.

**Older captures.** A `.db`/`.json` written by an otto build before sessions
existed used a different, unversioned shape and is not readable —
`otto monitor` on one of those fails loud naming the expected format. There
is no converter; re-capture with the current build. The `GET
/api/export/json` endpoint changed to this same `format:1` shape; a script
that scraped the old shape must be updated. A `.db` archive
captured by a pre-release build of `--live --db` replays with no chart specs
and a null interval: the dashboard renders it as one ungrouped, unit-less
chart per series. Re-capture it too.

**Editing.** Both kinds of source take event edits in the dashboard: a `.db`
archive saves them into the file as you go, and a `.json` keeps them in the
running `otto monitor` only, and Export saves an edited copy. Which saves how,
the unsaved-changes marker and the warning on stop are in [Sources and
saving](dashboard.md#sources-and-saving).

