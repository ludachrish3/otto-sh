# otto Zephyr test-bed configuration

Stock Zephyr samples with otto's Kconfig + devicetree overlays layered on,
used to validate otto's `EmbeddedHost` support against real RTOS targets. Four
guests build `samples/subsys/shell/shell_module` for `qemu_x86`; three build
for the ARM `mps2_an385`, two of those from `samples/subsys/llext/shell_loader`.

**The samples stay stock** — otto ships no `main.c` and patches no sample.
What this directory adds beyond configuration is limited to two deliberate,
Kconfig-gated out-of-tree modules: `snmp_agent/` (monitoring channel for the
x86 beds) and `ext_svc/` (base-owned service-thread helper for LLEXT
extensions on the ARM cov beds; see its README for what it deliberately does
NOT include). Any sentinel/marker behavior otto relies on comes from what the
stock Zephyr shell already does.

## Layout

```text
common/
    otto-overlay.conf       # always-on bits: shell, networking, runtime stats
    otto-overlay-v3_7.conf  # per-version supplements, applied when present
    otto-overlay-v4_4.conf
patches/
    <zver>-*.patch          # per-version Zephyr source patches (see its README)
configs/
    v3_7_fat_ram/           # x86: FAT on a RAM disk (the default for transfer tests)
        overlay.conf
        app.overlay
    v3_7_lfs/               # x86: LittleFS on the flash simulator
        overlay.conf
        app.overlay
    v2_7_fat_ram/           # x86: the 2.7 FAT bed
        overlay.conf
        app.overlay
    v4_4_lfs/               # x86: the 4.4 LittleFS bed
        overlay.conf
        app.overlay
    cov_an385/              # ARM: shared by both LLEXT bases
        overlay.conf
    v3_7_no_fs_arm/         # ARM: no filesystem at all — graceful-degradation target
        overlay.conf
    v3_7_no_fs/             # vestigial: the pre-ARM x86 no-fs config, no longer built
        overlay.conf
snmp_agent/                 # out-of-tree module registered on the x86 builds
ext_svc/                    # out-of-tree module registered on the ARM builds
```

`common/otto-overlay.conf` is the shared Kconfig overlay of the four x86 builds; the ARM
builds do not read it. Each x86 build also layers the supplement of its Zephyr version
(`common/otto-overlay-v3_7.conf`, `common/otto-overlay-v4_4.conf`; 2.7 has none), which is a
required input: its guest's overlay list in `scripts/bed/zephyr_guests.json` names it.
Per-filesystem deltas live in `configs/<dir>/overlay.conf` (FS Kconfig, per-instance IP) and
`configs/<dir>/app.overlay` (devicetree, when needed). Builds layer them via Zephyr's
`-DEXTRA_CONF_FILE="a;b"` semicolon list. A guest's unit id (which names its service and its
firmware file) is not always its configuration directory: the table below shows both.

## The configs and what they exercise

Four networked `qemu_x86` guests, each on its own TAP and /30:

| id             | otto host       | IP           | /30 subnet      | Filesystem                      | Why it exists                                                                                    |
|----------------|-----------------|--------------|-----------------|---------------------------------|--------------------------------------------------------------------------------------------------|
| `v3_7_fat_ram` | `zephyr37_fat`  | `192.0.2.1`  | `192.0.2.0/30`  | FAT on a 128 KiB RAM disk       | Default target for `EmbeddedFileTransfer`'s console `put`/`get` round-trip                       |
| `v3_7_lfs`     | `zephyr37_lfs`  | `192.0.2.5`  | `192.0.2.4/30`  | LittleFS on the flash simulator | Proves the console backend is FS-agnostic; LittleFS has different mount cost / on-disk semantics |
| `v2_7_fat_ram` | `zephyr27_fat`  | `192.0.2.13` | `192.0.2.12/30` | FAT on a RAM disk               | The oldest supported Zephyr; its shell predates `retval`                                         |
| `v4_4_lfs`     | `zephyr44_lfs`  | `192.0.2.29` | `192.0.2.28/30` | LittleFS on the flash simulator | The newest supported Zephyr, against the same FS as the 3.7 twin                                 |

