# otto cov

*Reference.*

Collect gcov coverage from the instrumented products on a lab's hosts and
render it, with your unit and manual coverage, as one HTML report. For a walk
from an instrumented build to a first report, see {doc}`../../setup/coverage`;
the rules and walkthroughs behind these commands are under `otto cov` in
{doc}`../topics`.

```{raw} html
:file: ../../_static/generated/termynal/help-cov.html
```

## Synopsis

```text
Usage: otto cov [OPTIONS] COMMAND [ARGS]...

Generate coverage reports from otto test --cov output.
```

```text
otto cov get    [--output PATH] [--tier NAME] [--ticket STR] [--note STR]
                [--tester-name STR] [--tester-email STR] [--clean]
otto cov clean
otto cov report [OUTPUT_DIRS]... [--dir PATH] [--overwrite-dir] [--report-title STR]
                [--tier NAME=PATH]... [--prefix PATH] [--tickets-json PATH]
otto cov check-stamp BINARY --gcno-dir DIR
otto cov kmodcov export DIRECTORY
otto cov kmodcov check DIRECTORY
otto cov embedded-gcov export DIRECTORY
otto cov embedded-gcov check DIRECTORY
otto cov embedded-gcov finish ELF OUT_LLEXT --objcopy PATH --gcno-dir DIR
```

`otto cov` itself takes only `-h`/`--help`; with no subcommand it prints its
help. Every subcommand also accepts `-h`/`--help`.

| Subcommand | What it does | Needs a lab |
| ---------- | ------------ | ----------- |
| {doc}`get` | Fetch the `.gcda` counters of every instrumented product on the coverage hosts and write one `capture.json` per host and product. `otto test --cov` runs the same collection at the end of a test run. | Yes |
| {doc}`clean` | Zero every instrumented product's counters on the coverage hosts, each product its own way, ahead of a fresh session. | Yes |
| {doc}`report` | Build the HTML report from every tier's data: end-to-end captures, unit counters from the build tree and the committed manual store. | Yes |
| {ref}`check-stamp <coverage-check-stamp>` | Check that a GCC-built ELF binary carries the gcov stamp of every `.gcno` file under a directory, before the binary ships. | No |
| {ref}`kmodcov <coverage-kmodcov-cli>` | Write the `otto_kmodcov` kernel-module library into your project (`export`), or compare a vendored copy with this otto's (`check`). | No |
| {ref}`embedded-gcov <coverage-embedded-gcov-cli>` | Write the patch that builds NASA's embedded-gcov runtime under GCC 12 through 14 (`export`), compare a copy (`check`), or strip a built extension and check its stamp (`finish`). | No |

## The coverage workflow

A *coverage tier* is a named layer of coverage data, such as `system`
(collected from the lab by your tests), `unit` or `manual`. You declare tiers
in `.otto/settings.toml` ({doc}`tiers`). Three commands drive the workflow:

1. **`otto cov clean`** resets every instrumented product's counters on the
   coverage hosts, so the next session starts from zero ({doc}`clean`).
2. **`otto cov get`** fetches the counters and writes one `capture.json` per
   host and product, anchored to the commit you are on, its `base_commit`
   ({doc}`get`). `otto test --cov` does the same after its last test
   ({doc}`during-tests`).
3. **`otto cov report`** reads those captures, sweeps your unit tests'
   counters from the build tree, loads the committed manual captures, and
   writes the report ({doc}`report`).

```console
$ otto --lab my_lab cov clean
$ otto --lab my_lab test --cov TestMyDevice
$ otto --lab my_lab cov report path/to/run_output/ --dir ./cov_report
```

![The coverage report's directory page: the app bar, a sortable tree of
the lib/ and product/ source directories and their files with
threshold-colored Line % and Branch % bars and one percentage column per
tier, and the per-node stats card](../../_static/generated/coverage-report.png)

A file page's **Columns** menu picks which columns the source view shows; in a
narrow window it starts from line numbers, a total hit count and the source
alone. See {ref}`coverage-report-columns`.

How the fetch, pairing, capture and render steps fit together is explained in
{doc}`../../architecture/subsystems/coverage/index`.

## Examples

Fetch the lab's coverage now, against the lab's only end-to-end tier:

```console
$ otto --lab my_lab cov get
```

Record a manual test session against a ticket, then commit it:

```console
$ otto --lab my_lab cov get --tier manual --ticket PROJ-123 --note "verified failover"
$ git add .otto/coverage/manual/
$ git commit -m "cov: manual verification for PROJ-123"
```

Report one run, several runs stitched together, or tracefiles you already
have:

