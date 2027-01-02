# otto_kmodcov: the rules

*Reference.*

The rules behind {doc}`kernel-modules`, the how-to for collecting a kernel
module's coverage: what the `module` method's library does, how its counts add
up across loads, which kernels, ISAs and compilers it builds for, and how to
build it without kbuild; then the init and exit routines and what the report shows, which hold for either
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
registration, so an `insmod` that succeeds has both files. A consumer that calls
the two functions itself must not call `kmodcov_unregister` for a module while
its `kmodcov_register` is still running.

A dump that cannot write a `.gcda` file fails the write to `dump` with that
error, and the kernel log names each file, as in
`otto_kmod_demo: writing /ro/cov/<object path>.gcda failed: -30` for a
`cov_dir` on a read-only file system (`-EROFS`; the shell reports
`write error: Read-only file system`). The counts stay in the accumulator and
the module keeps working: once the directory is writable, the next dump
writes them all.

`cov_dir` is an absolute path of at most 4094 bytes. A longer value fails
the `insmod` with the kernel's own parameter error, `cov_dir: string doesn't
fit in 4094 chars.` in the kernel log and `-ENOSPC` from `insmod`.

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

### Errors

What each operation on an instrumented module can fail with. A load is an
`insmod` of the consumer, a dump and a reset are writes to the two control
files, and an unload is an `rmmod`. The kernel log has the library's own line
for most of the library's errors; a failed allocation may leave none.

| Operation | Error | Returned by | When |
|---|---|---|---|
| load | `EINVAL` | the library | `cov_dir` is not an absolute path, or a unit's gcov data does not have the layout the library was built for |
| load | `ENOENT` | the library | nothing was linked between the two sentinel objects, or no unit was built with the coverage flags |
| load | `EPROTO` | the library | the consumer and the library, or two consumers, come from different compilers |
| load | `EOVERFLOW` | the library | more instrumented units than constructors between the sentinels |
| load | `EBUSY` | the library | `KMODCOV_INIT()` ran twice in one load |
| load | `ENOMEM` | the library | an allocation failed, or a control file's directory could not be created |
| load | `ENOENT` | the module loader | a symbol is unknown: the library is not loaded, or is built by the other compiler family |
| load | `ENOEXEC` | the module loader | the module was built for another kernel |
| load | `ENOSPC` | the module loader | `cov_dir` is longer than 4094 bytes |
| load | `EEXIST` | the module loader | the module is already loaded, or its unload has not finished |
| load | `EBUSY` | the module loader | the same, while the other load or unload is still under way, on newer kernels |
| load | `EINVAL` | the module loader | the same, on older kernels, while the earlier load's directory is still in `/sys/module` |
| load | `ENOMEM` | the module loader | an allocation failed before the module's init routine ran |
| dump | `EROFS` | the library | the file system that holds `cov_dir` is read-only |
| dump | `ENOSPC` | the library | that file system is full |
| dump | `ENOENT` | the library | the directory was removed while the dump was writing into it |
| dump | `ENOMEM` | the library | an allocation failed |
| dump | `ENFILE` | the library | the kernel could not open one more file |
| dump | `ENODEV` | the library | the module is still being loaded, or is being unloaded |
| dump | `ENOENT` | opening the file | the module is not loaded, or its control files are already gone |
| dump | `EACCES` | opening the file | the module is being unloaded: the file is gone and its directory is not yet, so a shell's `>` tries to create the file there |
| dump | `EINVAL` | opening the file | the module is being unloaded, on kernels before 2.6.23: the control files were removed while the file was being opened |
| reset | `ENODEV` | the library | the module is still being loaded, or is being unloaded |
| reset | `ENOENT` | opening the file | the module is not loaded, or its control files are already gone |
| reset | `EACCES` | opening the file | the module is being unloaded: the file is gone and its directory is not yet, so a shell's `>` tries to create the file there |
| reset | `EINVAL` | opening the file | the module is being unloaded, on kernels before 2.6.23: the control files were removed while the file was being opened |
| unload | `EAGAIN` | the module loader | the module is in use: the library, while a consumer is loaded or a control file is open |
| unload | `EBUSY` | the module loader | another load or unload of the module has not finished |
| unload | `ENOENT` | the module loader | the module is not loaded |

A dump passes on whatever error the file system gives it, so another file
system can add its own to these.

- **A dump goes on past a unit that failed** and returns the first error, so
  some units' files are then new and some are not. No count is lost in memory,
  and the next dump that succeeds writes them all.
- **A dump that runs out of space can destroy the previous file.** The file is
  emptied before it is written, so when the write then fails, the file is left
  short or empty. The counts are still in memory until the unload.
- **The unload's own dump reports nothing.** An `rmmod` succeeds whether or not
  the last counts were written. A write that failed is in the kernel log, an
  allocation that failed is not, so check the files after an unload whose
  counts matter.
- **An old BusyBox `rmmod` exits 0 when the kernel refused the unload.** Read
  `/proc/modules` to see whether the module is gone.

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
clang's file format changed at clang 20 (its stamp went from `408*` to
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
| `CC` | one specific compiler, such as `gcc-12` (passed on kbuild's command line, where it overrides the kernel's own choice); a compiler with flags, such as `"gcc-4.7 -m32"`, is accepted and reaches kbuild as one value |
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

The library builds against every kernel from 2.6.16 on, proven through 6.17,
each compiled with a gcc of its kernel's own era, 4.7 for 2.6.32 up to 15
for 6.17. On eleven guests it is loaded as well as built: otto's
conformance suite for the library runs on emulated two-CPU `-plain` guests of x86_64
2.6.16.62, 2.6.25.20, 2.6.32.71, 3.13.11, 4.4.302, 5.4.302, 5.15.227 and
6.17.13 and i386 2.6.16.62, 2.6.25.20 and 5.15.227, once with the library
and two consumers built through kbuild by the gcc of the kernel's era (4.7.3
up to 2.6.32, then 4.8.4, 5.4.0, 9.4.0, 11.4.0 and 15.2.0) and once with
them built by clang 21 as in [Building without
kbuild](#building-without-kbuild), and every test passes on all twenty-two
(the {ref}`compatibility matrix <kmodcov-matrix>` lists each). The guest kernels
are stock sources; the few build fixes the 2.6.16 and 2.6.25 guests need are
listed under
[Every change to stock source](../../../developing/kmodcov-provisioning.md#every-change-to-stock-source).
No other kernel
from 2.6.16 to 2.6.31 has been loaded. Each boundary of the arms for
those kernels was read from the tagged upstream header and is recorded
beside its arm in `kmodcov_compat.h`. On 2.6.16 the module version magic names the compiler
(`2.6.16.62 SMP preempt gcc-4.7`), so a module kbuild builds for that kernel
needs the gcc major.minor the kernel was built with; a build without kbuild
passes the kernel's string itself ([Building without kbuild](#building-without-kbuild)).

kbuild before 2.6.24 reads only `EXTRA_CFLAGS` and `EXTRA_LDFLAGS`, not
`ccflags-y` and `ldflags-y`; the library's `Kbuild` and `consumer.mk` detect
such a kernel and append to those names instead, so a consumer's `Kbuild`
stays the same on every kernel. On those kernels, put any compiler flags of
your own in the consumer's `Kbuild` (`EXTRA_CFLAGS += ...`), never on the
command line: `make EXTRA_CFLAGS=...` replaces the value `consumer.mk` adds to,
and silently drops the library's include path and force-included header.

`KBUILD_EXTRA_SYMBOLS` arrived in 2.6.26. Before it, copy the library's
`Module.symvers` into the consumer's directory before building it. On 2.6.25
modpost reads the module directory's `Module.symvers` and writes it back, and
the consumer's `depends` names `otto_kmodcov` as on newer kernels. 2.6.16's
modpost reads only the kernel's own `Module.symvers` (its `Makefile.modpost`
passes `-i $(objtree)/Module.symvers` and nothing else for an external
module) and writes none for an external module, so the library has no
`Module.symvers` there and no copy can help. The consumer still builds; the
only modpost warnings are one per library symbol it uses, as in
`*** Warning: "kmodcov_register" [.../otto_kmod_demo.ko] undefined!`
(and the same for `kmodcov_unregister`, `__gcov_init` and
`__gcov_merge_add`), and its `depends` is empty, so load `otto_kmodcov`
first yourself. The warnings are harmless only on a kernel without
`CONFIG_MODVERSIONS`, where the symbols resolve when the module loads after
`otto_kmodcov`. On a kernel with it the consumer has no version for those
symbols, and loading it taints the kernel with
`otto_kmod_demo: no version for "kmodcov_register" found: kernel tainted.`;
build it as [Symbol versions](#symbol-versions) shows instead.

Every kernel-facing call goes through a `KMODCOV_` name whose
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
this library expects`. Both layouts are loaded: gcc 4.7 on the 2.6 guests,
gcc 4.8 on the 3.13.11 guest.

