(coverage-store-json)=
# The coverage store (`store.json`)

*Reference.*

The fields of `store.json`, the versioned coverage store that `otto cov report`
writes beside every report for other tools to read. For the stable per-ticket
export instead, see {ref}`coverage-tickets-json`.

## What it is

`store.json` holds everything the report shows: every file's per-line and
per-branch hits by tier, validity states, the run table, tickets, overrides,
colors and thresholds. Use it to build your own tooling on top of a report
(a dashboard, a custom check, another viewer) without running otto's
pipeline. It sits at the top of the report directory:

```text
cov_report/
├── index.html
└── store.json
```

You can load it with otto's own reader:

```python
from pathlib import Path

from otto.coverage import CoverageStore

store = CoverageStore.load(path=Path("cov_report/store.json"))
print(f"{store.overall_pct():.1f}% overall over {store.file_count()} files")
print(f"manual tier alone: {store.overall_pct(tier='manual'):.1f}%")
```

Or read it as plain JSON from any language.

## Versioning

Every file carries a top-level `"format"` key. otto writes version `9` and
reads version `9` only. A file whose `"format"` is missing, of the wrong type,
or any other version is refused with a `ValueError` naming the versions and
telling you to regenerate it:

```text
ValueError: coverage store format v9 required; found v8 — regenerate with otto cov get/report
```

There is no migration: `store.json` is cheap to regenerate from the run
directories and the manual store, so delete and regenerate it. The committed
manual captures it is built from are not affected; they have their own
format ({doc}`get`).

The store's shape follows otto's report. A change of shape raises the version,
and dropping the old version from what otto reads and writes is a breaking
change, announced like any other. `tickets.json` (`--tickets-json`,
`--cov-tickets-json`) is the export built for tools otto does not control, and
has its own version counter ({ref}`coverage-tickets-json`).

## An example

This store comes from a project with two tiers, `system` and `manual`, and
one committed manual capture of `src/add.c`; it is abridged to one file and
two lines:

```json
{
  "format": 9,
  "tier_order": ["system", "manual"],
  "tier_colors": {"system": "green", "manual": "orange"},
  "thresholds": {"high": 90.0, "medium": 75.0},
  "stat_types": ["line", "branch", "decision"],
  "runs": [
    {
      "id": 0,
      "tier": "manual",
      "label": "example-device/adder",
      "source": "manual",
      "board": "example-device",
      "host": "example-device",
      "product": "adder",
      "run_dir": "",
      "labs": ["example_lab"],
      "captured_at": "2026-12-07T09:00:00Z",
      "tester": {"name": "ryan", "email": "ryan@example.com"},
      "ticket": "PROJ-101",
      "note": "exercised add() by hand",
      "base_commit": "4799f3f8d69b3d3604e82e50199efa2d807bbbc6",
      "dirty_remap": false,
      "aging": false
    }
  ],
  "tickets": {"PROJ-101": {"id": "PROJ-101", "url": "https://jira.example.com/browse/PROJ-101", "commits": ["4bfc85ea4b8f..."]}},
  "files": [
    {
      "path": "/home/me/proj/src/add.c",
      "excluded_lines": [],
      "branch_excluded_lines": [],
      "functions": [],
      "lines": {
        "3": {
          "hits": {"manual": 3},
          "branches": [
            {"block": 0, "branch": 0, "hits": {"manual": 2}, "reachable": {"manual": true}},
            {"block": 0, "branch": 1, "hits": {}, "reachable": {"manual": true}}
          ],
          "state": null,
          "run": {"0": 3},
          "ticket": ["PROJ-101"]
        },
        "5": {"hits": {"manual": 0}, "branches": [], "state": null, "ticket": ["PROJ-101"]}
      }
    }
  ],
  "overrides": [],
  "overrides_file_active": false
}
```

## Top-level keys

The store has exactly ten top-level keys:

| Key | Contents |
| --- | --- |
| `format` | The version stamp, `9`. |
| `tier_order` | The tier precedence list, highest first. Drives the column order and the row coloring. |
| `tier_colors` | Tier name to color string, from each tier's `color` or its kind's default. |
| `thresholds` | `{"high", "medium"}` from `[coverage.report]`: the color cutoffs ({doc}`thresholds`). |
| `stat_types` | The statistics vocabulary, `["line", "branch", "decision"]`. `decision` is declared but nothing produces it yet, so show "no decision data" rather than assume every declared type carries values. |
| `runs` | The run table, one record per capture, unit view or tracefile; a record's `id` is its index here ({ref}`below <coverage-store-runs>`). |
| `tickets` | Ticket id to a record of `id`, `url` (`null` when `[coverage.tickets]` sets no `url`) and `commits`, the commits that named it. Empty without `[coverage.tickets]`. |
| `files` | One record per source file ({ref}`below <coverage-store-files>`). |
| `overrides` | The asserted-coverage entries loaded from the override file ({ref}`coverage-overrides`): `id`, `tier`, `key` (`ticket:PROJ-412` or `commit:<full sha>`), `reason` and `as_of` (`null` for a commit entry). Per-line `asserted` lists point at these ids, so a reason is stored once. |
| `overrides_file_active` | `true` whenever an override file is configured and loaded, even when it holds no asserted entries (a file with only `[[reattribute]]` entries, or whose entries are all spent). `tickets.json`'s `overrides_active` reads this flag. |