Each of those is on its own /30 so the host VM's routing table holds a
distinct route per TAP. A shared `192.0.2.0/24` produced overlapping routes
and the kernel picked one, making the other instances unreachable from the
host.

Three ARM `mps2_an385` guests reach their console over a telnet port on the
hop instead. They have no TAP and no /30 — the address below is identity, not
a route:

| unit id     | config directory   | otto host        | Address      | Telnet | Sample         | Why it exists                                                          |
|-------------|--------------------|------------------|--------------|--------|----------------|------------------------------------------------------------------------|
| `no_fs_arm` | `v3_7_no_fs_arm`   | `zephyr37_nofs`  | `192.0.2.37` | `2325` | `shell_module` | `EmbeddedFileTransfer`'s graceful-degradation path against a real target |
| `cov`       | `cov_an385`        | `zephyr37_llext` | `192.0.2.33` | `2323` | `shell_loader` | LLEXT base for embedded coverage on 3.7                                |
| `cov44`     | `cov_an385`        | `zephyr44_llext` | `192.0.2.34` | `2324` | `shell_loader` | LLEXT base for embedded coverage on 4.4                                |

All seven run in the same `zephyr` Vagrant VM, each as its own
systemd-managed QEMU instance.

## How it fits

The `zephyr` Vagrant VM builds each config (`scripts/bed/guests/zephyr_build.sh`) and
runs each under QEMU as a `zephyr-qemu-<id>.service` systemd unit
(`scripts/bed/guests/zephyr.sh`). The guests and their addresses are rows of
`scripts/bed/zephyr_guests.json`. The
four x86 guests each get their own TAP (host side `192.0.2.{2,6,14,30}`,
Zephyr side `192.0.2.{1,5,13,29}`) and otto reaches their telnet shell at
`192.0.2.<n>:23`. The three ARM guests bridge their console to a telnet port
on the hop itself (`2323`/`2324`/`2325`). Either way otto SSH-hops through the
Ubuntu `zephyr` VM at `10.10.200.14`, which it knows as the host `test4`.

## Building

`scripts/bed/guests/zephyr_build.sh` builds the guests, in a group of four (`x86`) or three
(`arm`). It resets each Zephyr tree to its pinned release, applies the patches of `patches/`
and builds every guest of the group with the overlays and modules of this directory. The
images land in `~/firmware/<id>.elf`, with a checksum of each. A guest boots only from
there. The build is pristine, never incremental.

Run it through the VM's provisioners, from the host. Each command names the VM:

```bash
vagrant provision zephyr --provision-with zephyr-workspace       # build the four x86 guests
vagrant provision zephyr --provision-with zephyr-qemu            # start a guest whose image changed
vagrant provision zephyr --provision-with zephyr-qemu-cov-build  # build the three ARM guests
vagrant provision zephyr --provision-with zephyr-qemu-cov-unit   # start a guest whose image changed
```

A guest whose image did not change is not restarted. `west build` by hand into
`~/build/<id>` does not change what a guest runs, because its unit reads `~/firmware`.

## Changing the guests

Each list is in the order to do it. The table, `scripts/bed/zephyr_guests.json`, is read by
the build, the guest script, the dev VM's Ruby and `tests/project3/product/build.sh`, so a
change is made there once. Many of the other files below hold a literal that a test pins:
"run the pinned-literal tests" means running `tests/unit/scripts/test_zephyr_guests.py`,
`test_zephyr_build.py`, `test_zephyr_manifest.py`, `test_bed_provision.py`,
`test_lab_release_pins.py`, `tests/unit/test_conformance_bed.py` and
`tests/unit/labs/test_pinned_identities.py`; each failure names the literal to change. A step
marked "no test catches this" leaves a green suite and a broken bed if it is skipped.

Last, `vagrant provision zephyr` (one VM, named) builds what changed and restarts exactly the
guests whose image changed. The dev VM is the exception, below.

**Change an overlay, a patch or a module.**