```console
$ otto --lab my_lab cov report runs/2026-05-16_T1200/ --dir ./report
$ otto --lab my_lab cov report run_a/ run_b/ run_c/ --dir ./combined
$ otto --lab my_lab cov report --tier unit=unit.info --tier manual=manual.info --dir ./tracefiles
```

On success `otto cov report` logs the overall percentage, the file count and
the path to `index.html`. When it finds no coverage data anywhere (in the run
directories, the unit build tree or the manual store), it logs an error naming
every location it searched and exits `1`.

## Lab-free build helpers

The remaining subcommands run on your build machine and reach no lab, so a
build script or a CI job can call them without `--lab`. They write no output
directory.

(coverage-check-stamp)=
### Check a binary against its notes

```text
Usage: otto cov check-stamp [OPTIONS] {binary}
```

| Argument or option | Type | Default | Description |
| --- | --- | --- | --- |
| `BINARY` | path | required | The built ELF binary about to ship. |
| `--gcno-dir` | path | required | The directory holding the binary's `.gcno` files, searched recursively. |

GCC writes a build stamp into every `.gcno` notes file at compile time and
into the binary that links the objects. `check-stamp` passes when every
`.gcno` under `--gcno-dir` shares its stamp with the binary, and fails naming
a file that does not. A failure means the binary is older than its notes, so
the counters it writes could not be decoded against them later. Run it as the
last step of the build; {ref}`coverage-gcc-stamp-guard` explains when and why.

```console
$ otto cov check-stamp build/app --gcno-dir build
build/app: 2 .gcno stamp(s) match build
```

After `add.c` was recompiled without relinking `app`:

```console
$ otto cov check-stamp build/app --gcno-dir build
build/add.gcno: stamp 0x4ec9973e is not in build/app (the binary is stale relative to its notes)
```

A directory with no notes in it is refused the same way:

```console
$ otto cov check-stamp build/app --gcno-dir src
src: no .gcno file under it
```

Exit status: `0` when every stamp matches; `1`, with the message on standard
error, otherwise; `2` for a missing argument.

(coverage-kmodcov-cli)=
### Vendor the kernel-module library

```text
Usage: otto cov kmodcov export [OPTIONS] {directory}
Usage: otto cov kmodcov check [OPTIONS] {directory}
```

`otto_kmodcov` is a small kernel module that collects coverage from your own
kernel modules. otto never builds it: your build system builds it against
each of your kernels. These two commands keep your committed copy in step
with the otto you run. See {doc}`instrumenting/kernel-modules`.

| Command | `DIRECTORY` | What it does |
| --- | --- | --- |
| `export` | Where the vendored copy lives; created if absent | Writes the sources this otto ships, overwriting what is there. The copy is committed, so your own diff is the review. |
| `check` | The vendored copy to compare | Compares the copy byte for byte with this otto's library, ignoring your `kmodcov_local.h` override. |

```console
$ otto cov kmodcov export third_party/otto_kmodcov
third_party/otto_kmodcov: 14 file(s) written (otto %OTTO_VERSION%): Kbuild, Makefile, build.sh, consumer.mk, kmodcov.lds, kmodcov.c, kmodcov.h, kmodcov_compat.h, kmodcov_gcov.h, kmodcov_gcc.c, kmodcov_gcc_abi.c, kmodcov_clang.c, README.md, kmodcov_version.h
$ otto cov kmodcov export third_party/otto_kmodcov
third_party/otto_kmodcov: already current (otto %OTTO_VERSION%)
$ otto cov kmodcov check third_party/otto_kmodcov
third_party/otto_kmodcov: current, exported by otto %OTTO_VERSION%
```

When a file was edited, or the copy came from another otto, and when the
directory holds no copy:

```console
$ otto cov kmodcov check third_party/otto_kmodcov
third_party/otto_kmodcov: not this otto's library (exported by otto %OTTO_VERSION%) — differs: kmodcov.h. Re-export with `otto cov kmodcov export third_party/otto_kmodcov` and review the diff.
$ otto cov kmodcov check third_party/nothing
third_party/nothing: no otto_kmodcov there (no kmodcov.h)
```

`check` exits `0` when the copy is current, `1` when it differs and `2` when
the directory holds no copy (no `kmodcov.h`). `export` exits `0`. `otto init
--kmodcov` vendors the same copy, with a consumer starter.

(coverage-embedded-gcov-cli)=
### Patch and finish embedded-gcov builds

```text
Usage: otto cov embedded-gcov export [OPTIONS] {directory}
Usage: otto cov embedded-gcov check [OPTIONS] {directory}
Usage: otto cov embedded-gcov finish [OPTIONS] {elf} {out_llext}
```

embedded-gcov is NASA's coverage runtime for targets with no file system. It
relies on a GNU compiler and the gcov format. otto does not vendor it; it
ships only the patch that lets it build under GCC 12 through 14. See
{doc}`instrumenting/embedded`.

