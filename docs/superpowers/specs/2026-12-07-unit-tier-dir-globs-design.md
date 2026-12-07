# Unit tier build dirs accept globs (#1755) — design

## Why

A unit-kind coverage tier names each product's build directories literally:

```toml
[coverage.tiers.unit.products]
app = ["build/app/test_a", "build/app/test_b", "build/app/test_c"]
```

A product with many test build dirs needs every one written out, and every new
test target is another settings edit. Chris: "It's really annoying to list many
directories that are just some glob characters away from collapsing into a
single entry for a product." Goal: `app = ["build/app/test_*"]`.

## Rulings from Chris (2026-12-07; binding)

1. Globs expand when the report runs, not at settings load.
2. A glob that matches nothing is fine.
3. The overlap check between products runs at report time.
4. `*` does typical Linux path globbing.
5. Within one product, a dir equal to or inside another collapses to the
   outermost (no refusal).
6. `**` is supported recursively (`build/**/tests` matches at any depth).
7. Each glob's match count and every matched directory are logged at DEBUG.
8. Not a breaking change: no unit build path contains glob characters.
   (Design approved 2026-12-07.)

## Today

- `CoverageTierSpec.products: dict[str, list[Path]]`
  (`src/otto/models/settings.py` ~1000). `_one_dir_one_view` refuses, at
  settings load, a tier where one dir equals or sits inside another, in the
  same view or another (lcov `-d` recurses, so counters would count twice).
  It compares lexically: anchored at the project root, `..` folded, symlinks
  never resolved.
- `otto.coverage.unit_filter.plan_unit_views` anchors each dir
  (`anchor_path(d, project_root)`, `src/otto/utils.py:131`) at report time;
  `_has_counters` warns "harvest dir does not exist" / "has no .gcda files —
  run the unit tests first" per dir. Both report paths (`reporter.py:560`,
  `:1229`) call this one planner.
- `TierConfig.products` has one reader (`unit_filter.py:321`); `UnitView.dirs`
  has none in `src/`; harvesting reads `UnitDir.path` / `UnitDir.index`
  (`reporter.py:606-621`, tracefile names come from the index).

## Design

**Dialect (rulings 4, 6).** Python 3.10's filesystem glob with
`recursive=True`, directories only:
- `*` any run of characters within one segment, `?` one character;
- `[abc]`, `[a-z]` classes and `[!abc]` negation (`[^abc]` is *not*
  negation; no `[[:digit:]]` POSIX classes);
- a whole segment `**` matches zero or more directory levels;
- a segment starting with `.` is matched only by a pattern segment that
  starts with a literal `.`;
- no backslash escapes: a literal `*`, `?` or `[` is written `[*]`, `[?]`,
  `[[]`.
The docs state this list, not "same as bash". The exclusion rules'
`glob_to_regex` (`otto.coverage.exclusions.paths`) is a matcher, not a walk,
and stays as it is; both give `**` the same recursive meaning.

**What is a pattern.** One otto function decides it from the entry *as
written* (any of `*`, `?`, `[`), not `glob.has_magic` (undocumented). An
unmatched `[` still makes the entry a pattern. The anchor is never pattern
text: a relative entry is globbed with `root_dir=project_root`; for a `~` or
absolute entry, only the prefix otto injects (the expanded home) is passed
through `glob.escape`, and wildcards the user wrote stay live. So a checkout
at `/work/app[1]` or a home with `[` neither breaks matching nor reaches a
sibling checkout.

**Expansion (ruling 1), one result.** One function in `unit_filter`,
`expand_unit_dirs(tier, project_root) -> UnitTierDirs` (name left to the
builder), run once per tier at the top of `plan_unit_views`, before any
product selection, object reads or counter checks. Per written entry it
records: product, written text, pattern-or-literal, and its matches (sorted
as strings within the entry; written-entry order kept across entries). A
literal entry is carried through whether or not it exists or is a directory,
so its warnings survive; glob matches keep directories only. The overlap
check, the logging and the capture list all read this one result; nothing
re-expands.

**Overlap (rulings 3, 5).** Lexical identity as today (anchored, `..`
folded, symlinks not resolved), with `otto.utils.is_under`, in one function
beside the planner:
- Between products of a tier: a dir equal to or inside another product's
  dir is refused with `CoverageConfigError`, naming the tier table, both
  products, both written entries and both concrete dirs. Checked over the
  full expansion before counter filtering, so a missing or counterless dir
  still collides.
- Within one product: equal and nested dirs collapse to the outermost; one
  INFO line names what was folded into what. Literal/literal,
  literal/glob and glob/glob alike. The collapse decides capture roots only:
  the folded dirs are still assessed for the warnings below.
- Separate tiers stay independent (the same dir in two tiers is allowed, as
  today).
- `_one_dir_one_view` is removed; no load-time overlap check remains. The
  `harvest_dirs` removal refusal stays at load.

**Logging (ruling 2).**