1. Edit the file under `common/`, `configs/<dir>/`, `patches/`, `snmp_agent/` or `ext_svc/`.
   Every file of those is an input (the manifest, `zephyr_build.sh inputs`, hashes it, so
   `verify` refuses the old firmware) except the two READMEs and `configs/v3_7_no_fs/`
   (`_NOT_AN_INPUT` in `test_zephyr_manifest.py`).
2. A new overlay file goes into the `overlays` list of each guest that layers it, in the order
   it is layered. A listed file that is missing fails `test_every_listed_overlay_exists`;
   the whole-tree guard in `test_zephyr_manifest.py` fails for a file that no guest lists.
3. `test_the_listed_overlays_are_exactly_the_files_the_old_implicit_rule_picked` allows an x86
   guest only `common/otto-overlay.conf`, its version's supplement, and `overlay.conf` and
   `app.overlay` of its own directory, and an ARM guest only one `overlay.conf`. A file of
   any other name, listed as told, fails there until that test changes too.

**Add a guest.**

1. A row in `scripts/bed/zephyr_guests.json`: every field of the others (`read_table` refuses
   a missing field, an unknown version or group, and a repeated unit, TAP or port). For an x86
   guest the configuration directory is the unit id and `build_dir` is `build/<unit>`
   (`test_the_x86_build_dirs_are_named_for_their_units`).
2. Its overlays under `configs/<dir>/`, listed in the row.
3. Its element in the lab file `tests/_fixtures/lab_data/tech1/lab.jsonnet`: the element, and
   its id in the `embedded` lab's `resources`. Then the golden
   `tests/_fixtures/goldens/tech1_lab.json` rendered from it.
4. For an x86 guest, the unit table of `tests/integration/host/_hop_journal.py`.
5. `tests/conftest.py`, `_ZEPHYR_BACKEND_NE`: no test catches this. Without the guest's row no
   integration contract runs on it, and nothing fails. (The two LLEXT guests are not there on
   purpose; leave a guest out only for that reason.)
6. Record its shell transcript on the dev VM, after the guest is built and running:
   `make shell-transcripts`. Without one, the conformance vocabulary raises for the new
   element.
7. Run the pinned-literal tests; the counts of guests (`test_zephyr_manifest.py`,
   `test_zephyr_guests.py`), `_BUILT_AS`, `_PINNED_RESOURCES` and the ids in
   `test_pinned_identities.py`, the resource set in `tests/unit/scripts/test_bed_lease.py`, and
   its cell and the cell counts in `test_conformance_bed.py` each fail by name.
8. The guest tables of this file and of `docs/contributing.md`: no test catches this.

**Bump a Zephyr release** (a new tag within a version id, such as `v3.7.2` to `v3.7.3`).

1. `versions.<id>.tag` in the table: a release tag, never a branch.
2. The `<id>-*.patch` files of `patches/` for it: each must apply to the new tree, or the build
   stops at it.
3. `_ZEPHYR_KERNEL_VERSIONS` in `tests/conformance/_vocabulary.py` (the version `kernel
   version` prints). The lab file's `os_version` is `major.minor`, which the id already
   fixes, so it changes only when a version is added.
4. Run the pinned-literal tests: the tags in `_zephyr_build_harness.py` (`TAGS`) and
   `test_zephyr_build.py`, and `test_lab_release_pins.py`, each fail by name.
5. After the guests are rebuilt, record every guest's shell transcript again on the dev VM:
   `make shell-transcripts`. A bump always needs it: the recordings hold the answer to
   `kernel version`, and `test_each_zephyr_output_case_is_what_its_guest_sent` compares the
   vocabulary's new version with each of them.

**Bump an SDK.**

1. `versions.<id>.sdk` for each version that moves, and a row `sdks.<release>` with, for each of
   `linux-x86_64` and `linux-aarch64`, the `minimal` checksum: the line for
   `zephyr-sdk-<release>_<arch>_minimal.tar.xz` in the file `sha256.sum` of that release at
   `https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v<release>/sha256.sum`.
2. `groups.x86.qemu_sdk` is the SDK whose qemu runs the x86 guests: it takes the `hosttools`
   checksum too, and it must move when no x86 guest's version uses the old SDK any more
   (`read_table` refuses it).