(coverage-store-runs)=
## Run records

| Field | Contents |
| --- | --- |
| `id` | The run's index in `runs`. |
| `tier` | The tier this run credits. |
| `label` | The run's identity: what a line's runs list shows, how the report groups a context, and what `?ctx=` pins. `<host_id>/<product>` for a run on a host (the id `otto monitor` and `otto test` print), `<tier>/<product>` for a unit view, and the tier alone for a `--tier` tracefile. otto builds it; no input names its own. |
| `source` | Where the run came from: `run` (an end-to-end capture from a run directory's `cov/`), `manual` (a committed manual capture), `unit` (a unit view) or `tracefile` (a `--tier` tracefile). |
| `run_dir` | The run directory a `run` capture came from; `""` for every other source. |
| `board`, `host` | The capture's board id and host. Every end-to-end and manual run has a host; it is `""` only for a run with no single host behind it (a unit view, a tracefile). |
| `product` | The product the capture was produced from; `""` for a tracefile. |
| `labs`, `captured_at`, `tester`, `ticket`, `note`, `base_commit`, `dirty_remap` | Capture provenance, copied from `capture.json` ({doc}`get`). |
| `aging` | Computed at report time: `true` when the validity pass found a manual capture older than its tier's `max_age` ({ref}`coverage-validity`). |

A newer manual capture of the same tier, host and product supersedes the older
one ({ref}`coverage-supersede`), so the older one leaves no run.

When loading, otto rebuilds each run's label and refuses a run whose stored
label differs, naming the run id, and a run whose `source` is not one of the
four above.

`source` and `run_dir` are what the report's `Sources:` log line counts
({doc}`report`): per tier, its end-to-end captures and the distinct run
directories they came from, its manual captures, unit views and tracefiles. A
superseded or duplicate capture and a missing tracefile leave no run, so they
are never counted.

(coverage-store-files)=
## File and line records

Each file record has:

| Field | Contents |
| --- | --- |
| `path` | The file's absolute path on the machine that built the report. (`tickets.json` uses project-relative paths instead.) |
| `lines` | Line number to line record (below). |
| `excluded_lines` | The line numbers the exclusion rules removed from `lines` ({doc}`exclusions`). |
| `branch_excluded_lines` | Lines whose branches were removed while the line itself still counts. |
| `functions` | The functions the compiler reported, sorted by start line: `{name, start_line, end_line, hits}`, with `hits` mapping tier name to call count and `end_line` `null` when the compiler did not report one. |

Each line record under `lines` has:

| Field | Contents |
| --- | --- |
| `hits` | Tier name to execution count. |
| `branches` | One entry per `(block, branch)` on the line, each with its own per-tier `hits` and per-tier `reachable` flag. |
| `state` | `"stale"`, `"aging"` or `null`, set by the manual validity pass ({ref}`coverage-validity`). |
| `run` | Run id to hit count, only for runs that executed the line. |
| `stale_run` | Ids of runs whose evidence for this line was revoked. |
| `ticket` | The ticket ids named by the commit that last touched the line. A **list**, because a commit may name several tickets and each of them owns the line ({ref}`coverage-tickets-overlap`). |
| `asserted` | Tier name to the `overrides` ids that assert this line in that tier. Present **only while the tier's sole hits come from overrides**: a real run covering the line clears it. |

`run`, `stale_run`, `ticket` and `asserted` are left out of a line entirely
when empty, rather than written as `null`, `[]` or `{}`. In the example
above, line 5 was never hit, so it has no `run`.

Only `[coverage.tickets]` fills `ticket` and the `tickets` table. A report
without it still writes the full shape, with an empty `tickets` table and no
`ticket` on any line, and its coverage numbers are identical either way:
attribution labels lines and never changes what counts as covered.

## Per-host and per-product views are derived

The store keeps no per-line host data. One capture is exactly one host, one
product and one run, so grouping a line's `run` map by each run's `host` (or
`product`) gives per-host and per-product line counts without a stored table
for either. The report's runs page does exactly that.

```python
import json
from collections import Counter

store = json.load(open("cov_report/store.json"))
host_of = {run["id"]: run["host"] for run in store["runs"]}
lines_hit = Counter()
for record in store["files"]:
    for line in record["lines"].values():
        for run_id in line.get("run", {}):
            lines_hit[host_of[int(run_id)]] += 1
print(lines_hit.most_common())
```

Every end-to-end and manual run comes from one capture for one host and
product, so there is always a host to group by. A unit view or a tracefile
names no host and drops out of the per-host view.

## See also

- {doc}`report`: the report this store backs.
- {ref}`coverage-tickets-json`: the stable per-ticket export.
- {doc}`../../architecture/subsystems/coverage/index`: how the store is built.
