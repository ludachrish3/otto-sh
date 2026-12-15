# Embedded (LLEXT) products

*How-to guide.*

Set up a Zephyr LLEXT product to report its coverage over the board's console.
For how the console pipeline works and the board's limits, see
{doc}`embedded-reference`.

Embedded RTOS targets (Zephyr) have no filesystem that otto can `scp` or
`sftp` from, so otto pulls their coverage over the console instead.

## Setting up a product

**The coverage runtime ships inside your extension, not in the base
image**: an instrumented extension is self-contained — it carries its
product code, the embedded-gcov runtime, and the entry points otto calls.
The complete working example is the one {doc}`../../../setup/tracks/embedded`
builds: its build script, CMake, and extension source.

### One extension, one translation unit

On Cortex-M targets Zephyr's LLEXT type is `ELF_OBJECT`: an extension is a
single relocatable object, which in practice means a single translation
unit. The pattern that follows from this is `#include`-composition — the
product sources and the embedded-gcov runtime sources are included into one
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

(coverage-embedded-vendoring)=
### Vendoring embedded-gcov, and the modern-GCC patch

Vendor embedded-gcov (a git submodule works well) — and note that upstream
was written for GCC ≤ 11. **Zephyr SDK toolchains from 0.16.x onward ship
GCC 12+, and the stock runtime miscompiles against them in two ways**:

1. GCC 12 added a `checksum` field to `struct gcov_info` (between `stamp`
   and `filename`). Without it the runtime reads `filename` four bytes
   early — a bus fault the moment it touches the name.
2. GCC 12 changed gcov record *length* fields from 32-bit words to bytes
   (`GCOV_TAG_FUNCTION_LENGTH` 3 → 12, `GCOV_TAG_COUNTER_LENGTH(N)`
   `N*2` → `N*2*4`). Without it `gcov` reports *"record size mismatch"*
   and 0% coverage despite a valid dump.

otto ships a patch covering both (plus routing the runtime's serial output
through `printk`) that supports GCC 12 through 14. `otto init --embedded-gcov`
writes it into your project (`third_party/embedded-gcov-patch`, with a starter
`cov_entry.c` beside it), and re-running it after an upgrade refreshes the
patch; {doc}`../../init` has the area's contract. To write the patch alone,
export it out of the installed otto, then apply it to your vendored copy:

```bash
otto cov embedded-gcov export patches
git -C third_party/embedded-gcov apply ../../patches/embedded-gcov-zephyr-gcc12plus.patch
```

`otto cov embedded-gcov check patches` compares a copy you keep with the one
this otto ships: exit 0 current, 1 differs, 2 absent. The patch applies to
upstream commit `7cc670697d0b9fa23f7d22ed5f6776164d7732e2`.

Build the extension and run the report's cross-`gcov` with the **same** GCC
(i.e. the same Zephyr SDK) — the runtime hard-codes gcc's internal structs,
so mixing compiler versions across those steps reintroduces exactly the
failures the patch fixes.

### Entry points: `cov_init`, `cov_dump` and `cov_reset`

GCC registers each instrumented TU by emitting an `.init_array` constructor
that calls `__gcov_init` — but Zephyr 3.7's LLEXT loader never runs an
extension's constructors, and the constructor is a *local* symbol that
`llext call_fn` cannot reach by name. The fix (possible because the
extension is a single TU) is an exported wrapper that calls the constructor
through an assembler alias. The same pattern exports a reset entry point, so
one complete set of exports looks like this:

```{literalinclude} ../../../../src/otto/coverage/embedded_gcov/starter/cov_entry.c
:language: c
:start-after: "// doc: begin entry-points"
:end-before: "// doc: end entry-points"
```

`otto init --embedded-gcov` writes this starter under `third_party/embedded-gcov-patch-consumer/`; copy it into your extension's sources. If the
alias fails to link, find the generated constructor's name with
`nm <ext>.llext | grep _sub_I`.

