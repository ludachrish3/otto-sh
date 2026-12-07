# The JSON export format

*Reference.*

The fields of the JSON document `otto monitor --export` writes, for a script that
reads it. To write one, see {ref}`monitor-headless`; to load one in the dashboard,
see {doc}`review`.

The document is `format` 1: a `format` number and a list of `sessions`. A live
export holds one session, the run that wrote it. A converted `.db` archive holds
every session in it. The dashboard's **⋯ → Export** and `otto test --monitor` write
the same shape.

```json
{
  "format": 1,
  "sessions": [
    {
      "id": "2026-12-07T10-15-00Z",
      "label": "nightly",
      "start": "2026-12-07T10:15:00Z",
      "end": "2026-12-07T10:25:00Z",
      "metrics": [
        {"timestamp": "2026-12-07T10:15:05Z", "host": "router1", "label": "cpu", "value": 12.5}
      ]
    }
  ]
}
```

## Reading it

Every point of every series, from any script that parses JSON. The order of
`metrics` is not part of the format (an export from memory groups it by series,
one from an archive by time), so sort by `timestamp` when order matters:

```python
import json

with open("run.json") as f:
    document = json.load(f)

for session in document["sessions"]:
    for point in session["metrics"]:
        print(session["id"], point["host"], point["label"], point["timestamp"], point["value"])
```

## Fields

The top level has `format` (the number `1`) and `sessions` (an array). Each
session has:

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | The session's id (its start time) |
| `label`, `note` | string | The `--label` and `--note` given at the run, when there were any |
| `start` | string | ISO-8601 timestamp |
| `end` | string | ISO-8601 timestamp. Always present in a file `otto monitor --live --export` wrote (with or without `--db`) and in an export from a `.db` archive. When the archive never stamped an end (an abandoned stop), it is the time of the last point, or `start` for a session with no points. A `.json` or a dashboard export of a still-open session may omit it |
| `lab` | object | The lab as it was at run time: `hosts`, `links` and `elements` |
| `meta` | object | How the dashboard drew the run: the collection `interval`, the `charts` and the `tabs` |
| `metrics` | array | The points, below |
| `events` | array | The event markers: `id` (integer), `timestamp`, `end_timestamp` for a span, `label`, `source`, `color` and `dash` |
| `log_events` | array | Rows of a log-event table: `timestamp`, `host`, `tab` and `fields`, an object of strings |
| `chart_map` | object | Which chart each series label belongs to |
| `tunnels` | array; `age_seconds` may be absent | The tunnels last seen, each with `id`, `protocol`, `service_port`, `hops` (host ids, entry first), `status` (`ok`, `degraded` or `uncertain`), `carriers_present`, `carriers_expected` and `age_seconds` |
| `observed_at` | string | When a live dashboard last saw the session. Only the dashboard's **⋯ → Export** of a live session writes it, never `--export` |

Each entry of `metrics` is one point:

| Field | Type | Meaning |
| --- | --- | --- |
| `timestamp` | string | ISO-8601 time of the sample, with a UTC offset |
| `host` | string | The host id the series belongs to (empty in a very old capture) |
| `label` | string | The series name the dashboard shows |
| `value` | number | The sample |
| `meta` | object | Hover details a parser attached. Absent when there are none, and in every export read from a `.db` archive (a live run with `--db`, or a converted `.db`): the archive does not store them |
| `source` | string | The id of the management host that reported the series, when it was not the host itself. Absent otherwise |

Metric names and units are in {doc}`metrics`.

## What stays the same

The `format` 1 fields are a published contract. A later otto may add optional
fields, so read only the ones you need and ignore the rest. A field that exists
today keeps its meaning for as long as `format` is `1`. A change to a field's
meaning, or removing one, comes with `format` 2, and otto refuses a document of a
format it does not know instead of reading it partly.
