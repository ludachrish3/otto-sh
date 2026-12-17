(coverage-clang)=
# Clang products

*Reference.*

How otto reads the coverage of a product built with `clang --coverage`, and
what to configure for it. For a product built with GCC, see {doc}`gcc`.

Products compiled with ``clang --coverage`` emit gcov-*compatible*
counters in a GCC file format: GCC 4.8's up to clang 19 (stamped
``408*`` from clang 11) and GCC 11.1's from clang 20 (stamped ``B11*``). otto reads both
with ``llvm-cov gcov``, chosen by the stamp
({ref}`step 2 <coverage-gcov-resolution>` on the main page):

- **Auto-discovery**: with ``llvm-cov`` (or a versioned
  ``llvm-cov-<N>``) on ``PATH``, otto reads the stamp from the
  product's own ``.gcda`` files and uses it — no configuration, for any
  host whose record does not name a gcov of its own. Without ``llvm-cov``
  the report fails naming the ``llvm`` package.
- **Explicit config**: point the host toolchain's ``gcov`` at an
  ``llvm-cov`` binary; otto runs it as ``llvm-cov gcov`` at capture time
  ({ref}`per-host-toolchain` has the example).

(coverage-clang-b11)=
## Clang 20 and gcc 11.1.0

From clang 20, LLVM writes gcc 11.1's record layout and stamps it ``B11*``,
gcc 11.1.0's own stamp. Its notes record the compile directory as ``"."``,
a placeholder otto ignores: names resolve beside the notes, as they do for
older clang. Because the stamp alone chooses the reader, a gcc 11.1.0 build
is read by ``llvm-cov`` too unless it names its own gcov; the main page says
how ({ref}`coverage-gcov-resolution`).

```{warning}
Do not force clang to imitate a GCC version stamp
(``-Xclang -coverage-version=…``). otto reads ``408*`` and ``B11*``, the
stamps clang writes, with ``llvm-cov``, and every other GCC stamp with GNU
gcov, so forcing clang to another GCC stamp sends its data to GNU gcov,
which reads it incompletely, emits empty data, or crashes. Leave the stamp
as clang writes it.
```

The otto host needs `llvm-cov` installed (the `llvm` package) in place of
the `gcov` prerequisite from the main {doc}`../index` page.

The GCC page's {ref}`one build requirement <coverage-build-requirement>`
applies to clang builds too, and so does its advice to clean the counters
after a rebuild. For clang the clean matters more: clang's runtime adds new
counts into an old `.gcda` without checking that it belongs to the same
build, so skipping the clean gives wrong counts and no error.

(coverage-clang-branch-counts)=
## Branch counts

A clang product's branch records (`BRDA`) say whether each branch was
taken, not how often: `1` for taken, `0` for not taken and `-` for a branch
the program never reached. Line and function counts are exact, and so is the
branch coverage percentage; only the number of times each branch went its
way is missing. otto reads a clang build's counters through `llvm-cov gcov`,
whose output says whether a branch was taken but not how often, and no setting
changes that.

(coverage-clang-stale-deploys)=
## Stale deploys

The {ref}`.gcno stamp guard <coverage-gcc-stamp-guard>` from the GCC
page does not transfer to clang, because clang's stamp behaves
differently — so otto verifies the pairing itself, at collection:

- **The stamp is a hash of the program's structure, not a
  per-compilation value.**  Rebuilding unchanged code reproduces the
  identical stamp, so a rebuild between deploy and collection is
  harmless — under GCC the same rebuild invalidates every previously
  shipped binary.
- **A stale deploy fails silently at the toolchain level — so otto
  checks the files directly.**  When the shipped binary's code differs
  from the current `.gcno`, `llvm-cov gcov` rejects the counters
  (*"file checksums do not match"* / *"Invalid .gcda File!"*) but still
  exits 0. otto fails a capture whose gcov output carries that
  *"Invalid .gcda File!"* line even when gcov exits 0, and it verifies
  the pairing structurally before running gcov at all: the 12-byte header stamps must agree, and — because clang's
  structure stamp survives edits that merely *shift* lines (a comment
  or `#include` added above the code) — every function record in the
  `.gcda` (ident plus line-number and control-flow checksums, the same
  triplet `llvm-cov` verifies) must appear in the `.gcno`.  Either
  disagreement fails collection with the same friendly
  stamp-mismatch error GCC products get, naming the files; the remedies
  are the usual ones ({ref}`coverage-gcc-stamp-guard`).
- **One drift stays invisible to any gcov-level check**: an in-place
  edit that changes neither control flow nor line positions (tweaking
  a constant).  `llvm-cov` accepts the stale binary's counters as
  valid, and the files genuinely carry nothing to tell the difference;
  in otto's e2e flow the
  {ref}`base_commit guard <coverage-report-stale-builds>` is what
  covers that class.
- **There is no ship-step binary scan for clang.** clang does not lay
  out a `gcov_info` struct; the stamp is an inline constant in
  generated code, so the GCC page's build-time scan has no anchor —
  the collection-time check above is the guard.
