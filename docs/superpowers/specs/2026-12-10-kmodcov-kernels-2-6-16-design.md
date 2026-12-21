# otto_kmodcov on kernels 2.6.16 to 2.6.31: the ladder's lower arms, a build without kbuild, and proof on booted guests

**Date:** 2026-12-10
**Status:** draft for Chris's review. Rulings of 2026-12-10 and 2026-12-11 are quoted in §3; the landing order is §9; the decisions of 2026-12-11 and the calls I made are in §10. The plain-guest conformance target is implemented by `2026-12-20-kmodcov-plain-guests-and-nightly-design.md` (#2212).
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
- **Every kernel milestone the library claims is loaded, not only compiled.** Each one is a booted guest: 2.6.16, 2.6.25, 2.6.32, 3.13, 4.4, 5.4, 5.15 and 6.17 on x86_64, and 32-bit x86 at three of them (§4.7). A conformance suite (§4.12) runs the whole round trip on each: load, exercise, dump, reset, unload, fetch, and an `otto cov report` whose counts are checked.
- The guests run on the unix hop VM (test1) from images published as GitHub release assets, so nothing has to be rebuilt to use them. otto reaches them over the network (telnet at least, ssh where the guest supports it), with the serial console kept as a second way in.
- One kernel image per guest for `otto_kmodcov`, built with lock and memory debugging (ruling, 2026-12-11, §3).
- **Both of otto's kernel-module coverage methods are proven end to end on the newer kernels (ruling, §3):** `coverage = "module"` (`otto_kmodcov`, sysfs) and `coverage = "kernel"` (the kernel's own gcov, read through debugfs). The same module, exercised the same way under each setting, must give the same counts in `otto cov report`. The `kernel` method has unit tests today and has never been run against a real kernel.
- Several instrumented modules loaded at once keep independent counts.
- clang 21, built the reporting user's way (no kbuild), is proven by the same loaded round trip, not only by a clean build.
- A nightly stability and chaos lane (§4.13) loads and unloads for hundreds of rounds and puts the library under contention, on the same guests. It never runs in a routine gate.
- A written contract for building the library and a consumer without kbuild, and a worked clang example in the docs that the proof lane runs as written.
- The override surface has no holes: a `kmodcov_local.h` can replace every kernel-facing name, including the three the report hit.
- gcc 4.7 and 4.8 get the right counter count.
- otto reads what gcc 4.7 writes, so the proof can end in an otto report.

### Non-goals

