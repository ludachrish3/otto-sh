(coverage-report-thresholds)=
# Report thresholds

*Reference.*

Set the `[coverage.report]` cutoffs that color a report's percentages green,
yellow or red, and the floor that fails `otto cov report` when coverage is too
low. To remove lines from the measured data instead, see {doc}`exclusions`.

## Color cutoffs

`otto cov report` colors every coverage percentage it shows (the project
summary, each tier's column, the sortable file table and every file page)
against two cutoffs, in the style of `gcovr`:

- at or above `high`: **green**;
- at or above `medium`, below `high`: **yellow**;
- below `medium`: **red**.

Set them under `[coverage.report]` in `.otto/settings.toml`:

```toml
[coverage.report]
high = 90
medium = 75
```

With these values a file at 92.4 % renders green, one at 80 % yellow and one
at 60 % red.

| Field | Type | Meaning | Default |
| --- | --- | --- | --- |
| `high` | number, `0` to `100` | Percentage at or above which a cell renders green. | `80` |
| `medium` | number, `0` to `100` | Percentage at or above which a cell renders yellow; below it, red. | `70` |
| `fail_under` | number, `0` to `100` | Percentage below which `otto cov report` exits `1` ({ref}`below <coverage-fail-under>`). | none |

Every value must lie between `0` and `100`, and `medium` must not exceed
`high`. otto checks the table when settings load, so an inverted or
out-of-range block stops every command, not just the report. With
`high = 90` and `medium = 95`:

```console
$ otto --lab example_lab cov report --dir ./cov_report
warning: project root /home/me/proj: failed to load .otto/settings.toml: coverage.report: Value error, [coverage.report] medium (95.0) must not exceed high (90.0) [type=value_error]
Cannot run commands while a project fails to load (see warnings above).
```

A project with no `[coverage.report]` table gets the defaults, and no floor.
A report built from tracefiles with `--tier NAME=PATH` reads no settings, so
it always uses the defaults.

These cutoffs color percentages. They are separate from the
{ref}`tier and state colors <coverage-colors>`, which color source lines and
table columns by which tier covered them.

(coverage-fail-under)=
## Failing a run below a floor

The cutoffs only color cells. To make a CI job fail when coverage drops, set
a floor:

```toml
[coverage.report]
fail_under = 80
```

When the overall line coverage that `otto cov report` prints is below
`fail_under`, the command writes the report as usual and then exits `1`:

```console
$ otto --lab example_lab cov report --dir ./cov_report
INFO     === Rendering coverage report ===
INFO     Report written to /home/me/proj/cov_report/index.html
INFO     Done. Report: /home/me/proj/cov_report/index.html
INFO     Sources: manual — 1 manual capture(s)
INFO     Coverage: 75.0% overall (1 files)
INFO     Report: /home/me/proj/cov_report/index.html
ERROR    coverage 75.0% is below the floor of 80% ([coverage.report] fail_under)
```

The rules:

- **The report is written first.** Every output, `--tickets-json` included,
  exists before the floor is checked, so CI can still publish the report of
  a run it fails.
- **The total is judged as printed**, rounded half up to one decimal place.
  A run that reads `80.0%` passes a floor of `80`, even when the exact figure
  is 79.96 %.
- **It is the overall line coverage**: otto's total over every file and
  tier, the figure on the report's summary. Branch coverage and per-file
  figures play no part, and the floor is independent of `high` and
  `medium`.
- **It has no default.** With no `fail_under`, `otto cov report` never fails
  on coverage alone.
- **`--tier` reports ignore it**, because they read no settings.

### Gate CI on coverage

Only `otto cov report` checks the floor. The report that `otto test
--cov-report` writes at the end of a run never fails a run whose tests
passed. To gate a pipeline on coverage, add an `otto cov report` step over
the run's output directory after the tests:

```console
$ otto --lab nightly test --cov --cov-dir ./run TestMyDevice
$ otto --lab nightly cov report ./run --dir ./cov_report --overwrite-dir
```

The second command exits `1` when coverage is below the floor, failing the
job, and the report in `./cov_report` is still there to publish.

## See also

- {doc}`report`: the report these settings color.
- {doc}`exclusions`: remove lines from the measured data.
- {doc}`during-tests`: `--cov-dir` and `--cov-report` on `otto test`.