| name | what it does | arms by kernel version | proven by |
|---|---|---|---|
| `KMODCOV_MKDIR(path)` | create the last component of an absolute path whose parents exist; `-EEXIST` counts as success | below 2.6.25 `nd.dentry` and `path_release` (loaded on 2.6.16.62); 2.6.25 `nd.path` without `mnt_want_write` (loaded on 2.6.25.20); 2.6.26–2.6.38 `path_lookup` + `lookup_create`; 2.6.39–3.0 the same with `kern_path_parent` (untested); 3.1–3.5 `kern_path_create` with `done_path_create` written out (untested); 3.6–4.0 `kern_path_create` with `->d_inode`; 4.1–5.11 `d_inode()`; 5.12–6.2 `mnt_user_ns`; 6.3–6.14 `mnt_idmap`; 6.15+ `vfs_mkdir` returns the dentry | `2.6.32`, `3.13`, `4.4`, `5.15`, the beds' 6.8 live, and the 6.8 tree (`x86_64-cross`), `6.17`, the untested arms: none; 2.6.16.62 and 2.6.25.20 guest loads (see below the table) |
| `KMODCOV_FILE_WRITE(file, buf, len, ppos)` | write a kernel buffer at `*ppos`, advancing it | below 3.9 `vfs_write` under `set_fs`; 3.9–4.13 `kernel_write` with the offset by value; 4.14+ `kernel_write` by pointer | `2.6.32`, `3.13`, `5.4` |
| `KMODCOV_FILE_READ(file, buf, len, ppos)` | read into a kernel buffer from `*ppos`, advancing it — the seed of [counts across loads](#counts-across-loads) | below 4.14 `kernel_read` with the offset by value; 4.14+ `kernel_read` by pointer | `2.6.32`, `3.13`, `4.4`, `5.4` |
| `KMODCOV_BIG_ALLOC` / `KMODCOV_BIG_FREE` | the `.gcda` image buffer | below 4.12 `vmalloc`/`vfree`; 4.12+ `kvmalloc`/`kvfree` | `4.4`, `5.4` |
| `KMODCOV_WITHIN_MODULE(addr, mod)` | whether an address is the module's | below 2.6.29 the `module_core`/`core_size` and `module_init`/`init_size` ranges compared directly (loaded on 2.6.16.62 and 2.6.25.20); 2.6.29–3.16 `within_module_core` or `within_module_init`; 3.17+ `within_module` | `3.13`, `4.4`; 2.6.16.62 and 2.6.25.20 guest loads |
| `list_first_entry_or_null`, `list_last_entry`, `list_next_entry`, `__list_del_entry` | the list helpers the clang backend uses | provided below 3.10, 3.13, 3.13 and 2.6.38 | `2.6.32`, `3.13` (the "build: the clang backend's unit compiles with the column's gcc" row) |
| `pr_warn` | the kernel-log warnings of [counts across loads](#counts-across-loads) | `pr_warning` where the kernel has no `pr_warn` (below 2.6.37) | `2.6.32` |
| `pr_fmt`, `pr_err`, `pr_warning`, `list_first_entry` | kernel-log and list names older kernels lack, each defined only where the kernel has none | provided below 2.6.28, 2.6.24, 2.6.24 and 2.6.22 | 2.6.16.62 guest loads (all four provided); 2.6.25.20 guest loads (`pr_fmt` only, the kernel has the rest) |
| `KMODCOV_HAVE_BOOL`, `KMODCOV_HAVE_KMEMDUP`, `KMODCOV_HAVE_KASPRINTF`, `KMODCOV_HAVE_LIST_IS_LAST`, `KMODCOV_HAVE_KOBJ_ATTRIBUTE` | switches: `1` when the kernel has the facility, `0` to compile the library's own shim (`bool`, `kmemdup`, `kasprintf`, `list_is_last`, and `struct kobj_attribute` with its sysfs directory object) | `0` below 2.6.19, 2.6.19, 2.6.18, 2.6.18 and 2.6.25 | the shims: 2.6.16.62 guest loads; on 2.6.25.20 every switch is `1` |
| `KMODCOV_ATTR_TYPE`, `KMODCOV_ATTR(name, mode, show, store)` | the control files' attribute type and its initializer | `struct kobj_attribute` and `__ATTR` (the shim's own `struct kobj_attribute` below 2.6.25) | every column |
| `KMODCOV_INODE_UNLOCK(inode)` | release the parent directory's lock that `KMODCOV_MKDIR`'s default takes | `mutex_unlock` of `i_mutex` | `2.6.32`, `3.13` |
| `KMODCOV_ALLOC`, `KMODCOV_ALLOC_ARRAY`, `KMODCOV_STRDUP`, `KMODCOV_MEMDUP`, `KMODCOV_ASPRINTF`, `KMODCOV_FREE`, `KMODCOV_DEFINE_LOCK`, `KMODCOV_LOCK`, `KMODCOV_UNLOCK`, `KMODCOV_SYSFS_DIR`, `KMODCOV_SYSFS_DIR_PUT`, `KMODCOV_SYSFS_GROUP`, `KMODCOV_SYSFS_GROUP_REMOVE` | allocation, the lock, the sysfs control files | one default each, unchanged since 2.6.32; below 2.6.19 `KMODCOV_MEMDUP`, below 2.6.18 `KMODCOV_ASPRINTF`, and below 2.6.25 `KMODCOV_SYSFS_DIR`/`KMODCOV_SYSFS_DIR_PUT` use the shims above (loaded on 2.6.16.62) | every column |

A "2.6.16.62 and 2.6.25.20 guest load" is the conformance suite of
[Kernel versions](#kernel-versions) on the x86_64 and i386 guests of those
kernels: the library and two consumers built with gcc 4.7 through kbuild,
or with clang 21.1.8 by the script of [Building without
kbuild](#building-without-kbuild), loaded, and their counts checked exactly.
The arm named for each kernel is the one that kernel compiled in.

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

### Symbol versions

A kernel built with `CONFIG_MODVERSIONS` checks a CRC for every symbol a
module takes from elsewhere. The module's version entries (its `__versions`
section) must give each symbol the CRC its exporter has: the kernel's, from
the kernel's `Module.symvers`, and the library's for `kmodcov_register`,
`kmodcov_unregister` and the coverage hooks. What the loader does was
measured on 2.6.16, 2.6.25 and 2.6.32, and on 3.13, 4.4, 5.4, 5.15 and 6.17.
The three cases below describe the 2.6 kernels; the newer ones follow them.

- **A wrong CRC** refuses the load on all three:

  ```text
  otto_kmod_demo: disagrees about version of symbol kmodcov_register
  otto_kmod_demo: Unknown symbol kmodcov_register
  ```

- **A missing entry** for one symbol refuses the load on 2.6.32
  (`no symbol version for kmodcov_register`, then `Unknown symbol
  kmodcov_register`). On 2.6.16 and 2.6.25 the module loads and taints the
  kernel: `no version for "kmodcov_register" found: kernel tainted.`
- **A missing table**, a module with no `__versions` at all, is refused on
  2.6.32 with `invalid module format` and no kernel log line. On 2.6.16 and
  2.6.25 it loads and taints the kernel, naming the loader's layout symbol:
  `no version for "struct_module" found: kernel tainted.`

The newer kernels behave like 2.6.32, with one difference. On 3.13 and 4.4
all three cases are refused with the same kernel log lines as on 2.6.32.
From 5.4 on, a wrong CRC and a missing table are still refused, but a
missing entry only warns,
`no symbol version for kmodcov_register`, and the module loads.

A refused load can print its kernel log lines twice. BusyBox `insmod` from
1.35 on, on a kernel from 3.8 on, tries the `finit_module` call first and,
when the kernel refuses the module, tries again with `init_module`; measured
on 6.17 with BusyBox 1.35. A load that succeeds prints once, and BusyBox 1.21
calls `init_module` only.

With kbuild, modpost writes the entries when it can read the library's CRCs.
Three kernels were measured, one way each:

- **2.6.32.** Pass `KBUILD_EXTRA_SYMBOLS=<library build>/Module.symvers`
  when you build the consumer, as `consumer.mk` asks. By the kbuild
  sources, every kernel from 2.6.26 on takes this variable.
- **2.6.25.** Copy the library's `Module.symvers` into the consumer's
  directory first.
- **2.6.16.** Build the library and the consumer in one kbuild run, from a
  directory that holds both, with a `Kbuild` of one line:

  ```text
  top/
    Kbuild         obj-m := lib/ mymodule/
    lib/           the library's sources, its own Kbuild among them
    mymodule/      your module, its Kbuild including consumer.mk
  ```

  On x86_64:

  ```console
  $ make -C <kernel tree> M=$PWD/top KMODCOV=$PWD/top/lib CC=gcc-4.7 HOSTCC=gcc-4.7 modules
  ```

  On i386:

  ```console
  $ make -C <kernel tree> M=$PWD/top KMODCOV=$PWD/top/lib ARCH=i386 CC="gcc-4.7 -m32" HOSTCC=gcc-4.7 modules
  ```

  The consumer's own `Makefile` is not used here: kbuild reads the `Kbuild`
  of each directory the top one names, so the consumer's `Kbuild` must
  include `consumer.mk` itself. modpost then reads both modules at once: it
  prints no `undefined!` warning, the consumer's entries carry the library's
  CRCs, and its `depends` names `otto_kmodcov`. It still writes no
  `Module.symvers` for the library; the library's CRCs are its absolute
  `__crc_` symbols:

  ```console
  $ nm top/lib/otto_kmodcov.ko | grep ' A __crc_kmodcov_register'
  00000000cd60359f A __crc_kmodcov_register
  ```

Load the `otto_kmodcov.ko` built in that same run, or one built from the same
sources by the same compiler for the same tree, which has the same CRCs.

Kernels between 2.6.16 and 2.6.25 were not measured. If modpost writes no
`Module.symvers` for the library on yours, use the 2.6.16 way.

On a kernel with `CONFIG_MODVERSIONS`, as on those three, kbuild compiles
each object as `.tmp_<name>.o` first and renames only the object, so the
coverage notes keep the name `.tmp_<name>.gcno` and the library writes
`.tmp_<name>.gcda`. otto pairs either name with its source file.

Without kbuild, the example script writes the version entries itself on a
versioned tree, and the library's CRCs to `<out>/Module.symvers`, in the
columns of the kernel's own file. A consumer takes the library's CRCs from
that file, or with `--library-symvers <file>` from the `Module.symvers` of
the library already loaded, which must be one the script built for the same
interface: a library's CRCs depend only on its symbols and its interface
number, not on the otto release. The script reads that file before it
writes anything and refuses it when its CRCs differ from the library it
builds in the same run, as they do for a library built by kbuild. Modules
it built this way loaded on 2.6.16, 2.6.25 and 2.6.32 with no taint.

## Building without kbuild

Some teams build kernel modules with their own makefiles: each `.o` compiled
by one compiler command, the `.ko` linked by the linker, and no kbuild or
modpost anywhere. The library and its consumers build that way too. This is
the worked example, for clang 21 and an x86_64 or 32-bit x86 (i386) kernel
from 2.6.16 to 6.17. It builds the library and one consumer and checks the
result:

```{literalinclude} ../../../examples/kmodcov-clang-nokbuild/build.sh
:language: bash
:caption: docs/examples/kmodcov-clang-nokbuild/build.sh
```

Point `--lib` at the library's sources (`otto cov kmodcov export <dir>`
writes them) and `--demo` at a directory holding the two sentinel files and
your module's own `.c` files. Against a 2.6.16 tree built for SMP with
preemption:

```console
$ ./build.sh --clang clang --ld ld.lld --kdir ~/linux-2.6.16.62 \
    --lib ~/otto_kmodcov --demo ~/mymodule --name mymodule --out build \
    --vermagic "2.6.16.62 SMP preempt gcc-4.7"
built build/otto_kmodcov.ko and build/mymodule.ko
```

The `--vermagic` string must match the target kernel's own string exactly,
every word of it: the release, then the kernel's options (`SMP`, `preempt`,
and on 32-bit x86 the processor, such as `686`), then the compiler. A
2.6.16.62 kernel built for SMP with preemption and gcc 4.7 has
`2.6.16.62 SMP preempt gcc-4.7` on x86_64 and
`2.6.16.62 SMP preempt 686 gcc-4.7` on i386. Copy it from any module that
kernel's own build produced, on the target or in the build tree:

