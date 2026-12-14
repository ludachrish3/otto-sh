# otto_kmodcov: the rules

*Reference.*

The rules behind {doc}`kernel-modules`, the how-to for collecting a kernel
module's coverage: what the `module` method's library does, how its counts add
up across loads, and which kernels, ISAs and compilers it builds for; then the
init and exit routines and what the report shows, which hold for either
method. The example module is `qs_wordcount`, from the
{doc}`kernel-module track <../../../setup/tracks/kmod>`.

## The library

`otto_kmodcov` (`src/otto/kmodcov/` in otto's tree; shipped in the wheel) is a
small GPL kernel module every instrumented consumer links against — a
"library" in kernel space is just another loadable module that exports
symbols. It vendors both of the kernel's own gcov backends — `gcc_4_7.c`
for gcc (every format from gcc 4.7 to 15) and `clang.c` for clang (11 and
newer) — and builds whichever matches the compiler building it, exporting
that family's runtime symbols (`__gcov_init` and the `__gcov_merge_*` set,
or `llvm_gcov_init` and the `llvm_gcda_*` callbacks) so an instrumented
object links, plus the two calls a consumer actually drives:

```{literalinclude} ../../../../src/otto/kmodcov/kmodcov.h
:language: c
:start-at: "int kmodcov_register"
:end-at: "void kmodcov_unregister(struct module *mod);"
```

Registering creates `/sys/module/<module>/kmodcov/dump` and `.../reset` —
two write-only sysfs files beside the `parameters/` directory the loader
gives every module, so the module method needs no `CONFIG_DEBUG_FS` — and
gives the module a private **accumulator** — a copy of each instrumented
object's counters. Writing to `dump` adds the live counters into the
accumulator, zeroes the live ones, and writes the accumulator out as
`<cov_dir>/<absolute object path>.gcda`; because the accumulator holds the
running total and the live counters start over every time, two dumps in
one load add correctly instead of double-counting. Writing to `reset` zeroes
both. A module registered twice without an unregister between is refused
(`-EBUSY`), and a control file that cannot be created fails the
registration, so an `insmod` that succeeds has both files.

### Counts across loads

A module's counts accumulate across loads, the way a user-space program's
do across runs: load, exercise, unload, load again, exercise, unload, and
the `.gcda` files hold both loads' hits, until a clean deletes them. Each
load seeds an object's accumulator once, from the object's `.gcda` already
on disk, at that object's first dump and before the dump writes. Until
then the object is *pending*; afterwards it is *seeded* (the file was added
in, or there was none) or *skipped*, and neither reads the file again
during that load.

- **Reset stops a seed.** Writing to `reset` zeroes the live counters and
  the accumulator and skips every object, so a reset before the first dump
  means the file is never read. otto's clean ({doc}`../clean`, which
  `--cov-clean` runs too) resets a loaded module, then deletes the files:
  whatever dump runs between the two writes zeroed counters and cannot
  bring the old counts back. The `reset` file itself never deletes one.
- **A file that does not match is overwritten.** The whole file is checked
  against the loaded object before any of it is added: the gcov magic and
  version, the object's stamp, every function's checksums, and every
  record's length against the file's size. A file from another build —
  the module was rebuilt without a clean — adds nothing; the kernel log
  says once which file and why (`<module>: <file> does not match this
  object (<reason>); not adding its counts, and this dump overwrites it`)
  and that dump replaces it with this load's counts.
- **A file that cannot be read is kept.** An I/O or allocation failure
  leaves the object pending: a sysfs `dump` keeps the counts in memory,
  does not touch the file, fails with the error, and warns once in the
  kernel log. Each later dump retries. The unload's dump is the last
  chance: it retries once, and if it still fails it writes this load's
  counts and warns that the earlier loads' counts in that file are lost.

The `KMODCOV_INTERFACE` number does not change with this behaviour — a
consumer needs no rebuild — but the library itself does: it comes with an
otto release, and a lab picks it up by re-exporting the sources
(`otto cov kmodcov export`, or `otto init --kmodcov`) and rebuilding the
`otto_kmodcov` dev tool.

## Another kernel, ISA or compiler

