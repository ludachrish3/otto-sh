# otto_kmodcov on kernels 2.6.16 to 2.6.31: the ladder's lower arms, a build without kbuild, and proof on booted guests

**Date:** 2026-12-10
**Status:** draft for Chris's review. Rulings already given (2026-12-10) are quoted in §3; the open decisions are in §9.
**Issue:** #1956 (user-requested, P0 - HIGH, milestone 0.24.0)
**Depends on:** `2026-09-28-kgcov-kernel-compatibility-ladder-design.md` (the ladder, the override surface, the build columns)

## 1. Problem

A user tried `otto_kmodcov` on a kernel older than 2.6.32 and the library did not compile: no `linux/ratelimit.h`, no `struct kobj_attribute`, no `nd.path` in `struct nameidata`, and mutex names their kernel spells differently. Their build is unusual in two ways that matter here: they compile with clang 21 on x86, and they do not use kbuild. Their own makefiles compile each `.o` and link the `.ko` with the linker directly.

The library's floor today is 2.6.32, and every kernel column in the proof set is compile-only. Only the beds' 6.8 kernel ever loads the module.

A spike on 2026-12-10 (§8) measured what the gap really is:

- Against 2.6.25 the library needs three changes; against 2.6.16 about ten. All are small.
- gcc 4.7.3 builds and boots 2.6.16.62 and 2.6.25.20 for x86_64 with a short build patch each. A prototype of the missing arms then ran the whole cycle on both: load, exercise, dump, reset, unload, and `gcov-4.7` read back the exact counts expected.
- clang 21 compiles and links the prototype library and demo against both trees with hand-written commands and no kbuild. The result loads on both kernels and `llvm-cov` 21 reads back the same counts, once the kernel accepts the relocation type a modern assembler emits.
- **A shipped defect, found only because something was finally loaded:** `kmodcov_gcc.c` sets `GCOV_COUNTERS` to 9 for every gcc older than 5.1, but gcc 4.7 and 4.8 have 8 counter kinds. A library built with gcc 4.7 compiles cleanly, which is all the 2.6.32 column checks, and then fails every consumer's load with `-ENOMEM`. The docs claim gcc 4.7 today.

That last finding is the case for the proof standard in §3: a compile column did not catch it and could not have.

## 2. Goals and non-goals

### Goals

- The shipped library, both backends, builds and works on every kernel from 2.6.16 on.
- Proof by real end-to-end runs on booted kernels, one per range: 2.6.16 (the floor, 2.6.16 to 2.6.24) and 2.6.25 (2.6.25 to 2.6.31). A run drives otto's own host path and ends in an `otto cov report` whose counts are checked.
- The proof kernels have no debugfs. A comparison shows the counters are the same with and without it.
- clang 21, built the reporting user's way (no kbuild), is proven on the same guests.
- A written contract for building the library and a consumer without kbuild, and a worked clang example in the docs that the proof lane runs as written.
- The override surface has no holes: a `kmodcov_local.h` can replace every kernel-facing name, including the three the report hit.
- gcc 4.7 and 4.8 get the right counter count.
- otto reads what gcc 4.7 writes, so the proof can end in an otto report.

### Non-goals