```console
$ modinfo -F vermagic /lib/modules/2.6.16.62/kernel/fs/ext2/ext2.ko
2.6.16.62 SMP preempt gcc-4.7
```

When you have no module of that kernel to read, because neither the target nor
its build tree holds one, compose the string from the kernel's release and
build options as described above. For a 2.6.16.62 kernel built for SMP with
preemption by gcc 4.7, that is `2.6.16.62 SMP preempt gcc-4.7` on x86_64 and
`2.6.16.62 SMP preempt 686 gcc-4.7` on i386 (a `686` kernel):

```console
$ ./build.sh ... --vermagic "2.6.16.62 SMP preempt 686 gcc-4.7"
```

The script reads the target from the `--kdir` tree's generated
configuration header: `CONFIG_X86_64` builds x86_64 modules, `CONFIG_X86_32`
builds i386 ones (`--target=i386-linux-gnu -m32 -march=i686 -msoft-float
-mstack-alignment=4 -ffreestanding`, linked with `-m elf_i386`), and a tree
that sets neither is refused. For i386 it also takes from the tree what the
kernel's own Makefile does: `-mregparm=3 -freg-struct-return` from 2.6.21
on, `-mregparm=3` alone in 2.6.20, and before that `-mregparm=3` only when
`CONFIG_REGPARM` is set (a branch no load has exercised yet). It puts the
tree's `include/asm-i386/mach-default` (to 2.6.23) or
`include/asm-x86/mach-default` (2.6.24 to 2.6.27) on the include path; a
tree that keeps those headers in `arch/x86/include/asm` with the rest
(5.15 does) needs neither, and an i386 tree with none of the three is
refused. It handles the default
sub-architecture only: a kernel configured for one with its own headers
(`voyager`, `visws`, `numaq`, `bigsmp`, `summit`, `generic`, `es7000`, `rdc321x`) is
refused. Change `-march=i686` if your kernel is configured for another processor.
If you build an i386 library by hand, keep the attribute `kmodcov_clang.c`
puts on its `llvm_gcov_init` and `llvm_gcda_*` functions: clang 21's
coverage code calls them with every argument on the stack, even in a kernel that
passes arguments in registers.

