(coverage-report-thresholds)=
# Report thresholds

*Reference.*

The `[coverage.report]` cutoffs that color a report's percentages green,
yellow or red, and the floor that fails `otto cov report` when coverage is too
low. To remove lines from the measured data instead, see {doc}`exclusions`.

`otto cov report` colors every coverage percentage cell it renders —
the project summary, each tier's column, the sortable file table, and
every per-file page — against gcovr-style cutoffs: a cell at or above
`high` renders **green**, at or above `medium` renders **yellow**, and
below `medium` renders **red**. Configure the cutoffs under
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
printed, to one decimal place with an exact half rounded up, the same figure
the report's summary shows: a run that reads `75.0%` passes a floor of `75`,
and so does one at exactly 74.95% (1499 of 2000 lines), which prints as
`75.0%`. `fail_under` must fall within `0`-`100`, and it has no default: with no
floor, `otto cov report` never fails on coverage alone. The floor is otto's
total over every file and tier, the figure on the report's summary; it is
independent of `high` and `medium`. A report built with `--tier` reads no
settings, so no floor applies to it.

Only `otto cov report` judges the floor. The report `otto test --cov` writes at
the end of a run never fails a run that passed, so to gate CI on coverage, add
an `otto cov report` step over the run's output directory after the tests.
