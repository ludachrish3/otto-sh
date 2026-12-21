# Coverage report: a contexts switch and a products switch — Design

**Date:** 2026-12-21
**Issue:** #2292 (0.24.0, P1 - Medium)
**Status:** approved by Chris, 2026-12-21

## Intent

By default the coverage report breaks every line's hits down three ways: by
tier, by run (a *context*, in the spirit of coverage.py's dynamic contexts), and
by product. The per-run breakdown grows with captures × hit lines
(2026-07-09-coverage-run-contexts-design.md, §5). On a very large project that is
too much data to build and serve. The project needs a way to turn off the run
breakdown and, separately, the product breakdown, and keep a report of totals
and tiers. Both stay on by default.

## Goals

- Two independent switches, each set in the settings file and on the command
  line. The CLI flag wins.

  | Setting (`[coverage.report]`) | CLI (`otto cov report`) | Off drops |
  |---|---|---|
  | `contexts = true` | `--contexts / --no-contexts` | Everything per run: the per-line `run` map and the file page's run drilldown, the host scope filter (`ctx_tier_sets`), and the Runs page's per-run contributions (`run_contrib`). |
  | `products = true` | `--products / --no-products` | The per-product breakdown: the product scope filter (`product_tier_sets`). |

  `ctx_product_tier_sets`, the combined host-and-product breakdown, needs both
  switches on.
- **Contexts off, products on.** The loaders do not record per-line run hits.
  Each line's hits are folded into per-product, per-tier counts as they load,
  the same way they are folded into tiers. Memory and report size grow with
  tiers × products, not with runs, and the product filter keeps working.
- **Both on (the default).** No line carries per-product counts, in memory,
  in `store.json` or in the report: its run map already names each product's
  hits. A line's products are folded from it when read
  (`CoverageStore.product_hits`, the one read, through the same fold
  `credit_run` uses), and the product filter reads it. The default report is
  no bigger, and holds no more in memory, than before the switches.
- **Products off.** No per-product counts are built.
- **Both off.** The report holds totals and tiers only.

## Unchanged with either switch off

- Totals, per-tier line and branch counts, the Tiers pin, precedence and
  colours.
- Manual-tier validity: `max_age` and the stale/aging states.
- **Per-line stale run ids (`stale_run`)**, by Chris's ruling of 2026-12-21. The
  validity pass records them without reading run hits, so "which capture to
  re-verify" still works.
- The runs table on the Runs page, which still lists every run, and each
  run's own `aging` flag.

With `contexts` off, the Runs page's validity badge reads "not recorded": a
context's ok/stale reading comes from the per-run rollup, which is not
recorded.

A store merges a file record only when it keeps everything the record
holds: a line keeps its products in its run map or in its own map depending
on the breakdown, so `merge_file` judges the record by its lines and refuses
one holding per-run hits the store does not record, or a per-line product map
it does not keep.

## Non-goals

- Dropping tiers. Their cost is bounded by the number of tiers, and
  precedence, the Tiers pin, stats and validity depend on them.
- Collection. Captures stay the durable record and are written per run either
  way; the switches act only when the report is built.

## Constraints

- **ONE DECISION, ONE PLACE.** One resolver turns settings plus CLI overrides
  into the report's breakdown choice. Both `otto cov report` and the library
  entry point call it, and one test drives both directions through it.
- **The frontend is told, never left to guess.** The index payload says which
  breakdowns were recorded. The frontend hides a missing drilldown column and
  missing filter pickers, and says "not recorded" where contributions or the
  validity badge would be, instead of showing zeros or an unbacked OK.
- If the payload's shape changes, `OTTO_COV_DATA_FORMAT` (Python) and
  `EXPECTED_DATA_FORMAT` (TypeScript) go up together.
- A setting is documented where `[coverage.report]` is documented, and the
  flag on the `otto cov report` page. Each says when to turn it off.

## Evidence the PR carries

- Report size and peak memory on a fixture with many captures, for each of the
  four switch combinations.
- With either switch off, per-line totals and per-tier line and branch counts
  are identical to the report with both on.

## Approaches

1. **Off removes everything per run (chosen for `contexts`).** Biggest saving:
   nothing per run is built.
2. **Keep products by folding at load time (chosen, as its own switch).** A
   second fold beside the tier fold, in the shared insertion paths
   (`merge/tracefile.py`, `validity._insert_lines`), never a third copy.
3. **Drop only the drilldown maps.** Rejected: per-host stats on every tree node
   would still grow with the number of hosts.

## Left to the builder

- Where exactly the per-product counts live on `LineRecord` (and on branches,
  if the product filter covers branches today). Match today's
  `product_tier_sets` semantics exactly.
- Whether the data-format bump is needed. It is needed if any consumer would
  misread the new payload.