- Kernels 2.6.9 to 2.6.15 (no mutexes; ruled out).
- gcc 4.4 to 4.6 (#492).
- 32-bit x86. The guests are x86_64. See §9.
- Certifying any particular vendor kernel. A patched or backported kernel uses `kmodcov_local.h`, as today.
- Making a clang-built module loadable on a stock old kernel. That is the user's toolchain work (§4.5, "relocations"); the docs say what it takes.
- Turning the existing 2.6.32 to 6.17 build columns into booted guests. Follow-up (§7).

## 3. Decisions and rules

Rulings from Chris, 2026-12-10:

- **Floor 2.6.16.** "I think that your range for kernel version is totally good enough... 2.6.16. Let's go with that."
- **Source mismatch, not a compiler problem.** The compiler enters only where the proof needs one.
- **Real proof.** "We need to actually build against these kernel source trees and actually insmod the kernel module and collect counters and do the whole real integration and end-to-end testing. Mocking and just interface assumptions are not enough."
- **Clang.** "As long as we can compile just the kernel module with Clang and make sure that the symbols resolve and there can be a clean build... we could at least ensure compilation with Clang for these older kernels." The spike shows more is possible; §9 asks whether to take it.
- **No debugfs.** "We also need to ensure that kmodcov works without debug FS. That is the entire value add of it. So we need to ensure that that also produces coverage counters exactly the same way that debug FS does."
- **A worked clang example.** "It is valuable to document in an example... how a user would build an older kernel module with Clang... so they can at least recreate what you did, regardless of how they have their build set up."

Rules this spec adds:

- **Loaded or it is not proven.** A cell that claims a kernel and compiler works is backed by a run that loaded the module and checked counts. Compile-only cells stay in the matrix, labelled as such, and never stand in for a loaded one.
- **Each new shim can be switched off.** Every type or function the ladder now supplies for an old kernel sits behind a `KMODCOV_` name, so a kernel that backported the real thing says so in `kmodcov_local.h` and compiles none of the shim. Same rule as the existing ladder.
- **Boundary numbers are checked against tagged trees.** The spike measured what 2.6.16.62, 2.6.25.20 and 2.6.32.71 have. Where an interface arrived between two of those, the exact version in the `#if` is read from the tagged upstream trees during implementation and recorded beside the arm. The arm's code on each side of a boundary is proven by the guests; the number is proven by reading.

## 4. Design

### 4.1 Approaches for the proof

Three ways to prove a range, and what each costs:

1. **Guests started by the lane on the dev VM (recommended).** `make kmodcov` boots each guest under QEMU on the dev VM, runs `otto test --cov` against it over a forwarded TCP port, then shuts it down. The dev VM already holds everything the guests need: the Ubuntu 12.04 + gcc 4.7 image, the kernel trees, and an x86_64 system emulator. A guest with a one-script init boots in about a second under emulation (not yet measured with networking and a login service), so every run starts from a clean kernel, and a module that crashes the guest costs one test, not the bed. Nothing new runs on the hop VMs.
2. **Persistent bed guests on a hop VM, beside the BusyBox guests.** Matches the existing pattern (systemd units, `lab.jsonnet` hosts, `make qemu-restart`). But the kernel images can only be built where the gcc 4.7 container is, so they would be built on the dev VM and shipped to the hop VM at provisioning, and a guest wedged by a bad module stays wedged until someone restarts it.
3. **A scripted run inside the guest's init, results over the serial log** (what the spike did). Cheapest. It proves the library, but otto's own load, dump and fetch path is not in the loop, which the ruling asks for.

Approach 1 is the design below. Approach 3's script survives as the fastest smoke check inside provisioning (it proves a freshly built kernel boots and loads a module before the lane depends on it).

### 4.2 The ladder's lower arms (`kmodcov_compat.h`)

Measured on the three trees. "to confirm" marks an exact boundary still to be read from the tags.

| Name or interface | Older kernels | Boundary | Change |
|---|---|---|---|
| `linux/ratelimit.h` | absent before 2.6.27 | n/a | Delete the include from `kmodcov_clang.c`; nothing uses it. |
| `mnt_want_write()` / `mnt_drop_write()` | absent on 2.6.25 | 2.6.26 | `KMODCOV_MKDIR` arm without the write count. |
| `nd.path`, `path_put()` | `nd.dentry`, `nd.mnt`, `path_release()` on 2.6.16 | 2.6.25 | `KMODCOV_MKDIR` arm. |
| `struct kobj_attribute`, `kobject_create_and_add()` | absent on 2.6.16 | 2.6.25 | Shim: the struct, a `kobj_type` whose `sysfs_ops` dispatch to it, and a directory made with `kobject_init()`, `kobject_set_name()`, `kobject_add()`; removed with `kobject_del()` and `kobject_put()`. |
| `within_module_core()` / `within_module_init()` | absent on 2.6.16 and 2.6.25 | 2.6.30, to confirm | `KMODCOV_WITHIN_MODULE` arm from `module_core`, `core_size`, `module_init`, `init_size`. |
| `kmemdup()`, `kasprintf()` | absent on 2.6.16 | 2.6.19, to confirm | Shims. Two traps, both hit in the spike: these kernels force-inline every `inline`, and gcc cannot inline a variadic function, so the `kasprintf` shim is a plain static function; and `vsnprintf(NULL, 0, ...)` writes through the null pointer on 2.6.16, so the shim measures with a one-byte buffer. |
| `bool`, `true`, `false` | absent on 2.6.16 | 2.6.19, to confirm | Shim typedef and enum. |
| `linux/uaccess.h` | `asm/uaccess.h` on 2.6.16 | 2.6.18, to confirm | Conditional include. |
| `pr_err()`, `pr_warning()`, `pr_fmt` | only `pr_info()` and `pr_debug()` on 2.6.16 | 2.6.24, to confirm | Macro shims under `#ifndef`. |
| `list_first_entry()` | absent on 2.6.16 | 2.6.22, to confirm | Macro shim under `#ifndef`. |
| `list_is_last()` | absent on 2.6.16 | 2.6.18, to confirm | Shim. |

Unchanged and measured present back to 2.6.16: `path_lookup()`, `lookup_create()` (and that it holds the parent's lock on an error return), `vfs_mkdir()`, `vfs_write()` under `set_fs()`, `kernel_read()`, `filp_open()`, `sysfs_create_group()`, `kzalloc()`, `kcalloc()`, `kstrdup()`, `vmalloc()`, `DEFINE_MUTEX`, `i_mutex`, and `&mod->mkobj.kobj` as the parent of `/sys/module/<name>/kmodcov`.

`KMODCOV_INTERFACE` stays 2. The control files, the `cov_dir` parameter and the consumer macros do not change.

### 4.3 The override surface

Three holes, all closed:

- **`struct kobj_attribute` and `__ATTR` used directly in `kmodcov.c`.** The attribute type and the two attribute definitions go behind names in `kmodcov_compat.h`, alongside the existing `KMODCOV_SYSFS_*` names, so a build that replaces the sysfs calls can replace the attribute type with them.
- **`linux/mutex.h` included unconditionally, and the inode lock released by name.** The include moves under the lock names' default, so a build that defines `KMODCOV_DEFINE_LOCK`, `KMODCOV_LOCK` and `KMODCOV_UNLOCK` pulls in no `linux/mutex.h`. The `mutex_unlock(&...->i_mutex)` in the `KMODCOV_MKDIR` arms becomes a new name, `KMODCOV_INODE_UNLOCK(inode)`. `extern struct mutex gcov_lock` in `kmodcov_gcov.h` is unused and is deleted.
- **`linux/ratelimit.h`.** Deleted (§4.2).

### 4.4 gcc 4.7 and 4.8

`kmodcov_gcc.c` gains the arm upstream had before it dropped old compilers: 9 counter kinds for gcc 4.9 to 5.0, 8 for 4.7 and 4.8. The proof is the gcc 4.7 guest runs. gcc 4.8 has no run of its own and the docs say so.

On 2.6.16 the kernel's version magic includes the compiler (`2.6.16.62 gcc-4.7`), so a module must be built with the kernel's own gcc major and minor there. The docs state it; on 2.6.25 the token is gone.

### 4.5 Building without kbuild: the contract and the worked example

A new reference section states what a build that bypasses kbuild must do. Every item was needed in the spike:

- **Sources.** `kmodcov.c` plus `kmodcov_clang.c` under clang, or plus `kmodcov_gcc.c` and `kmodcov_gcc_abi.c` under gcc. Never both families.
- **Compile.** The kernel's own flags for a module (`-D__KERNEL__ -DMODULE`, the tree's include paths, its generated configuration header force-included), `KBUILD_MODNAME` and `KBUILD_BASENAME` defined, and `-include kmodcov_local.h` first when one exists.
- **Coverage flags** (`-fprofile-arcs -ftest-coverage`) on the consumer's own units only. Never on the library, the two sentinel files or the module descriptor.
- **Link.** The consumer's objects go through one `ld -r -T kmodcov.lds` with the begin sentinel first and the end sentinel last, then a second `ld -r` adds the descriptor.
- **Module descriptor** (what modpost would have written): `__this_module` in `.gnu.linkonce.this_module`, the `vermagic` string, `depends=otto_kmodcov` for a consumer. The library has no init or exit routine, so its descriptor must not name `init_module` or `cleanup_module`; a descriptor that does leaves two undefined symbols and the module does not load.
- **Version tag.** The library's `.modinfo` must keep `version=<otto version>+kmodcov<n>`; otto reads it and refuses a library without it.
- **Symbols.** With no modpost, nothing checks undefined symbols at build time. The example checks them: every undefined symbol of each `.ko` must be in the kernel's export list or, for a consumer, in the library's.
- **Version magic.** Where the kernel's version magic names the compiler (2.6.16 does), a clang build cannot take the string from the headers, because clang reports itself as gcc 4.2. The worked example takes the string as an argument and otherwise uses the tree's own.
- **Relocations.** clang, and any assembler from binutils 2.31 on, emits `R_X86_64_PLT32` for calls. Kernels before 4.16 reject it in a module ("Unknown rela relocation: 4"). A kernel built to accept clang modules already handles this; a stock one needs the two-line upstream change that treats it as `R_X86_64_PC32`. The docs name the symptom and the fix.

**The worked example** lives in `docs/examples/` and is included verbatim in the docs: a short script that builds the library and the demo consumer with clang against an old kernel tree with one command line per file, writes the two descriptors, links, and runs the symbol check. The proof lane runs that same file against the 2.6.16 and 2.6.25 trees, so the page cannot drift from what works.

### 4.6 kbuild on old kernels

`consumer.mk` and the library's `Kbuild` use `ccflags-y` and `ldflags-y`, which kbuild learned in 2.6.24. Both files gain an arm that uses `EXTRA_CFLAGS` and `EXTRA_LDFLAGS` on older kbuild (measured working on 2.6.16; the composite-object syntax and the `Kbuild` file name already work there). `KBUILD_EXTRA_SYMBOLS` does not exist before 2.6.26; the docs give the older practice (copy the library's `Module.symvers` beside the consumer), and note that 2.6.16's modpost only warns about the library's symbols, which is harmless without `CONFIG_MODVERSIONS`.

