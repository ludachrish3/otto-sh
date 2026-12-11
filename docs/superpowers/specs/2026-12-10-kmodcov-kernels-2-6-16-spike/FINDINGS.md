# kmodcov old-kernel spike: gcc 4.7.3 vs 2.6.16.62 and 2.6.25.20 (x86_64)

Date: 2026-12-10. Host: aarch64 dev VM. Compiler: docker image `otto-kmodcov-kernel:2.6.32`
(Ubuntu 12.04 amd64 under qemu-user: gcc-4.7 4.7.3-2ubuntu1~12.04, GNU ld 2.22, make 3.81, perl 5.14.2; no `bc`, no `xxd` in image).
Emulator: zephyr-sdk 0.16.8 `qemu-system-x86_64` (TCG) with `-L <sysroot>/usr/share/qemu`.

## Verdict

| kernel | built | booted to shell | hello.ko insmod + rmmod | patch size |
|---|---|---|---|---|
| 2.6.16.62 | yes (verified) | yes (verified) | yes, both rc=0, init+exit lines printed (verified) | 2 files, small, non-invasive |
| 2.6.25.20 | yes (verified) | yes (verified) | yes, both rc=0, init+exit lines printed (verified) | 3 files, small, all are backports of later upstream fixes |

No fallback kernels (2.6.18.8 / 2.6.24.7 / 2.6.27.62) were needed.
Neither tree needed `-fno-stack-protector`, sumversion `<limits.h>`, timeconst.pl or linker-script fixes with this toolchain
(no `__stack_chk_fail` in either vmlinux; verified by `strings | grep`). No `-fno-strict-overflow` / `-fno-delete-null-pointer-checks`
was added; the kernels booted and ran the module test without them, but only this tiny config and workload were exercised.

## Source tarballs (surprise)

kernel.org's CDN no longer carries the 2.6.14-2.6.26 stable point releases (only `linux-2.6.16.tar.*`, `linux-2.6.25.tar.*`;
`longterm/` has only v2.6.27+). Downloaded instead from the stable git snapshot endpoint, version verified via top-level Makefile:

    curl -fLO https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/snapshot/linux-2.6.16.62.tar.gz
    curl -fLO https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/snapshot/linux-2.6.25.20.tar.gz

Busybox: `https://busybox.net/downloads/binaries/1.21.1/busybox-x86_64` (static); runs on 2.6.16 (verified by boot).

## Common method (exact commands)

Helpers under `tools/` (all used as written):
- `tools/dk "<cmd>"`: `docker run --rm --platform linux/amd64 -u 1000:1000 -v <spike>:/work -w /work otto-kmodcov-kernel:2.6.32 sh -c "<cmd>"`
- `tools/applyfrag <tree>`: strips each symbol in `tools/frag.config` (copy: `config-fragment.txt`) from `.config`, appends the fragment,
  `yes '' | make ARCH=x86_64 CC=gcc-4.7 HOSTCC=gcc-4.7 oldconfig`; 3 passes (old kconfig keeps the *first* duplicate, hence strip-then-append).
- `tools/mkinitramfs <ver> <hello.ko>`: busybox + `/init` script (mount proc/sys, `mkdir -p /lib/modules/$(uname -r)` (busybox rmmod needs it),
  insmod, cat /proc/modules, ls /sys/module/hello, rmmod, cat /proc/modules, dmesg | grep, `reboot -f`) -> `initramfs-<ver>.cpio.gz`.
- `tools/boot <ver> <bzImage> <initramfs>`: `timeout 600 qemu-system-x86_64 -L $SDK/usr/share/qemu -m 256 -nographic -no-reboot
  -serial file:serial-<ver>.log -monitor none -display none -kernel ... -initrd ... -append "console=ttyS0 panic=1"`.

Per kernel:

    make ARCH=x86_64 CC=gcc-4.7 HOSTCC=gcc-4.7 allnoconfig
    tools/applyfrag <tree>
    make -j3 ARCH=x86_64 CC=gcc-4.7 HOSTCC=gcc-4.7 bzImage modules
    make -C <tree> ARCH=x86_64 CC=gcc-4.7 HOSTCC=gcc-4.7 M=/work/hello-XX modules

