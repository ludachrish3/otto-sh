# Kernel-module coverage: provisioning kernels, ISAs and compilers

This page is for otto's maintainers. It explains how otto proves the
`otto_kmodcov` library on each kernel, instruction set (ISA) and compiler of
the {ref}`compatibility matrix <kmodcov-matrix>`. To build and instrument your
own module, and for the rules every build must follow, see
{doc}`../cli/cov/instrumenting/kernel-modules`.

## What `make kmodcov` proves

`make kmodcov` is the lane that proves the library; `make release` runs it
through `make release-kmodcov-matrix`. It needs what only the dev VM has, and
a missing compiler, kernel tree or container image fails the lane rather than
skipping it. It does two things:

1. **Every compiler, on the bed.** It rebuilds the fixture with gcc 9, 10, 11,
   12, 13 and 14 and with clang 18 (`KMODCOV_TOOLCHAINS`), and for each one
   runs the kernel-module coverage suite on the bed.
2. **Every kernel, as a build.** It builds the fixture for each kernel of the
   set listed under
   [Kernel versions](../cli/cov/instrumenting/kmodcov-reference.md#kernel-versions)
   (`KMODCOV_KERNELS`: `x86_64-cross`, `2.6.32`, `3.13`, `4.4`, `5.4`, `5.15`,
   `6.17`). Each provisioned kernel is built inside a container image of its
   own era (see [below](#each-kernel-with-its-own-eras-compiler)); the x86_64
   cross build runs on the host with the VM's `x86_64-linux-gnu-gcc` 13.

Every gcc from 4.7 on is in the library's format table, and every clang from
11 on shares one format.

The lane folds what it measured into a candidate matrix and fails on a
downgrade against `schemas/kmodcov_matrix.json`;
`make release-kmodcov-matrix` copies the judged candidate over the committed
matrix.

## The cross build otto's proof runs

The `x86_64-cross` column builds x86_64 modules on the arm64 dev VM. It also
builds a copy of the [demo module](#the-fixtures-demo-module) the same way.
Any other pair of build and target machines changes only the `ARCH` name and
the `CROSS_COMPILE` prefix:

```bash
tar -xJf linux-6.8.tar.xz
make -C linux-6.8 ARCH=x86_64 CROSS_COMPILE=x86_64-linux-gnu- defconfig modules_prepare
KDIR=$PWD/linux-6.8 ARCH=x86_64 CROSS_COMPILE=x86_64-linux-gnu- \
    KMAKEFLAGS=KBUILD_MODPOST_WARN=1 \
    src/otto/kmodcov/build.sh build
```

**Why a source tree, not a headers package.** A distribution's headers
package ships host tools built for its own architecture, so it cannot be used
from a build machine of another architecture. A foreign target needs a source
tree prepared for it. `modules_prepare` builds the kernel's own host tools, so
the build machine needs `flex`, `bison`, `libelf-dev` and `libssl-dev` (the
Debian and Ubuntu package names) beside the cross compiler.

**Why `KBUILD_MODPOST_WARN=1`.** A tree prepared this way has no
`Module.symvers`: `make … defconfig modules_prepare` never produces one (the
kernel's own kbuild documentation says a full build is needed). Without the
flag, modpost fails outright on the core-kernel exports it cannot resolve
(`memcpy`, `kfree`, `_printk` and so on); with it, those become warnings. A
module meant to be *loaded*, as opposed to checked, is built against a fully
built tree or the target's own headers package, either of which ships a real
`Module.symvers`, and never against a bare `modules_prepare` tree.

**Which release `vermagic` is checked against.** The tree's own, from
`linux-6.8/include/config/kernel.release`. `build.sh` reads it from there when
`KDIR` is set and no release is given:

```bash
cat linux-6.8/include/config/kernel.release
```

## Each kernel with its own era's compiler

**Build an old kernel's modules with a compiler of that kernel's own era.** A
kernel tree is coupled to the compilers of its time in both directions:

- Its headers dispatch on `__GNUC__`. Kernels before 4.2 include a
  `compiler-gcc<major>.h`, which exists only for the major versions they knew.
- Its kbuild assumes that compiler's defaults. 2.6.32 and 3.13 refuse a gcc
  that builds position-independent executables by default, and 2.6.32's host
  tools refuse one that defaults to `-fno-common`.
- Distributions backport compiler fixes into their long-term kernels precisely
  because a newer gcc is not supported there.

A container image of the kernel's own distribution release is the cheap way
to get that compiler, and it is how `make kmodcov` builds every provisioned
kernel. Its oldest column, 2.6.32 in Ubuntu 12.04 with gcc 4.7 (the oldest gcc
whose `gcov_info` layout the library covers), runs exactly this inside the
image:

```bash
tar -xJf linux-2.6.32.71.tar.xz
make -C linux-2.6.32.71 CC=gcc-4.7 HOSTCC=gcc-4.7 defconfig modules_prepare
KDIR=$PWD/linux-2.6.32.71 CC=gcc-4.7 KMAKEFLAGS="HOSTCC=gcc-4.7 KBUILD_MODPOST_WARN=1" \
    src/otto/kmodcov/build.sh build
```

The images and the prepared trees come from
`scripts/provision_kmodcov_kernels.sh`. Its header is the one place that
mechanism is described.

A newer gcc *can* be shimmed onto such a tree: copy a `compiler-gcc<major>.h`
from `compiler-gcc4.h`, and pass `KCFLAGS=-fno-PIE` and `HOSTCFLAGS=-fcommon`.
That certifies an environment no user of that kernel has, so `make kmodcov`
does not certify it.

## Constructor sections

The library finds each instrumented unit through the constructor gcc or clang
emits for it. Two conventions exist for where that constructor goes, and
which one a gcc uses is decided when that gcc was configured, not by its
version:

- Ubuntu's `x86_64-linux-gnu-gcc-9` cross package emits `.ctors.65435`, while
  the native `gcc-9` emits `.init_array.00100`. (`make kmodcov` does not build
  with the cross gcc 9.)
- gcc 4.7, 4.8 and 5 put their constructor,
  `_GLOBAL__sub_I_65535_0_<first public symbol, or the file name>`, in plain
  `.init_array`; gcc 9 and later put `_sub_I_00100_0` in `.init_array.00100`.

The library's own linker script, `kmodcov.lds`, which `consumer.mk` applies at
the consumer's intermediate link, folds `.init_array.*`, `.ctors.*` and
`.ctors` into the one `.init_array` the sentinels bracket. Both conventions
therefore work on every kernel, including kernels before 4.0, whose module
linker script orders none of these sections itself.

No compiler `make kmodcov` builds with emits `.ctors`, so that convention is
proven on a rewritten object instead: the matrix row "build: a
.ctors-convention demo is bracketed too". What stays unsupported is older
than either convention: the gcc 4.4 to 4.6 counter layout (issue #492).

## Object names on 3.13 and 4.4

On the two columns whose kbuild compiles every object as `.tmp_<unit>.o`
before deciding whether to relink or rename it (3.13 and 4.4, with
`CONFIG_MODVERSIONS=y`), the `.gcno` file gcc writes keeps that name:
`.tmp_<unit>.gcno`, beside the object. A module's `.gcda` files carry the same
prefix. Collecting those files is tracked as #530.

## The fixture's demo module

`make kmodcov` proves the library with `tests/project5/kmod/demo/`, a small
bounded queue driven from a debugfs control file.

- `tests/project5/kmod/build.sh` builds the library out of tree from the
  fixture's vendored copy, then builds the demo in place against it, and
  checks both modules' `vermagic` before it calls the build a success.
- `tests/project5/build.sh` is the entry point for a person: it runs that
  script, then the container image's own `docker/build.sh`.
- The suite that drives the demo, `tests/project5/tests/test_kmod_demo.py`,
  never runs `cleanup`. Its teardown unloads the demo and then the library,
  because the next `make kmodcov` column's demo, built by another compiler,
  cannot use a library left resident.

### Building on old kernels: `demo_compat.h`

The demo carries a `demo_compat.h` with three definitions a module of
2.6.32's age carries itself, each under its own version guard:

| Definition | Provided below |
| --- | --- |
| `simple_open` | 3.5 |
| `kstrtol` (as `strict_strtol`) | 2.6.39 |
| `strim` (as `strstrip`) | 2.6.33 |

This is the demo's business, not the library's: a module written for one
kernel needs none of it. It is what lets `make kmodcov` build the same three
instrumented units, with the same coverage expectations, on every kernel of
the set.

### What a run covers

A run of `TestKmodDemo` produces exactly three tracked files per host, one
for each translation unit compiled with `$(KMODCOV_CFLAGS)`: `demo_main.c`,
`demo_parse.c` and `demo_policy.c`.

The demo's `ctl` read-back reports a `dropped` counter beside `enqueued` and
`drained`. Under the `fifo` and `lifo` policies it counts enqueues rejected
because the queue was full; under `drop-oldest`, which never rejects, it
counts evicted items instead.

The exit routine's lines (`demo_exit`'s cleanup and its `pr_info` calls) show
real hits rather than zero: the tests leave the queue non-empty before
teardown unloads the module, and the exit dump captures what the exit routine
did.

Three paths stay uncovered:

- sending `drain` with an argument (the `if (arg)` guard in `demo_parse.c`);
- lowering `limit` below the queue's current length (the `if (cap < q->len)`
  guard in `demo_policy.c`);
- the `default:` arm of the policy switch (`switch (q->policy)` in
  `demo_policy.c`), which is unreachable because the parser only admits the
  three named policies.

## Open proof work

- The two untested arms of
  [Kernel versions](../cli/cov/instrumenting/kmodcov-reference.md#kernel-versions)
  (issue #531).
- Proving a customized library against the matrix's own contracts (issue
  #406).