- Kernels 2.6.9 to 2.6.15 (no mutexes; ruled out).
- gcc 4.4 to 4.6 (#492).
- Booted guests for other architectures. The arm64 build columns stay as compile cells, labelled as such; the beds' own 6.8 kernel remains the loaded arm64 proof.
- Certifying any particular vendor kernel. A patched or backported kernel uses `kmodcov_local.h`, as today.
- Changing the target kernel in any way. otto meets the host as it is (owner's ruling, 2026-12-12): a clang-built module must load on a stock kernel, and the guest kernels carry no change to the module loader (§4.5, "relocations").

## 3. Decisions and rules

Rulings from Chris, in the order given. Where two disagree the later one is in force; the last three bullets of 2026-12-11 are the current word on debugfs and kernel images.

Rulings of 2026-12-10:

- **Floor 2.6.16.** "I think that your range for kernel version is totally good enough... 2.6.16. Let's go with that."
- **Source mismatch, not a compiler problem.** The compiler enters only where the proof needs one.
- **Real proof.** "We need to actually build against these kernel source trees and actually insmod the kernel module and collect counters and do the whole real integration and end-to-end testing. Mocking and just interface assumptions are not enough."
- **Clang (2026-12-10).** "As long as we can compile just the kernel module with Clang and make sure that the symbols resolve and there can be a clean build... we could at least ensure compilation with Clang for these older kernels." Raised on 2026-12-11, below.
- **No debugfs (narrowed on 2026-12-11, below).** "We also need to ensure that kmodcov works without debug FS. That is the entire value add of it. So we need to ensure that that also produces coverage counters exactly the same way that debug FS does."
- **A worked clang example.** "It is valuable to document in an example... how a user would build an older kernel module with Clang... so they can at least recreate what you did, regardless of how they have their build set up."

Rulings from Chris, 2026-12-11, on the first draft of this spec:

- **Guests on the unix VM, from published images.** "I think that the guests should run in the Unix VM. These images could be published to the [otto] GitHub, similarly to how the BusyBox images are, so they're always available and copyable instead of having to be rebuilt. That should help clear up resources on the dev VM."
- **Clang goes the whole way.** "The Clang proof should go further and prove the full round trip."
- **32-bit, and the debugfs comparison everywhere.** "Let's add a 32-bit x86 and run the debugfs comparison on both kernels, or really all kernels that we're going to test against." The comparison half was withdrawn later the same day (below).
- **Every milestone is loaded.** "I didn't realize that so far this has only been a compile test for all of these versions. I think that we should be actually [insmodding] and doing the full round trip for all kernel versions, not necessarily with debugfs. That one was good with just the 1 or 2 test cases to validate sanity, but all of these major milestones should be [insmodded] and tested in the [kmodcov] conformance test suite."
- **No debugfs comparison in the lanes (later, 2026-12-11).** "Let's reduce the number of [debugfs] instances. I really just need like one to make me comfortable that this is compatible. Otherwise, really we just need something that [otto] can understand in terms of counters that come out of the sysfs. So I'm actually maybe good with no [debugfs] at all. That helps cut down on testing resources, and really we just need to validate that [otto's] counters are valid." The one comparison is the spike's (§8): identical per-line counts with and without debugfs on 2.6.16 and on 2.6.25. No kernel is built a second time just to switch debugfs on. The comparison of otto's two coverage methods, two bullets down, is a different thing and does recur.
- **One image per kernel, the debug one; several modules at once (2026-12-11).** "The only other thing that's worth validating is that multiple kernel modules can have independent counts tracked at once with [kmodcov]. Actually, in this case, maybe keeping the debug kernels is the better route, because then each product can be tested with debugfs and with sysfs. And that way we don't have to have two images of every kernel."
- **Both methods, on the newer kernels (clarification, 2026-12-11).** "I want to validate that [otto] can work with both versions... this doesn't need to work on the older kernels, but we should, for the other ones that support it, make sure that debugfs and kmodcov coverage both work with newer kernels, depending on the different options within the settings.toml... we need to actually validate the end-to-end nature of kernel coverage for debugfs kernels... but then also make sure that we get the same counts in behavior for users using [otto] with kmodcov as the coverage mechanism. So it's kind of both ways. It's making sure that kmodcov works, and it's making sure that [otto] can still use debugfs for coverage using the native kernel coverage."
- **Stability and chaos, at night only.** "We might want to add some kind of stability parameter to this as well, but run it the nightly so that we can make sure that [insmodding and rmmodding] actually is stable and not prone to bugs, or maybe even chaos tests of some kind, like many file writes to the file system or something that would cause lock contention. But this would only run at night. I wouldn't want this in the normal test suite because that would take too long."
- **Network access.** "We might want to make these VMs accessible via the network at a very minimum, Telnet or SSH if they support it, because just going over the console is quite slow. Supporting the console is fine, but network access is going to be much better for file transfers."

Rules this spec adds:

- **Loaded or it is not proven.** A cell that claims a kernel and compiler works is backed by a run that loaded the module and checked counts. Compile-only cells stay in the matrix, labelled as such, and never stand in for a loaded one.
- **Each new shim can be switched off.** Every type or function the ladder now supplies for an old kernel sits behind a `KMODCOV_` name, so a kernel that backported the real thing says so in `kmodcov_local.h` and compiles none of the shim. Same rule as the existing ladder.
- **Boundary numbers are checked against tagged trees.** The spike measured what 2.6.16.62, 2.6.25.20 and 2.6.32.71 have. Where an interface arrived between two of those, the exact version in the `#if` is read from the tagged upstream trees during implementation and recorded beside the arm. The arm's code on each side of a boundary is proven by the guests; the number is proven by reading.
- **A guest that stops is a failure, never a retry.** Every cell starts from a fresh boot. A guest that stops answering fails its cell, and its console log is kept with the result. Nothing restarts a guest to turn a failure into a pass.
- **A published image is never the only copy of how it was made.** The recipe (pinned upstream source, patches, configuration, build script) stays in the tree and rebuilds the same image. The published bytes are verified against pins committed in the tree, whichever host served them.

## 4. Design

### 4.1 Where the guests run

Three approaches were weighed:

1. **Guests started by the lane on the dev VM.** My first recommendation. Everything needed is already there, and every run starts from a clean kernel. Not chosen: it keeps the kernel trees, the images and the emulators on the dev VM, which is the machine that is short of memory and disk.
2. **Guests on the unix hop VM (test1), beside the BusyBox guests, from published images. Chosen (ruling, 2026-12-11).** Matches the existing bed pattern: a TAP device and a small private network per guest, lab entries, systemd units.
3. **A scripted run inside the guest's init, results over the serial log** (what the spike did). It proves the library, but otto's own load, dump and fetch path is not in the loop. It survives only as the smoke check the image builder runs on a fresh image before publishing it.

Approach 2 had two costs in the first draft, and the design meets both:

- *Images can only be built where the old compilers are.* They are built once, published (§4.14), and test1's provisioning fetches and verifies them. No kernel is built on test1.
- *A guest wedged by a bad module stays wedged.* The guests are not always on. Each is an instance of one systemd template unit on test1, not enabled at boot. The lane starts the guest a cell needs, waits for its login service, runs the cell, and stops it. So every cell begins from a fresh boot (§3). test1 has 2.5 GB and already runs five BusyBox guests, so about thirty always-on guests would not fit in any case. How many run at once is measured in the plan.

What stays on the dev VM: the module builds. A module is built in a container of the kernel's own era against a small published build tree (§4.14), then otto carries it to the guest through test1 like any other bed host.

### 4.2 The ladder's lower arms (`kmodcov_compat.h`)

Measured on the three trees. "to confirm" marks an exact boundary still to be read from the tags.

| Name or interface | Older kernels | Boundary | Change |
|---|---|---|---|
| `linux/ratelimit.h` | absent before 2.6.27 | n/a | Delete the include from `kmodcov_clang.c`; nothing uses it. |
| `mnt_want_write()` / `mnt_drop_write()` | absent on 2.6.25 | 2.6.26 | `KMODCOV_MKDIR` arm without the write count. |
| `nd.path`, `path_put()` | `nd.dentry`, `nd.mnt`, `path_release()` on 2.6.16 | 2.6.25 | `KMODCOV_MKDIR` arm. |
| `struct kobj_attribute`, `kobject_create_and_add()` | absent on 2.6.16 | 2.6.25 | Shim: the struct, a `kobj_type` whose `sysfs_ops` dispatch to it, and a directory made with `kobject_init()`, `kobject_set_name()`, `kobject_add()`; removed with `kobject_del()` and `kobject_put()`. |
| `within_module_core()` / `within_module_init()` | absent on 2.6.16 and 2.6.25 | 2.6.29 (read from the tags) | `KMODCOV_WITHIN_MODULE` arm from `module_core`, `core_size`, `module_init`, `init_size`. |
| `kmemdup()`, `kasprintf()` | absent on 2.6.16 | `kmemdup` 2.6.19, `kasprintf` 2.6.18 (read from the tags) | Shims. Two traps, both hit in the spike: these kernels force-inline every `inline`, and gcc cannot inline a variadic function, so the `kasprintf` shim is a plain static function; and `vsnprintf(NULL, 0, ...)` writes through the null pointer on 2.6.16, so the shim measures with a one-byte buffer. |
| `bool`, `true`, `false` | absent on 2.6.16 | 2.6.19, to confirm | Shim typedef and enum. |
| `linux/uaccess.h` | `asm/uaccess.h` on 2.6.16 | 2.6.18, to confirm | Conditional include. |
| `pr_err()`, `pr_warning()`, `pr_fmt` | only `pr_info()` and `pr_debug()` on 2.6.16 | `pr_err`/`pr_warning` 2.6.24, `pr_fmt` 2.6.28 (read from the tags) | Macro shims under `#ifndef`. |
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

`kmodcov_gcc.c` gains the arm upstream had before it dropped old compilers: 9 counter kinds for gcc 4.9 to 5.0, 8 for 4.7 and 4.8. The proof is the gcc 4.7 guests. gcc 4.8 gets a loaded run of its own if the 3.13 guest's era compiler is 4.8 (Ubuntu 14.04's; to confirm when its image is built). Otherwise it has none and the docs say so.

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
- **Relocations.** clang, and any assembler from binutils 2.31 on, emits `R_X86_64_PLT32` for calls. Kernels before 4.16 reject it in a module ("Unknown rela relocation: 4"). A module has no procedure linkage table, so the type computes the same value as `R_X86_64_PC32`; upstream's own fix treats the two alike. The build therefore rewrites the type in the linked module (`plt32_to_pc32.py`, shipped beside the library sources, run by the worked example on kernels before 4.16), and the module loads on a stock kernel. The docs name the symptom and the step, and never ask for a kernel change. Whether 32-bit x86 has the same problem with its own relocation types is not measured (§4.11).

**The worked example** lives in `docs/examples/` and is included verbatim in the docs: a short script that builds the library and the demo consumer with clang against an old kernel tree with one command line per file, writes the two descriptors, links, and runs the symbol check. The conformance lane runs that same file to produce the modules its clang cells load, so the page cannot drift from what works.

### 4.6 kbuild on old kernels

`consumer.mk` and the library's `Kbuild` use `ccflags-y` and `ldflags-y`, which kbuild learned in 2.6.24. Both files gain an arm that uses `EXTRA_CFLAGS` and `EXTRA_LDFLAGS` on older kbuild (measured working on 2.6.16; the composite-object syntax and the `Kbuild` file name already work there). `KBUILD_EXTRA_SYMBOLS` does not exist before 2.6.26; the docs give the older practice (copy the library's `Module.symvers` beside the consumer), and note that 2.6.16's modpost only warns about the library's symbols, which is harmless without `CONFIG_MODVERSIONS`.

