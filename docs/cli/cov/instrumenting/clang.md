(coverage-clang)=
# Clang products

*Reference.*

How to build a product with `clang --coverage` so that otto can read its
counters, and what to install and configure on the otto host for it. For a
product built with GCC, see {doc}`gcc`.

## Build flags

clang takes the same `--coverage` flag as GCC, at compile and link time, and
writes the same two kinds of file: a `.gcno` notes file beside each object at
build time, and `.gcda` counter files at run time.

::::{md-tab-set}
:::{md-tab-item} Makefile
```make
CC      := clang
CFLAGS  += --coverage -O0 -g
LDFLAGS += --coverage
BUILD   := build

$(BUILD)/myproduct: $(BUILD)/src/main.o
	$(CC) $(LDFLAGS) -o $@ $^

$(BUILD)/%.o: %.c
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) -c -o $@ $<
```
:::
:::{md-tab-item} CMake
```console
$ cmake -S . -B build -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++
$ cmake --build build
```

with the same `add_compile_options(--coverage -O0 -g)` and
`add_link_options(--coverage)` lines the {doc}`GCC page <gcc>` shows.
:::
:::{md-tab-item} Command line
```console
$ clang --coverage -O0 -g -c -o build/src/main.o src/main.c
$ clang --coverage -o build/myproduct build/src/main.o
```
:::
::::

Linking needs clang's profile runtime (`libclang_rt.profile`). On Debian and
Ubuntu it ships in the `libclang-rt-<N>-dev` package; without it the link
fails with *cannot find …/libclang_rt.profile-x86_64.a*.