Each `.gcno` the example writes names its source by its absolute path, with
symbolic links resolved (`/home/me/mymodule/main.c`), wherever you run the
script from. That is the work of `-fdebug-compilation-dir=/` on the
consumer's compile lines: without it, clang 21 records a source that lies
under the directory it runs in relative to that directory (`mymodule/main.c`),
and a coverage tool run from anywhere else does not find the file. Keep the
option if you adapt the script.

A newer tree asks for more of what kbuild and modpost do, and the script
reads each from the tree:

- **split headers** (3.13 to 6.17; 2.6.32 has none): where the tree has `include/uapi`, the
  include path is kbuild's: `arch/x86/include`, its `generated`, `include`,
  then the `uapi` directories and their `generated` ones.
- **`linux/kconfig.h`** (3.13 to 6.17): where the tree has it, every unit
  includes it first instead of the configuration header, as kbuild does;
  the headers need its `IS_ENABLED`.
- **the old parameter check** (3.13 and 4.4): where `linux/moduleparam.h`
  still checks a `module_param_call` setter against the prototype without
  `const`, a setter written for the new one is a warning
  (`-Wno-error=incompatible-function-pointer-types`), as it is with the gcc
  of that era; clang 16 and later refuse it otherwise.
- **`INCLUDE_VERMAGIC`** (5.15 and 6.17): where `linux/vermagic.h` refuses
  every file but a descriptor, the descriptors are compiled with it defined,
  as modpost writes them.