Make variables beyond default: only `ARCH=x86_64 CC=gcc-4.7 HOSTCC=gcc-4.7` (and `-j3`). Nothing else.

Config fragment (on top of allnoconfig): EMBEDDED, MODULES, MODULE_UNLOAD, PRINTK, SERIAL_8250(+CONSOLE, NR/RUNTIME_UARTS=4),
BLK_DEV, BLK_DEV_RAM, BLK_DEV_INITRD, BINFMT_ELF, PROC_FS, SYSFS, TMPFS, UNIX98_PTYS, 64BIT, **PCI**.
Notes: on 2.6.16 BLK_DEV_INITRD `depends on BLK_DEV_RAM=y`; **PCI=y is required on 2.6.16** (with PCI off,
`arch/x86_64/kernel/pci-dma.c:51:19: error: 'pci_bus_type' undeclared`) - a config workaround, not a patch. Resulting SMP=n, PREEMPT=n.
Saved configs: `config-2.6.16.62`, `config-2.6.25.20` (also the live `.config` in each tree).

Timings (wall, verified with /usr/bin/time, qemu-user compile, -j3, from `make clean`):
- 2.6.16.62: kernel build 129 s; boot-to-shell + full test + reboot: ~1.1 s
- 2.6.25.20: kernel build 187 s; boot-to-shell + full test + reboot: ~0.7 s
(Boot is that fast because the kernel is tiny and the initramfs runs one script; still TCG.)

---

## 2.6.16.62

Failures hit, in order (exact text):
1. `include/linux/compiler.h:43:2: error: #error kernel 2.6.16 does not support building with gcc >= 4.3`
   - a deliberate guard added by the 2.6.16.y maintainer. Removed (patch below). Notable: upstream explicitly declared gcc>=4.3 unsupported for this tree.
2. `pci-dma.c:51:19: error: 'pci_bus_type' undeclared` -> fixed by CONFIG_PCI=y (config, not patch).
3. Link: `undefined reference to '__mutex_lock_slowpath'` / `'__mutex_unlock_slowpath'` - static functions referenced only from inline asm
   are discarded by gcc 4.7 unit-at-a-time; fixed by marking them used (what later upstream did with `__used`).

Patch (`patches/linux-2.6.16.62-gcc47.patch`):

```diff
--- a/include/linux/compiler.h	2026-12-10 20:14:23.083105943 -0600
+++ b/include/linux/compiler.h	2026-12-10 20:14:23.096105943 -0600
@@ -39,11 +39,7 @@
 #if __GNUC__ > 4
 #error no compiler-gcc.h file for this gcc version
 #elif __GNUC__ == 4
-#if __GNUC_MINOR__ >= 3
-#error kernel 2.6.16 does not support building with gcc >= 4.3
-#else
 # include <linux/compiler-gcc4.h>
-#endif
 #elif __GNUC__ == 3
 # include <linux/compiler-gcc3.h>
 #else
--- a/kernel/mutex.c	2026-12-10 20:18:10.462106051 -0600
+++ b/kernel/mutex.c	2026-12-10 20:18:10.464106051 -0600
@@ -55,7 +55,7 @@
  * We also put the fastpath first in the kernel image, to make sure the
  * branch is predicted by the CPU as default-untaken.
  */
-static void fastcall noinline __sched
+static void fastcall noinline __sched __attribute_used__
 __mutex_lock_slowpath(atomic_t *lock_count __IP_DECL__);
 
 /***
@@ -91,7 +91,7 @@
 
 EXPORT_SYMBOL(mutex_lock);
 
-static void fastcall noinline __sched
+static void fastcall noinline __sched __attribute_used__
 __mutex_unlock_slowpath(atomic_t *lock_count __IP_DECL__);
 
 /***
@@ -188,7 +188,7 @@
 	return 0;
 }
 
-static void fastcall noinline __sched
+static void fastcall noinline __sched __attribute_used__
 __mutex_lock_slowpath(atomic_t *lock_count __IP_DECL__)
 {
 	struct mutex *lock = container_of(lock_count, struct mutex, count);
@@ -199,7 +199,7 @@
 /*
  * Release the lock, slowpath:
  */
-static fastcall noinline void
+static fastcall noinline void __attribute_used__
 __mutex_unlock_slowpath(atomic_t *lock_count __IP_DECL__)
 {
 	struct mutex *lock = container_of(lock_count, struct mutex, count);
```