Everything else on the GCC page about the build applies unchanged:
{ref}`the one build requirement <coverage-build-requirement>`,
[where counters land](gcc.md#where-counters-land) and the `GCOV_PREFIX`
variables, and the advice to
[clean the counters after a rebuild](gcc.md#clean-the-counters-after-a-rebuild).
For clang the clean matters more: clang's runtime adds new counts into an old
`.gcda` file without checking that it belongs to the same build, so skipping
the clean gives wrong counts and no error.

## What the otto host needs

otto reads clang's counters with `llvm-cov gcov`, so the otto host needs
`llvm-cov` (the `llvm` package) in addition to the `lcov` prerequisite from the
main {doc}`../index` page:

```console
$ sudo apt install llvm lcov
$ llvm-cov --version | head -1
Ubuntu LLVM version 18.1.3
```

## How otto picks `llvm-cov`

`clang --coverage` writes gcov-*compatible* files in a GCC file format, and
stamps each file with the GCC version whose format it imitates:

| clang | Format | Stamp |
|---|---|---|
| up to clang 20 | GCC 4.8's (`402*` on old LLVM releases) | `408*` |
| clang 21 and later | GCC 11.1's | `B11*` |

You can see the stamp in the first 8 bytes of a notes file: the `gcno` magic,
then the version. On a little-endian machine each 4-byte word reads backwards,
so clang 18's `408*` shows as `*804`, and GCC 13's `B33*` as `*33B`:

```console
$ head -c 8 build/src/main.gcno; echo
oncg*804
```

otto chooses the reader by that stamp ({ref}`step 2 <coverage-gcov-resolution>`
on the main page), in one of two ways:

- **Automatically.** With `llvm-cov` (or a versioned `llvm-cov-<N>`) on `PATH`,
  otto reads the stamp from the product's own `.gcda` files and uses
  `llvm-cov`. No configuration is needed, for any host whose record does not
  name a `gcov` of its own. Without `llvm-cov`, the report fails naming the
  `llvm` package.
- **Explicitly.** Point the host toolchain's `gcov` at an `llvm-cov` binary.
  otto passes the one-word `llvm-cov gcov` wrapper that
  `lcov --gcov-tool` requires at capture time ({ref}`per-host-toolchain`):

  ```json
  {
      "toolchain": {
          "sysroot": "/usr/lib/llvm-18",
          "gcov": "bin/llvm-cov",
          "lcov": "/usr/bin/lcov"
      }
  }
  ```

(coverage-clang-b11)=
## Clang 21 and gcc 11.1.0

From clang 21, LLVM writes GCC 11.1's record layout and stamps it `B11*`,
which is gcc 11.1.0's own stamp. Its notes record the compile directory as
`"."`, a placeholder otto ignores: names resolve beside the notes, as they do
for older clang. Because the stamp alone chooses the reader, a gcc 11.1.0
build is read by `llvm-cov` too unless the host names its own `gcov`; the main
page says how ({ref}`coverage-gcov-resolution`).

```{warning}
Do not force clang to imitate a GCC version stamp
(`-Xclang -coverage-version=…`). otto reads `408*` and `B11*`, the stamps
clang writes, with `llvm-cov`, and every other GCC stamp with GNU gcov. Forcing
clang to another GCC stamp sends its data to GNU gcov, which reads it
incompletely, emits empty data, or crashes. Leave the stamp as clang writes
it.
```

(coverage-clang-branch-counts)=
## Branch counts

A clang product's branch records (`BRDA` lines) say whether each branch was
taken, not how often: `1` for taken, `0` for not taken and `-` for a branch the
program never reached. Line and function counts are exact, and so is the
branch coverage percentage; only the number of times each branch went its way
is missing.

This comes from how lcov reads `llvm-cov`. `llvm-cov gcov` can write either
annotated `.gcov` text files or a shorter *intermediate* listing, and lcov
asks for the listing, which says whether a branch was taken but not how often.
Every lcov from 2.0 on does this.

The two settings below go in `lcov_args`: for a lab host, in the record's
`toolchain.lcov_args` in `lab.json`
({doc}`../../../configuration/lab/coverage-toolchain`); for a unit tier, in its
`toolchain` table in `.otto/settings.toml` ({ref}`coverage-unit-toolchain`).
otto passes no setting of its own for either, so the entry is all it takes.

### Real branch counts

This setting makes lcov read the `.gcov` text files, which carry the counts:

::::{md-tab-set}
:::{md-tab-item} lab.json (a lab host)
```json
{
  "toolchain": {
    "lcov_args": ["--rc", "geninfo_intermediate=0"]
  }
}
```
:::
:::{md-tab-item} settings.toml (a unit tier)
```toml
[coverage.tiers.unit.toolchain]
lcov_args = ["--rc", "geninfo_intermediate=0"]
```
:::
::::

Use it only when both of these hold:

- **The build recorded absolute source paths.** clang records a source by the
  name it was compiled as, shortened to a relative name when the source lies
  under the directory the compiler ran in: `clang -c foo.c` records `foo.c`,
  and so does `clang -c "$PWD/foo.c"`. A source named by absolute path from
  outside that directory, such as from a separate build directory, is recorded
  whole. `strings -n 3` lists the names a notes file recorded:

  ```console
  $ strings -n 3 build/src/main.gcno
  oncg*804
  add
  src/main.c
  src/main.c
  main
  src/main.c
  src/main.c
  ```

  This build ran from the project root, so `src/main.c` is relative and the
  setting would drop it.
- **The sources are readable at those paths** on the machine running
  `otto cov`.

When either fails, that file leaves the report without failing it: `llvm-cov`
writes an empty report for it, and lcov skips it with one warning in the run's
log. This is why otto leaves lcov's default alone: under it, the capture does
not need the sources at all. Before relying on the setting, report once with
it and once without, and compare the file count `otto cov report` logs on
success. A lower count with the setting means a dropped file.

### C++ end-line errors

A clang C++ capture can fail with a `geninfo: ERROR` such as
`function … end line N less than start line` or
`Cannot derive function end line`, usually naming a destructor or a
standard-library header. lcov works out where each function ends from the line
data, and for clang's C++ output it sometimes gets that wrong. This entry in
the same `lcov_args` turns that step off, so functions are recorded without an
end line:

```json
{
  "toolchain": {
    "lcov_args": ["--rc", "derive_function_end_line=0"]
  }
}
```

It works with or without the text files above. To use both, put them in one
list:

```json
{
  "toolchain": {
    "lcov_args": [
      "--rc", "geninfo_intermediate=0",
      "--rc", "derive_function_end_line=0"
    ]
  }
}
```

Prefer it to `["--ignore-errors", "inconsistent"]`, which also gets the capture
through but hides every other consistency error lcov reports.

(coverage-clang-stale-deploys)=
## Stale deploys

The {ref}`.gcno stamp guard <coverage-gcc-stamp-guard>` on the GCC page,
`otto cov check-stamp`, does not work for clang, because clang's stamp behaves
differently. otto checks the pairing itself at collection instead.

- **The stamp is a hash of the program's structure, not a value chosen for
  each compilation.** Rebuilding unchanged code reproduces the same stamp, so
  a rebuild between deploy and collection is harmless. Under GCC the same
  rebuild invalidates every binary shipped before it.
- **The toolchain does not report a stale deploy, so otto checks the files
  directly.** When the shipped binary's code differs from the current `.gcno`
  file, `llvm-cov gcov` rejects the counters (*"file checksums do not match"*
  or *"Invalid .gcda File!"*) but still exits 0. Through `lcov`, the affected
  files come back with all-zero hit counts and no error text at all. So before
  it runs `lcov`, otto checks that the 12-byte header stamps agree, and that
  every function record in the `.gcda` file appears in the `.gcno` file: its
  identifier and its line-number and control-flow checksums, the same three
  values `llvm-cov` checks. The second check matters because clang's
  structure stamp survives edits that only *shift* lines, such as a comment or
  an `#include` added above the code. Either disagreement fails collection with
  the same stamp-mismatch error GCC products get, naming the files, and the
  remedies are the same ({ref}`coverage-gcc-stamp-guard`).
- **One kind of change stays invisible to any gcov-level check:** an in-place
  edit that changes neither control flow nor line positions, such as a
  different constant. `llvm-cov` accepts the stale binary's counters as valid,
  and the files carry nothing that tells them apart. For e2e coverage, the
  {ref}`base_commit guard <coverage-report-stale-builds>` covers that case.
- **There is no build-time binary scan for clang.** clang does not lay out a
  `gcov_info` structure; its stamp is a constant inside generated code, so the
  GCC page's scan has nothing to anchor on. The collection-time check above is
  the guard.

## See also

- {doc}`gcc`: the build requirement and counter locations every clang build
  shares.
- {doc}`../../../configuration/lab/coverage-toolchain`: the `toolchain` block,
  including `lcov_args`.
- {doc}`../report`: reporting the counters.
