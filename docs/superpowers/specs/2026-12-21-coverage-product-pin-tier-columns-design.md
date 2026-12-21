# Coverage report: a bare product pin fills the per-tier columns — Design

**Date:** 2026-12-21
**Issue:** #2294
**Status:** approved by Chris, 2026-12-21 ("Both pages"; branches stay out, filed as #2297)

## Intent

Under a bare product pin (a product, no context), the coverage report today
shows `—` in every per-tier column on the directory page and `·` in every
per-tier hit cell on the file page. `docs/cli/cov/report.md` documents this as
deliberate: a product spans tiers, so it has no tier colour to lend. Since
#2292 the report holds what is needed to fill those columns: each tree node's
`product_tier_sets`, and per line the run map (contexts on) or the product map
(contexts off). Chris wants the product's own per-tier numbers shown on both
pages.

## Goals

- **Directory page (tree rows and the stats card):** under a bare product pin,
  each tier column shows that product's line coverage in that tier, out of the
  node's line total. It reads the product's tier-set map (`scopeTreeSets`),
  which is the same rule a single-tier context already follows for its own
  tier.
- **File page:** each per-tier hit cell shows the hits that tier's runs of the
  product made on the line.
  - With contexts on, it reads the line's run map over the product's member
    runs.
  - With contexts off, it reads the line's `product[P]` map.
- **A tier where the product has no runs** still reads `—` (tree) and `·`
  (file page). A tier where it has runs but hit nothing reads 0.
- **A tier left out by the tier pin** keeps its real figure, marked excluded,
  as for contexts today.

## Unchanged

- Rows tint neutral under a bare product pin: a product has no single tier
  colour.
- The summary ("ctx") row, ticket pins and their composition, and the context
  and context-with-product scopes.
- Branches. They are not tracked per run, so their columns keep reading `—`
  under a product pin. Per-run and per-product branch credit is #2297.

## Constraints

- **ONE DECISION, ONE PLACE.** One helper gives a line's per-tier hits for a
  scope, choosing the run map or the product fold the way `readsProductFold`
  already decides. `lineInScope` and the file-page cells
  (`tierEntriesFocused`) both use it, so "is the line hit" and "how many hits
  per tier" cannot disagree. On the tree side, `rowCounts` keeps one rule for
  a scope's tier columns.
- **"The product has runs in this tier"** is decided from the scope's member
  runs (before tier narrowing), in one place.
- **Docs:** the `docs/cli/cov/report.md` paragraph that says a bare product
  pin reads `—`, and its screenshot `coverage-product-focus.png`, are
  rewritten and regenerated. Example output must be real.

## Approaches

1. **Both pages (chosen).** Consistent: the tree and the file page show the
   same per-tier evidence.
2. File page only: rejected, because the pages would disagree.
3. Keep the documented rule: rejected by Chris.