`otto_kmodcov` parses what the consumer's compiler emitted, which fixes the
one rule that binds every build: **the library and its consumers are built
by the same compiler family, and for gcc by the same major version.**
gcc's `gcov_info` layout is chosen by `__GNUC__` when the library is
compiled, so a consumer from another gcc major is refused at `KMODCOV_INIT()`,
loudly: `dmesg` names both majors, `KMODCOV_INIT()` returns `-EPROTO`, and a
consumer that returns that error from its init routine — the pattern in
[Instrumenting a module](kernel-modules.md#instrumenting-a-module) —
does not load at all. Nothing quietly reports less coverage than the build
asked for. A consumer from the other family never gets that far: the library
exports only its own family's runtime symbols, so `insmod` fails with
`Unknown symbol __gcov_init` (a gcc consumer on a clang-built library) or
`Unknown symbol llvm_gcov_init` (the reverse).
clang's file format changed at clang 21 (its stamp went from `408*` to
`B11*`), but the `llvm_gcda_*` calls the library answers did not, so for
clang the rule is just the family and kbuild's own floor of clang 11. What
each installed compiler was last measured to do, contract by contract, is
the {ref}`compatibility matrix <kmodcov-matrix>`.

The library's `build.sh` and the example's `module/Makefile` take the kernel
tree and the toolchain from the environment exactly as your own module's build
would, and pass them to kbuild unchanged:

| Variable | Meaning |
|---|---|
| `KDIR` | the kernel tree: a distro headers package or a prepared source tree, anywhere (default `/lib/modules/<release>/build`) |
| `ARCH`, `CROSS_COMPILE` | the target architecture and the cross toolchain prefix, as kbuild takes them |
| `LLVM=1` | build with clang, lld and the LLVM binutils |
| `CC` | one specific compiler, such as `gcc-12` (passed on kbuild's command line, where it overrides the kernel's own choice) |
| `KMAKEFLAGS` | extra `make` arguments, verbatim: the place for `CONFIG_*` overrides |

A module for another architecture is built against a kernel tree prepared
for that target, and a module meant to be loaded needs that tree's real
`Module.symvers`; an old kernel's modules are built with a compiler of that
kernel's own era. {doc}`../../../developing/kmodcov-provisioning` has the
cross-build recipe, what the build machine needs for it, and how otto
provisions old kernels and their compilers.

A stock kernel's config was written for the compiler that built it, and
kbuild applies that config's compiler-specific flags to every external
module. Two cases need `KMAKEFLAGS`, both proven on Ubuntu's
`6.8.0-86-generic`, configured for gcc 13:

- **clang against a gcc-built kernel**: tell kbuild the compiler is clang
  and replace the two gcc-only flags it rejects —
  `LLVM=1 KMAKEFLAGS="CONFIG_CC_IS_GCC= CONFIG_GCC_VERSION=0 CONFIG_CC_IS_CLANG=y CONFIG_CLANG_VERSION=180103 CONFIG_CC_IMPLICIT_FALLTHROUGH=-Wimplicit-fallthrough CONFIG_UBSAN_BOUNDS_STRICT= CONFIG_UBSAN_ARRAY_BOUNDS=y"`
  (`CONFIG_CLANG_VERSION` is `clang -dumpversion` as one number). A
  clang-built kernel needs none of this.
- **a gcc older than the kernel's**: tell kbuild the real version (it gates
  flags on `CONFIG_GCC_VERSION`) and turn off the options whose flags your
  gcc names in its error — for gcc 9, 10 and 11 against that kernel,
  `CC=gcc-11 KMAKEFLAGS="CONFIG_GCC_VERSION=110500 CONFIG_SHADOW_CALL_STACK= CONFIG_INIT_STACK_ALL_ZERO= CONFIG_ZERO_CALL_USED_REGS="`.
  gcc 12 and newer need nothing there.

