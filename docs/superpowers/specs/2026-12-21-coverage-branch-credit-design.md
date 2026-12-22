# Coverage report: branches credited to runs and products — Design

**Date:** 2026-12-21
**Issues:** #2298 (part 1), #2297 (part 2). One pull request, one commit each.
**Status:** approved by Chris 2026-12-21, including the 30% size limit and
dropping `store.json` formats 9 and 10. Design reviewed by Astra and Fable.

## Intent

The report credits lines to runs, so a context pin or a product pin narrows
every line figure. Branches carry only per-tier counts, so under either pin the
branch figures are blank, and the file page's branch pills ignore the pin. A
person asking "what did this product's tests prove?" gets half an answer.
Line-only was a first-version scope decision
(`2026-07-09-coverage-run-contexts-design.md`, decision 4), not a limit: every
load path has the run in hand when it adds a branch.

## Part 1: the file page's card shows a pinned product per tier (#2298)

- With a product pinned and no context (`isBareProduct`), the file page's
  stats card (`focusedFileRow`) leads with one row per tier, then the
  product's summary row, as `focusedTreeRow` does on the directory page.
- A tier's count is the number of the file's lines the product hit in that
  tier, read through `lineTierHits` over the scope's member runs. A tier the
  Tiers picker leaves out keeps its real figure and dims. A tier the product
  has no runs in reads "no data".
- For the same file and pins, the card and the file's row in the directory
  tree show the same per-tier Line %, with run contexts recorded and without.
  One test compares the two.
- Contexts, a context pinned with a product, and tickets keep their card.

## Part 2: branch credit per run and product (#2297)

### What a person sees

| Place | Today | After |
|---|---|---|
| Directory page and Runs page: Branch %, and the card's Branch column, under a context, a product, or both | blank | that scope's branches, in the same rows and tiers its Line figures fill |
| File page card, same pins | blank | the same |
| File page branch pills, same pins | ignore the pin | follow the pin (below) |
| Runs page, a context's Branch contribution | "not tracked per-run" | taken / total and %, like its Line row |

With run contexts off, a product pin still fills all of these from the
per-branch product map, and the Runs page's Branch row says "not recorded", as
its Line row does.

**A branch pill under a pin**
- Its state comes from the scope's selected runs: taken if one of them took
  it, otherwise not taken. A pin that leaves the scope no runs reads not
  taken everywhere.
- Its tooltip names the scope ("not taken by agent"), so it can't be read as
  "nobody took it". It lists the tiers the scope has runs in, with the scope's
  counts. A tier the Tiers picker leaves out keeps its count and is marked, as
  today.
- A branch unreachable in every tier stays struck through under any pin.
  A branch reachable only in another tier is not taken, not unreachable.

**Unchanged**
- Every figure with nothing pinned, and the denominator: every branch of the
  file, unreachable ones included, whoever took it.
- Tickets keep blank branch figures, since a ticket owns lines. When a ticket
  is pinned together with a context, a product or both, the pills follow that
  scope.
- On the Runs page, a product pin chooses which contexts are listed; each
  listed context's detail rows keep describing the whole context.

### Store

- **One credit record.** `run_hits` and `product_hits`, with how they merge,
  load and serialize, move into one small type that `LineRecord` and
  `BranchHits` both use. `CoverageStore.credit_run` adds a run's hits to it
  and `CoverageStore.product_hits` reads it, for a line or a branch alike.
  `merge_file` checks it for both. The `contexts` and `products` switches
  therefore govern branches exactly as they govern lines, with no new switch.
  Condition records (#2300) can use the same type later; nothing is built for
  them now.
- **One branch insertion.** `validity._insert_branch_triples` and the loop in
  `TracefileLoader` are the same logic written twice. They become one store
  method that finds or creates the branch, records reachability, adds the
  tier's hits and credits the run.
- `LineRecord.merge` copies an unmatched branch field by field. It goes
  through `BranchHits.merge` instead, so a field cannot be missed.
- **`store.json` format 11, breaking. otto reads 11 only.** Branch credit
  can't be rebuilt from 9 or 10, and `store.md` already says a reshape then
  drops the old version. Nothing in otto loads a stored store except a docs
  script that has just built it. The existing error tells the reader to
  regenerate the report.

### Report data (format 6)

- The three scoped signature maps move from the top of `Stats` into both the
  `lines` and the `branches` bucket, with one shape. One function builds a
  bucket's maps, one rolls them up the tree, and one reads them
  (`scopeTreeSets`).
- A label whose runs carry more than one product keeps its possibly empty
  entry, for branches as for lines; without it a productless run could credit
  a product.
- A branch in a file chunk carries `run` or `product` as a line does.
- The Runs page's Branch row reads the root's branch signatures for the
  context, over the root's branch total. It does not add up the runs, which
  would count a branch once per capture.

### Frontend

- `lineTierHits` becomes the per-tier hit read for a line or a branch, under a
  name that says so. `lineInScope` and a branch's taken state both go through
  it.
- `rowCounts` applies its one tier-column rule to lines and branches.

### Size

- **Estimate:** the default report grows by about 21 MB on about 90 MB, and
  peak memory by about 180 MB on about 750 MB. Both are close to a quarter.
  This is #2292's synthetic project (200 runs, 300 files of 400 lines, 30%
  credited) with the branch density of otto's gcov test fixtures, about 0.56
  branches per line, each taken by 60% of the runs that hit its line.
- **Measured before landing:** the same synthetic project, with those branches,
  on main and on this branch, for the four switch combinations.
- **Limit:** if the default report or its peak memory grows by more than 30%
  over main, the work stops and Chris decides.

### Known limit

A branch is what the compiler reported: a line, a block and a number. Two
compilers can number the same branch differently, so merged runs from
different compilers may not mean the same branch. That is true of the per-tier
counts today, and the docs say so.

### Approaches

- **A. Hit counts per run on each branch (chosen by Chris).** Works exactly as
  lines do; costs the size above; `--no-contexts` drops most of it.
- **B. Only the ids of the runs that took each branch.** Smaller, but a pinned
  pill has no counts, and branches would need their own rules beside lines'.
- **C. Totals per file and folder only.** Almost free, but pills still ignore
  the pin, so the file page contradicts the directory page.

### Tests

- The #2292 differential test covers branches, including on its manual
  captures: with either switch off, totals and per-tier branch counts equal
  the default report's.
- For each scope kind, with contexts on and off, a file's branch figures agree
  between its tree row, its card and its pills, and a directory's row equals
  its files added together.
- A label shared by two products, a revoked, an aging and a superseded
  capture, excluded branches, and an override each credit the branches they
  should and no others.
- Both loaders give one branch the same record for the same evidence.
- Credit survives matched and unmatched merges, a store round trip for each
  switch combination, and is refused for an unknown run id.
- Formats 9 and 10 are refused with the regenerate message.

### Docs

`docs/cli/cov/report.md` (run focus, product focus, Runs page), `store.md`
(format 11), the breakdown section of `thresholds.md`,
`docs/architecture/subsystems/coverage/renderer.md`, and the three screenshots
whose branch figures change.
