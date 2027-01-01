# Findability tasks

The findability study's task set (docs/contributing.md, "Measuring
findability"), one file per docs area. A task lives in the file of the area its
**first** answer page is in:

| File | First answer page in |
|---|---|
| `start.toml` | a top-level page, such as `installation`, `overview` or `tasks` |
| `setup.toml` | `setup/` |
| `configuration.toml` | `configuration/` |
| `cli.toml` | `cli/` |
| `extend.toml` | `extend/` |
| `architecture.toml` | `architecture/` |
| `use.toml` | `use/` (create it with its first task) |

Splitting by area keeps two pull requests that each add a task from
conflicting, unless both add to the same area (#1599). `scripts/findability.py`
reads every `*.toml` here as one set. A task id is unique across all the files.

Each task is a reader's real question, in the reader's words, never in the
docs' own terms: a reader who already knew a page's title would not need to
search. `answers` lists the pages that answer it outright, as site paths
without `.html`; reaching any one of them counts as found. `source` says where
the task came from: a user's issue, the naive-reader walk (#594), or the reader
checks run on #1429's lead lines, whose tasks were written as a newcomer would
ask them. The last kind are not users' own reports.

Keep the set fixed between runs: a study compares runs of the same tasks. A new
task goes in its area's file, and its first run is its own baseline.