The runtime lifecycle over the console is then:
`llext load_hex` → `call_fn <ext> cov_init` → exercise the product →
`call_fn <ext> cov_dump`, and `call_fn <ext> cov_reset` whenever counters are
cleared ({ref}`coverage-embedded-reset` lists when). Otto issues all of
them: the load and `cov_init` are the `embedded` product's `install`, the
dump is collection's, and the reset belongs to {doc}`../clean` — see
[Embedded coverage configuration](embedded-reference.md#embedded-coverage-configuration).

### Build: instrument only the extension

With Zephyr's `add_llext_target()`, coverage flags attach to the extension's
library target — the (throwaway) host app stays uninstrumented:

```{literalinclude} ../../../examples/quickstart-embedded/ext/CMakeLists.txt
:language: cmake
:caption: ext/CMakeLists.txt
```

(coverage-embedded-stamp-guard)=
### Post-build: strip, and guard the `.gcno` stamp

The instrumented object carries the `.init_array` entry for the gcov ctor,
and **Zephyr 3.7's loader refuses any extension containing one**
(`-ENOEXEC` on `.rel.init_array`). The ctor *function* stays in `.text`,
where `cov_init`'s alias reaches it, so the table is stripped after the build.

Every compilation also stamps a random 32-bit value into both the `.gcno`
notes file and the `gcov_info` struct baked into the object. The report step
refuses a `.gcda` whose stamp doesn't match the `.gcno` (*"stamp mismatch
with notes file"*) — and the classic way to hit that is a build graph that
recompiles the source (fresh `.gcno`, fresh stamp) but re-ships a **stale**
`.llext`. The failure surfaces minutes later, at report time, as a confusing
0%.

One command does both, so the guard runs on every build:

```{literalinclude} ../../../examples/quickstart-embedded/ext/build.sh
:language: bash
:caption: ext/build.sh
:start-at: '"$OTTO" cov embedded-gcov finish'
:end-at: '--gcno-dir'
```

`finish` strips the ELF into the second path, removing the constructor tables
and the debug info, with the objcopy `--objcopy` names. GNU objcopy,
`llvm-objcopy` and an SDK's prefixed objcopy all take the same flags; otto
never looks for one itself, so your build script names your toolchain's.
`finish` then runs the check `otto cov check-stamp` runs, on the stripped
extension: every `.gcno` under `--gcno-dir` must have its stamp in a
`gcov_info` there. Point `--gcno-dir` at the extension's own object
directory, since a tree holding several instrumented extensions fails. Exit 0
means they agree. Any mismatch, missing or unreadable input, or objcopy
failure exits 1 with a message naming the file at fault, which turns a silent
wrong-coverage report into an immediate, actionable build failure. `finish`
writes the stripped file under a temporary name beside the second path and
renames it into place only once the check passes. When anything fails it
removes that file and any earlier one at the second path, so a stale
extension is never left to install.

The {ref}`GCC page <coverage-gcc-stamp-guard>` describes the check, where the
ship step is a deploy rather than `llext load_hex`: where the stamp sits, and
how the binary's ELF header gives the pointer width and byte order it is read
in. To check a built extension without stripping it, run
`otto cov check-stamp EXTENSION --gcno-dir DIR`.

(coverage-embedded-declare)=
### Declare the product

Declare the stripped extension as a product of the built-in `embedded` kind,
with `cov_init` called after each load, in `.otto/products.jsonnet`:

```jsonnet
[
  {
    name: 'my_product_cov',
    kind: 'embedded',
    artifact: 'product/build/zephyr/my_product_cov.stripped.llext',
    call_after_load: ['cov_init'],
    match: { os_name: 'Zephyr' },
  },
]
```

and point `[coverage.embedded]` in `.otto/settings.toml` at the build tree
that holds its `.gcno`:

```toml
[coverage.embedded]
build_dir = "product/build"
```

What install, collection and a reset do with these fields is in
[Embedded coverage configuration](embedded-reference.md#embedded-coverage-configuration).

(coverage-embedded-toolchain)=
### Toolchain for embedded coverage

The report decodes an embedded board's counters with its cross-`gcov`. Name it
on the board's host entry in `lab.json`, in a `toolchain` block:
`sysroot` is the Zephyr SDK's target directory (for example
`/opt/zephyr-sdk-0.16.8/arm-zephyr-eabi`), `gcov` is
`bin/arm-zephyr-eabi-gcov`. {ref}`per-host-toolchain` has the fields and this example.

## Collecting and reporting

Run the tests with coverage on, then report the run:

```bash
otto --lab <lab> test --cov
otto --lab <lab> cov report <run dir>
```

The run collects each board's counters over its console after the tests, as
[How it works](embedded-reference.md#how-it-works) describes, and
{doc}`../../../setup/tracks/embedded` reports one extension across all three
tiers.
