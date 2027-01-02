# The kmodcov guests

`otto_kmodcov` is proven on kernels far older than any lab VM runs, 2.6.16, 2.6.25 and
2.6.32, and on newer ones from 3.13 to 6.17. A module built for one kernel loads only
into that kernel, so the proof needs a running kernel of each version. Twenty-eight small
QEMU guests behind `test1` are those kernels: the five 2.6 debug guests, and from 3.13 on each
guest with its `-gcov` twin, the same kernel built with the kernel's own gcov. Every
kernel also has a `-plain` build: versioned symbols and no debug options. Each
boots a pinned `bzImage` with a BusyBox initramfs, and otto reaches it through `test1` like the {doc}`BusyBox guests <busybox-bed>`.
Which image runs which tests is under [Plain and debug images](#plain-and-debug-images).

This page covers what the guests are, where they sit on `test1`, how long they live
and how they are provisioned. How the images are built and published is in
[Provisioning the kmodcov kernels](../../developing/kmodcov-provisioning.md).

## The guest set

| Guest | Kernel | QEMU | Guest address | TAP on `test1` | Console port |
| --- | --- | --- | --- | --- | --- |
| `kg2616-64` | 2.6.16.62, x86_64 | `qemu-system-x86_64` | 203.0.113.66 | `kgeth-1` (203.0.113.65) | 2460 |
| `kg2616-64-plain` | 2.6.16.62, x86_64 | `qemu-system-x86_64` | 203.0.113.194 | `kgeth-18` (203.0.113.193) | 2477 |
| `kg2616-32` | 2.6.16.62, i386 | `qemu-system-i386` | 203.0.113.70 | `kgeth-2` (203.0.113.69) | 2461 |
| `kg2616-32-plain` | 2.6.16.62, i386 | `qemu-system-i386` | 203.0.113.198 | `kgeth-19` (203.0.113.197) | 2478 |
| `kg2625-64` | 2.6.25.20, x86_64 | `qemu-system-x86_64` | 203.0.113.74 | `kgeth-3` (203.0.113.73) | 2462 |
| `kg2625-64-plain` | 2.6.25.20, x86_64 | `qemu-system-x86_64` | 203.0.113.202 | `kgeth-20` (203.0.113.201) | 2479 |
| `kg2625-32` | 2.6.25.20, i386 | `qemu-system-i386` | 203.0.113.78 | `kgeth-4` (203.0.113.77) | 2463 |
| `kg2625-32-plain` | 2.6.25.20, i386 | `qemu-system-i386` | 203.0.113.206 | `kgeth-21` (203.0.113.205) | 2480 |
| `kg2632-64` | 2.6.32.71, x86_64 | `qemu-system-x86_64` | 203.0.113.82 | `kgeth-5` (203.0.113.81) | 2464 |
| `kg2632-64-plain` | 2.6.32.71, x86_64 | `qemu-system-x86_64` | 203.0.113.210 | `kgeth-22` (203.0.113.209) | 2481 |
| `kg313-64` | 3.13.11, x86_64 | `qemu-system-x86_64` | 203.0.113.130 | `kgeth-6` (203.0.113.129) | 2465 |
| `kg313-64-gcov` | 3.13.11, x86_64 | `qemu-system-x86_64` | 203.0.113.134 | `kgeth-7` (203.0.113.133) | 2466 |
| `kg313-64-plain` | 3.13.11, x86_64 | `qemu-system-x86_64` | 203.0.113.214 | `kgeth-23` (203.0.113.213) | 2482 |
| `kg44-64` | 4.4.302, x86_64 | `qemu-system-x86_64` | 203.0.113.138 | `kgeth-8` (203.0.113.137) | 2467 |
| `kg44-64-gcov` | 4.4.302, x86_64 | `qemu-system-x86_64` | 203.0.113.142 | `kgeth-9` (203.0.113.141) | 2468 |
| `kg44-64-plain` | 4.4.302, x86_64 | `qemu-system-x86_64` | 203.0.113.218 | `kgeth-24` (203.0.113.217) | 2483 |
| `kg54-64` | 5.4.302, x86_64 | `qemu-system-x86_64` | 203.0.113.146 | `kgeth-10` (203.0.113.145) | 2469 |
| `kg54-64-gcov` | 5.4.302, x86_64 | `qemu-system-x86_64` | 203.0.113.150 | `kgeth-11` (203.0.113.149) | 2470 |
| `kg54-64-plain` | 5.4.302, x86_64 | `qemu-system-x86_64` | 203.0.113.222 | `kgeth-25` (203.0.113.221) | 2484 |
| `kg515-64` | 5.15.227, x86_64 | `qemu-system-x86_64` | 203.0.113.154 | `kgeth-12` (203.0.113.153) | 2471 |
| `kg515-64-gcov` | 5.15.227, x86_64 | `qemu-system-x86_64` | 203.0.113.158 | `kgeth-13` (203.0.113.157) | 2472 |
| `kg515-64-plain` | 5.15.227, x86_64 | `qemu-system-x86_64` | 203.0.113.226 | `kgeth-26` (203.0.113.225) | 2485 |
| `kg515-32` | 5.15.227, i386 | `qemu-system-i386` | 203.0.113.162 | `kgeth-14` (203.0.113.161) | 2473 |
| `kg515-32-gcov` | 5.15.227, i386 | `qemu-system-i386` | 203.0.113.166 | `kgeth-15` (203.0.113.165) | 2474 |
| `kg515-32-plain` | 5.15.227, i386 | `qemu-system-i386` | 203.0.113.230 | `kgeth-27` (203.0.113.229) | 2486 |
| `kg617-64` | 6.17.13, x86_64 | `qemu-system-x86_64` | 203.0.113.170 | `kgeth-16` (203.0.113.169) | 2475 |
| `kg617-64-gcov` | 6.17.13, x86_64 | `qemu-system-x86_64` | 203.0.113.174 | `kgeth-17` (203.0.113.173) | 2476 |
| `kg617-64-plain` | 6.17.13, x86_64 | `qemu-system-x86_64` | 203.0.113.234 | `kgeth-28` (203.0.113.233) | 2487 |

The lab host id is the guest id with `-qemu` added (`kg2616-64-qemu`). All twenty-eight are in
the lab `kmodcov` of `tech1` with `test1`, and in no other lab, so the host-contract conformance suite,
which crosses the `unix`, `busybox` and `embedded` labs, never reaches them. Each entry
declares `telnet`, `ssh` and `console`, the `shell` and `nc` transfers, `root`/`otto`, and
as its gcov the wrapper of the column its modules build in: the gcov 4.7 wrapper for the
2.6 guests, and for the newer ones the wrapper
[the guest-tree build columns](../../developing/kmodcov-provisioning.md#the-guest-tree-build-columns) names.

## Plain and debug images

A typical user's kernel has symbol versions and no debug options. The plain images are the
closest the bed has to such a kernel, so the conformance suite runs there. The debug
images came first and still carry the tests that need them: each debug base carries one
round trip of the library, and each `-gcov` twin carries the method tests.

Each kernel has up to three images, and each serves different tests:

| Image | Ids | What runs on it |
| --- | --- | --- |
| plain | `<base>-plain` | the module-method conformance suite, gcc and clang 21 cells, and four version controls per cell; the stability lane and two chaos scenarios |
| debug base | `kg2616-64`, ..., `kg617-64` | one short round trip of the library per guest, with the gcc of its build column; the stability lane and every chaos scenario |
| kernel gcov | `<base>-gcov` | the module-vs-kernel-method comparison, paired with the debug base |

The two lanes are `make kmodcov-nightly`, and both run with gcc or with clang 21. In short:

- **Stability:** hundreds of rounds of load, use and unload in one boot, each guest with its own
  number of rounds. Every round's counts must be the same and the kernel log clean. On a debug guest
  the memory the kernel lost must also be within the guest's allowance, after the loss of a control
  boot without the library is taken off. `kg313-64` has a longer boot of its own for the memory. On
  two of the guests without a leak detector, a module that leaks on purpose proves that the memory
  check sees a leak.
- **Chaos:** dumps and unloads during races, disk faults and failed allocations. Whether a full disk
  destroys a valid counter file is luck, so that scenario counts such files and demands none.

The rules and the numbers are under
[What `make kmodcov-nightly` proves](../../developing/kmodcov-provisioning.md#what-make-kmodcov-nightly-proves).
Everything in the table also runs every night on GitHub:
[the old kernels' jobs](../../contributing.md#the-old-kernels-jobs).

A plain image is the base kernel with the debugging options off: no `DEBUG_KERNEL`, no
debugfs, and no forced module loading. Module symbol versions are on
(`CONFIG_MODVERSIONS=y`), so every module the suite loads carries a version table and
the kernel checks it. The reference's
[Symbol versions](../../cli/cov/instrumenting/kmodcov-reference.md#symbol-versions) section
describes the loader on the 2.6 kernels. The four version controls load a module whose
versions are removed or wrong on purpose, and check what each kernel's loader was measured
to do with it: refuse it, taint the kernel, or, from 5.4, warn about a missing entry and
load the module.

The plain kernel command line adds nothing to the lab words (`console=ttyS0`, `panic=1`
and the address): no `pci=noacpi` and no `page_poison=1`. A plain image has no debugfs, so
the suite checks that `/proc/filesystems` does not list it. The plain 2.6.16 images have
no `/proc/sys`, so the suite cannot read the taint flags there and looks for the taint
in the kernel log instead.

The debug base images keep their debugging options and have no symbol versions. They
used to carry the conformance suite. Those matrix columns are retired: the
{ref}`compatibility matrix <kmodcov-matrix>` keeps their results with their dates and
shows them as `measured <date>, no longer run`. The 2.6.16 clearance note belongs to the
retired debug 2.6.16 columns only: their measured cells stand on it. The plain columns
stand on no note.

The three 5.15 i386 kernels (`kg515-32`, `kg515-32-gcov` and `kg515-32-plain`) are built
with `CONFIG_COMPAT_32BIT_TIME`. Their BusyBox 1.21.1 sleeps only through the system calls
that option provides: without it `sleep` returns at once, and `timeout -t`, which counts
seconds by sleeping, ends its command in milliseconds.

## Addresses and ports

The five 2.6 debug guests share `203.0.113.64/27`, the newer guests `203.0.113.128/26` and the
`-plain` guests `203.0.113.192/26`, each block cut into one /30 per guest; `test1`'s side of each
/30 is the lower address. The kernel takes its address from the command line
(`otto.ip=`, `otto.mask=`, `otto.gw=`), so one initramfs per word size serves every
guest of that size. The addresses are routable from `test1` and nowhere else.

The TAPs are not declared as `links` in the lab data, and `test1`'s entry does not list
them as interfaces. A declared link is what `otto link impair` acts on, and nothing
impairs these guests yet; declaring them would also add the TAPs to every lab `test1`
loads in, `unix` and `busybox` among them. otto reaches each guest through the hop.

Each guest's ttyS0 is a telnet listener on `127.0.0.1:<console port>` on `test1`, which
otto's `console` term dials through the hop. QEMU's telnet listener does not escape a
0xFF byte: a guest that writes `MARKA\377MARKB\377\377MARKC` to ttyS0 reaches the
listener as exactly those bytes, measured on a 2.6.32 and a 6.17 guest. Every guest runs
the same QEMU listener, so every entry declares `escapes_iac: false`. The QEMU monitor is
the socket `/run/kmodcov-guests/<id>.mon`.

On these guests the serial terminal is not used for logins or results, only read as the
kernel log; telnet and ssh are. On 2.6.16 under QEMU 7.0, a write to an idle serial
terminal stalls until the kernel next prints a message. On all three kernels, opening the
serial terminal can fail with `EINTR` after a killed child. The image smoke therefore
waits for telnet's `login:`, then proves both telnet and ssh.

The guests run `syslogd`, started before telnetd and dropbear accept logins. It writes to
`/tmp/messages` in tmpfs, rotated at 64 KB with one old copy kept. Without it, the line
`login` logs on every login goes to the console. On 2.6.16 that stalled serial terminal
fills up, and a later login blocks before its shell. The kernel log stays on the serial
console.

A host with no system logger and a serial console that has stopped sending shows this as
telnet logins that hang after the password once the console buffer is full, with any
telnet client, while ssh keeps working. These guests start `syslogd` so that the bed does
not trip over it, which means the bed never exercises that case.

The 32-bit guests run BusyBox 1.21.1, whose `login` prints `Password: ` and only then
discards pending input, so a password sent at once can be lost. otto waits briefly after
every password prompt it matches before it types the answer. The image smoke logs in
through otto's own telnet client, so it types the password the same way.

Every console byte is appended to `/var/log/kmodcov-guests/<id>.serial` on `test1`. The
file accumulates boots: before QEMU starts, each boot appends one marker line,

```text
=== kmodcov-guest <id> boot <YYYY-MM-DDTHH:MM:SSZ> ===
```

(the time in UTC), so one boot's console is the text from its marker to the next one.
Nothing rotates or truncates the file; it grows by every boot's console output until
someone removes it.

## Lifetime

A guest runs only while a test needs it. The systemd template `kmodcov-guest@.service`
starts one instance per guest (`kmodcov-guest@kg2625-64`), and nothing enables it, so no
guest boots with `test1` and none runs by default. A guest that panics or powers off
exits (`-no-reboot`, `panic=1`) and stays down: the unit does not restart it, so a
crash stays visible as a stopped unit and its console log. The template has no
`[Install]` section, so it cannot be enabled: `systemctl list-unit-files 'kmodcov-guest@*'`
lists it as `static`, not `disabled`, and `make vm-health` reports a guest whose unit is
not running with the status `STOPPED` and `on demand` beside it, without failing.
The two [module guests](../../contributing.md#the-module-guests) never run beside these on `test1`.

The machine is the one the images were proven with by the image build's smoke: two
CPUs as two sockets (2.6.16 brings up only one CPU of a two-core socket) and an e1000
NIC. ACPI stays on: `kg2632-64` calibrates its clock through it. The memory (256 MB
unless the entry says otherwise) and the kernel command line are the guest's values in
`scripts/kmodcov_guests/recipe.json`, and the fetch helper's `test1_run_sh` renders each
guest's `run.sh` from them, so the smoke and `test1` cannot drift apart. The accelerator and, on KVM,
the CPU are chosen when the guests are [installed](#provisioning).

## Measured on `test1`

These are times of the local bed, where the guests are emulated. On GitHub the guests run on KVM, so
these times do not hold there.

Measured on 2026-12-14 by `tests/e2e/cov/test_kmodcov_guest_access_e2e.py`, which boots
each guest through `tests/e2e/cov/_kmodcov_guests.py`. The clock starts on `test1` just
after `systemctl start` has returned, so QEMU is already forked, and stops at the guest's
telnet `login:`, polled about once a second (`reports/kmodcov-guests/boot-to-login.txt`).
A test gets the guest only once its ssh port accepts a connection too: the daemon makes its
host key at first start, and on 6.17 the port refuses for a second or more after the prompt
(measured 2026-12-19: prompt at 15.3 s, port open at 16.6 s). On the 5.15 and 6.17 guests the daemon then
greets each connection after 5.1 s, which an ssh client waits out. The boot times:

| Guest | Start to `login:`, over its measured boots |
| --- | --- |
| `kg2616-64` | 3.0 to 4.1 s (2 boots) |
| `kg2616-32` | 3.0 s (2 boots) |
| `kg2625-64` | 3.1 s (2 boots) |
| `kg2625-32` | 3.0 to 3.1 s (2 boots) |
| `kg2632-64` | 18.1 to 20.5 s (3 boots) |

The newer guests were measured the same way on 2026-12-19, two boots each, one guest
at a time (`reports/kmodcov-guests/access-samples/samples.txt`). All 24 boots reached
`login:`:

| Guest | Start to `login:`, over its two boots |
| --- | --- |
| `kg313-64` | 27.5 to 32.8 s |
| `kg313-64-gcov` | 28.6 to 31.6 s |
| `kg44-64` | 28.7 to 30.4 s |
| `kg44-64-gcov` | 25.7 to 28.7 s |
| `kg54-64` | 23.2 to 24.6 s |
| `kg54-64-gcov` | 23.4 to 23.6 s |
| `kg515-64` | 17.5 to 17.7 s |
| `kg515-64-gcov` | 17.9 s |
| `kg515-32` | 8.2 s |
| `kg515-32-gcov` | 8.2 s |
| `kg617-64` | 14.8 to 15.2 s |
| `kg617-64-gcov` | 14.9 to 15.1 s |

The plain guests' boots were not timed one by one. In the lane run of 2026-12-21 each
reached its login in a few seconds.

The slowest boot, 32.8 s, is well inside the suite's 120 s login budget
(`LOGIN_BUDGET_S` in `tests/e2e/cov/_kmodcov_guests.py`).

`test1` has 2.3 GB of memory. Each running guest took 60 to 110 MB of it, not its full
256 MB, since QEMU maps guest memory only as the guest touches it. With 1, 2 and 3
idle guests running at once, each read about 30 s after it was started, `free -m` on
`test1` reported 679, 619 and 509 MB available, against 758 MB with none, and every guest
answered on its telnet port. `test1` already had 526 MB in swap, and with three guests
36 MB was free. Three idle guests fit at once; the suite boots one at a time and has no
setting to boot more.

### One coverage cell, end to end

The cells below ran on the debug base images, before the plain images existed, so they
time the retired debug columns. On the plain images, measured on 2026-12-21 on the
development VM with the test bed: two plain cells, a 2.6.16 gcc cell and a 6.17 clang
cell, each with the conformance suite and the four version controls, took 300 s
together. The eleven debug round trips took 894 s, about 81 s a base. One full
`make kmodcov` run with every published guest, 752 tests, took 6136 s (1 h 42 min).

Measured on 2026-12-14 by `tests/e2e/cov/test_kmodcov_conformance_e2e.py`, one gcc 4.7
cell per guest (`reports/kmodcov-guests/cell-timings.txt`). The build of the library and
both consumers runs on the dev VM before the guest starts. The session runs from
`systemctl start` to the unit stopped: boot to the telnet `login:`, the four modules
pushed through `test1`, then the cell's thirteen tests, each loading, exercising, dumping
and fetching on its own. One of them is `otto test --cov` with its post-run fetch,
followed by `otto cov report`.

| Guest | Build on the dev VM | Start to `login:` | Modules pushed | `otto test --cov` and report | All thirteen tests | Stop | Session |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `kg2616-64` | 18.2 s | 3.7 s | 2.1 s | 8.1 s | 43.7 s | 0.3 s | 49.9 s |
| `kg2616-32` | 21.1 s | 3.9 s | 2.2 s | 8.2 s | 43.0 s | 0.3 s | 49.5 s |
| `kg2625-64` | 24.1 s | 3.8 s | 2.2 s | 8.6 s | 46.0 s | 0.3 s | 52.3 s |
| `kg2625-32` | 26.1 s | 3.9 s | 2.2 s | 8.6 s | 44.8 s | 0.3 s | 51.2 s |
| `kg2632-64` | 28.6 s | 18.8 s | 2.0 s | 9.0 s | 45.5 s | 0.3 s | 66.7 s |

Each row is one passing session of its guest, run alone. Adding the columns for one
coverage pass alone (start to `login:`, push, `otto test --cov` and the report, stop)
gives about 14 to 15 s on a 2.6.16 or 2.6.25 guest and about 30 s on `kg2632-64`, plus
the build; that sum was not measured as a run of its own.

On the newer guests each cell is one pytest session, measured on 2026-12-19, with the
gcc of the guest's build column through kbuild and with clang 21 without it. Every
session passed all thirteen tests. The setup is the first test's setup as pytest
reports it: the builds on the dev VM and the boot (and, for `kg617-64`, staging its
build tree); the log does not split it further.

| Guest | gcc session (setup) | clang session (setup) |
| --- | --- | --- |
| `kg313-64` | 120 s (68 s) | 100 s (54 s) |
| `kg44-64` | 228 s (108 s) | 185 s (76 s) |
| `kg54-64` | 239 s (123 s) | 183 s (79 s) |
| `kg515-64` | 216 s (86 s) | 184 s (66 s) |
| `kg515-32` | 109 s (60 s) | 88 s (46 s) |
| `kg617-64` | 217 s (95 s) | 186 s (77 s) |

The twelve sessions add up to about 34 minutes.

### Both coverage methods, one twin at a time

Each `-gcov` twin runs one session: the module method on its base guest first, then
the demo rebuilt for the kernel's gcov and the kernel method on the twin, each guest
booted in turn and driven through the same phases by `otto test --cov`, and then the
two stores compared. Measured on 2026-12-19, every pair passed with no difference outside the
declared method exceptions:

| Twin | Session |
| --- | --- |
| `kg313-64-gcov` | 147 s |
| `kg44-64-gcov` | 237 s |
| `kg54-64-gcov` | 249 s |
| `kg515-64-gcov` | 200 s |
| `kg515-32-gcov` | 119 s |
| `kg617-64-gcov` | 203 s |

The six pairs add up to about 19 minutes. Almost all of each session is the setup:
both builds, both boots, and the `otto test --cov` runs with their reports; the
comparison itself takes under 0.01 s.

The long attribution runs, many boots per guest to attribute any kernel warning or
leak to the library or to the kernel, have not been run on the 3.13 to 6.17 guests.

## On `test1`

| Path | What it holds |
| --- | --- |
| `/home/vagrant/kmodcov-guests/<id>/bzImage`, `initramfs` | the guest's kernel and initramfs, copied from the verified fetch |
| `/home/vagrant/kmodcov-guests/<id>/run.sh` | the QEMU command line the unit runs |
| `/home/vagrant/kmodcov-guests/<id>/tap.env` | the TAP and `test1` address the unit's start step reads |
| `/usr/local/sbin/kmodcov-guest-tap` | adds a TAP if it is absent and sets `test1`'s address on it |
| `/var/log/kmodcov-guests/<id>.serial` | the console log |

## Provisioning

The guest script `scripts/bed/guests/kmodcov.sh` installs the guests. The Vagrantfile's
`kmodcov-guests` provisioner, part of the `test1` define, runs it on the VM:

```bash
vagrant provision test1 --provision-with kmodcov-guests
```

The `test1` container of [the bed on GitHub](../../contributing.md#the-bed-on-github) runs the same
script when it boots. There the guests run on KVM (`BED_ACCEL=kvm`) with a fixed CPU,
`qemu32,vendor=GenuineIntel` for the i386 guests and `qemu64,vendor=AuthenticAMD` for the others,
and the install fails, naming `/dev/kvm`, when KVM cannot be used. On the VM they are
emulated.

It installs QEMU only when the package `qemu-system-x86` is missing, never
upgrades it, and suspends `needrestart`: `test1` also runs the
{doc}`BusyBox guests <busybox-bed>`, and an upgrade of the QEMU packages had `needrestart`
restart them.

It fetches each image through `tests/_fixtures/kmodcov_guests.py`, which reads its
sha256 from `tests/_fixtures/kmodcov_guest_pins.json` and refuses any other bytes. In a container
that was given [its kernel's files](../../contributing.md#the-guests-downloads) it takes them from
there, by the same check, and downloads none. A
re-run downloads only a file whose hash is not the pin, replaces a copy only when it
differs (written beside it under a temporary name, then renamed), adds only missing
TAPs (and refuses a device of a TAP's name that is not a tap owned by `vagrant`), writes
the unit and reloads systemd. It enables and starts no guest: the script's `start` checks that
every guest is installed, for the accelerator asked for, and makes the TAPs. The suite refuses to start a
guest whose installed kernel image or initramfs is not the one its own checkout pins.

These checks have three limits. The suite hashes both files before the start and again after
the login, so it cannot see one that was replaced and put back between the two. A module
build tree is checked before a build uses it, so one that a provisioning run by hand replaces
after that is not detected. A lane that stages its build trees clears the trees it asked the
script for, so a tree that a run by hand prepared in that moment is cleared with them.
Procedure excludes all three cases, the code does not: provision `test1` and the build trees
by hand only as an announced change of the bed, with no suite running.

The guest table lives twice, in the fetch helper (`TEST1_NETS`), which the script asks for it, and
in `tests/_fixtures/lab_data/tech1/lab.jsonnet`;
`tests/unit/host/test_kmodcov_guest_lab_entries.py` holds the two equal.

### Without `vagrant`

The script is plain shell. Where `vagrant` is not at hand, run its two verbs as root on
`test1`, from the checkout as `test1` mounts it. Copy that checkout whole, with the two commands under
[Files required at provision time](../../contributing.md#files-required-at-provision-time), and never
only the files that look needed:

```bash
sudo bash /vagrant/scripts/bed/guests/kmodcov.sh install
sudo bash /vagrant/scripts/bed/guests/kmodcov.sh start
```

The script is idempotent, so running it again changes nothing that is already right.
