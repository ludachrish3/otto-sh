# Kernel-module coverage

A `kind = "kmod"` product is a Linux kernel module, loaded and unloaded with
`insmod`/`rmmod` instead of staged and run. Declaring one and managing it with
otto needs nothing on this page: the product entry alone is enough, and it is
documented under [The `kmod` kind](../../../configuration/declared-products-tools.md#the-kmod-kind).

This page is for when you also want to **measure** the module. Coverage is
optional, and there are two ways to collect it: the `kernel` method and the
`module` method. Only the `module` method uses `otto_kmodcov`, the library
most of this page describes.

## Choosing a method

The product's `coverage` field names the method:

| `coverage` | When to use it | What you build and declare |
|---|---|---|
| `"none"` (the default) | you do not measure the module | nothing beyond the product entry |
| `"kernel"` | the host's kernel has its own gcov: it was built with `CONFIG_GCOV_KERNEL` and has debugfs mounted, as development and debug kernels often are | the module compiled with the kernel's gcov profiling, and the product's `gcov_path`. No `otto_kmodcov` ([The `kernel` method](#the-kernel-method)) |
| `"module"` | the host's kernel has no gcov of its own, which is most production and distribution kernels | `otto_kmodcov` built for that kernel and declared as a dev tool, and the module instrumented for it ([The `module` method](#the-module-method-otto_kmodcov)) |

`otto_kmodcov` is a convenience: otto ships it so that a module can be
measured on any kernel, including one you cannot rebuild. When the kernel
already has gcov, prefer the `kernel` method and skip the library entirely.
To check a host, look for the tree the kernel's gcov creates:

```bash
otto host <id> exec --sudo 'sh -c "test -d /sys/kernel/debug/gcov && echo kernel-gcov || echo no-kernel-gcov"'
```

It prints `kernel-gcov` when the tree is there. `no-kernel-gcov` has two
causes: the kernel was built without `CONFIG_GCOV_KERNEL`, which calls for the
`module` method, or it was built with it and debugfs is not mounted, in which
case mount it (`mount -t debugfs none /sys/kernel/debug`) and use the `kernel`
method.

One rule holds for both methods: a module's init routine counts only when the
module is loaded after the counters are reset, and its exit routine only when
the module is unloaded before they are fetched. {ref}`kmod-init-coverage` and
[what the report shows](#what-the-report-shows) explain it in the `module`
method's terms.

The `.ko` crosses to the host before the `insmod` whatever the method, and
where it lands is the entry's `stage_dir` — one field, one rule, on every kind
that places a file: see {doc}`../../../configuration/declared-products-tools`.
The staged copy is removed once the module is resident.

## The `kernel` method

When the kernel itself has `CONFIG_GCOV_KERNEL`, the kernel maintains
counters for every compiled-in and loaded object that was built with
profiling, under its own `/sys/kernel/debug/gcov/` tree, keyed by the absolute
path the object was built at. There is no library to build, no sentinel
files and no macros in the module's source. Compile the module with the
kernel's own profiling switch, `GCOV_PROFILE := y` in the module's `Kbuild`
(the kernel's gcov documentation, `Documentation/dev-tools/gcov.rst`, covers
it), and declare the product with `coverage = "kernel"` and its `gcov_path`:

```toml
[[products]]
name = "mymod"
kind = "kmod"
artifact = "module/mymod.ko"
coverage = "kernel"
# The module's build directory, under the kernel's gcov tree.
gcov_path = "/sys/kernel/debug/gcov/home/me/project/module"
match = { id = "dut" }
```

`gcov_path` is `/sys/kernel/debug/gcov` followed by the absolute path of the
directory the module was built in, on the machine that built it: a module
built in `/home/me/project/module` has its counters under
`/sys/kernel/debug/gcov/home/me/project/module`. It points the product at its
own subtree of that tree, and otto
copies the `.gcda` entries under it into `cov_dir` — debugfs entries report
size 0, so `scp` cannot fetch them directly, and this copy is the materialize
step. Resetting writes each entry under `gcov_path` individually, never the
tree's own global reset, which would zero every other loaded module's counters
along with this one's. See
{doc}`../../../configuration/declared-products-tools` for the parameter
table.

## The `module` method: `otto_kmodcov`

```{admonition} Optional
:class: note

`otto_kmodcov` is optional. You need it only when you want coverage for a
module **and** the host's kernel cannot provide a gcov tree in debugfs
(`/sys/kernel/debug/gcov`). A module with no coverage, or on a kernel that has
that tree, needs none of it.
```

Use this method when the host's kernel has no gcov of its own. Everything from
here to [Declaring the module and its library](#declaring-the-module-and-its-library)
is about this method only: what the library is, how to get and build it, and
how to instrument a module for it. The
{doc}`kernel-module track <../../../setup/tracks/kmod>` walks the same steps
on an example.

## What a module lacks

A user-space product needs nothing beyond `--coverage`: gcc's own
constructor registers each translation unit's counters before `main` runs,
and `__gcov_exit` flushes them when the process exits. Neither half of that
exists for an out-of-tree module on a stock kernel. `CONFIG_CONSTRUCTORS`
is off, so the kernel never runs a module's constructors and plain
`-fprofile-arcs` registers nothing with anyone. `CONFIG_GCOV_KERNEL` is
off too, so there is no in-kernel gcov and no
`/sys/kernel/debug/gcov/` tree to fall back on.

The way through is to run those constructors ourselves. Plain
`-fprofile-arcs` still emits one per translation unit — gcc's calls
`__gcov_init`, clang's `llvm_gcov_init` — into the module's `.init_array`;
the kernel keeps that section, it just never walks it. Two tiny sentinel
objects, linked first and last in the module's object list, bracket the
section so a runtime can call every constructor between them at the
module's own request. `otto_kmodcov` is that runtime.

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

## Getting the library

- **Setting up or refreshing a project's kmodcov area: `otto init --kmodcov`.**
  It vendors the library into `third_party/otto_kmodcov` (`--kmodcov-dir`
  names another directory), and writes a consumer starter beside it,
  `third_party/otto_kmodcov-consumer/`: the two sentinel files, a
  `Kbuild.example` and a `README.md`. Copy the sentinels and the Kbuild
  fragment beside your module. When `.otto/settings.toml` declares no
  `kmodcov` entry yet, it also appends a commented `[[dev_tools]]` entry to
  fill in. Re-run it after upgrading otto: it refreshes the vendored library
  and keeps the starter and your settings as they are. See {doc}`../../init`
  for the area's full detect/validate/scaffold contract.
- **The library sources alone: `otto cov kmodcov export <dir>`.** It writes
  the same sources with none of the rest of that scaffolding, which suits a
  tree otto did not scaffold, a CI job that vendors the library itself, or
  a re-export after an upgrade into a project that deleted the starter once
  its sentinels were copied, where `otto init --kmodcov` would write the
  missing starter files again.
  Commit the directory. A machine that only builds the module needs no otto
  at all. See {doc}`../index`.
- **Staying current**: `otto cov kmodcov check <dir>` exits 0 when the
  directory is current, 1 when it differs (naming the files and the otto
  that exported them), or 2 when it is absent; run it in CI. `otto init`
  reports the same drift as a warning for every declared kmodcov `source`.
  Neither command notices a file that a later otto no longer ships — both
  walk only the list of files this otto currently ships — so a re-export
  after an upgrade can leave such a file behind, for the project's own diff to
  catch.
- **Kernel differences**: the library builds from 2.6.32 on; the 2.6.39 to
  3.5 window builds from arms no kernel in the proof set has run, marked
  untested in the header, and a `kmodcov_local.h` beside the sources replaces
  one kernel-facing name at a time. `Kbuild` force-includes that file with
  `-include` whenever it exists, ahead of `kmodcov_compat.h`'s own `#ifndef`
  defaults, so a rebuild is all that is needed. See
  [Kernel versions](#kernel-versions) for the range, the names and the
  contract. `check` ignores the file and `export` never overwrites it.
- **What otto checks**: the built `.ko`'s `MODULE_VERSION`
  (`<otto version>+kmodcov<n>`, read directly off the file, no host tool)
  must carry this otto's interface number — checked at lab load when the
  file already exists, and checked again, unconditionally, at every
  `install` — the load driven by the `[[dev_tools]]` entry of
  [Declaring the module and its library](#declaring-the-module-and-its-library)
  below — before the library is loaded. `vermagic` and the compiler are
  what the module itself already reports: see [Building](#building) for the
  `vermagic` rule and
  [Another kernel, ISA or compiler](#another-kernel-isa-or-compiler) for the
  compiler-family one.

## Instrumenting a module

The worked example on this page is `qs_wordcount`, the module of the example
project of the {doc}`kernel-module track <../../../setup/tracks/kmod>`: a word
counter driven through two module parameters, under `module/`. A project that
reports coverage for a module must own that module's sources and build them
in place: coverage capture anchors every measured file to a committed git blob
under the project root. The library's own `README.md` — the copy you hold,
e.g. `third_party/otto_kmodcov/README.md` (`src/otto/kmodcov/README.md` in
otto's own source tree) — documents the same three steps that follow, in more
general terms, for any consumer.

A consumer becomes coverage-instrumented in three steps:

**1. Sentinels.** Link two tiny objects — one built from a file containing
only `KMODCOV_SENTINEL_BEGIN;`, one from a file containing only
`KMODCOV_SENTINEL_END;` — first and last in the object list, so `ld -r`'s
input-order guarantee (and the module linker script's `SORT(.init_array.*)`
then `.init_array` layout) keeps them, and only them, outside the
constructors every instrumented object contributes — `KMODCOV_INIT()` calls
what lies between. That is every constructor, not only gcov's: a module of
your own with `__attribute__((constructor))` functions linked between the
sentinels has those run by `KMODCOV_INIT()` too, which is what a
`CONFIG_CONSTRUCTORS` kernel would have done for them. The same Kbuild also
applies the flags step below to each instrumented object:

```{literalinclude} ../../../examples/quickstart-kmod/module/Kbuild
:language: make
:caption: module/Kbuild
```

The two sentinel files are the ones `otto init --kmodcov` writes into its
consumer starter, copied beside the module ([Getting the
library](#getting-the-library)).

The module's `Makefile` hands kbuild the library's build directory as
`KMODCOV` and its `Module.symvers` as `KBUILD_EXTRA_SYMBOLS`, so the
module's references to the library's exports resolve:

```{literalinclude} ../../../examples/quickstart-kmod/module/Makefile
:language: make
:caption: module/Makefile
```

**2. Flags.** Compile every instrumented object with `$(KMODCOV_CFLAGS)`,
defined by the library's own Kbuild fragment:

```{literalinclude} ../../../../src/otto/kmodcov/consumer.mk
:language: make
```

**3. Macros.** Call `KMODCOV_DECLARE()` at file scope, `KMODCOV_INIT()` first in
the module's init routine, and `KMODCOV_EXIT()` last in its exit routine — and
first on every error return of the init routine after `KMODCOV_INIT()` has
succeeded. The registration holds the module's own sysfs directory; a module
that leaves it held cannot be freed, and `insmod` or `rmmod` waits forever:

```{literalinclude} ../../../../src/otto/kmodcov/kmodcov.h
:language: c
:start-at: "/* File scope, once per consumer"
:end-at: "#define KMODCOV_EXIT() kmodcov_unregister(THIS_MODULE)"
```

The example applies all three at the call sites they describe. Declaring the
parameter, at file scope:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "KMODCOV_DECLARE();"
:end-at: "KMODCOV_DECLARE();"
```

Registering, first in the init routine, failing the module load if it
fails:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "int err = KMODCOV_INIT();"
:end-at: "return err;"
```

And unregistering, as the last statement of the exit routine — so the exit
dump `kmodcov_unregister` performs sees everything the exit routine did
before it:

```{literalinclude} ../../../examples/quickstart-kmod/module/qs_main.c
:language: c
:start-at: "static void __exit qs_exit(void)"
:end-at: "KMODCOV_EXIT();"
```

## Building

Build against the headers of the kernel release the module will **load
into** — a `.ko`'s `vermagic` string must match that release exactly, and a
mismatch fails `insmod` with a message only the kernel log explains, which
`otto host exec --sudo` ({doc}`../../host/exec`) reads:

```bash
otto host <id> exec --sudo dmesg
```

The vendored copy's own `build.sh <build-dir> [<release>]`
(`third_party/otto_kmodcov/build.sh` in a user's project; `src/otto/kmodcov/build.sh`
in otto's own tree — the same script, copied verbatim by `export`) takes
the release as its second, optional argument, defaulting to the build
machine's own running kernel when none is given, and checks the resulting
`.ko`'s `vermagic` against it — `KDIR` names a different
kernel tree to build against instead, and the release then comes from that
tree (see below). The library builds **out of tree**: it is never itself a
measured product, so `build.sh` copies its sources into a scratch directory
and builds them there against `/lib/modules/<release>/build`. The consumer
builds **in place**, next to its own committed sources, for the reason
given above. The example builds both, library first, from its project root:

```bash
third_party/otto_kmodcov/build.sh build/kmodcov
make -C module
```

For a host running another release, pass it to both:
`third_party/otto_kmodcov/build.sh build/kmodcov <release>` and
`make -C module KDIR=/lib/modules/<release>/build`.

Check the module's own `vermagic` the same way before it ships anywhere:
`modinfo -F vermagic module/qs_wordcount.ko` names the release it was built
for. Only the library's `.ko` carries `modinfo -F version`:
`<otto version>+kmodcov<n>`, naming the otto that exported the sources and the
interface they implement — the consumer's own `.ko` carries no such stamp, and
otto never looks for one there, only on the kmodcov dev tool's own artifact
(see [Getting the library](#getting-the-library) above for what otto checks).

## Another kernel, ISA or compiler

`otto_kmodcov` parses what the consumer's compiler emitted, which fixes the
one rule that binds every build: **the library and its consumers are built
by the same compiler family, and for gcc by the same major version.**
gcc's `gcov_info` layout is chosen by `__GNUC__` when the library is
compiled, so a consumer from another gcc major is refused at `KMODCOV_INIT()`,
loudly: `dmesg` names both majors, `KMODCOV_INIT()` returns `-EPROTO`, and a
consumer that returns that error from its init routine — the pattern above —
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
tree, and the reporting machine usually has no such file. That no longer
fails the capture: otto runs every capture with `--ignore-errors source`, so
a missing source file is never an error. Each header path otto cannot place in the project is logged — at INFO when no
project file shares its name, the usual case for a kernel header, and as a
warning when a project file of that name exists but its path does not match;
those records are kernel headers,
never the module's own files. If you have the kernel tree on the reporting
machine, `["--base-directory", "<kernel tree>"]` in the bed host's
`toolchain.lcov_args` ({doc}`../../../configuration/lab/coverage-toolchain`'s toolchain
table) lets lcov resolve them instead.

## Kernel versions

The library builds against every kernel from 2.6.32 on, proven through 6.17,
each compiled with a gcc of its kernel's own era, 4.7 for 2.6.32 up to 15
for 6.17. Every kernel-facing call goes through a `KMODCOV_` name whose
default `kmodcov_compat.h` chooses by `LINUX_VERSION_CODE`, and a
`kmodcov_local.h` beside the sources defines a name first to replace its
default outright (see [Getting the library](#getting-the-library)). The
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

## Declaring the module and its library

The two live in different seams. The consumer is an ordinary `kmod` product
with `coverage = "module"`:

```{literalinclude} ../../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin product"
:end-before: "# doc: end product"
```

The library is a `[[dev_tools]]` entry of kind `kmodcov` — project tooling
nothing measures, one entry per kernel, pointed at the hosts running it by its
`match` table. A project declares it only when one of its modules sets
`coverage = "module"`:

```{literalinclude} ../../../examples/quickstart-kmod/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin library"
:end-before: "# doc: end library"
```

otto loads the library on demand, at the consumer's own `install`, when it
is not already resident — so an `install-tools` before the run costs
nothing, and nothing depends on declaration order. Both halves of the
binding are checked at lab load: a host carrying a `coverage = "module"`
product with no matching `kmodcov` entry is refused, naming the products, the
host and the kind, and so is a host matching two of them. What each
teardown verb does to the library:

| Verb | The library |
|---|---|
| `otto run uninstall` | stays loaded; only the products come off |
| `otto run cleanup` | unloaded after the products, the order dev tools always come down in |
| `otto run uninstall-tools` | unloaded on its own, products left in place; the kernel refuses while a loaded module still uses it |

`qs_wordcount` sets `coverage = "module"` and keeps the default `cov_dir`,
`/tmp/qs_wordcount`, for `otto_kmodcov` to write under. A module built with
the sentinel/macro snippet above refuses to load without that `cov_dir=`
argument — `KMODCOV_INIT()` returns `-EINVAL` — so `coverage = "none"` on
such a module, or a manual `insmod`, fails with a message only the kernel log
shows ([Building](#building) reads it). See
{doc}`../../../configuration/declared-products-tools` for every parameter
these kinds take — this page only walks the build the params point at.

(kmod-teardown-ensure)=
### Unloading in a test, and putting it back

A test that unloads its module in its own teardown — which is how the exit
routine's counters reach the run ({ref}`kmod-init-coverage`) — leaves the
module uninstalled after the run; the library stays loaded
([above](#declaring-the-module-and-its-library)). Two things put the module
back, and a coverage run wants the second. `otto run install --ensure`
({doc}`../../run/defaults`) installs it again, for work outside a coverage
run: before `otto test --cov`, a loaded module loses its init routine
({ref}`kmod-init-coverage`). For a coverage run, leave the module unloaded
and mark the test `@pytest.mark.ensure("installed")`
([Declaring lab state](../../../setup/test-reference.md#declaring-lab-state-the-ensure-marker)):
it converges the lab after the pre-run reset. Either one loads the library
on demand, at the module's own `install`. The
{doc}`kernel-module track <../../../setup/tracks/kmod>` runs both halves.

A module that is still resident is skipped by every install
(`<name>: skipped — already installed`): nothing is loaded again, so its init
routine does not run again. To rerun the init routine, unload the module
first (`otto run uninstall`, or the test's own teardown), then install.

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