Getting a module to load is not the same as getting its counters read
back. The gcov that reads them is chosen per product by the data's own
stamp, unless the bed host's `toolchain.gcov` names one; the rule, and the
failure naming the package when a tool is missing, are on the
{ref}`main coverage page <coverage-gcov-resolution>`. What
naming `llvm-cov` there means for otto is [clang's own page](clang.md).

A clang build records the inlined kernel-header records differently:
clang's `.gcno` records no compilation directory, or a placeholder otto
ignores (gcc 9+ records it), so those records are relative to the kernel
tree, and the reporting machine usually has no such file. That does not
fail the capture: gcov reads the counters from the notes and data files, so
a missing source file is never an error. Each header path otto cannot place in the project is logged — at INFO when no
project file shares its name, the usual case for a kernel header, and as a
warning when a project file of that name exists but its path does not match;
those records are kernel headers,
never the module's own files, and they need no setting.

## Kernel versions

The library builds against every kernel from 2.6.32 on, proven through 6.17,
each compiled with a gcc of its kernel's own era, 4.7 for 2.6.32 up to 15
for 6.17. Every kernel-facing call goes through a `KMODCOV_` name whose
default `kmodcov_compat.h` chooses by `LINUX_VERSION_CODE`, and a
`kmodcov_local.h` beside the sources defines a name first to replace its
default outright (see [Getting the library](kernel-modules.md#getting-the-library)). The
2.6.39 to 3.5 window is the one stretch no kernel in otto's set has run:
from 2.6.39 to 3.0 upstream had renamed `path_lookup()` to
`kern_path_parent()`, and from 3.1 to 3.5 `kern_path_create()` existed
without `done_path_create()`. The header carries an arm for each half,
marked UNTESTED in a comment beside the code that names the headers column
which would prove it; a module on those kernels builds, and the caveat sits
where the reader is. A kernel whose version
number lies about its APIs (a distribution kernel with backports) gets the
same remedy, a `kmodcov_local.h` that defines the name. On the beds' 6.8
kernel the arm each name selects for 6.8 runs live, which is the newest for
every name but `KMODCOV_MKDIR` (its 6.3 to 6.14 arm); every other proven arm
is build-proven (compiled against that kernel's tree, never loaded) on the
kernel columns of the {ref}`compatibility matrix <kmodcov-matrix>`, and the
two untested arms are proven by nothing yet.

gcc 4.7 and 4.8 lay out 8 counter kinds per unit, not the 9 of gcc 4.9.
A library built with gcc 4.7 or 4.8 by an earlier otto counted 9, misread
every unit and failed every consumer load with `-ENOMEM`; rebuild it with
this otto. The library now checks its gcc's layout when it compiles (a
wrong table stops the build with `size of array 'kmodcov_layout_...' is
negative`) and checks a consumer's first unit when it loads: a unit it
would misread fails the load with `-EINVAL` and the kernel log line
`otto_kmodcov: <module>: the first unit's coverage data is not laid out as
this library expects`. gcc 4.8 is build-proven only; no load with it has
been checked yet.

| name | what it does | arms by kernel version | proven by |
|---|---|---|---|
| `KMODCOV_MKDIR(path)` | create the last component of an absolute path whose parents exist; `-EEXIST` counts as success | below 2.6.39 `path_lookup` + `lookup_create`; 2.6.39–3.0 the same with `kern_path_parent` (untested); 3.1–3.5 `kern_path_create` with `done_path_create` written out (untested); 3.6–4.0 `kern_path_create` with `->d_inode`; 4.1–5.11 `d_inode()`; 5.12–6.2 `mnt_user_ns`; 6.3–6.14 `mnt_idmap`; 6.15+ `vfs_mkdir` returns the dentry | `2.6.32`, `3.13`, `4.4`, `5.15`, the beds' 6.8 live, and the 6.8 tree (`x86_64-cross`), `6.17`, the untested arms: none |
| `KMODCOV_FILE_WRITE(file, buf, len, ppos)` | write a kernel buffer at `*ppos`, advancing it | below 3.9 `vfs_write` under `set_fs`; 3.9–4.13 `kernel_write` with the offset by value; 4.14+ `kernel_write` by pointer | `2.6.32`, `3.13`, `5.4` |
| `KMODCOV_FILE_READ(file, buf, len, ppos)` | read into a kernel buffer from `*ppos`, advancing it — the seed of [counts across loads](#counts-across-loads) | below 4.14 `kernel_read` with the offset by value; 4.14+ `kernel_read` by pointer | `2.6.32`, `3.13`, `4.4`, `5.4` |
| `KMODCOV_BIG_ALLOC` / `KMODCOV_BIG_FREE` | the `.gcda` image buffer | below 4.12 `vmalloc`/`vfree`; 4.12+ `kvmalloc`/`kvfree` | `4.4`, `5.4` |
| `KMODCOV_WITHIN_MODULE(addr, mod)` | whether an address is the module's | below 3.17 `within_module_core` or `within_module_init`; 3.17+ `within_module` | `3.13`, `4.4` |
| `list_first_entry_or_null`, `list_last_entry`, `list_next_entry`, `__list_del_entry` | the list helpers the clang backend uses | provided below 3.10, 3.13, 3.13 and 2.6.38 | `2.6.32`, `3.13` (the "build: the clang backend's unit compiles with the column's gcc" row) |
| `pr_warn` | the kernel-log warnings of [counts across loads](#counts-across-loads) | `pr_warning` where the kernel has no `pr_warn` (below 2.6.37) | `2.6.32` |
| `KMODCOV_ALLOC`, `KMODCOV_ALLOC_ARRAY`, `KMODCOV_STRDUP`, `KMODCOV_MEMDUP`, `KMODCOV_ASPRINTF`, `KMODCOV_FREE`, `KMODCOV_DEFINE_LOCK`, `KMODCOV_LOCK`, `KMODCOV_UNLOCK`, `KMODCOV_SYSFS_DIR`, `KMODCOV_SYSFS_DIR_PUT`, `KMODCOV_SYSFS_GROUP`, `KMODCOV_SYSFS_GROUP_REMOVE` | allocation, the lock, the sysfs control files | one default each, unchanged since 2.6.32 | every column |

The contract an override must keep: `KMODCOV_ALLOC` and `KMODCOV_ALLOC_ARRAY`
return zeroed memory; `KMODCOV_FREE` and `KMODCOV_BIG_FREE` accept `NULL`;
whatever `KMODCOV_ALLOC`, `KMODCOV_ALLOC_ARRAY`, `KMODCOV_STRDUP`, `KMODCOV_MEMDUP`
and `KMODCOV_ASPRINTF` return is releasable by `KMODCOV_FREE`, and
`KMODCOV_BIG_ALLOC`'s by `KMODCOV_BIG_FREE` — a mismatched pair corrupts rather
than fails. `KMODCOV_MKDIR` returns `0`, `-EEXIST` or another negative errno;
`KMODCOV_FILE_WRITE` returns the bytes written or a negative errno, and
`KMODCOV_FILE_READ` the bytes read (`0` at the end of the file) or a
negative errno.

A reader writes one of these for a distribution kernel whose version number
lies about its APIs, or to replace an untested arm that misbehaves:

```c
/* kmodcov_local.h */
#define KMODCOV_MKDIR(path) my_mkdir(path)
```

(kmod-init-coverage)=
## The init and exit routines

A module's init routine runs once, at `insmod`, and its exit routine once,
at `rmmod`. Their lines count only in a run whose counters were zeroed before
the load and collected after the unload:

- **A module loaded before the run loses its init routine.** With coverage
  on, `otto test` resets every instrumented product's counters before any
  test runs ({ref}`coverage-cov-clean-failures`), and for a loaded module
  that reset is its sysfs `reset` file, which zeroes what the init routine
  counted at load. `otto cov clean` resets it the same way
  ({doc}`../clean`). Unload the module before the run (`otto run
  uninstall`), and a test's `ensure("installed")` loads it after the reset:
  the init routine then counts.
- **A module still loaded at the fetch loses its exit routine.** A loaded
  module is dumped through its sysfs `dump` file, which counts everything the
  module ran so far but not the exit routine. Unload it before `otto test
  --cov`'s post-run fetch — a test class's teardown does
  ({ref}`kmod-teardown-ensure`) — and the exit dump `KMODCOV_EXIT()` writes
  is what the fetch collects.

## What the report shows

If `otto cov report` fails outright instead of showing anything below — a
gcov version mismatch — see
the remedies under
[Another kernel, ISA or compiler](#another-kernel-isa-or-compiler)
above.

A module's report tracks the translation units compiled with
`$(KMODCOV_CFLAGS)` — `qs_main.c` and `wordcount.c` in the example. The two
sentinel objects are compiled without those flags, so they are not
coverage-instrumented and contribute no coverage records. The
{doc}`kernel-module track <../../../setup/tracks/kmod>` reports one module
across all three tiers.

### Reading kernel-module line counts

Kbuild compiles a module with the kernel's own optimization flags, usually
`-O2`, and `$(KMODCOV_CFLAGS)` adds only the coverage flags. At that level the
compiler merges code, and gcov can tie a line to a block the optimized code
never runs. Two such lines are common: a `return` that the compiler folded
into a shared exit path, and the closing `}` of the exit routine. They read as
never hit even after the code ran, so a fully exercised module usually stays
below 100% line coverage. Check the remaining lines in the annotated source
before you write tests for them.