| Command | Arguments and options | What it does |
| --- | --- | --- |
| `export` | `DIRECTORY`: where to write the patch, created if absent | Writes `embedded-gcov-zephyr-gcc12plus.patch`, overwriting. |
| `check` | `DIRECTORY`: the directory holding the patch copy | Compares the copy byte for byte with this otto's patch. |
| `finish` | `ELF`: the built extension, before stripping. `OUT_LLEXT`: where to write the stripped extension. `--objcopy PATH` (required): the target toolchain's `objcopy`, GNU or `llvm-objcopy`; otto never searches for one. `--gcno-dir DIR` (required): the directory holding the extension's `.gcno` files. | Strips `ELF` into `OUT_LLEXT` with the `objcopy` you name, then runs `check-stamp`'s check on the result. |

```console
$ otto cov embedded-gcov export third_party/embedded-gcov-patch
third_party/embedded-gcov-patch: 1 file(s) written: embedded-gcov-zephyr-gcc12plus.patch
$ otto cov embedded-gcov check third_party/embedded-gcov-patch
third_party/embedded-gcov-patch: current
$ otto cov embedded-gcov check third_party/none
third_party/none: no embedded-gcov patch there
```

A `finish` step at the end of a Zephyr extension build:

```console
$ otto cov embedded-gcov finish build/cov_ext.elf build/cov_ext.llext \
    --objcopy /opt/zephyr-sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi-objcopy \
    --gcno-dir build/CMakeFiles/cov_ext.dir
```

On success `finish` prints `<OUT_LLEXT>: stamp <stamp> matches <DIR>`. `check`
exits `0` current, `1` differs and `2` absent; `finish` exits `1` with a
message naming the file at fault. `otto init --embedded-gcov` writes the same
patch, with a consumer starter.

## Prerequisites

Install these on the **otto host**, the machine that runs `otto test` and
`otto cov`:

| Package | Purpose | Required |
| ------- | ------- | -------- |
| `lcov` | Turns `.gcda` counters into `.info` tracefiles | Yes, 2.0 or newer |
| `gcov` | Reads `.gcda` counters for lcov; ships with GCC | Yes |
| `llvm` (`llvm-cov`) | Reads the counters of clang builds | Only for clang-built products ({doc}`instrumenting/clang`) |

```console
$ sudo apt-get install lcov
$ lcov --version
```

On RHEL or CentOS, `sudo yum install lcov`.