- **the module linker script** (3.13 to 6.17): where the tree's
  `scripts/module.lds` or `scripts/module-common.lds` merges the
  per-symbol export sections (`___ksymtab+<name>`) into the tables the
  loader reads, each module's last link takes it. The script then checks
  that no export of the library is left outside those tables.
- **the export table** (6.17): where `linux/export-internal.h` defines
  `KSYMTAB_FUNC`, `EXPORT_SYMBOL` only records each export, and the
  library's descriptor gets the table modpost would write, read from
  those records with `readelf` (the `READELF` variable names another).

Apart from those, the compile flags in the script are fixed, not read from
the kernel tree: they are the flags of an x86 module on a 2.6 kernel, which
the newer trees above also build with. For another kernel or architecture,
replace them with the flags your kernel's own kbuild passes when it
compiles a module (`make V=1` prints them), and change `--target` and the
`-m` emulation of each link to match.

Modules built by this script with clang 21.1.8 and ld.lld 21.1.8, its
PLT32 rewrite included, loaded and counted exactly on emulated two-CPU
guests: x86_64 2.6.16.62, 2.6.25.20 and 2.6.32.71, and i386 2.6.16.62 and
2.6.25.20. On each of the five, otto's conformance suite for the library
ran against the library and two consumers built by the script, and every
test passed: exact counts after a dump, a reset, a second dump and an
unload, counts summed across two loads, two consumers counted apart, a gcc
4.7 consumer refused with `Unknown symbol`, an unwritable `cov_dir`
reported, and `otto test --cov` loading the library on demand and reporting
exact hits, with counters read by `llvm-cov` 21.1.8 named as the guest's
`toolchain.gcov`. On the i386 guests the modules were built with
`-mregparm=3 -freg-struct-return` (2.6.25.20) and without either (2.6.16.62, whose kernel is not
configured with `CONFIG_REGPARM`). The module loader of those kernels is
unmodified; the guests carry the build fixes needed to compile those
kernels with gcc 4.7. Against the build trees of the x86_64 3.13.11,
4.4.302, 5.4.302, 5.15.227 and 6.17.13 guests and the i386 5.15.227 guest,
the script built the library and two consumers whose version magic equals
the one kbuild writes for the same tree, and every symbol they leave
undefined is exported by the kernel or the library. On each of those six
guests, otto's conformance suite for the library ran against those modules
and every test passed, the same tests as on the 2.6 guests, with counters
read by `llvm-cov` 21.1.8 ([Kernel versions](#kernel-versions)). On those trees clang prints
warnings such as `macro expansion producing 'defined' has undefined
behavior`; they come from the kernel's own headers and are harmless.

Whatever your own build looks like, it must do what the example does:

- **Sources.** The library is `kmodcov.c` plus `kmodcov_clang.c` under
  clang, or plus `kmodcov_gcc.c` and `kmodcov_gcc_abi.c` under gcc. Never both
  families.
- **Compile.** Use the kernel's own flags for a module: `-D__KERNEL__
  -DMODULE`, the tree's include paths, and its generated configuration
  header force-included. Define `KBUILD_MODNAME` and `KBUILD_BASENAME`. When
  you have a `kmodcov_local.h`, force-include it right after the
  configuration header (`--local` in the example).
- **Coverage flags.** `-fprofile-arcs -ftest-coverage` go on the consumer's
  own files only. Never on the library, the two sentinel files or a module
  descriptor.
- **Link.** The consumer's objects go through one `ld -r -T kmodcov.lds`,
  with `kmodcov_begin.o` first and `kmodcov_end.o` last. A second `ld -r`
  adds the module descriptor.
- **Module descriptor.** Without modpost, you write the `.mod.c` file it
  would have written: `__this_module` in the `.gnu.linkonce.this_module`
  section, the `vermagic` string, and `depends=otto_kmodcov` for a consumer.
  The library has no init or exit routine, so its descriptor must not name
  `init_module` or `cleanup_module`: a descriptor that does leaves two
  undefined symbols, and the library does not load.
- **Version tag.** The library's `.modinfo` must keep
  `version=<otto version>+kmodcov<n>`, which `kmodcov.c` declares. otto reads
  it and refuses a library without it. The example checks that it is there.
- **Symbols.** Without modpost, nothing checks undefined symbols when you
  build. The example does: every undefined symbol of each `.ko` must be
  exported by the kernel (its `Module.symvers`, or the `__ksymtab_` entries
  of its `System.map`) or, for a consumer, by the library. A failure reads
  `undefined symbol <name> in <module>.ko is exported by neither the kernel
  nor otto_kmodcov`. A weak undefined symbol that neither exports is
  accepted, as modpost accepts it: the loader leaves it at 0. A weak one
  that the kernel or the library does export needs a version entry like
  any other.
- **Symbol versions.** On a kernel with `CONFIG_MODVERSIONS`, give every
  export of the library a non-zero CRC in the CRC table of its export, and
  each module a version table with an entry for every symbol it takes from
  elsewhere, the loader's layout symbol first (`struct_module` on 2.6.16 and
  2.6.25, `module_layout` on 2.6.32). That is `__versions`, or on a kernel
  with `CONFIG_EXTENDED_MODVERSIONS` the extended tables, beside it or in its
  place; where the extended tables are present the loader reads only them.
  Each entry carries the exporter's CRC: the kernel's from its
  `Module.symvers`, the library's for the library's symbols
  ([Symbol versions](#symbol-versions)).
- **Version magic.** A kernel whose version magic names its compiler (2.6.16
  does: `2.6.16.62 SMP preempt gcc-4.7`) rejects a module whose string differs, and clang
  reports itself as gcc 4.2, so the string cannot come from the headers.
  Pass the kernel's exact string with `--vermagic`; for such a kernel the
  example stops with `this kernel's version magic names its compiler; pass
  --vermagic with the target kernel's exact string, as modinfo -F vermagic
  prints it for one of that kernel's modules (for example "2.6.16.62 SMP
  preempt gcc-4.7")` until you do. Otherwise it
  uses the tree's own string.
- **Relocations.** clang, and any GNU assembler from binutils 2.31 on, emits
  `R_X86_64_PLT32` relocations for calls in an x86_64 module. x86_64 kernels
  before 4.16 refuse them: `insmod` fails and the kernel log says
  `module otto_kmodcov: Unknown rela relocation: 4`. The library ships
  `plt32_to_pc32.py`, which rewrites each such relocation in a built `.ko`
  to `R_X86_64_PC32` (type 2), in place, and prints how many it rewrote in
  each file:

  ```console
  $ python3 ~/otto_kmodcov/plt32_to_pc32.py build/otto_kmodcov.ko build/mymodule.ko
  ```

  A module has no procedure linkage table, so both types address the same
  place, and kernels from 4.16 compute them alike. Only the type of each
  such relocation changes; every other byte of the file stays as built, and
  a second run rewrites nothing. It needs Python 3.6 or newer and nothing
  else. It is for x86_64 kernels before 4.16 and harmless on later ones.
  Run it on each `.ko` after its last link and before you sign the module:
  it changes the file, so a signature made earlier no longer verifies. The
  example runs it on both modules when the `--kdir` tree's `Makefile` names
  an x86_64 kernel older than 4.16, and always for an i386 tree, and prints
  what it did; `--keep-plt32` skips
  it. The kernels it has been loaded on are those listed above.

  On 32-bit x86, clang 21 compiles a plain call as `R_386_PC32`, but the
  calls its coverage instrumentation adds to the runtime (`llvm_gcda_*`)
  come out as `R_386_PLT32` (type 4). The i386 module loaders of 2.6.16.62,
  2.6.25.20 and 2.6.32.71 refuse it (`Unknown relocation: 4`); the 6.8
  loader handles it exactly as `R_386_PC32`. Which version first accepts
  it has not been established. The same script rewrites `R_386_PLT32` to
  `R_386_PC32`, and the example always does so for an i386 tree; rewritten
  i386 modules loaded on 2.6.16.62 and 2.6.25.20 kernels whose module loader
  is unmodified.

  A module built by kbuild (`consumer.mk`) with clang, or with a gcc whose
  assembler is binutils 2.31 or newer, for such a kernel carries the same
  relocations and meets the same refusal. kbuild does not run the rewrite
  for you: run the same command on the `.ko` files `make` wrote. The
  library's own `build.sh` copies the script beside its build, into
  `<build-dir>/lib/`.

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