### 4.7 The guests

- **Kernels.** 2.6.16.62 and 2.6.25.20, x86_64, built by `scripts/provision_kmodcov_kernels.sh` in the existing gcc 4.7 image from a pinned upstream snapshot plus a patch set kept in the tree:
  - build fixes for gcc 4.7 and binutils 2.22 (2.6.16: lift the tree's own "no gcc 4.3 or newer" guard, keep four mutex slow-path functions the compiler otherwise discards; 2.6.25: the same mutex fix, the vdso link flag, one assembler typo; each is the fix upstream made later);
  - the upstream `R_X86_64_PLT32` change, if §9's clang decision is yes.
  The docs list the patches. The proof kernels are stock source plus exactly those.
- **Configuration.** Small, modules with unload, sysfs, an in-memory root, e1000 networking, and **no debugfs**. SMP on if it boots reliably under emulation, otherwise off and stated.
- **Userland.** A static BusyBox built for old kernels, with a login service otto can reach.
- **Transport.** otto reaches a guest over TCP forwarded from the dev VM's loopback, not over the guest's serial terminal. Nothing in the spike measured this: the spike guests had no networking and no login service. It is the plan's first task (§4.11), because the whole otto-driven proof rests on it.
- **The 2.6.16 hang is unexplained and is treated as a possible library defect (§4.11).** The serial log is kept as the kernel-message record.
- **Lifetime.** Started by the lane, one clean boot per test module, stopped at the end. No units, no hop VM.

### 4.8 The proof runs

For each guest (2.6.16, 2.6.25):

1. **gcc 4.7, kbuild.** Library and demo built in the gcc 4.7 image against the guest's tree. `otto test --cov` loads both, exercises the demo, dumps mid-run and at unload; `otto cov report` follows. The existing kmod assertions apply (three counter files, expected hits per policy path, exit-routine lines, no double count across the mid-run dump).
2. **clang 21, no kbuild.** The worked example's output. At minimum: clean compile, clean link, every symbol resolved, the sentinels bracketing three constructors, the version tag present. If §9 says yes: the same loaded run and assertions as item 1, read back with `llvm-cov`.
3. **With and without debugfs.** A second build of each guest kernel with debugfs on. The same module sources and the same commands run on both; the per-line counts of every instrumented unit must be identical. The spike measured identical counts on both kernels for the two units whose code path does not differ.

The demo's control file is a debugfs file today, which is why the spike had to switch debugfs on to drive it. The demo gains a second way in that needs no debugfs, a write-only module parameter that takes the same commands (measured working from 2.6.16 up), and the guests use only that. The demo's own compatibility header grows the handful of names a 2.6.16 kernel lacks.

### 4.11 Kernel-level correctness: what is not yet excluded, and how the work excludes it

Chris, 2026-12-10: "Could there be some kind of race condition or kernel level issue with how the kmodcov implementation is done? There could be a mutex issue, some kind of misaligned struct... They're not necessarily environmental."

**The 2.6.16 hang.** After several clean runs, the 2.6.16 guest began to stop partway through the cycle, at a different point each time (once at the demo's unload, then at its load). 2.6.25 never did. What was observed: the guest CPU sat halted with interrupts enabled; the last lines in the log were always kernel messages; an image that had passed earlier also stopped; and with the guest script's output sent through the kernel log instead of the serial terminal, five runs of five passed, then four more in the debugfs comparison. My reading was a serial transmit stall in the emulated UART. **That reading is not proven, and a library defect is not excluded:**

- Every stop happened with the library and the demo loaded. No run without them was repeated enough to show the stall alone. The earlier module-free boots that passed were few.
- Routing output differently also changes timing, so the passes do not separate "the terminal was the problem" from "a race stopped being hit".
- The prototype was running new, untested code on that kernel: a hand-made sysfs object and its release, the `nd.dentry` directory-creation arm, and locking under a kernel whose mutex code was itself patched to build.
- A layout error has already been found once in this library by loading it (§1). Another one, in a structure only 2.6.16 lays out differently, would look exactly like an intermittent stop.

**Required before any 2.6.16 cell is claimed:**

1. Reproduce and attribute. On the serial terminal, run at least 50 boots each of: no modules; a trivial module only; the library only; the library and the demo. If the stop appears without the library, it is the environment. If it appears only with it, it is ours until shown otherwise.
2. When a guest stops, read where every task is sleeping (emulator monitor, then the kernel's task dump over the polled console), not only the CPU state.
3. Run the cycle on kernels built with the lock and memory debugging each version offers (mutex debugging, spinlock debugging, slab debugging, sleep-inside-atomic checks), and on an SMP, preemptible build with more than one emulated CPU.
4. Stress the cycle: a few hundred load, exercise, dump, reset, unload rounds per boot, with dumps and resets issued while commands are running, and check for leaked objects and held references after the last unload.
5. Pin the layouts. Compile-time assertions on the size and member offsets of every compiler-defined structure the backends read, per compiler family and version, and a load-time check that the first unit's data is self-consistent (a plausible function count, pointers inside the module) that refuses with a clear message instead of `-ENOMEM`.
6. The same five on 2.6.25 and, once it is a guest, 2.6.32.

**Other things not yet measured, each a task before the proof is trusted:**

- otto driving a guest at all: a login service on a 2.6.16 BusyBox, which of telnet or ssh, and otto's transfers against it. If neither works over the network, the fallback is the serial console on 2.6.25 and a fixed or polled serial driver on 2.6.16, and that fallback itself depends on item 1.
- The relocation route for clang. The spike rewrote the built modules (`prototype/plt32_to_pc32.py`); the guest kernels stayed as built. The design prefers the upstream kernel change, because it leaves the module exactly as a user ships it, but that patch has not been applied or tested on either kernel. If it does not apply cleanly, the proof uses the rewrite and the docs say so.
- The debugfs comparison. The spike's second kernel also switched general kernel debugging on (2.6.16 offers debugfs only under it). The comparison in the product must differ in debugfs alone where the kernel allows, and state the extra difference where it does not.
- Lane cost. The dev VM is arm64, so guests run fully emulated and gcc 4.7 runs under user-mode emulation: 2 to 3 minutes per kernel build, four kernel images, and an otto session per guest. The lane stays in `make kmodcov` (release only, never the routine gate), and the plan measures its time before adding it.

### 4.9 otto reads gcc 4.7's files

- `gcovformat.py` learns the gcc 4.7 notes stamp (`407*`). The record shape is expected to match the one already read for clang's `408*`; that is confirmed against the spike's real files before the layout is reused, and a mismatch gets its own layout.
- `gcov_for_stamp` maps `407*` to a tool named `gcov-4.7` instead of falling back to the default gcov.
- The classic-text output parser gcc 4.7's gcov needs already exists.
- On the dev VM `gcov-4.7` is an x86_64 binary inside the build image. The guests' lab entries name a wrapper as their `toolchain.gcov`, the existing per-host setting, and that is the route the proof uses. The stamp mapping is for a machine that has a native `gcov-4.7` on its path. The plan confirms first that a configured host tool wins over the stamp on the kernel-module path, as it does on the unit tier. No new product setting.
- gcc 4.8 to 7 notes stay unread; nothing here proves them. Follow-up (§7).

### 4.10 Matrix and documentation

- The matrix gains loaded cells for the two guests under each compiler, distinguishable from build cells. The page says which cells loaded a module and which only compiled.
- `kmodcov-reference.md`, "Kernel versions": the floor becomes 2.6.16; the arm table gains §4.2; the proof kernels' patches are listed; the gcc 4.7 note from §4.4.
- New reference section: building without kbuild (§4.5), with the worked example.
- `kernel-modules.md`: the one-line floor statement, and a pointer to the no-kbuild section for readers whose build is their own.
- `developing/kmodcov-provisioning.md`: the two new kernels, the guest images, the pinned clang.

## 5. Files

- Library: `kmodcov_compat.h`, `kmodcov.c`, `kmodcov_clang.c`, `kmodcov_gcc.c`, `kmodcov_gcov.h`, `Kbuild`, `consumer.mk`, `README.md`.
- Demo fixture: `tests/project5/kmod/demo/` (`demo_main.c`, `demo_compat.h`).
- Product: `src/otto/host/gcovformat.py`, `src/otto/host/toolchain_discovery.py`.
- Provisioning: `scripts/provision_kmodcov_kernels.sh`, the kernel patch set, the guest image builder, the pinned clang 21.
- Proof: new guest e2e tests under `tests/e2e/cov/`, the guests' lab entries, `Makefile` (`KMODCOV_KERNELS`), matrix schema, collator and renderer.
- Docs and example: as §4.10, plus `docs/examples/` for the worked clang build.

## 6. Compatibility

Nothing a current user has changes: same interface number, same control files, same macros, same `consumer.mk` behaviour on 2.6.24 and later. One behaviour changes for the better: a library built with gcc 4.7 or 4.8 used to fail at consumer load and now works.

## 7. Follow-ups (to file)

- A shipped-defect issue for the gcc 4.7 and 4.8 counter count, closed by this work, so the changelog names it.
- Boot the 2.6.32 column as a guest too. Its tree and compiler are already provisioned, and it is the one remaining floor claim nothing has loaded.
- otto reading gcc 4.8 to 7 notes.
- #492 (gcc 4.4 to 4.6) is unchanged.

## 8. Spike record

Run 2026-12-10 on the dev VM. Files: `/home/vagrant/build/kmodcov-old-kernels-spike/` (`FINDINGS.md`, `patches/`, `prototype/prototype.patch`, `tools/`, `results/`).

| Question | Result |
|---|---|
| Does gcc 4.7.3 build and boot 2.6.16.62 and 2.6.25.20? | Yes, both, with a 52-line and a 60-line patch. Clean build about 2 to 3 minutes under emulation; boot to shell about 1 second. |
| Does the prototype library work on them with gcc 4.7? | Yes on both: load, exercise, dump, reset, unload; `gcov-4.7` reads the expected counts (3 enqueues before the dump, 1 after the reset). |
| Does clang 21 build the library and demo without kbuild? | Yes against 2.6.16, 2.6.25 and 2.6.32. No errors; every undefined symbol resolves against the kernel's export list and the library. |
| Do the clang-built modules load? | Yes on both, with the same counts read by `llvm-cov` 21, after rewriting `R_X86_64_PLT32` to `R_X86_64_PC32` in the built modules. Without that the kernels refuse them. The kernel-side fix was not tried. |
| Same counters without debugfs? | Yes on both kernels, for the two units compared. |
| What went wrong on the way? | The gcc 4.7 counter-count defect (§1); two shim traps (§4.2); an intermittent, unexplained stop on 2.6.16 (§4.11). |

Not measured: SMP or preemptible guest kernels, kernels with lock debugging, the guests driven by otto itself, any guest networking, gcc 4.7 notes through otto's reader, 32-bit. The boot time above is for a one-script guest under full emulation on an arm64 host. The prototype sources are kept only as `prototype/prototype.patch` against commit 945d68954.

## 9. Open decisions

1. **Where the guests run.** Recommended: started by the lane on the dev VM (§4.1, approach 1). The alternative is persistent bed guests on a hop VM.
2. **How far the clang proof goes.** You asked for a clean compile with symbols resolved. The spike shows clang-built modules can also be loaded and their counts checked on our own guests, at the cost of one two-line upstream change in the guest kernels and a pinned clang 21 (about 210 MB) on the dev VM. Recommended: take the loaded proof.
3. **32-bit x86.** Assumed out. If the reporting user's kernel is 32-bit, a third guest is needed and the answer changes the plan.
4. **The debugfs comparison.** Recommended: on both kernels, since the second kernel image per version is cheap once provisioning builds it. The cheaper option is one kernel.