otto passes lcov's options as lcov 2.0 spells them (`--rc
branch_coverage=1`, where lcov 1.x wrote `lcov_branch_coverage`). It does not
check the version, so an older lcov is not refused, but its captures are not
supported. Some older distributions package lcov 1.x; install a release from
lcov's own project when yours does.

On each **remote host** that runs an instrumented product:

- The product is compiled with `gcc --coverage` or `clang --coverage` (both
  mean `-fprofile-arcs -ftest-coverage`).
- Its `.gcda` files are written under the product's `cov_dir`; that is what
  `GCOV_PREFIX` in its run or install command is for.
- The host has `mktemp` and a `tar` that can create an archive (GNU or
  BusyBox).

otto archives the product's whole `cov_dir` with a plain `tar -cf` into one
file that `mktemp` makes in the host's temporary directory (`$TMPDIR`, else
`/tmp`). It fetches that archive, keeps only the `.gcda` files from it, and
removes it from the host. The fetching user needs read access to everything
in `cov_dir` (otto writes nothing there, so a root-owned `cov_dir` with
readable counters works) and a writable temporary directory.

If any of those steps fails (a read-only or missing temporary directory, an
unreadable file or directory, no `tar` at all), that product's fetch fails
with the command's message, and its counters stay on the host rather than
being half collected. A failed fetch is a failed product: `otto cov get`
names it and exits `1`, and `otto test --cov` names it in its coverage
warning.

(coverage-gcov-resolution)=
## Which gcov reads the counters

The tool that reads a product's `.gcda` files must understand their format.
Another GCC major version's gcov, or GNU gcov on clang's `408*` files, fails
`otto cov report` with geninfo's *"Incompatible GCC/GCOV version"*. For each
`<host>/<product>` directory of a run, otto picks the reader in this order:

1. **The host record's `toolchain.gcov`, when it names one.** A record whose
   gcov is not the default (`usr/bin/gcov` under sysroot `/`) is used as is.
   A cross gcov can only come from here, and otto does not second-guess it. A
   record that names only an `lcov` says nothing about gcov and falls through
   to step 2.
2. **The data's own stamp.** Every `.gcda` header carries a gcov format
   version, its *stamp*, and the stamp alone chooses the reader:

   | Stamp | Read by |
   | --- | --- |
   | `402*`, `408*`, `B11*` | `llvm-cov gcov` (`llvm-cov`, or the highest `llvm-cov-<N>`, on `PATH`) |
   | a GCC stamp of the system `gcov`'s major version | that `gcov` |
   | any other GCC stamp | `gcov-<major>` from `PATH`; `apt install gcc-12` ships `gcov-12` |
   | a stamp that decodes to no GCC major (GCC 4.x's `407*` form) | the system gcov, with one warning naming the directory and the stamp |

   clang writes `408*` up to clang 20 and `B11*` from clang 21
   ({doc}`instrumenting/clang`). **gcc 11.1.0 writes `B11*` too**, and
   llvm-cov silently loses counts on data from gcc 11 and later. So a gcc
   11.1.0 build names its `gcov-11` by hand: in the host record's
   `toolchain.gcov` (step 1), or in a unit tier's `coverage_tool`
   ({ref}`coverage-unit-toolchain`). gcc 11.2 and later write their own stamps
   and need nothing.

   When the reader the data needs is not installed, otto says so before lcov
   runs, naming the host, product, stamp and the package to install.
   `otto test --cov` logs it as a warning and writes no capture;
   `otto cov get` and `otto cov report` fail with it.
3. **lcov's own diagnostics** for a directory with no readable `.gcda`.

The common cases need no configuration: several gcc versions on one build
machine, or clang. Only a cross gcov, which no stamp can name, and a gcc
11.1.0 build are configured; see
{doc}`../../configuration/lab/coverage-toolchain`. The per-compiler pages
under {doc}`instrumenting/index` say what each build needs.

A unit tier's build directories use the tier's own `toolchain` setting in
place of the host record: its `coverage_tool` when set, else the same stamp
rule as step 2, read from the notes (`.gcno`) of the directory's kept sources.
There is no step 3: a directory with no readable stamp is read by `gcov` from
`PATH`, and a stamp that decodes to no GCC major is read that way without a
warning ({ref}`coverage-unit-toolchain`).

(coverage-configuration)=
## Configuration

Coverage settings live in two places.

**Where the counters live on a host** belongs to the product that writes them:
its `cov_dir`, which defaults to `/tmp/<name>` and which its `install` command
hands the program as `GCOV_PREFIX`. {ref}`declared-placeholders` shows a full
product entry, and {doc}`../../setup/coverage` walks through it:

```toml
[[products]]
name = "firmware"
kind = "shell"
artifact = "build/fw.bin"
cov_dir = "/tmp/firmware"
install = "GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} ./fw.bin &"
```

**Everything lab-wide** belongs to the `[coverage]` table of the project's
`.otto/settings.toml`. {ref}`settings-coverage` says which keys switch
collection on; the smallest table that does is a `hosts` selector:

```toml
[coverage]
hosts = "device.*"
```

otto finds the source root by walking up from the current directory to the
`.otto/` directory. Source paths need no mapping: each source file a capture
names is resolved on its own, and one recorded on another machine (a
container or a CI build) is matched by its trailing path components under the
project root.

The `hosts` regex limits collection to part of the lab. Use it, for example,
to keep an SSH jump host that fronts a coverage target out of the coverage
set. The regex is **fully matched** against each host id (`re.fullmatch`),
never searched within it: `device` selects only the host whose id is exactly
`device`, so write `device.*` to match a family. A pattern that matches none
of the hosts the run may walk fails the command:

```console
$ otto --lab example_lab cov get
ERROR    pattern 'device' fullmatches none of the 2 host(s) this run may walk,
         so the selection is empty and nothing would be contacted.

         Host patterns are FULL matches, never substring searches. To match by prefix,
         append a wildcard — 'device.*' — wrapping any alternation first, as
         '(device).*'.
```

A project with no `[coverage]` table is refused by every lab-bound `otto cov`
command, naming the settings files it checked:

```console
$ otto --lab example_lab cov clean
ERROR    no project declares [coverage]; checked: /home/me/proj/.otto/settings.toml. See https://otto-sh.readthedocs.io/en/stable/setup/coverage.html#switch-coverage-on
```

Tiers, exclusions, report thresholds and ticket attribution are further
sub-tables of `[coverage]`: see {doc}`tiers`, {doc}`exclusions`,
{doc}`thresholds` and {doc}`tickets`.

## See also

- {doc}`../../setup/coverage`: set up coverage from scratch.
- {doc}`during-tests`: the coverage `otto test` collects by itself.
- {doc}`three-tiers`: collect and report an end-to-end, a unit and a manual
  tier.
- {doc}`instrumenting/index`: build your product for coverage.

```{toctree}
:caption: Subcommands
:hidden:

get
report
clean
```
