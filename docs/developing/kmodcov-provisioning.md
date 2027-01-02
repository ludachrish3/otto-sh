# Kernel-module coverage: provisioning kernels, ISAs and compilers

This page is for otto's maintainers: how otto proves `otto_kmodcov` on the
kernels, ISAs and compilers of the {ref}`compatibility matrix <kmodcov-matrix>`.
Building and instrumenting your own module, and the rules every build must
follow, are on {doc}`../cli/cov/instrumenting/kernel-modules`.

## The cross build otto's proof runs

otto's own proof runs this recipe — it also builds a copy of the
[demo module](#the-fixtures-demo-module) the same way — on an arm64 machine
building x86_64 modules (any other pair changes only the `ARCH` name and the
`CROSS_COMPILE` prefix):

```bash
tar -xJf linux-6.8.tar.xz
make -C linux-6.8 ARCH=x86_64 CROSS_COMPILE=x86_64-linux-gnu- defconfig modules_prepare
KDIR=$PWD/linux-6.8 ARCH=x86_64 CROSS_COMPILE=x86_64-linux-gnu- \
    KMAKEFLAGS=KBUILD_MODPOST_WARN=1 \
    src/otto/kmodcov/build.sh build
```

A distro headers package ships host tools for its own architecture and
cannot be used from a different build machine; a foreign target needs a
source tree prepared for it (and `modules_prepare` builds the kernel's own
host tools, so the build machine needs `flex`, `bison`, `libelf-dev` and
`libssl-dev` — the Debian and Ubuntu package names — beside the cross
compiler).

That `KMAKEFLAGS=KBUILD_MODPOST_WARN=1` is there because a prepared source
tree like this one has no `Module.symvers`: `make … defconfig
modules_prepare` never produces one (the kernel's own kbuild docs say a
full build is needed), so without it modpost fails outright on the
core-kernel exports (`memcpy`, `kfree`, `_printk`, …) it cannot resolve;
with it, those become warnings instead. A module meant to be *loaded*, as
opposed to checked, is built against a fully built tree or the target's
own headers package — either ships a real `Module.symvers` — never a bare
`modules_prepare` tree.

The release to check `vermagic` against is the tree's own
(`cat linux-6.8/include/config/kernel.release`), which is what the script
reads when `KDIR` is set and no release is given.

## Each kernel with its own era's compiler

**Build an old kernel's modules with that kernel's own era of compiler.** A
kernel tree is coupled to the compilers of its time in both directions: its
headers dispatch on `__GNUC__` (kernels before 4.2 include a
`compiler-gcc<major>.h` that exists only for the majors they knew), its
kbuild assumes that compiler's defaults (2.6.32 and 3.13 refuse a
PIE-by-default gcc, 2.6.32's host tools a `-fno-common` one), and
distributions backport compiler fixes into their long-term kernels
precisely because a newer gcc is unsupported there. A container image of
the kernel's own distribution release is the cheap way to have that
compiler; this is how `make kmodcov` builds for every provisioned kernel it
proves. Its oldest column, 2.6.32 in Ubuntu 12.04 with gcc 4.7 (the oldest
gcc the library's `gcov_info` layouts cover), runs exactly this, inside
the image:

```bash
tar -xJf linux-2.6.32.71.tar.xz
make -C linux-2.6.32.71 CC=gcc-4.7 HOSTCC=gcc-4.7 defconfig modules_prepare
KDIR=$PWD/linux-2.6.32.71 CC=gcc-4.7 KMAKEFLAGS="HOSTCC=gcc-4.7 KBUILD_MODPOST_WARN=1" \
    src/otto/kmodcov/build.sh build
```

The images and the prepared trees come from
`scripts/provision_kmodcov_kernels.sh`, whose header is the one home of that
mechanism.

A newer gcc *can* be shimmed onto such a tree — a `compiler-gcc<major>.h`
copied from `compiler-gcc4.h`, `KCFLAGS=-fno-PIE`, `HOSTCFLAGS=-fcommon` —
but that certifies an environment no user of that kernel has, and
`make kmodcov` does not certify it.

## What `make kmodcov` proves

What is proven, and where: `make kmodcov` (which `make release` runs) rebuilds
the fixture with gcc 9, 10, 11, 12, 13 and 14 and with clang 18 and runs
the kernel-module coverage suite on the bed for each, then builds it for
every kernel of the set under [Kernel versions](../cli/cov/instrumenting/kmodcov-reference.md#kernel-versions)
(`x86_64-cross`, `2.6.32`, `3.13`, `4.4`, `5.4`, `5.15`, `6.17`): each
provisioned kernel inside the image of its own era described above, and
the x86_64 cross build on the host with the VM's `x86_64-linux-gnu-gcc`
13. Every gcc from 4.7 on is in the format table, and every clang from 11
on shares one format.

It then boots the guests on `test1`, one at a time. On each plain guest's gcc
and clang 21 cells it runs the conformance suite and the four version
controls; on each debug base guest, one round trip of the library; on each
`-gcov` twin, the module-vs-kernel-method comparison. Which image serves which
tests is under
[Plain and debug images](../architecture/subsystems/kmodcov-guests.md#plain-and-debug-images).
`KMODCOV_GUEST_CELLS` and `KMODCOV_METHOD_GUESTS` select a subset; neither
selects the round trips. The tests are ordered by build tree, so a tree is
staged once for all of its cells. The version controls reuse the modules the
conformance cell built, when it ran in the same session; otherwise they build
the cell themselves.

One full run with every published guest, on 2026-12-21 on the development VM
with the test bed, ran 752 tests in 6136 s (1 h 42 min): the toolchain and
kernel-column builds, the 22 plain cells' conformance suite and version
controls, the eleven debug round trips, the method pairs and the guest-access
tests. Two plain cells with their version controls took 300 s together, and
the eleven round trips 894 s, about 81 s a base. On 2027-01-01, with the
compilers' round trips in the emulated module guests, 780 tests took 7300 s.
The lane's limit, `KMODCOV_TIMEOUT`, is 9600 s: that run times 1.3, rounded up
to the next ten minutes. The parts are measured under
[One coverage cell, end to end](../architecture/subsystems/kmodcov-guests.md#one-coverage-cell-end-to-end).

The tests on the guests also run every night on GitHub, in the `ordinary` jobs of
[the old kernels](../contributing.md#the-old-kernels-jobs). The compilers' proofs, the builds for
every kernel and the comparison with the matrix do not.

Where a gcc puts its constructor is decided when that gcc was configured,
not by its version: Ubuntu's `x86_64-linux-gnu-gcc-9` cross package, a
compiler `make kmodcov` does not build with, emits `.ctors.65435` where the
native `gcc-9` emits `.init_array.00100`. No compiler `make kmodcov` builds
with emits `.ctors`, which is why the matrix carries a synthetic
`.ctors`-convention row. The library's own linker script, `kmodcov.lds`, which
`consumer.mk` applies at the consumer's intermediate link, folds
`.init_array.*`, `.ctors.*` and `.ctors` into the one `.init_array` the
sentinels bracket, so both conventions work on every kernel — including
kernels before 4.0, whose module linker script orders none of these sections
itself. What stays unsupported is older than either convention: the gcc 4.4
to 4.6 counter layout (issue #492).

On the two columns whose kbuild compiles every object as `.tmp_<unit>.o`
before deciding whether to relink or rename it (3.13 and 4.4,
`CONFIG_MODVERSIONS=y`), the `.gcno` gcc writes keeps that name —
`.tmp_<unit>.gcno` beside the object — and a module's `.gcda` files carry
the same prefix. gcc 4.7, 4.8 and 5 put their constructor,
`_GLOBAL__sub_I_65535_0_<first public symbol, or the file name>`, in plain
`.init_array`; gcc 9 and later put `_sub_I_00100_0` in `.init_array.00100`.
No compiler `make kmodcov` builds with emits `.ctors`, so that convention is
proven instead on a rewritten object — the matrix row "build: a
.ctors-convention demo is bracketed too". Collection of those files is
tracked as #530.

## What `make kmodcov-nightly` proves

`make kmodcov` loads the library a few times on each guest. Two more lanes ask
what happens over hundreds of loads and when something goes wrong. Neither
`make kmodcov` nor `make release` runs them:

```bash
make kmodcov-nightly                                   # both lanes, every guest
make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_ROUNDS=20
make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_SCENARIOS=full,read-only
make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_COMPILER=clang21 KMODCOV_BOOTS=1
```

`KMODCOV_COMPILER` builds the modules: `gcc`, the default, is the gcc of the guest's
build column, and `clang21` is the pinned clang 21. Each test reads the compiler
from the built modules and fails when it is another one. Every guest must pass with
both. On GitHub both lanes run every night with each compiler
([the old kernels' jobs](../contributing.md#the-old-kernels-jobs), which also says what to do when one
is red).

### The stability lane

The **stability lane** boots each plain and debug guest twice, or as often as
`KMODCOV_BOOTS` says. In each boot it repeats one round: load the library and two
consumers, exercise them, dump, reset, exercise, dump, unload. It fails unless

- every round's counter files are the first round's, byte for byte, and the
  first and the last round's hold the exact counts;
- nothing of the modules is left and the kernel log is clean;
- the kernel's lock checker is still on, where the guest has it;
- the kernel's leak detector finds nothing lost since the library's first load,
  where the guest has it, and does find the memory that a test module loses on
  purpose;
- on a debug guest, the kernel lost no more memory than the guest is allowed to
  ([the memory check](#the-memory-check)).

The number of rounds is the guest's own unless `KMODCOV_ROUNDS` sets it. Some
guests have a ceiling, and asking for more is refused:

| Guests | Rounds in a boot | Why |
|---|---|---|
| `kg2625-32`, `kg2625-64`, `kg2632-64`, `kg313-64` | at most 150 | every load fills the tables of the lock checker, which turns itself off when one is full |
| `kg44-64`, `kg54-64`, `kg515-32`, `kg515-64`, `kg617-64` | at most 300 | the same |
| `kg2616-64`, `kg2616-64-plain` | at most 300 | the kernel keeps nine finished threads of its own a round, and can start no process after about 450 |
| every other guest | 300, no ceiling | |

### The memory check

Only the debug guests have this check. The plain guests run the same library code, and
the debug guests find more: their leak detector sees a lost block of any size. The
check sees what the detector does not: memory that grows and is still in use, and
any loss on 2.6.16 and 2.6.25, which have no detector.

The check takes what the kernel lost between round 50 and the last round,
subtracts what a **control boot** lost over the same rounds, and fails when the
rest is more than the guest's allowance. The control boot does the same work
without the library: its modules have no coverage, and the test script writes the
files a dump would. Each debug guest and compiler has a control boot of its own, and a
boot is compared only with a control boot of as many rounds and the same kind of
work. A boot of fewer than 100 rounds has no control boot and no memory check,
and its record says so with an empty value. The leak detector then still runs,
but without the loss on purpose that shows it works.

| Guests | Memory allowance | Leak the check caught |
|---|---|---|
| `kg2625-32`, `kg2625-64`, `kg2632-64` | 256 KiB | 8 KiB a round |
| `kg313-64` | 256 KiB, judged only in its memory boot | 8 KiB a round, in a boot of 150 rounds |
| `kg44-64` | 324 KiB | 4 KiB a round |
| every other debug guest | 256 KiB | 4 KiB a round |

The last column was measured on 2026-12-31 with gcc: a module that loses that much was
loaded in every round, and the check failed on every guest. A smaller leak can
pass the memory check. From 2.6.32 on the leak detector looks for those. On 2.6.16
and 2.6.25 nothing does.

**`kg313-64` has a boot of its own for its memory.** After its 150 rounds the
leak detector's own records still weigh too much for a verdict: some boots were
over the allowance, and far longer ones showed no steady leak. So its ordinary boots
keep every other check, and their record has `memory_judged: false`.
`KMODCOV_MEMORY_BOOT=1` adds a boot of 700 rounds, with a control boot, in which the
memory is judged. Lock checking is switched off in both, because its tables would
not last. On GitHub this boot runs once a week, with each compiler.

**The check is proved in every gcc run.** A test of its own boots
`kg2616-32` with a module that loses 4 KiB a round, and `kg2625-64` with one that
loses 8 KiB a round. Neither guest has a leak detector, which would report the loss
too. The test passes only when the memory check reports it and nothing else is wrong. A run with `KMODCOV_ROUNDS`, or with other guests, leaves it
out.

An allowance is one and a half times the largest loss measured on the guest,
and at least 256 KiB. To set one for a new guest:

1. Run the stability lane on it. Every boot fails with "no measured memory
   allowance" and the loss. If the two losses are more than 100 KiB apart, run
   it twice more, for six boots. A loss that grows with the number of rounds is
   a leak: find it, and never allow for it.
2. Add the result to `ALLOWANCE_KB` in `tests/e2e/cov/_kmodcov_memory.py`.
3. Lose memory on purpose. Both boots must fail with "the kernel lost". The
   chaos lane is left out of such a run:

   ```bash
   make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_LEAK=4096
   ```

On `kg313-64` the boots of step 3 run as its memory boot does, for 700 rounds.

The kernel of the 64-bit 2.6.16 guests loses about 40 KiB in every module
load, 30 MB in a boot, whatever is loaded. The control boot loses the same, and
the check there rests on it.

For all 22 guests together with gcc, the stability lane took seven to eight and a half
hours (25,600 s and 30,061 s, measured 2026-12-30 and 2026-12-31 on the development
VM), and the chaos lane below about four and a half (16,705 s, measured 2026-12-31).
The stability lane has changed since then: the plain guests had control boots too, and the
proof of the memory check did not exist.

### The chaos lane

The **chaos lane** boots a guest once per scenario. Each repeats its fault
several times, and an epoch in which the fault never met a dump, a load or an
unload fails: it would prove nothing. After each epoch, with everything quiet again,
the counter files must hold the exact counts. An error must be one that the
[reference lists](../cli/cov/instrumenting/kmodcov-reference.md#errors) for
that operation.

| Scenario | What goes wrong |
|---|---|
| `writers` | four processes write `dump` and `reset` at once |
| `two-consumers` | both consumers load together, then one reloads while the other dumps |
| `unload-races` | a consumer is unloaded during a dump, and loaded while its unload finishes |
| `churn` | eight processes create, fill and delete files beside the coverage directory |
| `full` | the coverage file system is full, before the first dump and during later ones |
| `read-only` | the coverage file system is read-only for one dump |
| `removed` | one process deletes the coverage directory again and again while another dumps |
| `allocation-failure` | the kernel fails memory allocations in a load and in a dump |

`writers` and `churn` run on the plain guests too, the others on the debug
guests alone.

In `full`, the first dump onto the full disk must fail. In every epoch a later dump must
also start on the full disk with a valid file of every unit to write over: that is what the
library has to survive. Whether such a dump costs a file depends on luck, so the test counts the
files that were lost and demands none: `files_lost` in its record may be 0. A counter file that is
gone after a dump, not only shorter, is a failure. In `removed`, `dumps_enoent` counts in the same
way the dumps that failed because their directory was being deleted.

How allocations are made to fail depends on what the kernel survives.
`INJECTION_METHODS` in `tests/_fixtures/kmodcov_routes.py` has a row per guest. Where the kernel cannot do it, a second build of the library is used,
whose allocations fail on request, so those results say nothing about the
library as shipped. The compiler of the run builds it too:

| Guests | Failed allocations in a load | Failed allocations in a dump |
|---|---|---|
| `kg2616-32`, `kg2616-64`, `kg2632-64` | second build | second build |
| `kg2625-32`, `kg2625-64`, `kg313-64`, `kg44-64` | kernel's injector | kernel's injector, and the second build for the dump's buffers |
| `kg54-64`, `kg515-32`, `kg515-64`, `kg617-64` | kernel's injector | kernel's injector |

### What a run of the lanes leaves

Each test leaves a JSON record in `reports/kmodcov-nightly/records/`, and its
kernel log, console and script output in a directory of its own beside it. The
record names the compiler the modules were built with, the processor model, and
whether the guest was emulated (`tcg`) or ran on KVM (`kvm`). Each
`make kmodcov-nightly` and `make kmodcov-nightly-job` empties the records first, so
they are all of one run. A failed test also has `evidence/`: where each CPU was and what the script had
written, taken before the guest was stopped. The compatibility matrix never
reads any of it.

## The old-kernel guests

The kernels older than the provisioned columns (2.6.16, 2.6.25 and 2.6.32)
are proven on QEMU guests otto builds itself, because no distribution ships
those kernels any more. There are five 2.6 debug guests; the newer guests, 3.13 to
6.17 each with its `-gcov` twin, are listed with their toolchains under
[the guest-tree build columns](#the-guest-tree-build-columns):

| id | kernel | word size |
|---|---|---|
| `kg2616-64` | 2.6.16.62 | x86_64 |
| `kg2616-32` | 2.6.16.62 | i386 |
| `kg2625-64` | 2.6.25.20 | x86_64 |
| `kg2625-32` | 2.6.25.20 | i386 |
| `kg2632-64` | 2.6.32.71 | x86_64 |

Every kernel, 2.6 and newer, also has a `-plain` guest (`kg2616-64-plain`),
built from its base's recipe entry with the debugging options off and symbol
versions on.

`scripts/bed/guests/kmodcov.sh` installs all of them on `test1`, the VM as well as the
container of the bed on GitHub
([Provisioning](../architecture/subsystems/kmodcov-guests.md#provisioning)).

`scripts/build_kmodcov_guest_images.py` builds them from the recipe in
`scripts/kmodcov_guests/` (its header is the one home of how), inside the
`otto-kmodcov-kernel:2.6.32` image with gcc 4.7.3. Each guest is released
as four files: `<id>.bzImage`, `<id>-buildtree.tar.xz` (the trimmed tree a
module builds against), `<id>-config` and `<id>-source.tar.xz` (the record:
patches, fragments, final configuration, recipe entry and build image ID).
Each word size adds `initramfs-<bits>.cpio.gz` (BusyBox, dropbear, a serial
getty) and `userland-source-<bits>.tar.xz`, its record. Tests fetch them
through `tests/_fixtures/kmodcov_guests.py` into
`~/.cache/otto/kmodcov-guests/`, from the releases named in
`tests/_fixtures/kmodcov_guest_pins.json` only, and refuse any file whose
sha256 is not the pinned one. The guests come from three of the four releases:

| Release | Guests |
|---|---|
| `ci-assets-kmodcov-guests-1` | the two 2.6.16 debug guests, and the shared initramfs and userland of each word size |
| `ci-assets-kmodcov-guests-3` | the `-plain` guests, except `kg515-32-plain` |
| `ci-assets-kmodcov-guests-4` | the other debug guests, the `-gcov` twins, and `kg515-32-plain` |

`ci-assets-kmodcov-guests-2` holds earlier builds of guests that release 4 rebuilt; nothing
is fetched from it any more.

The debug and `-gcov` guests from 4.4 on boot with `pci=noacpi`, the first of the recipe's own
command-line words (after `console=ttyS0` and the lab address). The PC machine
of QEMU before 9.2 builds its PCI interrupt routing table in a 128-pass ACPI
loop, which a checked kernel run without hardware virtualisation can interpret
very slowly. Kernels from 4.16 on stop any such loop after 30 seconds; when
the loop is stopped, the network card gets no interrupt. The 4.4 kernel has no
such limit: on QEMU 7.0 its network driver waits about 160 seconds at this
point, and the hosted smoke runs out of time. With the word, the kernel routes
interrupts from the firmware's MP table instead and skips the ACPI scan of the
PCI root bridge. It then logs a block of `can't claim BAR` address conflicts
and leaves the network card's I/O port range unassigned; the card works
through its memory range. The 3.13 guest passes the hosted smoke with ACPI
routing and keeps it. The `-plain` guests add no such word.

### The guest-tree build columns

Five build columns of `make kmodcov` compile the library and the demo
against these published build trees, one per guest: `2.6.16-x86_64`
(`kg2616-64`), `2.6.16-i386` (`kg2616-32`), `2.6.25-x86_64` (`kg2625-64`),
`2.6.25-i386` (`kg2625-32`) and `2.6.32-guest` (`kg2632-64`). Each builds
with gcc 4.7 in the `otto-kmodcov-kernel:2.6.32` image; the i386 columns
pass `-m32` in `CC`. The modules are compiled only, never loaded. How a
consumer links against the library on these kernels, which differs before
2.6.26, is under
[Kernel versions](../cli/cov/instrumenting/kmodcov-reference.md#kernel-versions).

`scripts/provision_kmodcov_kernels.sh <id>...` (its header is the one home
of how) fetches each `<guest>-buildtree.tar.xz` through
`tests/_fixtures/kmodcov_guests.py`, checks it against its pin and unpacks it
under `${OTTO_KMODCOV_KERNELS_DIR}/<id>/`. Provisioning any of these ids
also writes and keeps:

- `${OTTO_KMODCOV_KERNELS_DIR}/gcov-4.7-wrapper`: gcov 4.7 run in the
  2.6.32 image, with the working directory mounted at its own path. It never
  pulls the image: without it, the wrapper fails;
- `${OTTO_KMODCOV_KERNELS_DIR}/clang-21/`: the pinned clang 21.1.8 for
  the machine's own architecture, from the inputs release; the tests run its compiler,
  `clang-21/usr/lib/llvm-21/bin/clang`.

The image, the wrapper and clang are tooling and stay between runs. The
unpacked trees are a cache:
`scripts/provision_kmodcov_kernels.sh --clear-trees <id>...` removes them
(the stamp first), and the next provisioning fetches them again from the
cache or the release. `--clear-trees` takes guest-tree ids only.

The dev VM cannot hold every guest's unpacked tree at once, so the guest
cells stage them. `make kmodcov` stages by default (`KMODCOV_STAGE_TREES=1`;
`0` uses the trees already provisioned); a direct pytest run stages only
with `OTTO_KMODCOV_STAGE_TREES=1`. Staging, each tree is provisioned just before the cells that build
against it (`scripts/provision_kmodcov_kernels.sh <id>`, for that one tree)
and cleared with `--clear-trees <id>` once they are over, on a failure or
an interrupt too. A guest's gcc and clang cells run back to back and share
one staging; a coverage-method pair holds its base guest's tree and its
twin's for its whole run, and a kernel-build column named after a guest
tree stages that tree the same way. At most one cell's or pair's trees are unpacked
at a time. A tree already prepared when its cells begin, provisioned by
hand, is used as found and never cleared, or refused by name when its stamp is
not the pinned archive's; a tree directory that is there but
not prepared (no stamp, release file or `modpost`) is refused by name and
left alone. Not staging, a missing tree fails its cell. `OTTO_KMODCOV_NO_PULL=1` reaches the
staged provisioning too.

One staging lane runs per kernels directory: a staging lane holds
`.kmodcov-stage.lock` there for its whole run, and a second one is refused
at once. Do not provision or clear trees there by hand while one runs; it
would read your tree as found, or clear it under you. The script itself
takes a lock per tree, `.tree-<id>.lock` in the kernels directory, while it
checks, clears, unpacks and stamps that tree. A second run on the same tree
waits for it, and after 600 seconds (`PROVISION_LOCK_SECONDS`) fails, naming
the lock file; the lane then leaves that tree to the other run. If a staged
provisioning is stopped by its bound or an interrupt, its script gets
SIGTERM, then SIGKILL, and the container preparing the tree
(`otto-kmodcov-prep-<digest>-<id>`, the digest naming the kernels
directory) is removed before the tree is cleared. A container of that name
left by a stopped run is removed before the next preparation of the tree.

The newer guests have tree ids too, named `<version>-<isa>`, with `-gcov`
after the id of a `-gcov` variant: `3.13-x86_64`, `4.4-x86_64`,
`5.4-x86_64`, `5.15-x86_64`, `5.15-i386` and `6.17-x86_64`, each with its
`-gcov` twin. Each tree builds in its guest's module-build column image,
with the recipe's `cc` and `hostcc`, and its coverage is read by the gcov
of the gcc that column pins. The module-build column is the guest's build
column, except for the 6.17 guests (see
[the 6.17 module-build column](#the-617-module-build-column)).
`tests/_fixtures/kmodcov_toolchain.py` is the one home of this table,
derived from the recipe and the column's pinned packages:

| Guests | Module-build column image | gcc | gcov wrapper |
|---|---|---|---|
| the five 2.6 debug guests | `otto-kmodcov-kernel:2.6.32` | 4.7.3 | `gcov-4.7-wrapper` |
| `kg313-64`, `kg313-64-gcov` | `otto-kmodcov-kernel:3.13-amd64` | 4.8.4 | `gcov-4.8-wrapper` |
| `kg44-64`, `kg44-64-gcov` | `otto-kmodcov-kernel:4.4-amd64` | 5.4.0 | `gcov-5-wrapper` |
| `kg54-64`, `kg54-64-gcov` | `otto-kmodcov-kernel:5.4-amd64` | 9.4.0 | `gcov-9-wrapper` |
| `kg515-64`, `kg515-32` and their `-gcov` twins | `otto-kmodcov-kernel:5.15-amd64` | 11.4.0 | `gcov-11-wrapper` |
| `kg617-64`, `kg617-64-gcov` | `otto-kmodcov-kernel:6.17-amd64-gnu` | 15.2.0 | `gcov-15-wrapper` |

Provisioning writes a column's wrapper and builds its image once per run,
however many of the requested trees build in it.

The tree ids form one ordered inventory: today's kernel ids, then the newer
guests' trees in the recipe's order. It has three projections:

- **supported**: every guest tree, published or not. `--list` shows these
  and the other columns, and any of them can be named to the script.
- **provisioned by default**: the trees of the published guests, `-gcov` and `-plain`
  variants included. A run of the script with no id provisions these and the other
  columns.
- **default build**: the trees of the published base guests built in the
  `2.6.32` column, never a variant. These are the guest trees `make kmodcov`
  builds as compile-only columns by default: the five 2.6 trees. The newer
  guests' trees are not compile-only columns, because each of their kernel
  series already has one (`3.13` to `6.17`) and their guest cells build the
  same modules against the same trees.

Every guest is published, so the second projection is all twenty-eight trees:
a run of the script with no id provisions the eleven plain trees too.

A plain guest's tree id is its base's with `-plain` after it
(`2.6.16-x86_64-plain`, `6.17-x86_64-plain`), with one exception: the plain
tree of `2.6.32-guest` is `2.6.32-x86_64-plain`. It builds in its base guest's
column image, with the same gcc and gcov wrapper as the table above gives
the base. The same script provisions it, and staging treats it like any
other guest tree. Each plain tree holds the kernel's `Module.symvers` with
non-zero CRCs and the tree's `genksyms`, which a versioned module build
needs.

### The amd64 guest build columns

The guest kernels from 3.13 on build in five amd64 images, one per Ubuntu
release: `3.13-amd64` (14.04), `4.4-amd64` (16.04), `5.4-amd64` (20.04),
`5.15-amd64` (22.04) and `6.17-amd64` (25.10), each tagged
`otto-kmodcov-kernel:<id>`. They are not `make kmodcov` columns, so
`--list` and the Makefile's kernel list leave them out, and they have no
prepared tree; `scripts/provision_kmodcov_kernels.sh --help` names them.

Each is built from mirrored inputs only. Its base is a `docker save`
tarball loaded with `docker load` and named by its local image ID. Docker
reports a different ID for the same loaded tarball on each image store:
the manifest digest on the containerd store, the config digest (the
tarball's `manifest.json` `Config`) on the classic store. `BASE_IDS` in
the script pins both, and the script accepts either, builds from the one
that matched, and refuses any other ID, naming both pins and what it found.
Its toolchain is the list of debs in
`scripts/kmodcov_guests/toolchains/<id>.debs`, one `<url> <sha256>` line
each. The script installs them with `docker run --pull never --network
none <base image ID> dpkg -i` and `docker commit`, with no Dockerfile, so
no registry is consulted. A base that is not loaded is pulled by its digest
on the dev VM, and refused instead when `OTTO_KMODCOV_NO_PULL=1`.

`OTTO_KMODCOV_NO_PULL=1` makes a build mirror-only. Under it:

- The amd64 guest build columns use only a base already loaded with
  `docker load`.
- Every `fetch` in the provisioning script downloads nothing: each pinned
  file of any column or guest tree must already be in that column's
  `_downloads/` (under `$OTTO_KMODCOV_KERNELS_DIR/<column>/`) with its
  sha256.
- The release-fetch helper `tests/_fixtures/kmodcov_guests.py`, which
  provisioning calls for guest assets and inputs, downloads nothing: each file must
  already be in the guest cache, `~/.cache/otto/kmodcov-guests/` or the directory
  `OTTO_KMODCOV_GUEST_CACHE` names, with its pin. A file that is missing or is another
  one is refused, naming both hashes, and nothing in the directory is changed.
- `scripts/build_kmodcov_guest_images.py` reads each pinned input only from
  a `--mirror` directory (not from its own download cache), uses only a
  pinned BusyBox from a `--mirror` directory, runs the two Alpine images
  the dropbear build uses by their local image IDs (either of the two
  pinned per image in `images.dropbear_image_ids` in the recipe, for the
  same reason as `BASE_IDS`), and runs every container
  with `docker run --pull never`, so an image that was not loaded is
  refused. The userland record names each Alpine image by the first
  pinned ID, its manifest digest, whichever of the two docker reports, so
  the record is the same bytes on either image store.
- The docker run that prepares a column's tree passes `--pull never`.

A missing or different file is refused by name. The switch does not reach
the `docker build` of the 2.6.32 column or of the arm64 headers columns,
which still pull their bases and packages, and it does not reach the
gcov-4.7 wrapper provisioning writes to disk, which runs later with
docker's own pull policy. All five columns are pinned: each base by the
registry digest of its `linux/amd64` image manifest and by its two image
IDs, and each toolchain by the closure of the packages `packages_for`
names, checked against the release's signed `Packages` indexes. The 3.13,
4.4 and 5.4 closures are resolved by apt inside their amd64 bases. The 5.15
and 6.17 closures are resolved by apt run natively on arm64 against the
amd64 base's package status and the signed amd64 indexes, because apt's
signature check crashes under amd64 emulation for those releases. Each deb
URL is its Launchpad `+files` link, which keeps serving a published file
after the archive drops it; Ubuntu 25.10 is served by
`archive.ubuntu.com`. A column whose base digest or either base image ID is
not a full `sha256:` digest, or whose debs read `TO-FETCH` or are empty, is
refused by the script and `scripts/build_kmodcov_guest_images.py` before
anything is fetched.

The 6.17 install and the 5.15 `-m32` compile run on a native amd64
machine: a probe on the hosted runner built kg617-64 and kg515-32. Under
the emulator on the arm64 dev VM, `dpkg -i` of the 6.17 toolchain and
`gcc -m32` in the 5.15 image both crash with the qemu-user SIGSEGV below.
For building modules against the 6.17 trees,
[the 6.17 module-build column](#the-617-module-build-column) gives the
dev VM a column that works.

A column of another architecture than the machine's own needs an emulator. On
the arm64 dev VM that is every amd64 column, these five and 2.6.32: the script
checks for the handler `/proc/sys/fs/binfmt_misc/qemu-x86_64` before any docker
work, and names the packages to install when it is not there. On an x86_64
machine, such as a hosted runner, they run natively and nothing is checked. The
script asks `uname -m` once and the same answer chooses the clang 21 packages,
which run on the machine itself and not in a column's image. A test points the
check at a file of its own with `OTTO_KMODCOV_BINFMT_CHECK`; no workflow sets it.

Building a 4.16-or-newer tree under amd64 emulation on the dev VM fails at
`allnoconfig`: Ubuntu 20.04's flex 2.6.4 crashes under qemu-user 8.2.2
(`x86_64-binfmt-P: QEMU internal SIGSEGV {code=MAPERR, addr=0x20}`, 3 of 3
runs) while generating `scripts/kconfig/lexer.lex.c`. This hits 5.4, 5.15
and 6.17; the hosted x86_64 workflow is the route for them.

Under the same emulator, GNU grep in the `5.15-amd64` and `6.17-amd64-gnu`
images crashes on every call, even `grep --version`. kbuild then skips
`genksyms` without a message, and a module built against a kernel with
`CONFIG_MODVERSIONS=y` exports no symbol versions. The fix is a grep shim,
a workaround that changes no image. Provisioning runs `grep --version`
in each column image it sets up. Where that fails, it copies the grep of
the `5.4-amd64` image (GNU grep 3.4, which runs under the emulator) and the
`libpcre.so.3` it needs into `$OTTO_KMODCOV_KERNELS_DIR/<column>/grep-shim/`.
That path is a link to a directory beside it that the script made and marked,
and a new shim replaces the old one in a single rename, so a build that starts
meanwhile finds one or the other.
Every container that runs in that column, from the test harness, the gcov
wrappers or the script itself, then mounts these two files read-only over the
image's own. Those columns build with grep 3.4 instead of their image's
grep. A shim that is missing a file, or whose grep is not executable, is
refused, never mounted in part.
Where the probe passes, there is no shim and nothing is mounted. On an
x86_64 machine the probe always passes, so no column there gets a shim. A
probe that ends with any status other than the crash's own (139), such as a
docker error or a timeout, is refused and changes nothing.
`scripts/build_kmodcov_guest_images.py` never uses the shim: the published
guests are built on x86_64.
`scripts/provision_kmodcov_kernels.sh --grep-shims [<column>...]`, given
first, does this step alone, for the given columns or for every column
image present.

The grep shim has these limits:

- Anything at the shim path that the script did not make, such as a plain
  directory or a link to an unmarked one, is refused, and nothing is changed.
  Remove it by hand, then run `--grep-shims` again.
- The replaced directory stays until the next replacement, for a build that was
  already reading it. A build that spans two replacements can still lose it. A
  replacement happens only when the shim's content changes.
- When an image's own grep starts to work, its shim is removed at once. A build
  that is just starting in that column can fail.
- Nothing coordinates two provisioning runs of one column. Two at the same
  moment can leave an unused `grep-shim.<random>` directory behind. Remove it by
  hand.

### The 6.17 module-build column

Ubuntu 25.10 makes the Rust core utilities the default: `/usr/bin/ls` and
its siblings are links into `/usr/lib/cargo`. Under qemu-user on an arm64
machine those programs crash, so the maintainer scripts of `dpkg -i` fail
and the `6.17-amd64` image cannot be built there. The base also ships GNU
core utilities as `/usr/bin/gnu<tool>`, and those run.

The `6.17-amd64-gnu` column, tagged `otto-kmodcov-kernel:6.17-amd64-gnu`,
is `6.17-amd64` with one step first. It has the same pinned base, its two
image IDs and the same debs, read from `6.17-amd64.debs`. The step makes a
directory of links to the `gnu<tool>` programs and puts it first on
`PATH`, and points each `/usr/bin/<tool>` link into `/usr/lib/cargo` at
its `gnu<tool>` instead. `PATH` alone is not enough: a script that names a
tool by its absolute path, such as a `#!/usr/bin/env bash` line, still
runs the Rust one, and `/usr/bin/env` hangs under the emulator. The links
are made with `gnumkdir`, `gnuln` and `gnureadlink`, because the default
ones are the crashing ones. The build refuses the image if a `/usr/bin`
link that has a GNU program still leads into `/usr/lib/cargo` after
`dpkg -i`, or if
`/usr/bin/env true` does not finish within 60 seconds in it. The column is
built the same way as the guest build columns, from mirrored inputs with
no network. A few Rust tools have no GNU version (`b3sum`, `hashsum`, the
`sha3` and `shake` sums) and stay as they are; the module builds do not
use them.

The 6.17 trees build their modules in this column, and the `gcov-15`
wrapper runs in its image, so provisioning `6.17-x86_64` or
`6.17-x86_64-gcov` builds `6.17-amd64-gnu` and never `6.17-amd64`.
`6.17-amd64` itself does not change: the published 6.17 guests were built
in it, and their source records name its recipe. `--help` lists the
module-build columns, and `--list` shows each 6.17 tree with the
`6.17-amd64-gnu` image.

### The two releases

- `ci-assets-kmodcov-inputs-<n>` holds every input the build reads, byte
  for byte, so a rebuild never depends on an upstream that has moved:
  the three kernel snapshots from git.kernel.org, the five cdn.kernel.org
  tarballs of the 3.13-and-newer guests, the five Ubuntu amd64 bases of the
  guest build columns (`ubuntu-<release>-amd64.docker.tar.xz`) and their
  toolchain debs, the BusyBox binaries and
  sources, the BusyBox 1.35.0 configuration, the dropbear 2012.55 source,
  the Alpine 3.5 packages dropbear is compiled with and the two Alpine 3.5
  images they are installed into (`docker save` of the pinned digests), the
  nine gcc 4.7 debs `scripts/provision_kmodcov_kernels.sh` pins, and the
  clang and LLVM 21.1.8 debs for arm64 and amd64 with the apt.llvm.org
  `Packages` index that pins them. `MANIFEST.tsv` gives each file's
  upstream URL and where its pin lives. The sha256 of every file in the
  release is committed under `inputs` in
  `tests/_fixtures/kmodcov_guest_pins.json`, and a rebuild checks each
  downloaded file against that committed list, failing on a missing, extra
  or different file; the release's own `SHA256SUMS` is a convenience, not
  the check. The deb names have `~` and `+` replaced by `_`, because GitHub
  renames such names on upload; the rebuild matches files by sha256, so a
  renamed asset still finds its pin. The image tarballs
  (`*.docker.tar.xz`) are pinned by their own bytes: `docker save` does
  not write the same bytes twice, so
  saving the images again gives new files that need a new inputs release.
- The inputs release does not hold everything a rebuild reads. Provisioning
  the `otto-kmodcov-kernel:2.6.32` build image pulls the Ubuntu 12.04 base
  image by digest from Docker Hub and installs packages from
  old-releases.ubuntu.com. A rebuild by the workflow therefore depends on
  those two upstreams; a rebuild on the dev VM depends on the image already
  provisioned there.
- `ci-assets-kmodcov-guests-<n>` holds the guest files above and their
  `SHA256SUMS`. The pin file names it, and the inputs release it was
  built from.

**The pinned clang** is 21.1.8,
`1:21.1.8~++20251221032922+2078da43e25a-1~exp1~20251221153059.70` from
apt.llvm.org's `llvm-toolchain-noble-21` suite: `clang-21`, `lld-21`,
`llvm-21` and the six packages they depend on in that suite.

**A release is not deleted or edited by hand.** Not a file replaced, not a
file added. A changed guest or input goes into the next number, and the pin
file moves to it in a reviewed commit, so every commit keeps naming bytes
that still exist.

### Checking the releases

A published release is never edited, and a job that has its files from a cache
would not notice one that was. This asks GitHub for every file the pin file
names, in every release it names, and compares the sha256 GitHub states with the
pin. It downloads nothing and uses no cache:

```bash
uv run python -m scripts.audit_kmodcov_releases
```

It needs `gh` with read access. It fails when a file is missing or different, or
when a release cannot be read, and names every such file, not only the first. A call
that GitHub does not answer is made again a few times before that.

The nightly runs it in the job `Old-kernel releases (pins vs GitHub)`, and its log
names each file. What to do when that job is red:

- **`cannot be read`:** GitHub did not answer, or the release is gone. Rerun the job. If it
  stays red, look whether the release is still there.
- **`is missing`, or another sha256 than the pinned one:** someone changed a published
  release. Find out who and why. Never pin the new bytes, and never repair the
  release by hand: [the rule above](#the-two-releases) holds for a repair too.

The [old kernels' jobs](../contributing.md#the-old-kernels-jobs) can be green on the
same night, because they have their files from a cache.

The check sees the releases only. Two things the 2.6.32 column's image is built from are not
in them: its Ubuntu 12.04 base on Docker Hub, and its packages on
old-releases.ubuntu.com. When one of those goes away, the check stays green and the next
build of that image fails.

### The files of one kernel

`scripts/provision_kmodcov_kernels.sh --inputs <guest tree id>...` prints the pinned
files that provisioning those trees reads on this machine, and fetches none. A job
that tests one old kernel fetches exactly these, with what its guests boot from and
their kernel configurations, which the tests read ([the guests' downloads](../contributing.md#the-guests-downloads)), and then
`scripts/stage_kmodcov_inputs.sh kernel DIR KERNEL` sets up the trees, clang and the
column's image from that directory with downloads off. Only the 2.6.32 column still
pulls something: its `docker build`, as above.

### Rebuilding and republishing

A guests release is built by the
[hosted workflow](#the-hosted-workflow) only: every guest without pins, and
every published guest on the [rebuild list](#the-rebuild-list), goes into the
next release. The release is uploaded as a draft, and the owner publishes it.
`ids --unpublished` prints that plan. It refuses the whole plan, printing a
`REFUSED:` line per cause and nothing on stdout, while the build column or
recipe entry of any guest in it is not ready or the rebuild list is not sound;
a release cannot ship a subset. The shared userland (`initramfs-<w>.cpio.gz`,
`userland-source-<w>.tar.xz`) stays in release 1.

### The rebuild list

A published guest is built again only when a reviewed commit asks for it. The
list is `rebuild` in `tests/_fixtures/kmodcov_guest_pins.json`: each guest id,
with the release its assets are pinned to at that moment.

```json
"rebuild": {
  "kg54-64": "ci-assets-kmodcov-guests-2",
  "kg54-64-gcov": "ci-assets-kmodcov-guests-2"
}
```

The list is empty except between the commit that asks for a rebuild and the
commit that pins its result. A unit test and `ids --unpublished` both refuse
the pin file, with one sentence per cause, when:

- a listed id is not in the recipe, or has no pins;
- a base is listed without each of its `-gcov` twins, or a twin without its
  base. The two are compared with each other, so they are always rebuilt
  together. A `-plain` guest has fragments of its own and is listed by itself;
- a listed guest is no longer pinned to the release recorded beside it: the
  commit that pinned the rebuild did not empty the list, or the recorded
  release is wrong;
- the four assets of any guest, listed or not, do not name one release.

The configuration fragments of a published guest change only in a commit that
has that guest on the list.

### Releasing a new or rebuilt guest

`<m>` is the number of the inputs release the pin file names
(`inputs_release`). `<n>` is a number higher than every guests release, drafts
included.

1. On a branch, commit the change to the recipe with the request to build it.
   For a rebuild, that is the guest and its release under `rebuild`. For a new
   guest, it is the id in `AWAITING_RELEASE` in
   `tests/_fixtures/kmodcov_guests.py`. A rebuild also needs
   [these edits](#edits-that-go-with-a-rebuild-request).
2. Push the branch and probe the guests from it, before the change lands:

   ```bash
   gh workflow run kmodcov-guest-images.yml --ref <branch> \
       -f only="<id> <id>" -f inputs_release_number=<m>
   ```

3. Land the reviewed change on `main`.
4. Run release mode from `main`; it is refused on any other ref. It builds every guest that awaits a release
   and every guest on the list, and uploads the draft:

   ```bash
   gh workflow run kmodcov-guest-images.yml \
       -f release_number=<n> -f inputs_release_number=<m>
   ```

5. [Verify the draft on the bed](#verifying-a-draft-on-the-bed). A bad draft is
   deleted, and the next run takes a higher number.
6. The owner publishes the draft.
7. In one reviewed commit, [pin the new release](#pinning-a-new-release), then
   [bring the bed to it](#after-the-pin-commit).

While a new guest awaits its release, the unit tests that say every recipe
guest is published have to allow for it, in the same commits.

A new kernel, an entry of its own under `kernels`, needs one thing more. It has no
[nightly job](../contributing.md#the-old-kernels-jobs) until one of its guests is published. The
pull request that pins them also adds its planned minutes to `TEST_MINUTES` in
`tests/_fixtures/kmodcov_nightly_plan.py`; without them a unit test and the bed's lanes on GitHub
fail.

A change to a guest's kernel command line or memory alone needs no rebuild and
no release: both are in `scripts/kmodcov_guests/recipe.json` and reach `test1`
in the guest's `run.sh`. It does need `test1` provisioned again. The check
before a guest starts compares only the kernel image and the initramfs, so an old
`run.sh` is not refused. The guest's file in `tests/unit/host/data/kmodcov_run_sh/`
changes in the same commit.

The earlier releases keep the superseded files, so the pin file of an older
commit still verifies, and a guest can be rebuilt more than once.

### Edits that go with a rebuild request

The commit that puts guests on the list also changes these, or the unit suite
fails:

- `tests/unit/scripts/data/kmodcov_unrebuilt_guests_config.json` records the
  fragments and required symbols of every guest that is not on the list. Remove
  each guest the list gains, and the digest of a fragment no remaining guest
  uses.
- `tests/unit/scripts/data/kmodcov_debug_resolved_config.json` records what the
  fragments of each debug and `-gcov` guest resolve to. Change the entries of
  the guests whose fragments change.
- `tests/unit/host/test_kmodcov_guest_assets.py` has a test that writes the
  requested list out in full. Write the new list there.

### Verifying a draft on the bed

Run the new images on the bed while the release is still a draft: a published
release is never deleted, and the guard refuses a later rebuild while a
higher-numbered release than the pinned one holds the asset, so a bad published
release could only be superseded by first pinning it, while a bad draft is
simply deleted.

1. Download the draft's assets. A draft is visible only to an account that can
   write to the project:

   ```bash
   gh release download ci-assets-kmodcov-guests-<n> -R ludachrish3/otto-sh --dir CHECK
   ```

2. Prepare the [pin commit](#pinning-a-new-release) locally, with its check of
   the download. Do not push it: nobody else can fetch a draft's files.
3. Put the assets in the guest cache, `~/.cache/otto/kmodcov-guests/`, on the
   dev VM, and in the same directory of the `vagrant` user on `test1`. The
   fetch helper uses a cached file whose sha256 is its pin and downloads
   nothing. It cannot download a draft's asset:

   ```bash
   cp CHECK/kg* ~/.cache/otto/kmodcov-guests/
   ssh vagrant@10.10.200.11 mkdir -p .cache/otto/kmodcov-guests
   scp CHECK/kg*.bzImage vagrant@10.10.200.11:.cache/otto/kmodcov-guests/
   ```

   Every checkout on a machine shares that cache. A checkout on other pins
   deletes a file that is not its pin and fetches its own, so copy the assets
   again if a fetch is then refused.
4. Announce the change of the bed. Then, on the Vagrant host, from a checkout
   with the pin commit, provision `test1`:

   ```bash
   vagrant provision test1 --provision-with kmodcov-guests
   ```

   Until `test1` is provisioned back, a checkout on the old pins refuses to
   start the rebuilt guests. A checkout from before this check starts them
   without looking, so every session using the bed rebases first.
5. Provision each rebuilt guest's build tree that is kept on the dev VM again
   (`scripts/provision_kmodcov_kernels.sh <tree id>`), or clear it
   (`--clear-trees <tree id>`). `make kmodcov` stages the trees that are not
   there.
6. Run `make kmodcov`, and the [timing check](#after-the-pin-commit) when a
   5.15 i386 guest was rebuilt.

When all of it passes, the owner publishes the draft. When something fails,
delete the draft, provision `test1` from a checkout of `main`, and clear the
trees of the rebuilt guests.

### Trying a build on the dev VM

The dev VM cannot configure the 5.4, 5.15 and 6.17 kernels (see the flex crash
above). The commands here try other named guests before a hosted run, and
upload nothing. They have built the 2.6 debug guests and their userland. No
build of kg313-64, kg44-64 or their `-gcov` variants has been run there yet.

```bash
set -e   # a refusal from `ids` stops here instead of reaching `build` with no ids
# The ids the dev VM can attempt; 5.4, 5.15 and 6.17 build on the hosted runner only.
ids=$(uv run python -m scripts.build_kmodcov_guest_images ids kg313-64 kg313-64-gcov kg44-64 kg44-64-gcov)
uv run python -m scripts.build_kmodcov_guest_images build $ids --out OUT
for id in $ids; do
    uv run python -m scripts.build_kmodcov_guest_images smoke "$id" --out OUT
done
uv run python -m scripts.build_kmodcov_guest_images sizes --out OUT
```

The builds are reproducible: building kg2616-64, kg2625-32, kg2632-64 and
both initramfs twice gave identical bytes. The rebuilt shared userland in
`OUT` must equal its release 1 pins (`CHECKOUT` is the otto checkout):

```bash
uv run python -m scripts.build_kmodcov_guest_images assets --with-userland $ids \
    | grep -E '^(initramfs|userland-source)-' \
    | while read -r name; do
        jq -r --arg n "$name" '"\(.assets[$n])  \($n)"' CHECKOUT/tests/_fixtures/kmodcov_guest_pins.json
      done | (cd OUT && sha256sum -c --strict)
```

`build_kmodcov_guest_images.py` reads inputs from `--mirror` directories
first. Its published mirror URL (`MIRROR_BASE_URL`) is not set, although the
inputs release exists and the hosted workflow passes its files with `--mirror`,
so a build without `--mirror` downloads each input from its upstream URL and
checks it against the recipe's pin.

### Uploading an inputs release

Upload an inputs release as a draft with the next unused number `<n>`. An
existing tag is never reused, draft or published. The owner then publishes it:

```bash
# the inputs, from the directory they were gathered into
cd INPUTS
gh release create ci-assets-kmodcov-inputs-<n> -R ludachrish3/otto-sh --draft \
    --title ci-assets-kmodcov-inputs-<n> --notes "kmodcov guest inputs" ./*
```

### Pinning a new release

Download the release. Its `SHA256SUMS` gives the digest of every asset:

```bash
gh release download ci-assets-kmodcov-guests-<n> -R ludachrish3/otto-sh --dir CHECK
cat CHECK/SHA256SUMS
```

One commit then makes these changes:

- In `tests/_fixtures/kmodcov_guest_pins.json`, set each asset's sha256 under
  `assets`, and map each name to `ci-assets-kmodcov-guests-<n>` under
  `asset_release`. All four assets of a rebuilt guest move to the new release.
  The file's `release` stays `ci-assets-kmodcov-guests-1`, where every asset
  without an `asset_release` entry is served.
- For a rebuild, set `rebuild` back to `{}`, and add each guest that leaves the
  list to `tests/unit/scripts/data/kmodcov_unrebuilt_guests_config.json`, with
  the digest of each fragment it brings. The unit test that compares the record
  prints what it expected.
- For a new guest, remove its id from `AWAITING_RELEASE` in
  `tests/_fixtures/kmodcov_guests.py`.
- In `tests/unit/host/test_kmodcov_guest_assets.py`, move the guests to the
  new release in `_PINNED_TO`, the table of the release each guest is pinned to,
  and remove the test that writes the requested list out in full.
- When a 5.15 i386 guest moves to an image built with
  `CONFIG_COMPAT_32BIT_TIME`, remove `userland_options: noTimeout` from
  its entry in `tests/_fixtures/lab_data/tech1/lab.jsonnet`, and the `noTimeout`
  local with the last of the three. The entry then renders neither
  `userland_options` nor `sw_version`, so remove both fields from the element of
  the same name in `tests/_fixtures/goldens/tech1_lab.json`. That file is the
  rendered lab, edited by hand (no command writes it), and
  `tests/unit/labs/test_testbed_templates.py` fails while the two differ.
  `tests/unit/host/test_kmodcov_guest_lab_entries.py` reads from the pins which
  guests still need it, and fails while one that does not still has it. Change the
  paragraph on those images under
  [Plain and debug images](../architecture/subsystems/kmodcov-guests.md#plain-and-debug-images)
  too.
- In the table of releases under [The old-kernel guests](#the-old-kernel-guests),
  add the new release and move the rebuilt guests to it.

Then check the download against the pin file. The names must be the same on
both sides, so a guest in the release that nobody pinned stops the check, and
every digest must match. Only the last line means the check passed:

```bash
(
  set -o pipefail
  names=$(jq -r --arg r ci-assets-kmodcov-guests-<n> \
      '.asset_release | to_entries[] | select(.value == $r) | .key' \
      CHECKOUT/tests/_fixtures/kmodcov_guest_pins.json | LC_ALL=C sort) || exit 1
  diff <(echo "$names") <(ls CHECK | grep -vxF SHA256SUMS | LC_ALL=C sort) || exit 1
  jq -r --arg r ci-assets-kmodcov-guests-<n> \
      '. as $pins | .asset_release | to_entries[] | select(.value == $r)
       | "\($pins.assets[.key])  \(.key)"' \
      CHECKOUT/tests/_fixtures/kmodcov_guest_pins.json | (cd CHECK && sha256sum -c --strict)
) && echo "the download is what the pin file names"
```

### After the pin commit

The pin commit's pull request carries what the bed shows with the new images:

1. Provision `test1` with `vagrant provision test1 --provision-with
   kmodcov-guests`, on the Vagrant host, from a checkout with the new pins.
   Announce it as a change of the bed: it replaces the images for every
   checkout, and one on older pins then refuses to start those guests. Only
   a checkout that has this check refuses: have every session using the bed
   rebase onto it first.
   The bed on GitHub needs nothing: each job installs the guests its own checkout
   pins, and a new pin is a new cache entry.
2. Provision each rebuilt guest's build tree that was prepared by hand again, or
   clear it. The suite refuses a tree of the old archive.
3. When a 5.15 i386 guest was rebuilt with `CONFIG_COMPAT_32BIT_TIME`, show on
   the bed that `sleep 2` takes two seconds on each of the three.
4. Run `make kmodcov`, then `make kmodcov-matrix` to write what it measured to
   `schemas/kmodcov_matrix.json`, and commit the regenerated matrix.

### The hosted workflow

`.github/workflows/kmodcov-guest-images.yml` builds the guests releases, run by
hand on an `ubuntu-24.04` runner. Its `inputs_release_number` must equal
the inputs release the pin file names; it fetches that release and checks
every file against the committed pins. It never names a guest itself: the
builder's `ids`, `columns` and `assets` subcommands give it the guest ids,
their build columns and the asset names, and a unit test holds the
workflow's own id check equal to `ids`. It has two modes:

- **Release mode** (`release_number` set, `only` empty) builds the guests the
  pin file does not pin yet and the ones on its rebuild list
  (`ids --unpublished`), smoke-boots each, and uploads their files as a
  **draft** `ci-assets-kmodcov-guests-<n>`. The run also rebuilds the shared
  userland and fails unless the bytes equal their pins, and does not upload
  it. The workflow refuses a number that is not higher than every guests
  release, drafts included, or has more than six digits, and any ref but `main`.
  It never publishes.
  Before building and again just before creating the draft, it runs
  [the guard](#what-the-guard-lets-through).
- **Probe mode** (`only` set to guest ids separated by single spaces,
  `release_number` empty) builds and smokes just those guests. After a
  successful build every guest is smoked, even when an earlier smoke
  fails, and the step then names the guests that failed. It keeps the
  build and smoke logs as a workflow artifact, and keeps the images of each
  guest that built completely (kernel image, build tree and the initramfs
  of its word size) for three days as the `kmodcov-guest-probe-images`
  artifact; a local smoke also needs the guest's build image loaded. It
  skips both release steps, so it never creates, edits or uploads a
  release. Use it to try a newly mirrored column before a release run:

  ```bash
  gh workflow run kmodcov-guest-images.yml -f only=kg54-64 -f inputs_release_number=<m>
  ```

The first step refuses a malformed or unknown `only`, and `only` together with
`release_number`. Either mode refuses, before loading anything, a guest whose
build column's toolchain is not mirrored yet. The build images come from the
`docker save` tarballs of the inputs release, and each build column's debs are
copied from its `MANIFEST.tsv` rows, both by `scripts/stage_kmodcov_inputs.sh
columns`; a column with no row, or a row naming a
file not among the verified inputs, fails the step. Provisioning then runs
with `OTTO_KMODCOV_NO_PULL=1`, so a base missing from the tarballs is refused,
not pulled, and no deb or source is downloaded. In both modes, BusyBox comes
only from the verified inputs release, as a pinned copy; a missing or
different copy fails the build. A run that builds a 2.6 guest provisions the
2.6.32 image, whose gcc 4.7 debs and `linux-2.6.32.71.tar.xz` must be in the inputs
release; that image's `docker build` still pulls the Ubuntu 12.04 base from
Docker Hub and its packages from old-releases.ubuntu.com, which the switch
does not stop. Every other step runs with `OTTO_KMODCOV_NO_PULL=1` set for the
whole job, so the build and the smoke take inputs, BusyBox and images only
from the inputs release.

On a hosted runner every guest from 3.13 on builds and passes the smoke, as its
`otto_kmodcov` build and as its `-gcov` build, and a release-mode run
rebuilds the shared userland to its pins and uploads its draft. The plain
2.6.16 and 2.6.32 guests of `ci-assets-kmodcov-guests-3` were built there too.
The 2.6 debug guests are built by the same workflow; no hosted build of them
has been measured, so probe them before a release run. The workflow stops
after five hours.

### What the guard lets through

`scripts/check_kmodcov_guests_unpublished.sh` lists every
`ci-assets-kmodcov-guests-*` release, drafts included, and checks each planned
asset by its exact name:

- An asset of a guest on the rebuild list passes only when the release the pin
  file names for it holds it and no guests release with a higher number does.
- Any other asset is refused when any guests release holds it.

So a second number dispatched before the pin commit lands cannot upload the
same guests again. A draft that was abandoned or only partly uploaded, and never
published, is deleted by the maintainer before the next release run. Deleting
an unpublished draft is not editing a published release. The next run reuses
nothing of it and takes a number higher than every guests release, drafts
included.

### Every change to stock source

The guests run stock kernel.org stable sources with these patches
(`scripts/kmodcov_guests/patches/`), and nothing else:

- `linux-2.6.16.62-gcc47.patch` (both 2.6.16 guests):
  `include/linux/compiler.h` stops refusing gcc 4.3 and later, and
  `kernel/mutex.c` builds under gcc 4.7.
- `linux-2.6.16.62-i386-gcc47.patch` (`kg2616-32`): the i386 `vsyscall` DSO is
  linked with `-m32` instead of the `-m elf_i386` gcc 4.7 rejects.
- `linux-2.6.25.20-gcc47.patch` (both 2.6.25 guests): the vDSO is linked
  with `-m64`, `arch/x86/lib/copy_user_64.S` closes its function under its
  real name (the build's assembler rejects the misspelled `END`), and
  `kernel/mutex.c` builds under gcc 4.7.

`kg2632-64` and every guest from 3.13 on, the `-gcov` twins included, build
from their stock sources with no patch.

No patch touches a module loader (`kernel/module*.c`, `arch/*/kernel/module*.c`):
the guests stand for kernels users run unchanged, so a module otto builds
must load on them as shipped. A unit test refuses a recipe whose patches
change one. A clang-built module meets a stock loader through the
relocation rewrite on the kmodcov reference page's
[Building without kbuild](../cli/cov/instrumenting/kmodcov-reference.md#building-without-kbuild)
section, not through the kernel.

## The fixture's demo module

`make kmodcov` proves the library with `tests/project5/kmod/demo/`, a small
bounded queue driven from a debugfs control file. `tests/project5/kmod/build.sh`
builds the library out of tree from the fixture's vendored copy, then the demo
in place against it, and checks both modules' `vermagic` before it calls the
build a success; `tests/project5/build.sh` is the human entry point, running
that script and then the container image's own `docker/build.sh`. The dev VM has no
headers of its own kernel: name the module guests' tree with
`KDIR=$(uv run python -c 'from scripts.bed.kernel_headers import build_tree; print(build_tree())') tests/project5/build.sh`
(`make module-guests` unpacks it). The suite
that drives the demo, `tests/project5/tests/test_kmod_demo.py`, never runs
`cleanup`: its teardown unloads the demo and then the library, because the next
`make kmodcov` column's demo, built by another compiler, cannot use a library
left resident.

The demo also carries a `demo_compat.h`, three definitions of what a
module of 2.6.32's age carries itself: `simple_open` below 3.5, `kstrtol`
below 2.6.39 and `strim` below 2.6.33, each under its own version guard.
It is the demo's business, not the library's — a module
written for one kernel needs none of it — and it is what lets `make kmodcov`
build the same three instrumented units, with the same coverage
expectations, on every kernel of the set.

A run of `TestKmodDemo` produces exactly three tracked files per host —
`demo_main.c`, `demo_parse.c`, `demo_policy.c`, one per translation unit
compiled with `$(KMODCOV_CFLAGS)`. The demo's own `ctl` read-back
reports a `dropped` counter alongside `enqueued` and `drained`: under the
`fifo`/`lifo` policies it counts rejected enqueues into a full queue, but
under `drop-oldest` — which never rejects — it counts evicted items instead.
The exit routine's lines — `demo_exit`'s cleanup and its `pr_info` calls —
show real hits rather than zero, because the tests leave the queue non-empty
before teardown unloads the module and the exit dump captures what the exit
routine did. Three paths stay uncovered: sending `drain` with an argument
(`demo_parse.c`'s `if (arg)` guard), lowering `limit` below the queue's
current length (`demo_policy.c`'s `if (cap < q->len)` guard), and the policy
switch's `default:` arm (`demo_policy.c`'s `switch (q->policy)`), unreachable
since the parser only ever admits the three named policies.

Open proof work: the two untested arms of
[Kernel versions](../cli/cov/instrumenting/kmodcov-reference.md#kernel-versions)
(issue #531), and proving a customised library against the matrix's own
contracts (issue #406).