### 4.7 The guests

**The set.** One guest kernel per milestone the matrix already names, plus the two new ones.

| Kernel | What it stands for | x86_64 | 32-bit x86 | Module compiler (gcc cells) |
|---|---|---|---|---|
| 2.6.16.62 | the floor, 2.6.16 to 2.6.24 | yes | yes | gcc 4.7 |
| 2.6.25.20 | 2.6.25 to 2.6.31 | yes | yes | gcc 4.7 |
| 2.6.32.71 | today's floor column | yes | no | gcc 4.7 |
| 3.13 | existing column | yes | no | its Ubuntu release's gcc |
| 4.4 | existing column | yes | no | its Ubuntu release's gcc |
| 5.4 | existing column | yes | no | its Ubuntu release's gcc |
| 5.15 | existing column | yes | yes | its Ubuntu release's gcc |
| 6.17 | existing column | yes | no | its Ubuntu release's gcc |

The 32-bit choice is mine (§10): the two ranges #1956 is about, because the reporting user's word size is not known, and one modern kernel, because the compiler-defined structures the library reads are laid out differently on a 32-bit build and one old pair does not show that the modern code path is right too.

**One build of each kernel for `otto_kmodcov` (ruling).** No gcov of the kernel's own in this build; the newer guests have a second build that has it, for the `kernel` method (§4.8 item 3). Debugfs on, more than one CPU, preemption, and every lock and memory check the version offers (mutex and spinlock debugging, slab debugging, sleep-in-atomic checks, lock-order proving from 2.6.18, the leak detector from 2.6.31, the address checker where x86_64 has it). The conformance suite, the nightly lane and §4.11's attribution work all run on it.

What one image costs, and what covers it:

- *No lane runs a kernel built without debugfs,* which is the configuration the library exists for. Three things stand in: the library is checked at build time to reference no debugfs symbol, in every cell; the conformance suite's `module`-method tests run on this build with debugfs not mounted (a test that needs it mounts it and unmounts it again); and the spike loaded and counted correctly on 2.6.16 and 2.6.25 kernels built without debugfs (§8).
- *A debug kernel is slower under emulation and lays some kernel structures out differently from a production kernel.* The plan measures the slowdown on one guest before sizing the lanes. If it is too slow, the lock-order prover is the first check to drop, and the matrix says which checks each guest ran with.