Module vermagic (verified, `hello-16/hello.ko`): `vermagic=2.6.16.62 gcc-4.7`
`include/linux/vermagic.h`: `UTS_RELEASE " " SMP PREEMPT ARCH "gcc-" __GNUC__ "." __GNUC_MINOR__` -> **compiler major.minor IS part of vermagic**;
there is no `mod_unload` token in 2.6.16. A module must be built with gcc 4.7.x to match a gcc-4.7 kernel (insmod checks the string).

Serial log excerpt (`serial-2.6.16.62.log`; printk and script output interleave on ttyS0, hence ordering):
```
SPIKE_SHELL_UP kernel=2.6.16.62
HELLO_EXIT kmodcov spike
SPIKE_INSMOD_RC=0
SPIKE_PROC_MODULES:
hello 1280 0 - Live 0xffffffff88000000
[0;0mrefcnt[0m    [1;34msections[0m
SPIKE_SYSFS_MODULE_PRESENT
Restarting system.
SPIKE_RMMOD_RC=0
SPIKE_PROC_MODULES_AFTER:
SPIKE_DMESG:
HELLO_INIT kmodcov spike
HELLO_EXIT kmodcov spike
SPIKE_DONE
.
machine restart
```

---

## 2.6.25.20

Failures hit, in order (exact text):
1. `gcc-4.7: error: unrecognized command line option '-m'` / `gcc-4.7: error: elf_x86_64: No such file or directory` in
   `arch/x86/vdso/vdso.so.dbg`; fixed by `-m elf_x86_64` -> `-m64` and `-m elf_i386` -> `-m32` (as upstream later did).
2. `Error: .size expression for copy_user_generic_c does not evaluate to a constant` (binutils 2.22 gas) in
   `arch/x86/lib/copy_user_64.S`; upstream typo, `END(copy_user_generic_c)` -> `END(copy_user_generic_string)`.
3. Same `__mutex_lock_slowpath` / `__mutex_unlock_slowpath` undefined at link; fixed with `__used`.

Patch (`patches/linux-2.6.25.20-gcc47.patch`):

```diff
--- a/arch/x86/vdso/Makefile	2026-12-10 20:23:48.562106213 -0600
+++ b/arch/x86/vdso/Makefile	2026-12-10 20:23:48.563106213 -0600
@@ -25,7 +25,7 @@
 
 export CPPFLAGS_vdso.lds += -P -C
 
-VDSO_LDFLAGS_vdso.lds = -m elf_x86_64 -Wl,-soname=linux-vdso.so.1 \
+VDSO_LDFLAGS_vdso.lds = -m64 -Wl,-soname=linux-vdso.so.1 \
 		      	-Wl,-z,max-page-size=4096 -Wl,-z,common-page-size=4096
 
 $(obj)/vdso.o: $(src)/vdso.S $(obj)/vdso.so
@@ -68,7 +68,7 @@
 vdso32-images			= $(vdso32.so-y:%=vdso32-%.so)
 
 CPPFLAGS_vdso32.lds = $(CPPFLAGS_vdso.lds)
-VDSO_LDFLAGS_vdso32.lds = -m elf_i386 -Wl,-soname=linux-gate.so.1
+VDSO_LDFLAGS_vdso32.lds = -m32 -Wl,-soname=linux-gate.so.1
 
 # This makes sure the $(obj) subdirectory exists even though vdso32/
 # is not a kbuild sub-make subdirectory.
--- a/arch/x86/lib/copy_user_64.S	2026-12-10 20:25:38.013106265 -0600
+++ b/arch/x86/lib/copy_user_64.S	2026-12-10 20:25:38.013106265 -0600
@@ -341,7 +341,7 @@
 11:	pop %rax
 7:	ret
 	CFI_ENDPROC
-END(copy_user_generic_c)
+END(copy_user_generic_string)
 
 	.section __ex_table,"a"
 	.quad 1b,3b
--- a/kernel/mutex.c	2026-12-10 20:25:59.680106275 -0600
+++ b/kernel/mutex.c	2026-12-10 20:26:03.589106277 -0600
@@ -58,7 +58,7 @@
  * We also put the fastpath first in the kernel image, to make sure the
  * branch is predicted by the CPU as default-untaken.
  */
-static void noinline __sched
+static void noinline __sched __used
 __mutex_lock_slowpath(atomic_t *lock_count);
 
 /***
@@ -270,7 +270,7 @@
 /*
  * Release the lock, slowpath:
  */
-static noinline void
+static noinline void __used
 __mutex_unlock_slowpath(atomic_t *lock_count)
 {
 	__mutex_unlock_common_slowpath(lock_count, 1);
@@ -315,7 +315,7 @@
 }
 EXPORT_SYMBOL(mutex_lock_killable);
 
-static noinline void __sched
+static noinline void __sched __used
 __mutex_lock_slowpath(atomic_t *lock_count)
 {
 	struct mutex *lock = container_of(lock_count, struct mutex, count);
```