3. The lab file's toolchain version for its guests, then the golden `tech1_lab.json`, which
   holds the SDKs' sysroots.
4. Run the pinned-literal tests: the SDK literals in `test_zephyr_guests.py` (the qemu SDK pin),
   `test_bed_provision.py` (the `dev-zephyr-sdk` loop) and `test_zephyr_build.py` each fail
   by name. The next build downloads the SDK next to the old one (they coexist) and holds it
   to the checksum.

**The dev VM follows neither bump.** Its own workspace `~/zephyrproject-<version>` and SDK
`~/zephyr-sdk-<sdk>` are what `tests/project3/product/build.sh` builds the coverage extension
against, and the build of the guests does not touch them. After an SDK bump the new SDK is not
there and the coverage product does not build; after a tag bump the extension is built from the
old tree and loaded into a base of the new one. No test catches this. Bringing them up to date
is the maintainer's decision and act, not a step of this list: some of what is on that VM
cannot be made again.

## Filesystem mount notes

- **`v3_7_fat_ram`**: a fresh RAM disk is unformatted; `CONFIG_*_MKFS`
  formats it on first mount. Mount once per boot before transferring with
  `fs mount fat /RAM:`, then `fs read` / `fs write` (and otto's `get` /
  `put`) operate under `/RAM:`.

- **`v3_7_lfs`**: the `zephyr,fstab` node in `app.overlay` has `automount;` so
  the FS is mounted at `/lfs` by the time the shell is up. No manual mount.

- **`v3_7_no_fs_arm`**: no `fs` shell command exists at all. otto's console
  backend detects this and returns a clear error rather than hanging.

## Build verification status (as of 2026-05-23)

The Kconfig and devicetree symbols used in `configs/v3_7_lfs/` and the
`zephyr,ram-disk` binding in `configs/v3_7_fat_ram/app.overlay` are the
expected set for Zephyr 3.7 LTS but **have not been build-verified end to
end**. If `west build` complains about an unknown symbol or binding, the fix
is local to the affected `overlay.conf` / `app.overlay` — none of the other
configs are affected.

## Thread stack sizes

The x86 telnet images (`v2_7_fat_ram`, `v3_7_fat_ram`, `v3_7_lfs`,
`v3_7_no_fs`, `v4_4_lfs`) set three options at the end of their
`overlay.conf`:

```
CONFIG_SHELL_STACK_SIZE=4096
CONFIG_SYSTEM_WORKQUEUE_STACK_SIZE=2048
CONFIG_HW_STACK_PROTECTION=y
```