**Source.** Each kernel is built from a pinned upstream snapshot plus a patch set kept in the tree:

- build fixes for the era compiler where the tree needs them (measured for 2.6.16 and 2.6.25: lift the tree's own "no gcc 4.3 or newer" guard, keep four mutex slow-path functions the compiler otherwise discards, the vdso link flag, one assembler typo; each is the fix upstream made later);
- no change to the module loader. The guest kernels refuse `R_X86_64_PLT32` exactly as a user's stock kernel does, so a clang cell passes only if the build's rewrite works. A unit test refuses any guest patch that touches a module loader file. What the 32-bit guests do with clang's `R_386_PLT32` is to confirm when the first 32-bit clang module is loaded; if it is refused, the fix is again in the module build.

The docs list every patch. A guest kernel is stock source plus exactly those. The modern kernels (3.13 on) have not been built this way yet; the existing columns use Ubuntu's packaged headers, which are not built with the checks above.

**Configuration.** Small. Modules with unload, sysfs, an in-memory root, and the e1000 network driver built in, so one initramfs per word size serves every kernel.

**Userland.** A static BusyBox and a static ssh server, in an initramfs shared by all kernels of a word size. Both must be binaries that run on a 2.6.16 kernel: linked against a C library that does not refuse old kernels (a static glibc of recent years exits with "kernel too old" below 3.2), so musl, uClibc or a build of the 2.6 era. Which pinned BusyBox build runs on 2.6.16 with networking is not measured; the spike's guests had a shell and nothing else. If no single userland serves 2.6.16 through 6.17, there are two initramfs per word size and the design is otherwise unchanged.

**Network (ruling).** Each guest has a real network card on its own TAP device on test1 and its own small private network, the arrangement the BusyBox guests use, on an address block no other bed guest or bed network holds (the plan names it after reading the lab data). A telnet service always; an ssh service wherever the static server runs on that kernel, and the matrix says which guests have it. otto's transfers use the network. The serial console stays: it is bridged to a listener on test1 as a second way in, and its log is the kernel-message record kept with every result.

**Lab entries.** One host per guest in the bed's lab data, reached through test1. Each names its build tree and its coverage tool (§4.9).

**Lifetime.** Started for a cell, stopped after it (§4.1).

### 4.8 What is proven on each guest

For every guest in the table:

1. **gcc of the kernel's era, kbuild.** The conformance suite (§4.12).
2. **clang 21, no kbuild (ruling: the full round trip).** The worked example (§4.5) builds the library and the demo. The same conformance suite then loads them and checks the same counts, read back through otto with `llvm-cov` 21 as the host's coverage tool. Required on 2.6.16, 2.6.25 and 2.6.32, the kernels where the spike has already compiled and linked this way. On the newer guests it is attempted in the same landing, and the matrix records exactly what loaded: a modern kernel built by hand, outside kbuild, has not been tried, and a cell is never claimed from a compile (§3).
3. **Both coverage methods, same counts (ruling).** On every guest whose kernel can do it, the demo is declared twice in the fixture's settings, once per method, and the same exercise runs under each:
   - `coverage = "module"`: built for `otto_kmodcov`, counters dumped through sysfs;
   - `coverage = "kernel"`: built with the kernel's own gcov profiling, counters read from the kernel's gcov tree in debugfs through the product's `gcov_path`.

   Each run ends in `otto cov report`. The per-line and per-branch counts must be the expected exact numbers under each method, and identical between the two, except where the methods differ by design. Those places are listed in the test, each with its reason, and nowhere else may differ. One is expected: `otto_kmodcov` writes its last counters from inside the module's exit routine, so lines after that point in the exit routine are not counted, while the kernel keeps a copy taken after the routine has finished. Whether the moment of a reset differs is to be measured.

   An out-of-tree module is profiled by the kernel's gcov only if its makefile asks for it or the kernel was configured to profile everything; the fixture's second build of the demo asks for it.

   **Which guests.** The kernel's own gcov arrived in 2.6.31, but it only learned the file format gcc 4.7 writes in about 3.13 (to confirm against the tags), so the three oldest guests cannot do it with their compiler and are out, as you allowed. Expected set: 3.13, 4.4, 5.4, 5.15 and 6.17, and 32-bit 5.15. With clang, the kernel's gcov exists only from about 5.2, so the clang half of this comparison is 5.4 and later.

   **A second image where it is needed.** `otto_kmodcov` is written for a kernel without its own gcov: both supply the same compiler entry points. So a kernel built with its own gcov very probably cannot load the library, and the two methods need two builds of the same kernel version. That is one extra image on each of those six guests, about seventeen images in all. If the first measurement shows the library does load on such a kernel, one image serves both and the extra six are dropped. Making the library coexist by renaming its entry points was considered and set aside: the compiler emits calls to those names in every instrumented unit, so the consumer's objects would have to be rewritten after compilation, and a user would never do that. Accepted 2026-12-11, after the image count was stated: "Looks good. It seems like we're in sync."

The demo's control file is a debugfs file today, which is why the spike had to switch debugfs on to drive it. The demo gains a second way in that needs no debugfs, a write-only module parameter that takes the same commands (measured working from 2.6.16 up), and the conformance suite uses only that. The demo's own compatibility header grows the handful of names a 2.6.16 kernel lacks.

### 4.9 otto reads gcc 4.7's files

- `gcovformat.py` learns the gcc 4.7 notes stamp (`407*`). The record shape is expected to match the one already read for clang's `408*`; that is confirmed against the spike's real files before the layout is reused, and a mismatch gets its own layout.
- `gcov_for_stamp` maps `407*` to a tool named `gcov-4.7` instead of falling back to the default gcov.
- The classic-text output parser gcc 4.7's gcov needs already exists.
- On the dev VM `gcov-4.7` is an x86_64 binary inside the build image. The guests' lab entries name a wrapper as their `toolchain.gcov`, the existing per-host setting, and that is the route the proof uses. The stamp mapping is for a machine that has a native `gcov-4.7` on its path. The plan confirms first that a configured host tool wins over the stamp on the kernel-module path, as it does on the unit tier. No new product setting.
- gcc 4.8 to 7 notes are not read in landing 1. The 3.13 and 4.4 guests build with gcc of that range, so landing 2 adds the stamps those guests' compilers write (#1973), each confirmed against real files from a loaded run.

### 4.10 Matrix and documentation

- The matrix gains loaded cells: one per guest, word size, compiler and build route. They are distinguishable from build cells, and the page says which cells loaded a module and which only compiled. The existing arm64 build columns stay, labelled compile-only.
- `kmodcov-reference.md`, "Kernel versions": the floor becomes 2.6.16; the arm table gains §4.2; the guest kernels' patches are listed; the gcc 4.7 note from §4.4.
- New reference section: building without kbuild (§4.5), with the worked example.
- `kernel-modules.md`: the one-line floor statement, and a pointer to the no-kbuild section for readers whose build is their own.
- `developing/kmodcov-provisioning.md`: the guest set, where the images come from, how to rebuild and republish them, the pinned clang.
- A new architecture page for the guests, beside the BusyBox bed's, and their lanes in `quality-gates.md`.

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
6. The same five on every other guest. Items 3 and 4 do not stay one-off checks: the nightly lane (§4.13) runs them on every guest from then on.

**Other things not yet measured, each a task before the proof is trusted:**

- otto driving a guest at all: a login service on a 2.6.16 BusyBox, which of telnet or ssh works there, and otto's transfers against it. This is the plan's first task, because every otto-driven cell rests on it. If the network fails on a kernel, that guest falls back to the serial console and the matrix says so.
- The relocation route for clang. The spike rewrote the built modules (`prototype/plt32_to_pc32.py`) and loaded them on unpatched 2.6.16 and 2.6.25 kernels with exact counts. The design keeps that route. An earlier draft patched the guest kernels instead; that was withdrawn because it proves nothing about a user's stock kernel. The rewrite is not yet loaded on 2.6.32 or on any 32-bit guest.
- 32-bit x86 altogether: that gcc 4.7 builds and boots a 32-bit 2.6.16 and 2.6.25, the library's layouts on a 32-bit build, and which relocation types clang emits there.
- Building the 3.13 to 6.17 kernels from source in a small configuration with their era compilers, and a clang 21 build without kbuild against them.
- Lane cost. Both VMs are arm64, so every guest runs fully emulated on test1 and every x86 module build runs under user-mode emulation on the dev VM. The plan measures one cell end to end before the lane is sized, and the conformance lane stays out of every routine gate (§4.12).

### 4.12 The conformance suite

One suite, written once, run against every cell. A cell is a guest, a word size, a compiler and a build route (gcc with kbuild, clang without). Today's kernel-module end-to-end tests run on the beds' 6.8 kernel only; the suite grows out of their assertions.

Each documented behaviour of the library gets a test. At least:

- the library loads, and otto reads its version tag and interface number;
- a consumer loads and its two control files exist with the documented modes;
- exercise then dump: one counter file per unit in the coverage directory, with exact counts;
- reset zeroes the counters, and counts after it are exact;
- a dump mid-run followed by the dump at unload does not double count;
- unloading: the consumer's unload writes its counters; the library cannot be unloaded while a consumer holds it; after both are gone nothing of either is left under `/sys/module`;
- loading again sums with the earlier capture;
- **several instrumented modules at once (ruling):** two consumers loaded together, exercised differently, each with its own control files and its own counter files; each one's counts are exact, a dump or reset of one leaves the other's counts untouched, and unloading one leaves the other working. The fixture gains a second small consumer for this;
- on the guests that have both methods: the same counts from `coverage = "kernel"` and `coverage = "module"` (§4.8 item 3), which is also the first end-to-end test the `kernel` method has had;
- a consumer built by a different compiler family is refused at load with the documented message;
- a coverage directory that cannot be written produces the documented error and leaves both modules working;
- after every test, the kernel log holds no warning, no oops and no lock or memory report;
- the otto path end to end: `otto test --cov` drives the load, the exercise, the dumps and the fetch over the network, and `otto cov report` shows the expected hits per line and per branch;

The plan derives the final list from `kmodcov-reference.md`, so a behaviour the docs state and no test checks is a finding.

**What becomes of today's lane.** Nothing is removed. The compiler-by-compiler proofs on the beds' 6.8 kernel, the `x86_64-cross` build column and the arm64 build columns stay in `make kmodcov` as they are, and `make release-kmodcov-matrix` still folds and commits the matrix. The guest cells are added beside them.

**Where it runs.** `make kmodcov`, which the release runs and no routine gate does, as today; it now drives the guests on test1 under the bed lease. The guest cells of the suite also run in the nightly job (§4.13, landing 3), so a library change that breaks an old kernel shows the next morning and not at the next release.

### 4.13 The nightly stability and chaos lane

A separate lane with its own marker, excluded from every routine gate and from `make coverage`, like the existing stability and chaos tiers. It runs on the same guests as the conformance suite.

**Stability.** A round is: load the library, load the consumer, exercise, dump, reset, exercise, unload both. The lane runs a fixed number of rounds per guest, at most 150 in one boot and a few hundred a night over several boots (a setting; under more rounds in one boot lockdep's tables fill on 2.6.25 and 2.6.32 and it switches itself off) and checks, every round, that the counts are exact, and at the end that nothing leaked: no module reference left, no sysfs entry left, no growth in the kernel's memory use beyond a measured allowance, no report from the leak detector where the kernel has one, and a clean kernel log.

**Chaos.** Each scenario runs while rounds are in progress, and passes when the library either completes correctly or refuses with a documented error, with no warning, oops, hang or leak:

- dumps and resets written from several processes at once, while the exercise commands run;
- two consumers loading at the same moment, and one dumping while the other loads or unloads;
- an unload racing a dump, and a load racing an unload;
- many writers filling and churning the filesystem that holds the coverage directory during a dump (the lock contention you named);
- the coverage directory full, read-only, or removed mid-dump;
- allocation failures injected during load and dump, on kernels that have fault injection (2.6.20 on);
- more than one emulated CPU with preemption, so two control-file writes really do interleave.

A failure keeps the guest's console log, its kernel log and where each task was sleeping. Per the standing rule, a scenario that fails once in many runs is a defect to find, not a test to soften or retry.

**Where "nightly" runs.** The nightly workflow runs on GitHub's hosted machines, which cannot reach the bed. Because the images are published, the job does not need the bed: it fetches the images and build trees, builds the modules in the era containers (natively, since the hosted machines are x86_64), boots the guests under QEMU on the hosted machine, and runs this lane and the conformance suite against them. The same lane can be started by hand against test1's guests (`make` target, bed lease) to chase a failure. It is not added to the release's campaign or to any other gate: the ruling is night only, and the campaign already leaves the chaos lanes out. If the job needs hardware virtualization to fit, the plan says so: hosted Linux machines usually offer it, and without it a few hundred rounds on every guest and build may not fit one job's time limit, so the job is split per guest and its cost is measured before it is sized. Chris, 2026-12-11: "I think it would be easiest to just use a generic GitHub runner and then just have QEMU images for anything you need to run on it. That way you don't have to worry about the host OS." So the job asks nothing of the hosted machine beyond QEMU: every kernel under test is a published image. The one part that still touches the host is the module build, which runs in containers of old Ubuntu releases on the host's own kernel; a userland that old can misbehave on a current kernel. If the hosted-machine measurement (§9) shows that, the build moves into a published QEMU builder image as well, and the host then runs QEMU and nothing else. Decided 2026-12-11 (§10). It has not been tried, which is why §9 measures it first, and the alternatives are a machine of our own registered with GitHub, or a nightly timer on the bed itself.

### 4.14 Published images

Modelled on the BusyBox artifacts: assets of a GitHub release on the otto project, a pin file in the tree, fetch-and-verify on use.

- **What is published,** per kernel image: the kernel image; a trimmed build tree (headers, configuration, the export list, the tree's build tools) that is all a module build needs; and one initramfs per word size. With them, the corresponding source for each kernel as built: the pinned upstream snapshot, the patches and the configuration. The same for the userland in the initramfs: BusyBox's source and the configuration of the binary used, and the ssh server's. These are GPL works, and whoever distributes the binaries owes the source alongside them.
- **Pins.** A committed file holds every asset's SHA-256. Every fetch is verified against it. Unlike the BusyBox mirror, which stands in front of an upstream site, this release is the only place the images are served from; the recipe in the tree is the fallback. Assets are never replaced in place: a changed recipe publishes a new numbered release and re-pins.
- **How they are built.** One script, from the recipe in the tree. It runs anywhere docker runs: slowly under emulation on the dev VM (measured: 2 to 3 minutes for a 2.6 kernel), natively on an x86_64 machine. The intended route is a manually started workflow on a hosted x86_64 machine that builds everything, boots each image through the smoke check, and attaches the result to a draft release for the maintainer to publish.
- **Cheap to fetch and to start (Chris, 2026-12-11).** "We would store those as artifacts somehow so that we could stash them easily for retrieval... we don't want to build a [QEMU] image on every runner... only want to use an image that is very cheap to retrieve and initialize." No job builds an image. A job downloads release assets, and the nightly workflow keeps them in the runner cache keyed on the pin file, as the BusyBox artifacts are. A guest is a kernel image plus an initramfs that boots straight from memory: nothing is installed and there is no disk to prepare. The spike's guests were a few megabytes and reached a shell in about a second under full emulation. A builder image, if one is needed (§4.13), carries compilers and so is much larger; its size and start time are measured before that route is taken.
- **Who uses them.** test1's provisioning (kernel images and initramfs), the dev VM's module builds (build trees), and the nightly job (all three).
- **Nothing is kept after publishing (ruling, 2026-12-11).** "We should store the build process in the [tree], but... all of the artifacts can be gotten rid of once they are published. So they should be reproducible, but we don't need to keep it around on the dev VM." Kernel sources, built kernels and images are deleted from the machine that built them once the release holds them. A lane fetches the build trees it needs into a cache, verifies them, and the cache may be cleared at any time. Three things make that safe:
  - *The inputs are published too.* The upstream source snapshots and the era compilers' packages are mirrored in the same release. Some of them (the gcc 4.7 packages, old Ubuntu pools) already disappear from their original hosts without notice, and a recipe whose inputs are gone reproduces nothing.
  - *Reproducible means rebuilt and compared.* The build fixes its timestamps, user and host names so a rebuild gives the same bytes, and the build workflow checks a rebuilt image against the pins from time to time. Where a kernel cannot be made byte-identical, a rebuild is published as a new numbered release and re-pinned; it never replaces assets in place.
  - *The release is not deleted or edited by hand.* It is the only copy between rebuilds. The docs say so, and the nightly job fails loudly on a missing or changed asset.
- **The era containers** that compile modules are tooling, not published artifacts. They are rebuilt from the mirrored packages by the existing provisioning script, so they may be pruned when disk is short and are otherwise left in place between runs.
- **Sizes** are measured in the plan before the asset layout is fixed.

## 5. Files

- Library: `kmodcov_compat.h`, `kmodcov.c`, `kmodcov_clang.c`, `kmodcov_gcc.c`, `kmodcov_gcov.h`, `Kbuild`, `consumer.mk`, `README.md`.
- Demo fixture: `tests/project5/kmod/demo/` (`demo_main.c`, `demo_compat.h`).
- Product: `src/otto/host/gcovformat.py`, `src/otto/host/toolchain_discovery.py`.
- Guest images: the image build script and its recipe (patches, configurations, pins of upstream sources), the asset pin file, the manually started build workflow.
- Bed: `Vagrantfile` (a guest provisioner for test1 beside `provision_busybox_bed`), the guest hosts in `tests/_fixtures/lab_data/`.
- Module builds: `scripts/provision_kmodcov_kernels.sh` (era containers for x86, build trees fetched instead of prepared), the pinned clang 21.
- Tests: the conformance suite and the stability and chaos lane under `tests/e2e/cov/`, their markers in `pyproject.toml`, `Makefile` targets and selectors, `nightly.yml`.
- Matrix: schema, collator and renderer.
- Docs and example: as §4.10 (including the new architecture page and `quality-gates.md`), plus `docs/examples/` for the worked clang build.

## 6. Compatibility

Nothing a current user has changes: same interface number, same control files, same macros, same `consumer.mk` behaviour on 2.6.24 and later. One behaviour changes for the better: a library built with gcc 4.7 or 4.8 used to fail at consumer load and now works.

## 7. Issues

- #1963: the gcc 4.7 and 4.8 counter count (filed; closed by landing 1).
- #1971: every kernel milestone as a loaded guest under the conformance suite (landing 2).
- #1972: the nightly stability and chaos lane (landing 3).
- #1973: otto reading gcc 4.8 to 7 notes, which the 3.13 and 4.4 guests' gcc cells need before they can end in an otto report (landing 2).
- #492 (gcc 4.4 to 4.6) is unchanged.

## 8. Spike record

Run 2026-12-10 on the dev VM. The findings and the prototype patch are kept in the tree beside this spec, in `2026-12-10-kmodcov-kernels-2-6-16-spike/`, and the kernel build patches moved to `scripts/kmodcov_guests/patches/` when the guest image recipe took them over, so clearing the dev VM loses nothing. Working files: `/home/vagrant/build/kmodcov-old-kernels-spike/` (`FINDINGS.md`, `patches/`, `prototype/prototype.patch`, `tools/`, `results/`).

| Question | Result |
|---|---|
| Does gcc 4.7.3 build and boot 2.6.16.62 and 2.6.25.20? | Yes, both, with a 52-line and a 60-line patch. Clean build about 2 to 3 minutes under emulation; boot to shell about 1 second. |
| Does the prototype library work on them with gcc 4.7? | Yes on both: load, exercise, dump, reset, unload; `gcov-4.7` reads the expected counts (3 enqueues before the dump, 1 after the reset). |
| Does clang 21 build the library and demo without kbuild? | Yes against 2.6.16, 2.6.25 and 2.6.32. No errors; every undefined symbol resolves against the kernel's export list and the library. |
| Do the clang-built modules load? | Yes on both, with the same counts read by `llvm-cov` 21, after rewriting `R_X86_64_PLT32` to `R_X86_64_PC32` in the built modules. Without that the kernels refuse them. The kernel-side fix was not tried. |
| Same counters without debugfs? | Yes on both kernels, for the two units compared (per-line counts identical in both phases). The debugfs kernel also had general kernel debugging on, which 2.6.16 requires for debugfs. This is the one comparison the design relies on; none recurs. |
| What went wrong on the way? | The gcc 4.7 counter-count defect (§1); two shim traps (§4.2); an intermittent, unexplained stop on 2.6.16 (§4.11). |

Not measured: SMP or preemptible guest kernels, kernels with lock debugging, the guests driven by otto itself, any guest networking, gcc 4.7 notes through otto's reader, 32-bit. The boot time above is for a one-script guest under full emulation on an arm64 host. The prototype sources are kept only as `prototype/prototype.patch` against commit 945d68954.

### 8.1 Second round, 2026-12-11 (`FINDINGS-2.md` beside this spec)

**A correction to the table above.** The first round moved the counter files out of the guest as a hex dump through the kernel log, and the kernel's 1 KB message buffer silently dropped bytes. The files it decoded are truncated (one is 334 bytes; these files are always a multiple of 4). Every count in the table above that came from a 64-bit guest, including the with-and-without-debugfs comparison, is therefore unverified until re-run with the fixed extraction (one line per write, and a checksum computed in the guest and compared outside). It is a fault of the spike's plumbing, not of the library. The re-run is done (`FINDINGS-3.md`): gcc 4.7 with kbuild and clang 21 without, on 2.6.16 and on 2.6.25, 30 boots of 30 passed with every checksum equal and exactly the counts the workload implies (3 enqueues, 1 drain and 6 commands before the reset; 1, 1 and 1 after, and the exit routine once). The with-and-without-debugfs comparison was not repeated; the design no longer rests on it (§4.8 item 3). The stop on 2.6.16 did not recur in 10 boots that wrote to the serial console, and is still unexplained.

| Question | Result |
|---|---|
| Can otto reach a 2.6.16 guest over the network? | Yes. `otto host ... exec` answers over telnet and over ssh, and otto's shell transfer round-trips a 256 KB file with equal checksums each way (telnet 46 kB/s up, 98 down; ssh 408 up, 101 down, under QEMU's user-mode networking). Same on 2.6.25. |
| Which userland runs on 2.6.16? | All five BusyBox binaries the bed pins, 32- and 64-bit, with a working telnet service. A static dropbear 2012.55 built against musl gives ssh. One initramfs per word size is enough. |
| What did not work? | otto's netcat transfer, both directions. The cause is the user-mode networking used for the measurement (its ports are not forwarded), so it has to be re-tried on the bed's TAP arrangement. |
| Does gcc 4.7 build and boot a 32-bit 2.6.16? | Yes, with `-m32` passed on the compiler name and a one-line change to the vsyscall link (patch beside this spec). |
| Does the library work there? | Yes, with no source change beyond the prototype: load, exercise, dump, reset, unload in 7 boots of 7, checksums equal, and `gcov-4.7` reads exactly the counts the workload implies. This is the first fully verified round trip on any old kernel. |
| Any stop or oops? | None in about 20 boots, but all guest output went through the kernel log, so this says nothing yet about the stop seen in the first round (§4.11). |

## 9. Landing order

Three landings, each its own pull request, each leaving the tree releasable. The guest machinery is built once, in the first.

1. **The floor (#1956, #1963).** The ladder's lower arms, the override holes, the gcc 4.7 and 4.8 fix, otto reading gcc 4.7's files, the no-kbuild contract and the worked example. The guest machinery: image builder, published images, test1 provisioning, network access, lab entries. The conformance suite, run on 2.6.16 and 2.6.25 in both word sizes and on 2.6.32, with gcc 4.7 and with clang 21. The compile-time layout assertions and the load-time self-check of §4.11 item 5. The release's input mirror (§4.14). The second consumer in the fixture and the several-modules-at-once test (§4.12). §4.11's attribution work, before any 2.6.16 cell is claimed. The matrix schema, collator and page that tell a loaded cell from a compiled one, since the first loaded cells arrive here.
2. **Every milestone loaded (#1971).** The 3.13, 4.4, 5.4, 5.15 and 6.17 guests, 32-bit 5.15, their gcc and clang cells, the second image and the two-method comparison of §4.8 item 3, otto reading the notes their era compilers write (#1973), and §4.11's attribution runs repeated on each new guest.
3. **Nightly stability and chaos (#1972).** The lane, the nightly job, and the periodic rebuild-and-compare of the published images (§4.14).

Before landing 1's plan is written, three short measurements decide whether the design stands as drawn: otto reaching a 2.6.16 guest over the network, a 32-bit 2.6.16 built and booted with gcc 4.7, and one guest booted and driven on a GitHub hosted machine, with and without hardware virtualization, timed. The first of these also settles which userland binaries run on 2.6.16.

## 10. Decisions of 2026-12-11, and calls I made

Decided 2026-12-11: "I agree with all of your recommendations." Items 1, 2, 3 and 5 stand as proposed; item 4 as amended there.

1. **Where the nightly runs.** Decided: on GitHub's hosted machines, booting the published guests there (§4.13). The alternatives that are still nightly: a machine of our own registered with GitHub, or a timer on the bed.
2. **Which kernels get a 32-bit guest.** Decided: 2.6.16, 2.6.25 and 5.15 (§4.7). Every kernel is possible at the cost of five more guests.
3. **How far the clang round trip must reach.** Decided as §4.8 has it. §4.8 requires it on 2.6.16, 2.6.25 and 2.6.32 and only attempts it on 3.13 to 6.17, because building a module for a modern kernel by hand, outside kbuild, is untried and may be a project of its own. If you want it required everywhere, landing 2 does not close until it works, or the modern clang cells use kbuild's own clang support instead of the no-kbuild route.
4. **Where modules are built.** Decided 2026-12-11: on the dev VM, in era containers, from build trees fetched from the release for the run. Nothing built for the guests is kept on the dev VM after it is published (§4.14).
5. **How much lands for 0.24.0.** Decided: landing 1 is the P0 and closes the user's report; landings 2 and 3 follow in the same milestone if it has room, in that order.

Calls I made, for you to overrule:

- Guests start for a cell and stop after it, and are not always-on units (§4.1).
- Guest kernels are built from upstream source, not taken from Ubuntu's packages, so each has the lock and memory checks on (§4.7).
- The two-method comparison uses a second image per newer kernel unless the library turns out to load on a kernel with its own gcov (§4.8).
- With one debug image per kernel, the library is checked at build time to reference no debugfs symbol, and debugfs stays unmounted outside the tests that need it (§4.7).
- The conformance suite also runs nightly, not only at release (§4.12).
- The existing arm64 build columns stay as compile-only cells (§2).
- The published release also carries each kernel's source, patches and configuration (§4.14).