Module vermagic (verified): `vermagic=2.6.25.20 mod_unload `
`include/linux/vermagic.h`: `UTS_RELEASE " " SMP PREEMPT MODULE_UNLOAD ARCH` -> **compiler version is NOT part of vermagic** in 2.6.25
(it was dropped somewhere between 2.6.16 and 2.6.25).

Serial log excerpt (`serial-2.6.25.20.log`):
```
Booting from ROM..Linux version 2.6.25.20 (@e9b4ec824e09) (gcc version 4.7.3 (Ubuntu/Linaro 4.7.3-2ubuntu1~12.04) ) #3 Fri Dec 11 02:32:20 UTC 2026
SPIKE_SHELL_UP kernel=2.6.25.20
HELLO_INIT kmodcov spike
SPIKE_INSMOD_RC=0
SPIKE_PROC_MODULES:
hello 1664 0 - Live 0xffffffff88000000
[1;34mholders[0m    [0;0minitstate[0m  [1;34mnotes[0m      [0;0mrefcnt[0m     [1;34msections[0m
SPIKE_SYSFS_MODULE_PRESENT
HELLO_EXIT kmodcov spike
SPIKE_RMMOD_RC=0
SPIKE_PROC_MODULES_AFTER:
SPIKE_DMESG:
HELLO_INIT kmodcov spike
HELLO_EXIT kmodcov spike
SPIKE_DONE
Restarting system.
machine restart
```

---

## Header / kbuild facts (grep, verified; file:line relative to each tree)

| fact | 2.6.16.62 | 2.6.25.20 |
|---|---|---|
| `KBUILD_EXTRA_SYMBOLS` in scripts/Makefile.* | absent | absent (Makefile.modpost:47-48 only reads `$(objtree)/Module.symvers` and `$(KBUILD_EXTMOD)/Module.symvers`) |
| `ccflags-y` | absent | honoured: Makefile.lib:3 `ccflags-y += $(EXTRA_CFLAGS)`, :99 `_c_flags = $(KBUILD_CFLAGS) $(ccflags-y) ...`; also verified on command line (`ccflags-y=-DPROBE_CCFLAGS` appeared in V=1 output) |
| `EXTRA_CFLAGS` | honoured: Makefile.lib:89 `_c_flags = $(CFLAGS) $(EXTRA_CFLAGS) $(CFLAGS_$(*F).o)` (verified: gcov probe) | honoured via ccflags-y (verified: gcov probe) |
| `struct kobj_attribute` | absent | include/linux/kobject.h:127 |
| `kobject_create_and_add` | absent | include/linux/kobject.h:96 |
| `linux/ratelimit.h` | absent (only `printk_ratelimit()` kernel.h:159) | absent (`printk_ratelimit`, `printk_timed_ratelimit` in kernel.h:191-193) |
| `struct nameidata` | `nd.dentry` / `nd.mnt` (include/linux/namei.h:17-18) | `nd.path` (namei.h:19) |
| `path_lookup` | include/linux/namei.h:64 `extern int FASTCALL(path_lookup(const char *, unsigned, struct nameidata *));` | include/linux/namei.h:66 |
| `lookup_create` | include/linux/dcache.h:339 `struct dentry *lookup_create(struct nameidata *nd, int is_dir)` | include/linux/dcache.h:363 (same) |
| `kmemdup` | absent | include/linux/string.h:107 |
| `kasprintf` | absent | include/linux/kernel.h:161 |
| `within_module_core` | absent | absent |
| `DEFINE_MUTEX` | include/linux/mutex.h:91 | include/linux/mutex.h:103 |
| `vfs_mkdir` | include/linux/fs.h:907 `int vfs_mkdir(struct inode *, struct dentry *, int)` | fs.h:1080 (same prototype) |
| `vfs_write` | include/linux/fs.h:1057 | include/linux/fs.h:1237 |
| `filp_open` | include/linux/fs.h:1348 `struct file *filp_open(const char *, int, int)` | fs.h:1567 |
| `set_fs` / `get_ds` | include/asm-x86_64/uaccess.h:32 / :30 | include/asm-x86/uaccess_64.h:30 / :28 |
| `/sys/module/<name>` | `struct module_kobject { struct kobject kobj; struct module *mod; }` (module.h:59-63); `struct module_kobject mkobj;` in struct module (module.h:243) -> `&mod->mkobj.kobj` | same plus `struct kobject *drivers_dir` (module.h:57-62); `mod->mkobj` at module.h:260 -> `&mod->mkobj.kobj` |
| /sys/module/hello contents at runtime | `refcnt sections` (verified) | `holders initstate notes refcnt sections` (verified) |