With Zephyr's defaults (2048 and 1024 bytes, no guard) the telnet shell
thread used its whole stack on the bed's workload
([#1208](https://github.com/ludachrish3/otto-sh/issues/1208)). Measured on
2026-11-27 with `kernel stacks` (`kernel thread stacks` on 4.4):

| Guest | `shell_telnet` unused, of 2048 | `sysworkq` unused, of 1024 |
|---|---|---|
| `zephyr44_lfs` | 0 | 12 |
| `zephyr37_lfs` | 0 | 72 |
| `zephyr37_fat` | 28 | 72 |
| `zephyr27_fat` | 272 | 256 |

A stack grows downward. On the 4.4 image the linker placed the logging
thread's stack directly below the shell's with nothing between them, so the
shell's overrun overwrote the logging thread's saved registers and the guest
halted with a page fault in `logging`.
systemd restarted it each time (253 restarts by 2026-11-27), and otto's
retry of a failed open hid most of those from the bed lanes.

`CONFIG_HW_STACK_PROTECTION` puts a 4 KiB guard page below each stack
(`CONFIG_X86_STACK_PROTECTION=y` in all four built configs, and the stacks
are a page apart in each new image's symbol table). An overrun then hits the
guard page and raises a fatal error, where before it wrote into a
neighbour's stack. That fault has not been provoked on the bed, so what the
guest prints for it is not recorded here. The guard also rounds every stack
up to whole pages on 3.7 and 4.4, which is why `kernel stacks` reports
4096 for each of them there.

After the change, one full `make conformance-bed` run (1822 passed, 55
minutes of guest uptime) left every guest with 0 restarts and these peaks:

| Guest | `shell_telnet` used, of 4096 | `sysworkq` used |
|---|---|---|
| `zephyr44_lfs` | 2152 | 1016 |
| `zephyr37_lfs` | 2116 | 956 |
| `zephyr37_fat` | 2020 | 956 |
| `zephyr27_fat` | 1776 | 768 |

The 4.4 and 3.7 LittleFS peaks are above the old 2048 bytes, and the work
queue's are within a few bytes of its old 1024.

This is a defect of the image's configuration, not one of the Zephyr-side
bugs the next section keeps on purpose. The ARM serial-console image
(`v3_7_no_fs_arm`) is not changed: its shell thread had 1068 of 2048 bytes
unused after 15 days.

To check a guest, run `kernel stacks` on it (`kernel thread stacks` on 4.4)
and read the `unused` column. The count is a high-water mark since boot, and
0 means the thread has used its whole stack or more.

## Known guest defects (kept on purpose)

The 3.7 guests carry two Zephyr-side bugs that otto users with real 3.7
hardware can hit. They are **not** worked around on the bed: a flaky host is
the cheapest way to keep otto honest about the shapes it must survive. Read
from `subsys/shell/backends/shell_telnet.c` at `799e7a82` and verified by
packet capture on the hop, 2026-09-13.

- **A connection closing mid-send can kill the telnet backend for the guest's
  life.** If any close (FIN *or* RST) lands while `shell_telnet` still has
  queued output, its next `telnet_send` fails — `net_tcp_queue` returns
  `-ENOTCONN` for a socket no longer in `TCP_ESTABLISHED` — logging `Failed to
  send N, shutting down` and closing the client fd. A `net_socket_service`
  POLLERR for that same fd, already queued, then reads `SO_ERROR` on a closed
  fd (`Telnet socket N error (0)`), no longer matches the client slot, and
  drops into `telnet_restart_server()`. The rebind fails `EADDRINUSE (-112)` —
  the just-closed contexts still hold port 23 and the code sets no
  `SO_REUSEADDR` — and the backend is unregistered:
  `Telnet fatal error, failed to restart server`. When the rebind happens to
  succeed you get the other face: `Telnet shell backend initialized` followed
  by `Telnet client already connected` forever (#260). Either way the only
  recovery is `make qemu-restart` (or `systemctl restart
  zephyr-qemu-<id>.service` on the hop for one guest). The guest itself stays
  up: ICMP, SNMP `sysUpTime`, and the systemd unit all answer — only the
  console is gone. otto's part of this — releasing a console connection while
  the guest is still sending — is tracked as a tunnel-safe teardown in #324;
  the restart-path defects below are Zephyr's.

- **3.7's RST-to-SYN is malformed, so a dead console reads as a hang, not a
  refusal.** With no listener, the guest answers a SYN to port 23 with an RST
  whose ack equals the SYN's own ISS instead of ISS+1. A Linux client in
  SYN-SENT must drop that segment (RFC 793), so `connect()` retransmits until
  its timeout. The healthy 3.7 guests do the same on any closed port (`nc -z
  192.0.2.5 2323` times out); 4.4 refuses correctly. Consequence for every
  console probe: **silence is not evidence** — a passive `recv()` on a healthy
  3.7 guest also looks like silence, because 3.7 sends no unsolicited banner.
  Assert a real `~$` after writing CRLF, before and after anything that churns
  the console; and count journal signatures scoped to the unit invocation
  (`journalctl -u <unit> _SYSTEMD_INVOCATION_ID=<id>`), never `-b`, which
  counts every restart's `backend initialized`.

Diagnostic recipe for "is it dead or just held?": on the hop, `sudo tcpdump -S
-ni zeth-<id> 'tcp port 23'` around one `nc -z 192.0.2.<n> 23`. `[S.]` back
means alive and held or serving; `[R.]` with `ack == the SYN's seq` means the
backend is gone (restart it); nothing back at all means the guest's network
stack is down.
