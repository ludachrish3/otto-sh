(coverage-report-thresholds)=
# Report thresholds

*Reference.*

The `[coverage.report]` cutoffs that color a report's percentages green,
yellow or red, and the floor that fails `otto cov report` when coverage is too
low. To remove lines from the measured data instead, see {doc}`exclusions`.

`otto cov report` colors the coverage percentages of the stats card (every
row, on every page), the directory tree's Line and Branch columns, the Runs
page's per-context contribution and the tickets page's line percentage against
gcovr-style cutoffs. The directory tree's per-tier columns are plain. A cell
at or above `high` renders **green**, at or above `medium` renders
**yellow**, and below `medium` renders **red**. Configure the cutoffs under
`[coverage.report]`:

```toml
[coverage.report]
high = 80
medium = 70
```

| Field | Meaning | Default |
|-------|---------|---------|
| `high` | Percentage at or above which a cell renders green | `80` |
| `medium` | Percentage at or above which a cell renders yellow; below it renders red | `70` |
| `fail_under` | Percentage below which `otto cov report` exits 1 ([below](#coverage-fail-under)) | none |
| `contexts` | Record the per-run breakdown: `false` drops it ([below](#coverage-report-breakdown)) | `true` |
| `products` | Record the per-product breakdown: `false` drops it ([below](#coverage-report-breakdown)) | `true` |

Both values must fall within `0`-`100`, and `medium` must not exceed
`high` — an inverted or out-of-range `[coverage.report]` block is a
settings error, rejected at parse time rather than at report time.
A project with no `[coverage.report]` section gets the defaults shown
above, and no floor. This is distinct from the
per-tier {ref}`legend colors <coverage-colors>`, which color source
lines and table columns by which tier covered them, not by
percentage.

(coverage-fail-under)=
## Failing a run below a floor

The cutoffs only color cells. To make a CI job fail when coverage drops, set a
floor:

```toml
[coverage.report]
fail_under = 75
```

When the overall line coverage that `otto cov report` prints is below
`fail_under`, the command exits 1 with:

```text
coverage 72.0% is below the floor of 75% ([coverage.report] fail_under)
```

The report is written first, so CI can still keep it. The total is judged as
printed, to one decimal place: a run that reads `75.0%` passes a floor of
`75`. `fail_under` must fall within `0`-`100`, and it has no default: with no
floor, `otto cov report` never fails on coverage alone. The floor is otto's
total over every file and tier, the figure on the report's summary; it is
independent of `high` and `medium`. A report built with `--tier` reads no
settings, so no floor applies to it.

Only `otto cov report` judges the floor. The report `otto test --cov` writes at
the end of a run never fails a run that passed, so to gate CI on coverage, add
an `otto cov report` step over the run's output directory after the tests.

(coverage-report-breakdown)=
## Very large projects: leave a breakdown out

By default a report breaks line and branch hits down by tier, by run and by
product. Runs with the same label form one *context*. The per-run breakdown
grows with the number of captures and the lines and branches each one hit, so
on a very large project it can make the report slow to build or to open. Two
switches leave a breakdown out:

```toml
[coverage.report]
contexts = false   # no per-run breakdown
products = false   # no per-product breakdown
```

`otto cov report --no-contexts` and `--no-products` do the same for one
invocation, and `--contexts` and `--products` turn a breakdown back on. A flag
wins over the setting; an omitted flag uses the setting. A report built with
`--tier` reads no settings, so only the flags apply to it
({ref}`the --tier escape hatch <coverage-tier-name-path>`). Both switches are
`true` or `false`, nothing else.

| Switch off | What the report drops | What stays |
|------------|-----------------------|------------|
| `contexts` | Each line's and each branch's live-run detail, so the live runs leave the file page's run drilldown; the host and context filter; each context's **Line** and **Branch** contribution figures on the Runs page, where both rows read `not recorded`. The combined host-and-product breakdown goes too. | Every run still listed on the Runs page; each line's stale-run chips (which capture to re-verify); the product filter. |
| `products` | The product filter. The combined host-and-product breakdown goes too. | The run breakdown and the host and context filter. |

Both off leaves totals, tiers and the Runs page's run list. Neither switch changes anything else:
totals, each tier's line and branch counts, the Tiers pin, precedence, colors,
thresholds, the stale, aging and excluded flags, and the Runs page's list of
runs are the same either way. The one reading that differs is the Runs page's
validity badge: with `contexts` off it reads `not recorded`, never ok or stale,
because which run a revocation hit is part of the per-run breakdown. A capture
past `max_age` still shows aging there, since each run records that itself.
Collection is untouched too: captures stay the durable record, written per run
either way, and the switches act only when the report is built
({doc}`store` documents what the store holds).

Turn `contexts` off when the report is too big to build or open and you do not
need to filter by host or run. Turn `products` off when you do not need to
filter by product. Leave both on otherwise: they are the default for a reason.
With `contexts` on, the product breakdown adds no data per line or branch: the
product filter reads their run detail. Only with `contexts` off does each line
and each branch carry its own small per-product count, so the product filter
keeps working.

A report built with `--no-contexts` says so in its data. With one tracefile
tier, for instance:

```console
$ otto -l my_lab cov report --tier unit=t.info --no-contexts
```

writes `cov_data/index.js` with this entry:

```text
"breakdown": {"contexts": false, "products": true}
```

and each line in the file's chunk under `cov_data/files/` carries its per-tier
hits and no `run` map:

```text
"lines": {"1": {"hits": {"unit": 3}, "branches": [], "state": null}, "2": {"hits": {"unit": 0}, "branches": [], "state": null}, "3": {"hits": {"unit": 1}, "branches": [], "state": null}}
```