Raw grep output: `facts.txt`.

## gcov probe (hello built with `EXTRA_CFLAGS='-fprofile-arcs -ftest-coverage'`, not loaded) - verified

| | 2.6.16.62 (`hello-16-gcov/`) | 2.6.25.20 (`hello-25-gcov/`) |
|---|---|---|
| constructor section | `.init_array` (+ `.rela.init_array`), no `.ctors` | `.init_array` (+ `.rela.init_array`), no `.ctors` |
| `nm -u` | `__gcov_init`, `__gcov_merge_add`, `printk` | same |
| .gcno | `hello.gcno` written (also `hello.mod.gcno`: EXTRA_CFLAGS instruments the generated hello.mod.c too) | same |
| `xxd -l 12 hello.gcno` | `6f6e 6367 2a37 3034 ...` = magic "gcno" LE, version bytes `2a 37 30 34` = LE word "407*" (gcc 4.7) | `6f6e 6367 2a37 3034 ...` same |

Note: gcc 4.7 on this Ubuntu emits `.init_array` even for these old trees; the old kernels' module loaders do not run
`.init_array`/`.ctors`, so a gcov companion must invoke constructors itself (inferred, not tested).

## Verified vs inferred
- Verified by running: all build/boot/insmod/rmmod results, failure texts, vermagic strings, gcov probe outputs, timings, kbuild `ccflags-y`/`EXTRA_CFLAGS` behaviour (EXTRA_CFLAGS via gcov probe on both; ccflags-y on 2.6.25 via V=1).
- Inferred from grep only: header symbol presence table, KBUILD_EXTRA_SYMBOLS absence, 2.6.16 ccflags-y absence.
- Inferred: that `__used` fixes match upstream's eventual fixes; robustness beyond this minimal config (SMP, PREEMPT, real drivers, networking) is untested. Without `-fno-strict-overflow`/`-fno-delete-null-pointer-checks` larger configs may still misbehave.

## Files
- trees (built, with `.orig` copies of patched files): `linux-2.6.16.62/`, `linux-2.6.25.20/`
- bzImages: `linux-2.6.16.62/arch/x86_64/boot/bzImage`, `linux-2.6.25.20/arch/x86/boot/bzImage`
- initramfs: `initramfs-<ver>.cpio.gz` (+ unpacked `initramfs-<ver>-root/`); serial logs `serial-<ver>.log`; build logs `log-*.txt`
- patches: `patches/`; configs: `config-<ver>`; modules: `hello-16/`, `hello-25/`, gcov probes `hello-*-gcov/`
- `clang21/` in this directory was NOT created by this spike (appeared 20:12 from another session); left untouched.
