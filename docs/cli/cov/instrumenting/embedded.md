# Embedded (LLEXT) products

*How-to guide.*

Set up a Zephyr LLEXT extension to report its coverage over the board's
console, from vendoring the runtime to declaring the product. For how the
console pipeline works, the configuration rules and the board's limits, see
{doc}`embedded-reference`.

An embedded RTOS target such as Zephyr has no filesystem that otto can reach
with `scp` or `sftp`, so otto collects its coverage over the serial console
instead. The extension carries a small coverage runtime, NASA's
[embedded-gcov](https://github.com/nasa-jpl/embedded-gcov), that prints its
counters as a hexdump when otto asks; otto turns the hexdump back into `.gcda`
files. embedded-gcov needs a GNU compiler and the gcov format, so this page
applies to GCC builds only.

The complete working example is the project the
{doc}`embedded track <../../../setup/tracks/embedded>` builds: its build
script, its CMake file and its extension source. This page walks through the
same steps for your own extension.

## Before you start

You need:

- a Zephyr base image with LLEXT support, running on the board, with a shell
  on its console ({doc}`../../host/embedded` sets the board up as a host);
- the Zephyr SDK whose GCC builds your extension, and its cross `gcov`;
- `lcov` on the otto host;
- an otto project (`otto init`).

## Step 1: scaffold the coverage area

`otto init --embedded-gcov` writes the pieces otto owns into your project:

```console
$ otto init --embedded-gcov
```

It creates:

| Path | What it is |
|---|---|
| `third_party/embedded-gcov-patch/embedded-gcov-zephyr-gcc12plus.patch` | the patch that makes embedded-gcov build with modern GCC (`--embedded-gcov-dir` names another directory) |
| `third_party/embedded-gcov-patch-consumer/cov_entry.c` | a starter file with the entry points otto calls |
| a commented `[coverage.embedded]` block in `.otto/settings.toml` | to fill in once the build exists |

Run it again after upgrading otto: it refreshes the patch and keeps the starter
and your settings as they are. {doc}`../../init` has the area's full contract.

(coverage-embedded-vendoring)=
## Step 2: vendor embedded-gcov and apply the patch

Vendor embedded-gcov into your project; a git submodule works well. The patch
applies to upstream commit `7cc670697d0b9fa23f7d22ed5f6776164d7732e2`:

```console
$ git submodule add https://github.com/nasa-jpl/embedded-gcov third_party/embedded-gcov
$ git -C third_party/embedded-gcov checkout 7cc670697d0b9fa23f7d22ed5f6776164d7732e2
$ git -C third_party/embedded-gcov apply ../embedded-gcov-patch/embedded-gcov-zephyr-gcc12plus.patch
```

### Why the patch is needed

Upstream embedded-gcov was written for GCC 11 and earlier. **Zephyr SDK
toolchains from 0.16.x onward ship GCC 12 or later, and the stock runtime
miscompiles against them in two ways:**

1. GCC 12 added a `checksum` field to `struct gcov_info`, between `stamp` and
   `filename`. Without it the runtime reads `filename` four bytes early, which
   is a bus fault the moment it touches the name.
2. GCC 12 changed gcov record *length* fields from 32-bit words to bytes
   (`GCOV_TAG_FUNCTION_LENGTH` from 3 to 12, `GCOV_TAG_COUNTER_LENGTH(N)` from
   `N*2` to `N*2*4`). Without it `gcov` reports *"record size mismatch"* and 0%
   coverage despite a valid dump.

otto's patch fixes both, routes the runtime's serial output through `printk`,
and supports GCC 12 through 14.

Build the extension and run the report's cross `gcov` with the **same** GCC,
that is, the same Zephyr SDK. The runtime hard-codes GCC's internal
structures, so mixing compiler versions across those steps brings back exactly
the failures the patch fixes.

### Write or check the patch without `otto init`

The `otto cov embedded-gcov` commands handle the patch on their own. They need
no lab.

```text
Usage: otto cov embedded-gcov [OPTIONS] COMMAND [ARGS]...

Commands:
  export  Write the embedded-gcov patch this otto ships into DIRECTORY.
  check   Compare DIRECTORY with the patch this otto ships; exit 0 current, 1 differs, 2 absent.
  finish  Strip ELF into OUT_LLEXT, then check its gcov stamp matches the .gcno files.
```

| Command | Argument | Exit codes |
|---|---|---|
| `otto cov embedded-gcov export DIRECTORY` | where to write the patch; created if absent | `0` |
| `otto cov embedded-gcov check DIRECTORY` | the directory holding your copy | `0` current, `1` differs, `2` absent |

`finish` is described in {ref}`Step 5 <coverage-embedded-stamp-guard>`.
`export` overwrites, so re-export after an upgrade and review the diff:

```console
$ otto cov embedded-gcov export patches
patches: 1 file(s) written: embedded-gcov-zephyr-gcc12plus.patch
$ otto cov embedded-gcov export patches
patches: already current (embedded-gcov-zephyr-gcc12plus.patch)
```

Run `check` in CI to catch a copy that has fallen behind the installed otto:

```console
$ otto cov embedded-gcov check patches
patches: current
$ otto cov embedded-gcov check patches
patches: not this otto's patch — differs: embedded-gcov-zephyr-gcc12plus.patch. Re-export with `otto cov embedded-gcov export patches` and review the diff.
$ otto cov embedded-gcov check elsewhere
elsewhere: no embedded-gcov patch there
```

## Step 3: put the runtime and your code in one extension

**The coverage runtime ships inside your extension, not in the base image.**
An instrumented extension is self-contained: it carries its product code, the
embedded-gcov runtime and the entry points otto calls.

### One extension, one translation unit

On Cortex-M targets, Zephyr's LLEXT type is `ELF_OBJECT`: an extension is a
single relocatable object, which in practice means a single translation unit.
So include the product sources and the embedded-gcov runtime sources into one
`.c` file:

```c
#include <stdint.h>
#include <zephyr/llext/symbol.h>
#include <zephyr/sys/printk.h>

#include "gcov_public.c"   /* embedded-gcov runtime … */
#include "gcov_gcc.c"
#include "gcov_printf.c"

/* … your product code … */
```

### Entry points: `cov_init`, `cov_dump` and `cov_reset`

GCC registers each instrumented translation unit by emitting an
`.init_array` constructor that calls `__gcov_init`. Zephyr 3.7's LLEXT loader
never runs an extension's constructors, and the constructor is a *local*
symbol that `llext call_fn` cannot reach by name. Because the extension is a
single translation unit, an exported wrapper can call the constructor through
an assembler alias. The same pattern exports the dump and reset entry points,
so one complete set of exports looks like this:

```{literalinclude} ../../../../src/otto/coverage/embedded_gcov/starter/cov_entry.c
:language: c
:start-after: "// doc: begin entry-points"
:end-before: "// doc: end entry-points"
```

`otto init --embedded-gcov` writes this starter under
`third_party/embedded-gcov-patch-consumer/`; copy it into your extension's
sources. If the alias fails to link, find the generated constructor's name:

```console
$ nm build/ext/zephyr/mathops.llext | grep _sub_I
```

Over the console, the runtime's lifecycle is then:
`llext load_hex` → `call_fn <ext> cov_init` → exercise the product →
`call_fn <ext> cov_dump`, and `call_fn <ext> cov_reset` whenever the counters
are cleared ({ref}`coverage-embedded-reset` lists when). otto issues all of
them: the load and `cov_init` are the `embedded` product's `install`, the dump
belongs to collection, and the reset to {doc}`../clean`; see
[Embedded coverage configuration](embedded-reference.md#embedded-coverage-configuration).

## Step 4: instrument only the extension

With Zephyr's `add_llext_target()`, the coverage flags attach to the
extension's library target, `<name>_llext_lib`, so the throwaway base
application stays uninstrumented:

```{literalinclude} ../../../examples/quickstart-embedded/ext/CMakeLists.txt
:language: cmake
:caption: ext/CMakeLists.txt
```

The build itself is an ordinary `west build`:

```console
$ west build -d build/ext ext -b mps2_an385 -- -DEMBEDDED_GCOV_DIR="$PWD/third_party/embedded-gcov"
```

It writes the extension, before stripping, to `build/ext/zephyr/mathops.llext` and the
notes file the report needs to
`build/ext/CMakeFiles/mathops_llext_lib.dir/src/ext.c.gcno`.

(coverage-embedded-stamp-guard)=
## Step 5: post-build: strip, and guard the `.gcno` stamp

Two things must happen after every build.

**Strip the constructor table.** The instrumented object carries an
`.init_array` entry for the gcov constructor, and **Zephyr 3.7's loader refuses
any extension containing one** (`-ENOEXEC` on `.rel.init_array`). The
constructor *function* stays in `.text`, where `cov_init`'s alias reaches it,
so only the table is stripped.

**Check the stamp.** Every compilation writes a random 32-bit stamp into both
the `.gcno` notes file and the `gcov_info` structure in the object. The report
refuses a `.gcda` file whose stamp does not match the `.gcno` file (*"stamp
mismatch with notes file"*). The classic way to hit that is a build graph that
recompiles the source (a fresh `.gcno` file with a fresh stamp) but ships a
**stale** `.llext`. The failure then surfaces minutes later, at report time, as
a confusing 0%.

`otto cov embedded-gcov finish` does both in one command, so the guard runs on
every build:

```text
Usage: otto cov embedded-gcov finish [OPTIONS] {elf} {out_llext}

Strip ELF into OUT_LLEXT, then check its gcov stamp matches the .gcno files.
```

| Argument or option | Type | Default | Description |
|---|---|---|---|
| `ELF` | path | required | The built extension, before stripping. |
| `OUT_LLEXT` | path | required | Where to write the stripped extension. |
| `--objcopy` | path | required | The target toolchain's `objcopy` (GNU or `llvm-objcopy`). otto never searches for one. |
| `--gcno-dir` | path | required | The directory holding the extension's `.gcno` files. |
| `-h`, `--help` | | | Show the help and exit. |

The example's build script runs it right after `west build`:

```{literalinclude} ../../../examples/quickstart-embedded/ext/build.sh
:language: bash
:caption: ext/build.sh
:start-at: '"$OTTO" cov embedded-gcov finish'
:end-at: '--gcno-dir'
```

What `finish` does, in order:

1. Strips the ELF with the `objcopy` you name, removing the constructor tables
   and the debug information. GNU `objcopy`, `llvm-objcopy` and an SDK's
   prefixed `objcopy` all take the same flags; your build script names your
   toolchain's.
2. Runs the same check as `otto cov check-stamp` on the stripped extension:
   every `.gcno` file under `--gcno-dir` must have its stamp in a `gcov_info`
   there. Point `--gcno-dir` at the extension's own object directory, since a
   tree holding several instrumented extensions fails the check.
3. Writes the stripped file under a temporary name beside `OUT_LLEXT` and
   renames it into place only once the check passes. When anything fails it
   removes that file and any earlier one at `OUT_LLEXT`, so a stale extension
   is never left to install.

On success it prints one line in this form, naming each stamp it matched:

```text
<OUT_LLEXT>: stamp <0x…> matches <--gcno-dir>
```

| Exit code | Meaning |
|---|---|
| `0` | The stripped extension's stamps match every `.gcno` file. |
| `1` | A stamp mismatch, missing or unreadable input, or an `objcopy` failure. The message names the file at fault. |

This turns a silent wrong-coverage report into an immediate build failure you
can act on. The {ref}`GCC page <coverage-gcc-stamp-guard>` describes the check
in detail: where the stamp sits, and how the binary's ELF header gives the
pointer width and byte order it is read in. To check a built extension without
stripping it, run `otto cov check-stamp`:

```console
$ otto cov check-stamp build/ext/zephyr/mathops.llext --gcno-dir build/ext/CMakeFiles/mathops_llext_lib.dir
```

(coverage-embedded-declare)=
## Step 6: declare the product

Declare the stripped extension as a product of the built-in `embedded` kind,
with `cov_init` called after each load, and point `[coverage.embedded]` at the
build tree that holds its `.gcno` files. The example project's entries:

```toml
[[products]]
name = "mathops"
kind = "embedded"
artifact = "build/ext/zephyr/mathops.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "dut" }

[coverage]
hosts = "dut"

[coverage.embedded]
build_dir = "build/ext"
```

Products for boards running different Zephyr versions can each point at their
own build tree:

```toml
[coverage.embedded.builds."3.7"]
build_dir = "build/ext-zephyr37"
```

`dump_fn` and `reset_fn` default to `cov_dump` and `cov_reset`; set them only
when your extension exports other names. What install, collection and a reset
do with these fields is in
[Embedded coverage configuration](embedded-reference.md#embedded-coverage-configuration).

(coverage-embedded-toolchain)=
## Step 7: name the cross `gcov`

The report decodes an embedded board's counters with its cross `gcov`. Name it
in a `toolchain` block on the board's host entry in `lab.json`
({ref}`per-host-toolchain`):

```json
{
    "ip": "192.0.2.1",
    "os_type": "zephyr",
    "toolchain": {
        "sysroot": "/opt/zephyr-sdk-0.16.8/arm-zephyr-eabi",
        "gcov": "bin/arm-zephyr-eabi-gcov",
        "lcov": "/usr/bin/lcov"
    }
}
```

`sysroot` is the Zephyr SDK's target directory, `gcov` is relative to it, and
`lcov` is the otto host's own copy. A board left without a `toolchain` block
falls back to a `gcov` found from the `.gcno` files under its build directory.

## Collect and report

Install the extension, run the tests with coverage on, then report the run:

```console
$ otto --lab mylab run install
$ otto --lab mylab test --cov
$ otto --lab mylab cov report <run dir>
```

The run collects each board's counters over its console after the tests, as
[How it works](embedded-reference.md#how-it-works) describes. The counters
land in the run directory under `cov/<host_id>/<product>/`, for example
`cov/dut/mathops/…/ext.c.gcda`. {doc}`../../../setup/tracks/embedded` reports
one extension across all three tiers.

## See also

- {doc}`embedded-reference`: how collection and resets work, and the board's
  limits.
- {doc}`../../host/embedded`: setting up an embedded board as a host.
- {doc}`../../../configuration/declared-products-tools`: every `embedded`
  parameter.
