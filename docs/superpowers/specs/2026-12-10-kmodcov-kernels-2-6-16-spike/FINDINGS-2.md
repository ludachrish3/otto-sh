# kmodcov old kernels, round 2: network guest + 32-bit 2.6.16

Date: 2026-12-11. Same host/toolchain as FINDINGS.md (gcc 4.7.3 in `otto-kmodcov-kernel:2.6.32`, zephyr-sdk QEMU, TCG). Everything below was run.

## Method
- `m2/src16`, `m2/src25`: `cp -al` hardlink copies of the spike trees + `make mrproper` (originals untouched). They carry the existing gcc-4.7 patches.
- `m2/tools/kbo <src> <out> <arch> <frags>`: allnoconfig in `O=`, strip-then-append fragments, 3x oldconfig, `make -j3 bzImage && make -j3 modules`. `kbuild-only` = build step. `CCV` overrides CC.
- Trap: with `O=`, `make -j3 bzImage modules` in one call races on scripts/mod in 2.6.16 (`fixdep: scripts/mod/.file2alias.o.d: No such file or directory`); sequential bzImage-then-modules fixes it.
- `m2/tools/mkguest.py`: newc initramfs modelled on `scripts/build_busybox_guest_images.py` (static dev nodes, BusyBox init, `telnetd -F -l /bin/login`, root/otto with the bed's hash, rcS output to /dev/kmsg). `m2/tools/netboot`: qemu `-netdev user,hostfwd 127.0.0.1:2323->23, 2222->22 -device e1000`. `tlogin.py` raw telnet login; `trybb` boot+probe per BusyBox.

## Question 1: 2.6.16 network guest
Kernel `m2/o16net` (x86_64): old fragment + `m2/tools/net.frag` + `ia32.frag` = NET INET UNIX PACKET NETDEVICES E1000 FUTEX SHMEM EPOLL KALLSYMS HOTPLUG IA32_EMULATION (NETDEV_1000 does not exist in 2.6.16). No source change beyond the 64-bit patch. Build 70 s (after a 451 s first attempt that hit the race). bzImage 954,718 B. `e1000: eth0: e1000_probe: Intel(R) PRO/1000 Network Connection`, `NIC Link is Up 1000 Mbps Full Duplex`. Boot to eth0 up + telnetd: ~5 s. Initramfs 549 KB (1.16.1) to 699 KB (1.35.0); 837 KB with dropbear.

### 1.1 Pinned BusyBox on 2.6.16: works, all five
`m2/tools/trybb <bzImage> <tag> 2323`, binaries from ~/.cache/otto/busybox (sha256 = busybox_pins.json). Every one booted, configured eth0 with ifconfig, ran telnetd and accepted a root login; `uname -r` = 2.6.16.62.

| binary | bits | libc (from upstream artifact name, not independently verified) |
|---|---|---|
| 1.16.1-i686 | 32 (IA32_EMULATION) | uClibc |
| 1.21.1-i686 | 32 | uClibc |
| 1.28.1-x86_64 | 64 | defconfig-multiarch (uClibc) |
| 1.31.0-x86_64 | 64 | musl |
| 1.35.0-x86_64 | 64 | musl |

`busybox <applet> --help` rc 0 for telnetd/ifconfig/ip/nc/login on 1.28.1/1.31.0/1.35.0; 1.16.1/1.21.1 return 1 for `--help` (old convention; their telnetd/ifconfig/login demonstrably ran; ip/nc on those two not exercised). On 1.35.0, `nc -l -p 9564` + `netstat -ltn` shows the LISTEN line (netstat also prints `/proc/net/tcp6: No such file or directory`, rc 0). IA32_EMULATION was added up front; not tested without.

### 1.2 Telnet login: works
```
kmc16 login: root
Password:
~ # uname -r; id ...
2.6.16.62
uid=0(root) gid=0(root) groups=0(root)
          inet addr:10.0.2.15  Bcast:10.0.2.255  Mask:255.255.255.0
```

### ssh (time-boxed): works
dropbear 2012.55 (bed pin, sha256 04982af2...b0f verified), static in `alpine:3.5` linux/amd64 (musl 1.1.15; pulled for this), `m2/tools/build-dropbear.sh`, 4 m 55 s. static-pie, 265,032 B. Runs on 2.6.16 as `/bin/dropbear -F -r <rsa key> -p 22` (no `-E`, keeps logging off serial). Glibc-static from the 12.04 image not tried (glibc 2.15 targets >= 2.6.24).

### 1.3 otto drives the guest: works over telnet and ssh; nc transfer does not work under user-mode networking
Scratch project `m2/otto-proj`: `.otto/settings.toml` (`[[lab.sources]] backend="json" paths=["lab_data"]`), `lab_data/lab.json` with element `kmc16`, host `ip 127.0.0.1, os_type busybox, board qemu` (so the host id is **kmc16-qemu**), `valid_terms [telnet, ssh]`, `valid_transfers [shell, nc]`, `telnet_options.port 2323`, `ssh_options {port 2222, kex_algs [dh-group14-sha1, dh-group1-sha1], server_host_key_algs [ssh-rsa]}`, root/otto, bb1350's userland_options. otto needs `OTTOPATH=<project>` (it refuses cwd discovery: "otto finds projects only through OTTOPATH"). `--term/--transfer` are options of `otto host`, not of the verb.
```
OTTOPATH=m2/otto-proj uv run --project <worktree> otto --lab kmc host --term telnet kmc16-qemu exec 'uname -r'
INFO     @kmc16 qemu > | 2.6.16.62      (1.9 s wall; ssh: same answer, 8.2 s)
```
Transfers (`put`/`get`), 262,144-byte random file, md5 2ef9bfcdd00d5db5439fda5e1da6da03 locally, in the guest, and after round trip:

| term | transfer | put | get | md5 |
|---|---|---|---|---|
| telnet | shell | 45.7 kB/s (8.0 s wall) | 98.0 kB/s (3.6 s) | equal |
| ssh | shell | 407.5 kB/s (8.1 s) | 101.4 kB/s (9.7 s) | equal |
| both | nc | FAIL `Remote nc listener on 127.0.0.1:9564 not ready within 5.0s (... listener check 'netstat' ...; the listener process was still running)` | FAIL `the sender on kmc16 qemu ended without connecting to 127.0.0.1 port 45161` | - |

nc fails because of the slirp topology (random guest ports are not forwarded; the guest dials 127.0.0.1, i.e. itself). Not shown to be a 2.6.16 problem; needs the bed's TAP to test.

### 1.4 2.6.25.20: works
`m2/o25net`, same fragments, no extra source change; build 433 s; bzImage 1,145,464 B; boot to eth0 up ~2 s; BusyBox 1.35.0 + dropbear only. otto exec telnet/ssh -> 2.6.25.20. Shell transfers: telnet put 129.7 / get 288.1 kB/s; ssh put 693.0 / get 261.4 kB/s; md5 all equal.

## Question 2: ARCH=i386 2.6.16.62 with gcc 4.7.3: works with two changes
Out dir `m2/o16i386`, config `m2/tools/base32.frag` (old fragment minus 64BIT), no networking.
1. Make variable `CC="gcc-4.7 -m32"`: a command-line `CC=gcc-4.7` overrides arch/i386/Makefile's `CC := $(CC) -m32`, giving `asm-offsets.c:1:0: error: CPU you selected does not support x86-64 instruction set`.
2. Patch `m2/tools/linux-2.6.16.62-i386-gcc47.patch`: arch/i386/kernel/Makefile vsyscall link `-m elf_i386` -> `-m32` (fixes `gcc-4.7: error: unrecognized command line option '-m'` / `elf_i386: No such file or directory`). Applied in m2/src16 only (hardlink broken first).
Build 106 s + 132 s. bzImage 649,029 B. Boot with `qemu-system-i386` (present in the SDK), BusyBox 1.21.1-i686, initramfs 551 KB, whole run 0.7 s:
```
Linux version 2.6.16.62 (...) (gcc version 4.7.3 (Ubuntu/Linaro 4.7.3-2ubuntu1~12.04) )
G32_UP kernel=2.6.16.62 arch=i686
HELLO_INIT kmodcov spike
G32_INSMOD_RC=0
hello 992 0 - Live 0xd0802000
HELLO_EXIT kmodcov spike
G32_RMMOD_RC=0
```
vermagic `2.6.16.62 686 gcc-4.7`.

### Stretch: prototype on 32-bit: works
`m2/tools/kb32`: lib rc=0, demo rc=0, no source change (1 warning: demo_main.c:122 debugfs_create_file discards const). `m2/tools/run32 <n>` boots `cov32.sh` (the spike's mkcov sequence): insmod lib/demo 0, drive via /sys/module/otto_kmod_demo/parameters/cmd, dump 0, reset 0, rmmod demo/lib 0; 7 boots all reached G32_DONE. gcov-4.7 -b -c on run 5, rc 0:

| | A (6 cmds) | B (reset, "enqueue 1", unload) |
|---|---|---|
| demo_cmd_set / demo_apply / demo_parse | 6 / 6 / 6 | 1 / 1 / 1 |
| demo_enqueue / demo_drain / demo_init / demo_exit | 3 / 1 / 1 / 0 | 1 / 1 / 0 / 1 |
| lines policy / parse / main | 52.83 / 83.33 / 69.23 % | 43.40 / 46.67 / 56.41 % |

Matches what the workload implies. Outputs in `m2/res32-A`, `m2/res32-B`.

## IMPORTANT: the /dev/kmsg workaround truncates gcda dumps (earlier spike results affected)
Run 1 (`logs/serial-cov32-1.log`): gcov-4.7 died on demo_main (`*** buffer overflow detected ***: gcov-4.7 terminated`; plain gcov SIGSEGV), decoded counters were garbage (`12901679104, 9604406215207551504, ...`). Cause: with stdout on /dev/kmsg, `od` writes 4 KB blocks; write_kmsg hands each to `printk("%s")`, whose `static char printk_buf[1024]` (kernel/printk.c:534 in 2.6.16, :673 in 2.6.25) truncates. Bytes vanish mid-line (`... 00 00 0 00 00 ...`). Fix: `od ... | while read l; do echo "$l"; done` plus in-guest md5sum; runs 5-7 decoded md5-identical files (336/644/628 B). The earlier spike's extracted files are truncated the same way: `pg-2.6.16.62/demo/*.gcda` 334/324/600 B, `pg-2.6.25.20/demo/*.gcda` 334/268/576 B (334 is not a multiple of 4). Treat `results/` counts as unreliable. Not a library defect.

## Hangs / oops
None: 0 hangs, 0 oopses over ~10 x86_64 2.6.16 network boots (several minutes of telnet/ssh/otto each), 1 2.6.25 network boot, 1 i386 hello boot, 7 i386 kmodcov boots. All script output went via /dev/kmsg and dropbear ran without -E, so this round does not test whether the serial-write stop reproduces.

## Disk
3.8 GB free at start, 4.0 GB at end (another session freed space). New files about 150 MB. Docker `alpine:3.5` (amd64) pulled; nothing deleted.