| Situation | Result |
|---|---|
| A glob entry | DEBUG: "unit <tier>/<product>: <pattern> matched N directories" (N may be 0), then one DEBUG line per matched directory |
| Glob matches nothing | that DEBUG line only; no warning, no refusal |
| Glob-matched dir with `.gcno` but no `.gcda` | today's WARNING "run the unit tests first" |
| Glob-matched dir with neither | DEBUG skip |
| Literal dir missing / no `.gcda` | today's WARNINGs |
| Dir with counters | today's selection and stale-counter checks; the per-dir "kept" INFO line now names the dir |

A dir reached by both a literal and a glob takes the literal's behaviour.
An empty match does not waive product selection or toolchain validation,
which run as today.

**Schema, template and docs.** The class docstring and field doc of
`CoverageTierSpec` (and so the generated `schemas/settings.schema.json`,
whose `products` property gains a description), the `otto init` template and
its golden, `docs/cli/cov/tiers.md` (`coverage-unit-one-place`, the
`products` row, the skip-lines paragraph), and the docstrings of
`TierConfig.products`, `load_tiers`, `plan_unit_views` (new `Raises:`),
`UnitView.dirs` and `UnitDir.index` all move from "refused at load" to the
rules above, with a glob example and the dialect list. Docs add: matching
dirs are captured whatever their age, so keep the build tree clean; a glob
follows directory symlinks while overlap stays lexical. A findability task
for "collapse many unit build dirs into one entry" goes with the page change.

## Compatibility

- Not breaking (Chris, 2026-12-07: no unit build path contains `*`, `?` or
  `[`): an entry with those characters is now a pattern. The docs give the
  literal spelling (`build/test[[]1]`) for completeness.
- Not breaking, release note: an overlapping tier is refused when a report
  runs rather than at every settings load (and a command that never reports
  never refuses it); within one product, equal or nested dirs that used to be
  refused are now accepted and captured once.

## Tests

- Dialect: `*` within a segment, `?`, `[ab]`, `[!a]`, `**` at any depth
  (zero levels too), hidden dirs, files dropped, `[*]` literal.
- Anchor safety: project root containing `[x]` with one literal and one glob
  entry; a `~` entry with a home containing `[`; an absolute pattern.
- Expansion order; a literal that is missing or a file keeps its WARNING.
- Overlap at report time, moved from `tests/unit/models/test_settings_coverage.py`
  and `tests/unit/cov/test_tiers.py` (load now accepts): glob in product A
  reaching product B's dir refused (naming both); absolute vs relative, `~`,
  `..` folded, string-prefix siblings disjoint, same dir in two tiers
  allowed; a missing or counterless dir still collides; refusal before any
  capture or destination clearing. The no-root and unexpandable-`~user`
  load-time cases are dropped (`plan_unit_views` always has a root; the
  `~user` anchoring error keeps winning, `tests/unit/cov/test_pipeline.py:806`).
- Within-product collapse: equal (two literals, two globs), nested
  (`build/*` with `build/app/test_*`, `build/**/tests` matching nested
  `tests`), the INFO fold line, and a folded inner dir with `.gcno` only
  still warning.
- Logging table rows, including the zero-match DEBUG line and one DEBUG
  line per matched directory.
- Through both report entry paths: a glob view captures each matched dir as
  the written-out list did (paths, selections, toolchains), with distinct
  `UnitDir.index` / tracefile names; dirs added between two reports are
  picked up.

## Left to the builder

Names of the expansion function and its result type; exact INFO/DEBUG
wording.

## Amended during implementation (2026-12-07)

The expansion uses otto's own directory walker (`os.scandir` and
`fnmatch.fnmatchcase`, segment by segment), not `glob.glob` with
`glob.escape` and `root_dir`: the 3.10 floor has no `include_hidden`, and
the walker matches only the segments from the first pattern segment on, so
the anchor is never pattern text. `**` follows directory symlinks with a
cycle guard (the `(st_dev, st_ino)` of each directory on the current path)
and skips dot directories. A match keeps its anchored path as written (a
literal) or as walked (a pattern), never a normalized one. Only a listable
directory (one stat-able, readable directory; `_dir_problem`) takes part as
a dir: its physical key (`otto.utils.resolved_path`, the kernel's reading)
is both what the fold compares and where it is captured
(`Candidate.capture`), so `build/link/../tests` is still the `tests` beside
the link's target and a root that is itself a symlink is capturable
(geninfo's `find` does not enter a symlinked starting point). A path that
names no listable directory (missing, unreadable, a loop, a file) keeps its
written path, is compared lexically, may fold into a cover but never covers
or replaces a dir, and a literal one warns with the reason. Within one
product there is ONE fold rule (`_covers`): a dir whose key equals another's
counts once under the first, and one whose key lies inside another's folds
to the outermost, provided every directory between them can be listed
(the capture walk follows no directory symlink and cannot enter an
unlistable dir). The fold and the cross-product check look each key's
ancestors up in an index, so they are near-linear in the number of matched
dirs. Between products, the overlap check stays lexical.
