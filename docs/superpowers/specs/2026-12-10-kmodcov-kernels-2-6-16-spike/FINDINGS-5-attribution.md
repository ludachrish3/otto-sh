2.6.16 cells: CLEARED TO RUN and PASSING (on 2026-12-14 the conformance suite passed 13 of 13 on each 2.6.16 cell, kg2616-64 and kg2616-32, built by gcc 4.7 through kbuild and by clang 21 without kbuild, in the ten-cell session of 15:13Z and in the `make kmodcov` lane of 15:53Z). The stop is the 2.6.16 serial transmit stall, a documented gap: results are read over telnet and ssh. The lost end markers are the test script's shell being interrupted while opening the serial port after a child exits; no otto module is involved and reaping the child first gives 0 in 5000. The `cov_dir` leak on 2.6.32 is fixed (0 objects after the fix). Open: under stress the lockdep tables fill on 2.6.25 and 2.6.32 after about 220 and 288 rounds, with no lock-order report; on 2.6.32 the leak detector flagged one or two objects in 2 of 12 stress boots that were gone when read, origin unknown.

# Attribution runs for the 2.6.16 stop, and lock, layout and stress checks on five debug guests

Date: 2026-12-12. Host: the aarch64 dev VM, with the guests under TCG emulation (zephyr-sdk 0.16.8
`qemu-system-x86_64` / `qemu-system-i386`), one emulator at a time. Working files:
`/home/vagrant/build/kmodcov-old-kernels-spike/m5/` (`tools/`, `runs/<guest>/<set>/boot-NN.log`, a `.json` per boot,
`reeval-all.txt`, `stress-table.txt`, `eval-sample.txt`, `overlap.txt`).

**Correction, 2026-12-13.** Both unexplained failures in this document have since been investigated on the same
guests. Their evidence is under `/home/vagrant/build/kmodcov-old-kernels-spike/m8/`. The sections "The lost end
markers", "The spike's stop", "Still inferred or unexplained" and "Consequences for the guest cells" give the current
findings.

**Verdict line changed, 2026-12-14, by the project owner's ruling.** Until then it read:

> 2.6.16 cells: BLOCKED (the rule needs 0 stops on every guest and no lock, memory or leak report: the 2.6.16 guests had 0 stops in 301 boots, but 2.6.25 and 2.6.32 lost end markers to an EINTR on opening /dev/ttyS0; under stress the lockdep tables filled on 2.6.25 and 2.6.32, counted as a failure beyond the literal pattern, which does not match it; and on 2.6.32 every consumer load leaks its cov_dir string, 600 of 600 loads per stress boot by the guest's own count)

What the ruling settles and leaves:
- The 2.6.16 and 2.6.25 cells may run. None is marked passing until it has run on the guests.
- The stress lane runs at most 150 rounds per boot, so lockdep stays active for the whole of each boot instead of
  switching itself off when its tables fill.
- The 2.6.32 stress cell stays unmarked until the leak detector's transient suspects are attributed. That is deferred
  work, not an explanation.

Two statements of the old line were already superseded by the findings below:
- "the 2.6.16 guests had 0 stops in 301 boots" counts end markers by this harness's rule. It does not mean serial
  output worked: the 2.6.16 guests were stalling on every idle serial write in these runs too, and kernel log lines
  hid it.
- It names the EINTR only for 2.6.25 and 2.6.32. 2.6.16 is not free of it; 0 in 301 is consistent with chance at the
  2.6.16 rate.

Statements replaced in this document:
- the spike's stop was "observed once", with "no rate" (it was seen 9 times in a row);
- the spike's stop was "not reproduced and not attributed" (it is now reproduced and explained);
- "the mechanism is open" for the EINTR (it is now established);
- "the EINTR failure is an unlikely explanation" for the spike's stop (the spike's stop has its own, different
  mechanism);
- 2 CPUs and a different init as the reason the published 2.6.16 guests did not stop (the CPU count does not
  prevent the stall);
- 0 of 301 as evidence about the EINTR on 2.6.16.

## What the verdict does and does not say

- On the two 2.6.16 guests, 0 of 301 boots stopped by this harness's rule (end marker present at the timeout): sets
  (a)-(d), both stress runs and one amplification boot.
  Two earlier harness trial boots on kg2616-64 (one set (a), one set (d)) are not counted; both reached the end marker.
  None printed a lock or memory report. That includes the library-only and library-plus-demo sets.
  These guests have no lockdep (it arrived in 2.6.18) and no kmemleak, though, so lock and leak coverage there is
  partial (see "What checked locking on 2.6.16").
  - "Did not stop" is not "worked normally". Every idle write to `/dev/ttyS0` on these guests stalls until the next
    kernel log line (see "The spike's stop"). The 5 s heartbeat, module messages and the halt line carried the
    output out. The end marker after `kill $HB` arrived only because the halt path prints.
  - 0 of 301 EINTR stops on 2.6.16 is consistent with chance at the measured 2.6.16 rate (see "The lost end
    markers").
- The first spike's stop is now **explained**. It is a QEMU 7.0 16550 model plus 2.6.16 8250 driver interaction that
  stalls serial tty output until the next kernel log line. It needs no otto module (see "The spike's stop").
- The BLOCKED line comes from the rule, which covers every guest. Three things trip it:
  - end markers lost on 2.6.25 and 2.6.32;
  - the lockdep tables filling up under stress (counted as a failure beyond the literal pattern, which does not
    match `BUG: MAX_…_ENTRIES too low!`);
  - a real leak through the library header's `cov_dir` parameter on 2.6.32.
- None of the three is a lock-order or layout fault in the library.
  - The lost end markers need no otto code: they also happened with no module loaded and with a control module.
  - The lockdep table filling was seen only with the otto modules. The control module did not fill it in 300 loads.
    By the source reading below, any module reloaded often enough would fill it eventually, and the otto modules
    fill it about five times faster per load.

## Images

All 24 assets in `kmodcov-guests-out/` matched `tests/_fixtures/kmodcov_guest_pins.json` (sha256), and the boots used:

| file | sha256 |
|---|---|
| kg2616-64.bzImage | c718e808e87f57a134a8aecbbe659dca7b38084c9b281292a42eb6801893d4cf |
| kg2616-32.bzImage | 49f396cd94742274144a98af65dfe6bcc8a3e5143eadcf78ba9e3c00f66f01e1 |
| kg2625-64.bzImage | be053313521a5eb7bdec4a69aa4a489e358933f0975dc01fbf89b855d0e77406 |
| kg2625-32.bzImage | 38b6af0b0e3f3f92cfe7210e3a914a9efbc3652ec3bd75770ae9941a3dd5dc98 |
| kg2632-64.bzImage | 94d557ba63c23d311b3835f782c6ad9bf2e51a3123c57a657fe832846b99ceb2 |
| initramfs-64.cpio.gz | e3a14341f0e4d87a4eb9a49a929fbf37c7a1d3e389f5764f68ab393ac194e85d |
| initramfs-32.cpio.gz | 80f28f86e339319824b1053c9d936e45046d56dc658ae7152f7ee39aaf2a7562 |

Every image is debug, SMP and preemptible, and boots with `-smp 2,sockets=2,cores=1,threads=1 -m 256` and an e1000
NIC (the build script's `MACHINE_OPTIONS` and `GUEST_NIC`). The command line is the smoke's:
`console=ttyS0 panic=1 otto.ip=… otto.host=<id>`.

The modules were built with gcc 4.7.3 in `otto-kmodcov-kernel:2.6.32` against each guest's published build tree:
the shipped library (`src/otto/kmodcov/build.sh`), the demo and demo2 (`tests/project5/kmod`), and a hello module.
Before 2.6.26 the build copies `Module.symvers` beside the demos; on 2.6.16 the demos carry no `depends`.

## Harness

- **Injection.** `tools/attrib <guest> <set> <from> <to>` appends a second newc cpio after the published initramfs,
  which is never rebuilt. The added cpio holds the stock `etc/inittab` plus one `::once:` line, the per-set script
  (`tools/guest-script.sh`) and the modules. `tools/runset` refuses to start while MemAvailable < 1500 MB or while a
  qemu is alive.
- **Two output channels.**
  - Progress and results: written to `/dev/ttyS0` as `AT …` lines, with the end marker `AT_END_MARK`.
  - A heartbeat: written to `/dev/kmsg` every 5 s as `AK_HB n step=<step> <ttyS0 tx/rx>`. It goes out through the
    kernel's polled console.
  - Every set runs the same heartbeat, (a) included, so the sets differ only in module activity.
  - A boot shorter than 5 s can end before the first beat. For such boots the heartbeat is no liveness channel.
    Zero-heartbeat boots per set are listed below.
- **Stop.** A boot is a stop if the end marker is missing at TMO=180 s, or 3600 s for stress. A guest that prints
  its halt line and then nothing more for 60 s is treated as a stop at that point, not at TMO. That is why the
  kg2625-64 (a) stop boots ended at 63 s, with qemu still running when the harness captured and stopped it. Before qemu is killed,
  the harness takes three monitor samples 2 s apart (`info cpus`, then `cpu 0` / `cpu 1` + `info registers`). It then
  waits 12 s for heartbeats and, for the first three stops per guest, takes `pmemsave 0 0x10000000`.
- **Classes.**
  - kernel hung: RIP not moving and no heartbeat;
  - alive-but-silent: heartbeat continues, ttyS0 result missing;
  - crashed: oops or panic text;
  - halted, end marker lost: guest halted or powered off without the marker;
  - killed by host: qemu exited on a signal we did not send;
  - harness fault.
- **Pass.** The end marker is present, every `AT RC` is 0, and no lock, memory or oops pattern appears. In addition:
  - (d): at least 4 `.gcda`, each with a non-zero size that is a multiple of 4;
  - stress: `rounds=300 bad=0 bgbad=0`, 0 otto modules left, and an empty kmemleak where it exists;
  - stress run 2: also all 11,100 steps ok, 0 background errors, and 300 background rounds.
- **Item 2's sysrq task dump was not possible.** All five images have `# CONFIG_MAGIC_SYSRQ is not set`, read from
  the published `kmodcov-guests-out/<id>-config` files, which match their pins. The same files are the source of the
  debug options quoted below. The images were kept exactly as pinned. Register and cpu samples plus a memory image replace it.
  - What a `pmemsave` image can give with `System.map` alone: symbol and offset for every sampled RIP, and the raw
    bytes of any kernel object whose address is known.
  - What it cannot give: there is no vmlinux and no gdb, so no type information, no task-list walk and no stack unwind.
  - No stop needed one: every stop was a guest that had halted. The two memory images that were attempted, on
    kg2625-64 (a) boots 5 and 8, failed. The monitor rejected the unquoted path (`invalid char 'h' in expression`).
    The harness was fixed afterwards, but those two boots kept only registers.
- **Re-evaluation.** `tools/reeval` re-reads every log with one parser, and all tables here come from it. Two
  corrections were made against the live harness:
  - A return code is read as `name=digits`. In kg2616-64 (c) boot 28 the kernel printed
    `e1000: … Link is Up` straight after `AT RC insmod_lib=0`, and the live parser read `0e1000:` as a failure.
    That boot is listed as a harness fault, with no guest error.
  - kmemleak's two start-up lines on every 2.6.32 boot are excluded: `Kernel memory leak detector initialized` and
    `Automatic memory scanning thread started`. With the literal pattern (`kmemleak` anywhere), all 80 kg2632-64
    item-1 boots fail. With those two lines excluded, 2 fail (the two EINTR stops). Every other kmemleak line still
    counts, and so do heartbeat lines naming the `kmemleak_scan` step.

## Item 1: sets (a)-(d)

Each cell gives stops/boots, then in brackets the boots not passing and the boots with zero heartbeats.

| guest | (a) no modules | (b) hello | (c) library | (d) library + demo + demo2, full cycle |
|---|---|---|---|---|
| kg2616-64 | 0/50 (0; 13) | 0/50 (0; 2) | 0/50 (0; 3) | 0/50 (0; 0) |
| kg2616-32 | 0/20 (0; 3) | 0/20 (0; 1) | 0/20 (0; 1) | 0/20 (0; 0) |
| kg2625-64 | **2/60** (2; 11) | 0/20 (0; 0) | 0/20 (0; 0) | 0/20 (0; 0) |
| kg2625-32 | 0/20 (0; 4) | 0/20 (0; 0) | 0/20 (0; 0) | 0/20 (0; 0) |
| kg2632-64 | 0/20 (0; 4) | **1/20** (1; 0) | 0/20 (0; 0) | **1/20** (1; 0) |

- kg2625-64 (a) has 60 boots: the planned 20, plus 40 interleaved with the EINTR test below.
- Every stop is the same class: **halted, end marker lost: open of /dev/ttyS0 failed EINTR**. The stops are
  kg2625-64 (a) boots 5 and 8, kg2632-64 (b) boot 16 and kg2632-64 (d) boot 6.
- In each of them the log runs to `AT END`, then shows `/etc/attrib.sh: line N: can't create /dev/ttyS0: Interrupted
  system call`, then `System halted.` / `Power down.`. N is the end-marker write that follows `kill $HB`.
- No guest hung, crashed or stayed alive-but-silent in any set, by the class definitions above. The 2.6.16 guests
  were still stalling on serial output (see "The 301 attribution boots were stalling too").
- Counts in (d): `tools/eval-d` extracted the dumped `.gcda` and checked each against the md5 the guest printed. Then
  `gcov-4.7 -b -c` ran on boots 01, 10 and 20 of every guest, 15 boots in all.
  - Every one gave first phase enqueue 3, drain 1, apply 6, init 1, exit 0, and after reset 1 / 1 / 1 / 0 / 1.
  - Enqueue is `demo_policy.c:51` and drain `:75`. Apply, init and exit are read from gcov's "function … called N"
    lines, because in the shipped `demo_main.c` line 54 is a case label and the older line numbers no longer apply.
  - All 7 md5s matched in every boot evaluated.
  - On the 2.6.16 guests every `.gcda` size is a multiple of 4: 336, 372, 712, 324 B, across all (d) boots.

## Item 3: lock and memory reports

Every log was scanned for `possible recursive|inconsistent lock|BUG: sleeping|Slab corruption|kmemleak` plus
oops, `BUG:`, `WARNING: at`, `Call Trace`, `soft lockup` and `INFO: task … blocked`.

- **Lock-order and sleeping reports: none**, on any guest, in any set.
- **Lockdep table exhausted** (its own class, counted as a failure). It appears only in stress, and never in sets
  (a)-(d):
  - 2.6.25: `BUG: MAX_LOCKDEP_ENTRIES too low!` / `turning off the locking correctness validator.`
  - 2.6.32: `BUG: MAX_STACK_TRACE_ENTRIES too low!` / `turning off the locking correctness validator.`, followed by
    `Call Trace: save_trace+0xc7/0xd0 …`.
  - The literal pattern does not match these lines. They are counted as failures because they say lock validation
  stopped.
  - **Rounds after that line ran with no lock validation.** The round it appeared in, per stress boot:
    - kg2625-64: 222, 220, 220, 218, 224
    - kg2625-32: 222, 220, 223, 225, 223
    - kg2632-64: 289, 288, 289, 287, 289
- **Leak**: see its own heading below.

### Why the lockdep tables fill, and what the library adds

- **Source, linux-2.6.25.20.** `kernel/lockdep.c:821` `alloc_list_entry()` returns
  `list_entries + nr_list_entries++` and prints `BUG: MAX_LOCKDEP_ENTRIES too low!` at `MAX_LOCKDEP_ENTRIES`, which
  is 8192 (`kernel/lockdep_internals.h:18`). `zap_class()` (`kernel/lockdep.c:2915`), called from
  `lockdep_free_key_range()` at module unload, only `list_del_rcu`s the entries and never lowers `nr_list_entries`.
  So every load of a module that takes locks spends table space for good. `/proc/lockdep_stats`'s
  "direct dependencies" line is `nr_list_entries` (`kernel/lockdep_proc.c:271`).
- **Source, linux-2.6.32.71.** The table that filled is a different one. `save_trace()` (`kernel/lockdep.c:365-393`)
  appends to `stack_trace[]` through `nr_stack_trace_entries`, and prints `BUG: MAX_STACK_TRACE_ENTRIES too low!` at
  `MAX_STACK_TRACE_ENTRIES`, which is 262144 (`kernel/lockdep_internals.h:68`). The only write to that counter in the
  file is the `+=` at line 387, so it is not lowered at unload either. `MAX_LOCKDEP_ENTRIES` is 16384 there (line 57).
  This table was **not measured**: the readings below do not include its counter, and no otto boot on 2.6.32 read
  `/proc/lockdep_stats`.
- **Measurement on kg2625-64.** `/proc/lockdep_stats` was read before the loop, every 50 cycles and after, in a
  control and in one otto stress boot:

| boot | per cycle | direct dependencies (before → 100 → 200 → 300) | per module load, steady | lock classes per load |
|---|---|---|---|---|
| control `lockctl`: no otto code, one mutex, one sysfs file, one debugfs file, all written each cycle | 1 load | 756 → 1100 → 1308 → 1514 | 2.1 | 1.0 |
| otto stress round: library + demo + demo2, dumps, resets, exercise | 3 loads | 742 → 4198 → 7456 → 8192 (full between 200 and 250) | 10.9 | 1.0 |
| control `lockctl` on kg2632-64 (direct-dependency cap 16384; not the table that filled on 2.6.32) | 1 load | 1358 → 1704 → 1906 → 2136 | 2.2 | 1.0 |

- **Reading.** Classes grow at one per load in both. Dependencies grow about five times faster per module load with
  the library and demos, so this is **not** "in line with the control".
  - The comparison rests on kg2625-64 only, one boot per arm.
  - At 2.1 per load the control would need about 3,500 loads to fill the 8192 table. It ended at 1514 after 300, so
    the control never showed exhaustion. That any reloaded module fills it eventually is a reading of the source, not
    a measurement.
- **The probable source of the extra dependencies,** an inference not taken apart further: the library writes
  `.gcda` files from the kernel (VFS open, write and close) while holding its own lock, under a sysfs `store` and at
  unload. Every reload creates new classes for the module-static locks (`kmodcov_lock`, the demo's `demo_lock`).
  Each class then links afresh to the filesystem and sysfs locks it is taken with.
- **Consequence.** On 2.6.25 the lock checker covers only about 220 of 300 stress rounds; on 2.6.32 about 288. A
  shorter cycle count, or fewer reloads per boot, would keep lockdep on for the whole run.

### What checked locking on 2.6.16

2.6.16 has no lockdep; it arrived in 2.6.18. The 2.6.16 stress runs therefore had **no lock-dependency validation at
all**. What the 2.6.16 configs do set, in both kg2616-64 and kg2616-32: `DEBUG_MUTEXES`, `DEBUG_SPINLOCK`,
`DEBUG_SPINLOCK_SLEEP`, `DEBUG_SLAB`, `DEBUG_VM` and `DETECT_SOFTLOCKUP`. Those catch misuse of one lock (wrong owner,
double unlock, sleeping in atomic), slab corruption and soft lockups. They do not catch an order inversion that never
deadlocks. None of them reported anything in 301 boots.

## Item 4: stress

Every round of a 300-round boot does the following:
1. load the library, the demo and demo2;
2. exercise them through the demo's debugfs `ctl` (checking `err=0` after each command) and demo2's `tick`;
3. while (2) runs, a background loop issues `dump` and `reset` on both consumers;
4. do a foreground dump and check every `.gcda` size;
5. reset, exercise again, and unload all three.

| guest | run | boots | stops | rounds | steps ok | bg ops / boot | rounds without bg ops | rounds/s | modules left | kmemleak (forced double scan) |
|---|---|---|---|---|---|---|---|---|---|---|
| kg2616-64 | 1 (background activity not counted) | 5 | 0 | 300 ×5 | not counted | not counted | not counted | not measured | 0 / 0 | not available |
| kg2616-32 | 1 (background activity not counted) | 5 | 0 | 300 ×5 | not counted | not counted | not counted | not measured | 0 / 0 | not available |
| kg2616-64 | 2 | 5 | 0 | 300 ×5 | 11100 ×5 | 18804–24248 | 0 | 8.1–9.1 | 0 / 0 | not available |
| kg2616-32 | 2 | 5 | 0 | 300 ×5 | 11100 ×5 | 13988–30076 | 0 | 8.8–11.1 | 0 / 0 | not available |
| kg2625-64 | 2 | 5 | 0 (5 fail: lockdep) | 300 ×5 | 11100 ×5 | 8336–13800 | 0 | 4.3–4.8 | 0 / 0 | not available |
| kg2625-32 | 2 | 5 | 0 (5 fail: lockdep) | 300 ×5 | 11100 ×5 | 10264–18128 | 0 | 4.0–5.3 | 0 / 0 | not available |
| kg2632-64 | 2 | 5 | 0 (5 fail: leak, lockdep) | 300 ×5 | 11100 ×5 | 28084–31060 | 0 in 4 boots, 1 in boot 3 | 3.1–3.7 | 0 / 0 | 599, 599, 595, 599, 599 objects |

- "Modules left" is `ls /sys/module | grep -c otto` / `grep -c otto /proc/modules` after the last round.
- **Run 1.** The background loop counted only its errors, so run 1 does not show that dumps and resets overlapped the
  exercise.
- **Run 2.**
  - The loop counts every operation, per round.
  - It overlapped all 300 rounds in 24 of 25 boots and 299 of 300 in kg2632-64 boot 3, at a median of 44–96
    operations per round.
  - It returned no errors.
  - `steps ok` = 300 rounds × 37 checked steps: every step ran and its exit status was checked.
- Only kg2632-64 has kmemleak. Its forced scan is `echo scan` twice, 6 s apart, after the last unload, and only the
  stress boots run it. Sets (a)-(d) on kg2632-64 had **no forced scan**, so their lack of a kmemleak report proves
  nothing.

## Library-interface defect: every consumer load leaks its `cov_dir` string on 2.6.32

This is not a lock or layout bug, and not the 2.6.16 stop.

- **Kmemleak in every kg2632-64 stress boot.**
  - The guest reported `AT KMEMLEAK bytes=439935` in all five boots: the size of its `/sys/kernel/debug/kmemleak`
    file after the forced scans. That is 600 records of 732–734 bytes, one per consumer load (300 rounds × demo and
    demo2).
  - The serial logs hold fewer complete records: 599 in boots 1, 2, 4 and 5 and 595 in boot 3: about 439,200 and 436,300
    bytes of record text at 733 bytes a record. Where the missing 1–5 records were lost is not shown. It could be the serial path, or the second
    read of the kmemleak file printing less than the first, which was counted.
  - Serial-only evidence is therefore a lower bound wherever output is large, including the hexdumps and these
    leak dumps. Where it matters, the guest-side count or md5 is the number to trust. The (d) hexdumps were checked
    against guest md5s, and every evaluated one matched.
  - Each object is 32 bytes (kmalloc-32) and holds the `cov_dir` value: `/tmp/s` or `/tmp/s2`.
  - Every backtrace is the same:

```
unreferenced object 0xffff880008444b58 (size 32):
  comm "insmod", pid 383, jiffies 4294896622
  hex dump (first 32 bytes):
    2f 74 6d 70 2f 73 00 5a 5a 5a 5a 5a 5a 5a 5a 5a  /tmp/s.ZZZZZZZZZ
  backtrace:
    [<ffffffff8121cb91>] kmemleak_alloc+0x21/0x50
    [<ffffffff81099690>] __kmalloc_track_caller+0x170/0x1f0
    [<ffffffff81081d75>] kstrdup+0x35/0x70
    [<ffffffff81049cb2>] param_set_charp+0x62/0xc0
    [<ffffffff8104a041>] parse_args+0x211/0x300
    [<ffffffff81066372>] load_module+0x1622/0x1aa0
    [<ffffffff81066852>] sys_init_module+0x62/0x260
```

- **Why.** Every consumer expands `src/otto/kmodcov/kmodcov.h:71-72`: `static char *cov_dir;
  module_param(cov_dir, charp, 0444);`.
  - In linux-2.6.32.71, `param_set_charp()` (`kernel/params.c:224`) does
    `*(char **)kp->arg = kstrdup(val, GFP_KERNEL)`.
  - `free_module()` does call `destroy_params(mod->kp, mod->num_kp)` (`kernel/module.c:1549`). But `destroy_params()`
    (`kernel/params.c:605`) is empty apart from `/* FIXME: This should free kmalloced charp parameters.  It doesn't. */`.
  - So 32 bytes leak per load that passes `cov_dir`, and otto always passes it.
- **Controls on kg2632-64 (`charpctl`).** A module with no otto code whose only feature is one `charp` parameter:
  - loaded 300 times with `val=/tmp/s`: **300** objects by the guest's count (`objects=300 bytes=219796`), same
    backtrace; the serial log holds 297 of the records;
  - loaded 300 times without a value: **0**.
  - So the leak needs the value to be set, and needs nothing from the library beyond the parameter type.
- **Which kernels leak, from the sources readable here.**
  - 2.6.16.62 and 2.6.25.20: `param_set_charp()` stores `*(char **)kp->arg = (char *)val` (`kernel/params.c`), a
    pointer into the module's argument copy, which `free_module()` releases with `kfree(mod->args)`. No allocation,
    no leak.
  - 2.6.32.71: leaks, as above.
  - 2.6.33 to 3.12: **not read.**
  - 3.13, 4.4, 5.4, 5.15 and 6.17: header packages only. `include/linux/moduleparam.h` gives `struct kernel_param_ops`
    a `void (*free)(void *arg)` in all five, and 4.4 onwards declare `param_free_charp()`. That suggests unload frees
    a charp value there. `kernel/params.c` itself is not in those trees, so this is not verified from source.
- **Fix shapes**, not made here; a separate fix task follows:
  - a fixed-size `module_param_string` buffer instead of `charp`; or
  - freeing `cov_dir` in the exit macro only on kernels whose `destroy_params` does not.

## The lost end markers: EINTR on opening /dev/ttyS0

This is a harness-script failure mode and needs no otto module: it happened in set (a), and in the `lockctl` control
boot on kg2632-64. It also happened with modules loaded (kg2632-64 (b) and (d)), always at the same script line.

**Rates in these runs.** Every boot running the unchanged script, which ends `kill $HB` followed by
`echo AT_END_MARK > /dev/ttyS0`. That includes stress run 1, whose kept script (`tools/guest-script.run1.sh`) ends
the same way:

| kernel | EINTR / boots |
|---|---|
| 2.6.16 (both guests) | 0 / 300 |
| 2.6.25 (both guests) | 2 / 212 (kg2625-64 (a) 2/60; kg2625-64 (b)-(d), stress, `lockctl` and otto-lockdep boot: 0/67; kg2625-32, sets and stress: 0/85) |
| 2.6.32 | 3 / 88 ((b) 1/20, (d) 1/20, `lockctl` 1/1; (a), (c), stress, `charpctl` with and without a value: 0) |
| 2.6.25 + 2.6.32 pooled | 5 / 300 ≈ 0.017 |

### Mechanism (established)

1. The heartbeat child exits when it is killed. The kernel queues SIGCHLD on the script's shell.
2. The shell then opens `/dev/ttyS0` for the redirect. While SIGCHLD is pending, `uart_open` returns
   `-ERESTARTSYS`. Almost always this is the `if (signal_pending(current)) return -ERESTARTSYS;` at the end of
   `uart_block_til_ready`, which runs even for a CLOCAL port (`drivers/serial/serial_core.c:1552-1553` in 2.6.32.71,
   `:1503-1504` in 2.6.25.20, `:1491-1492` in 2.6.16.62). A few hits were the
   `mutex_lock_interruptible(&port->mutex)` failure in `uart_get` (`:1569-1570` in 2.6.32.71, `:1518-1519` in
   2.6.25.20). Those were seen only with port readers running (see "Evidence").
3. busybox 1.35.0 ash installs its SIGCHLD handler with `sa_flags = 0`, so without SA_RESTART (`shell/ash.c:3799`).
   The kernel therefore returns EINTR to the shell instead of restarting the open (read, not traced).
4. ash's `openredirect()` (`shell/ash.c:5516-5594`) does not retry. It prints `can't create /dev/ttyS0: Interrupted
   system call`.

The earlier hypothesis below ("Amplification test") of an open blocked on a draining close is not the mechanism.
The BKL wait in 2.6.32's `tty_open` is uninterruptible (`drivers/char/tty_io.c:1852-1858`, read), so it cannot return
this error.

### Evidence (measured)

All under `m8/`. Reproducer (`m8/tools/rep.py`, `m8/R2/shell-nowait.sh`): a busybox script that per iteration starts
a sleeping child, kills it and opens `/dev/ttyS0`, 1000 opens per boot, 5 boots per row, no otto module. Every row
also ran three busy background loops: reading `/proc/version` in the rate and control rows, or
`/proc/tty/driver/serial` in the "port readers" rows, the stall rows and the 2.6.25 and 2.6.32 breakpoint traces.

- **Kernel record.** Hardware breakpoints on the two `-ERESTARTSYS` sites in `uart_open` (QEMU gdbstub;
  `A/trace/*.hits`, `R2/trace-k2632b.out`):
  - kg2632-64, port readers: 25 failed opens, 25 hits; 24 at the `uart_block_til_ready` tail, 1 at `uart_get`.
  - kg2625-64, 2 CPUs, port readers: 60 hits (the cap); 57 and 3.
  - kg2616-64, 2 CPUs, `/proc/version` readers: 1 failure, 1 hit, at the `uart_block_til_ready` tail.
  - In every hit the task was busybox, with shared pending signals 0x10000 (SIGCHLD) and nothing blocked.
  - On kg2632-64 the return slot held -512 (`-ERESTARTSYS`) in 5 of 5 hits. That trace ran with
    `/proc/version` readers, not port-file readers.
- **Exact controls**, 2 CPUs, each a one-variable change (`R2/shell-nowait.sh`, `R2/shell-wait.sh`,
  `R2/cprog/forkopen.c`). The C program forks, kills and opens with ash's open flags, its SIGCHLD handler installed
  as ash does or with SA_RESTART added:

  | row | kg2632-64 fail/opens | kg2625-64 fail/opens |
  |---|---|---|
  | shell, `kill $k` | 136/5000 | 100/5000 |
  | shell, `kill $k; wait $k` | 0/5000 | 0/5000 |
  | C, no SA_RESTART | 116/5000 | 7/5000 |
  | C, SA_RESTART | 0/5000 | 0/5000 |
  | C, child reaped before the open | 0/5000 | 0/5000 |

  Fisher exact, two-sided: p < 1e-29 for every contrast except kg2625 C 7 vs 0, p = 0.016.
  These controls were not run on 2.6.16.
- **Error on record.** The guest counted 236 `Interrupted system call` lines for 236 shell failures, and no other
  error. The 30 lines copied to the log all read exactly `/etc/rep.sh: line 11: can't create /dev/ttyS0:
  Interrupted system call`. Every C failure returned -4, EINTR (123 of 123).

### Rates per version (measured, 2 CPUs, kill-then-open with three `/proc/version` readers unless stated)

| kernel | failed opens |
|---|---|
| 2.6.16 (kg2616-64) | 18/5000 (0.36%); 19/5000 with port readers instead; 23/5100 on 1 CPU |
| 2.6.25 (kg2625-64) | 45/5000 (0.9%); 100/5000 in the control run above |
| 2.6.32 (kg2632-64) | 108/5000 and 97/5000 (about 2%); 136/5000 in the control run above |

- kg2616 vs kg2625: p = 8.7e-4. kg2625 (45) vs kg2632 pooled (205/10000): p = 6.8e-8; against each run alone,
  3.0e-7 and 1.3e-5.
- **The difference between versions is not explained.** The C program shows the same ordering (116 vs 7), which
  points at the kernel (inferred). The shell-to-C drop also differs by version (136 to 116 on 2.6.32, 100 to 7 on
  2.6.25); that is not explained either.
- An earlier reading put the split on the port mutex, taken by the heartbeat's `/proc/tty/driver/serial` read on
  2.6.25 and 2.6.32. **That reading is withdrawn.** The heartbeat in these runs was asleep in `sleep 5` when killed,
  so no reader held the mutex at the failing opens.

### 2.6.16 is not clear of it

- The same code path fails on 2.6.16 (kg2616-64): 18 and 19 per 5000 opens on 2 CPUs, 23 per 5100 on 1 CPU, and
  one breakpoint hit.
- At those rates, 0 failures in 301 boots has probability 0.26 to 0.34 (computed). The 0/301 here is consistent with
  chance.
- This assumes the per-open rate transfers to this harness's shape: one long-lived sleeping child killed after
  many steps, with no busy background loops. That shape was not rerun, so the transfer is inferred.

**One-variable test (e)**, kg2625-64: the same script with `kill $HB` moved after the marker write.
- Boots 21-60 of (e) and (a) were interleaved in blocks of five: (e) 21-25, (a) 21-25, (e) 26-30, and so on.
- Result: (e) **0/60**, (a) **2/60**. Both baseline stops were in the first, non-interleaved 20.
- At the baseline 2/60 the chance of 0/60 is (58/60)^60 ≈ 0.13. On its own this test is inconclusive. The exact
  controls above answer the question it asked on the reproducer, on 2.6.25 and 2.6.32; transfer to this harness is
  inferred.

**Amplification test.** Each arm boots with no modules, writes about 10 KB (120 lines) to `/dev/ttyS0`, then ends one
of three ways:
- (x) `kill $HB`, then open ttyS0 for the marker;
- (y) open for the marker, then `kill $HB`;
- (z) `kill $HB; wait $HB`, then open.

Arms were interleaved boot by boot.

| guest | (x) kill → open | (y) open → kill | (z) kill, wait → open |
|---|---|---|---|
| kg2632-64 | 1/10 EINTR | 0/10 | 0/10 |
| kg2625-64 | 0/10 | not run | 0/10 |
| kg2616-64 | 0/1 | not run | not run |

- The hypothesis tested here was that the open blocks while the previous close drains transmit. (x) gave 1/20, so
  the evidence was against it. The established mechanism above does not depend on pending transmit.
- In the one (x) failure, all 120 burst lines had already reached the serial file before the EINTR line.
- The burst changed nothing else: a few (y)/(z) logs show 119 of 120 lines where a kernel line is spliced into one.

**Serial lag**, as a separate measurement: the script's ttyS0 output arrives after the kernel's halt line.
- 2.6.16 (d): every boot has 70–3125 bytes of script output after `System halted.`, the last byte within 0.25 s.
  On 2.6.16 this is the serial stall described in "The spike's stop": the halt line's console write releases it.
- 2.6.25: the gap from the halt line to the last byte reached 8–13 s in some boots.
- This measurement shows no loss of the short `AT` lines apart from the EINTR cases. It does **not** show that the
  serial copy is complete: the large kmemleak dumps came out 1–5 records short (see the leak section).

**What this means for scripts.**
- Places checked: everything under `scripts/` (including the guest images' `rcS`, `sshd` and `inittab` in
  `scripts/build_kmodcov_guest_images.py`), `tests/e2e`, `tests/_fixtures`, `src/otto/kmodcov` and the Vagrantfiles.
  **No shipped file kills a background child and then writes to the console.**
- The guest inittab respawns `getty -L ttyS0`. That opens ttyS0 in a freshly forked child, not in a shell that has
  just killed or reaped one, so it is not this pattern.
- The guest smoke runs its steps over telnet and ssh, but it first waits for getty's `login:` on the serial log
  (`scripts/build_kmodcov_guest_images.py:1057-1059`, limit 120 s). On 2.6.16 that prompt is a tty write on the
  stalled path (see "The spike's stop"). `login:` appeared in 216 of 216 kg2616-64 and 92 of 93 kg2616-32 attribution
  boots, which also ran a script on the same tty. Whether the prompt depends on a later kernel log line in a smoke
  boot was not tested on its own.
- At risk are guest scripts still to be written, such as the nightly lane's per-boot scripts. Under busybox ash, a
  redirect to `/dev/ttyS0` right after a child exits can fail with EINTR. Measured shapes without a failure:
  - `wait` for the killed child before the next console open (shape (z)): 0/5000 on 2.6.25 and on 2.6.32 in the
    exact controls, not run on 2.6.16;
  - write the result before killing background helpers (shape (y)): 0/10 here, a small count.
- A retry of the redirect on EINTR would mask the failure, not remove it.

### The 32-bit guests: the shell decides (measured 2026-12-14)

All rows: 2 CPUs, 5 boots of 1000 opens. Logs under `/home/vagrant/build/kmodcov-old-kernels-spike/m8/A/runs/` and
`m10/`; summaries `m8/chain6.out` to `chain9.out` and `m10/chain13h.out`.

| guest | shell script, child killed | shell script, no child | C, handler without SA_RESTART | C, SA_RESTART | C, child reaped |
|---|---|---|---|---|---|
| kg2616-32 (BusyBox 1.21.1; a kernel-log line per second keeps the stalled serial line draining) | 0/5000 | 0/5000 | 30/5000 | 0/5000 | 0/5000 |
| kg2625-32 (BusyBox 1.21.1) | 0/5000 | 0/5000 | 6/5000 | 0/5000 | 0/5000 |
| kg2616-64 (BusyBox 1.35.0; same once-a-second script as kg2616-32) | 29/5000 | - | - | - | - |

- The i386 kernels interrupt the open like the x86_64 ones: the C program fails on both, every failure -4 (EINTR).
- The 32-bit guests' shell never fails because BusyBox 1.21.1 ash leaves SIGCHLD at its default action
  (`shell/ash.c:12988`, read; the running shell's `SigCgt` is `0x2`, measured, one boot per guest), and the kernel
  discards a default-action SIGCHLD before queueing it (`kernel/signal.c` 2.6.16.62 `:1062`, 2.6.25.20 `:933`, read).
  BusyBox 1.35.0 ash installs a handler with `sa_flags = 0` (`shell/ash.c:3799`, read; `SigCgt` `0x10002` on
  kg2625-64, measured).
- Cause added: the kg2625-32 shell script with one more line, `trap : CHLD`, fails **49/5000** (10, 7, 12, 13, 7 per
  boot) against 0/5000 without it (Fisher exact p < 1e-14).
- Without the once-a-second kernel-log line, two kg2616-32 shell boots reached the 900 s timeout with no result and
  no output: the first serial write never drained (the stall described under "The spike's stop").
- Open: the BusyBox version where ash began catching SIGCHLD was not bisected. The C rate differs between the two
  32-bit guests (30 against 6); those rows differ in the kernel-log line and ran under different host load.

## The spike's stop

**What the spike's stop looked like.** In the first spike the 2.6.16 guest stopped part-way through the cycle.
- `serial-cov-2.6.16.62-HANG.log` ends with the demo's own `loaded, queue capacity 8`, just before the script's
  `COV_INSMOD_DEMO_RC` line.
- In the monitor run of the control image (below), the CPU was halted with interrupts enabled in 6 of 6 samples.
  That run stopped at a different line, `unloaded after 4 enqueue(s)`.
- **Rate (read from the spike session's transcript, not recounted from logs; all but the last log were
  overwritten).** It was not seen once. It happened on 9 consecutive runs that wrote to the serial tty with the hex
  dumps:
  - one e2e run under a 600 s limit, seen stuck and then killed; its length is not on record;
  - 4 of 4 runs of the HANG image, each ended by a 40 s limit;
  - 3 of 3 runs of a control image, each ended by a 40 s limit;
  - one monitor-equipped run of the control image, sampled at about 30 s.
- After the script's output moved to `/dev/kmsg`, 5 of 5 completed.
- Two earlier serial-tty runs with hex dumps on the same kernel completed (02:45Z and 02:48Z, 600 s limit). The
  second used the control image. Their logs were overwritten, so what released them is not on record.
- A process check 6 s before the first 40 s run found no emulator running. None was made between runs.
- Setup of those runs: allnoconfig plus a fragment (`SMP=n`, `PREEMPT=n`), booted without `-smp`, one CPU; `/init`
  as PID 1 writing to the serial console.

### Mechanism (established)

Read from `linux-2.6.16.62/drivers/serial/8250.c` and QEMU v7.0.0 `hw/char/serial.c` (saved as
`m8/B/qemu-serial-v7.0.0.c`):

1. **A console write leaves THRI set.** Every kernel console write ends with `up->ier |= UART_IER_THRI` and an IER
   write (8250.c:2232-2233). It does this even while the port is closed. The interrupt handler then empties the
   transmit buffer, and when it is empty `__stop_tx` clears THRI again (8250.c:1064-1070).
2. **The startup probe sets UART_BUG_TXEN.** The memory images show `bugs` = 0x02 (measured). The probe
   (8250.c:1611-1623, read) writes IER=THRI and sets TXEN when no THRE interrupt follows. QEMU raises a THRE
   interrupt only when THRI changes (qemu-serial:394-400, read; an unchanged write raised nothing in the probe, n=1).
   That the first open's probe writes over an IER that already has THRI, left by step 1, is inferred.
3. **start_tx consumes the interrupt.** With THRI clear, the next tty write reaches `serial8250_start_tx`. It sets
   THRI, a 0 to 1 change, which QEMU answers with a THRE interrupt.
   Under TXEN it then reads IIR (8250.c:1093-1103). In QEMU that read clears the pending THRE (qemu-serial:509-513).
   The read returns THRI, not "no interrupt", so the driver does not transmit either. Nothing is left pending.
4. **No backup timer.** 2.6.16's 8250 has no backup timer (read). Data stays in the transmit buffer until the next
   kernel console write toggles IER and re-arms QEMU's THRE.

Result: every idle tty write stalls until the next kernel log line. Measured state of a stall: IER=0x07, LSR=0x60,
IIR=0xc1 in 30 of 32 monitor records; the other 2 hold no register values. 2.6.25 and 2.6.32 have a backup timer, and 2.6.32's start_tx decides on LSR
only (read).

### Evidence (measured, kg2616-64 unless stated)

- **Cause removal on 1 and 2 CPUs.** Two throwaway kernels built from the kg2616-64 recipe source and config differ
  only in `drivers/serial/8250.c` (`m8/B/plain`, `m8/B/lsr`). The `lsr` kernel decides in start_tx on LSR and does
  not read IIR. 1000 idle writes per boot, no killed child, three busy loops reading `/proc/tty/driver/serial`:

  | CPUs | stock driver (plain) | no IIR read (lsr) | logs |
  |---|---|---|---|
  | 1 | 10/10 stalled | 0/10 | `m8/A/runs/kg2616-64/Z-plain`, `Z-lsr` |
  | 2 (`-smp 2,sockets=2,cores=1,threads=1`) | 10/10 stalled | 0/10 | `Z-r2plain`, `Z-r2lsr` |

  Fisher exact, two-sided, p = 1.1e-5 for each pair.
- **The emulator binary.** The SDK's `qemu-system-x86_64` reports `v7.0.0-6-g2cc2e86de6-dirty`; its 6 commits over
  v7.0.0 do not touch `hw/char/serial.c` (`m8/B/qemu-compare.json`). A runtime probe of the binary (n=1,
  `m8/R2/probe/probe.txt`) showed both halves: rewriting IER unchanged did not raise THRE; a 0 to 1 THRI change did;
  the next IIR read cleared it.
- **The HANG log's stop point.** The spike kernel was rebuilt and the HANG-era `/init` reconstructed
  (`m8/B/hang/`). 10 of 10 boots stopped at `loaded, queue capacity 8` (`m8/R2/hang/hang-recon/`). The log tail is
  byte-identical to `serial-cov-2.6.16.62-HANG.log` from `Freeing unused kernel memory` on. The modules used are the
  last spike-time build; that they are the exact HANG binaries is not provable.
- **Today's library stalls the same way.** Same run shape on the `plain` kernel with today's library and demo: 10 of
  10 stalled (`m8/R2/hang/today-lib/`).
- **otto's library plays no part.** The reproducer that stalls 10/10 loads no module. In the spike the modules only
  supplied log lines and the script structure.

### CPU count does not prevent it

An earlier reading said two CPUs prevent the stall. That is wrong. On 2 CPUs the stock driver stalled 10 of 10 boots
(above), and all 35 2-CPU kg2616-64 boots on the stock driver in the investigation stalled. Across 1 and 2 CPUs, 59
idle-write boots plus every kill-then-open boot on kg2616-64 showed the stall, with no exception. On kg2625-64 and
kg2632-64, 75 reproducer boots on 1 and 2 CPUs scored 0 stalls. In 5 of 35 2-CPU boots, 1 to 10 lines got out
before the stall. A race with the second CPU's interrupt handler fits the source, but that is inferred; no trace
shows it.

### Why the spike's runs never released

- The one free release seen in a quiet boot is the one-shot "many lost ticks" warning (arch/x86_64/kernel/time.c:323),
  printed once per boot after 1000 lost-tick events. No other periodic log line was seen in these images. This was
  read for the 64-bit kernel only; nothing is said here for the i386 guest.
- 1-CPU boots of the rebuilt spike kernel and of the `plain` kernel (`m8/R2/item6.out`, measured): 31 of 35 boots
  printed no warning within 150-200 s; 26 of the 30 sampled boots ended below 1000 events. The rate varied from 0.04
  to 6.4 events/s between boots of one image, and from 2.2 to 9.1 on the other kernel. What drives the rate is
  unexplained.
- On 2 CPUs the warning came in 35 of 35 boots (25 on the published kg2616-64 kernel, 10 on `plain`). Those boots
  lasted 52-116 s in all; when in the boot the warning came was not timed.
- The spike's HANG and control runs used a 40 s limit. They were killed long before a plausible release.
- The two earlier completed runs, and the 10 boots in FINDINGS-3 that wrote to the serial console, fit release by a
  kernel log line (inferred). They are not evidence that the stall was absent.

### The 301 attribution boots were stalling too

The 2.6.16 boots in this document were stalling on every idle tty write as well. Kernel log lines hid it. In
`m5/runs/kg2616-64/d/boot-01.log` (2 CPUs) the script's `AT` lines appear only after a module message; the hexdump
runs until a heartbeat line, which is spliced into the middle of a hex line; the tail follows `System halted.`. The
32-bit guest shows the same in `m5/runs/kg2616-32/d/boot-*.log`: the heartbeat's transmit counter jumps by one 4095-byte
buffer per 5 s heartbeat. The heartbeat, sent to `/dev/kmsg` every 5 s, released each stall.

## Still inferred or unexplained

- Second-CPU race (why 5 of 35 two-CPU boots let 1-10 lines out before stalling): inferred from source; no trace.
- Real 16550A behaviour: inferred, not tested.
- Cause of the per-version EINTR rate (18 per 5000 in one session vs 45-100 vs 97-136 per 5000): unexplained.
- What drives the lost-tick rate (0.04 to 6.4 events/s on one image, 2.2 to 9.1 on the other kernel; 9 of 10 released in one session, 0 of 15 later): unexplained.
- The 8-13 s gap from the halt line to the last serial byte on some 2.6.25 boots: unexplained.
- The smoke's `login:` wait on 2.6.16: not tested.
- The failing shell is identified by name only (`comm`, no pid): inferred.
- Transfer of the per-open EINTR rate to this harness's long-lived heartbeat child, with no busy background loops:
  inferred; that shape was not rerun.
- `-ERESTARTSYS` to EINTR at signal delivery: read, not traced. -512 in the kernel and -4 in userspace are both
  measured.
- The exact EINTR controls on 2.6.16: not run.
- Cause of the 3,305-byte difference between the `plain` kernel and the published bzImage: unexplained. `plain` has
  its own control rows on 1 and 2 CPUs.
- The HANG-era module binaries: not provable.
- The spike's original long run: its length, and whether a warning came, are not on record.

The reviewers' scan of the investigation logs under `m8/` found no boot that fails outside these two mechanisms.
This says nothing about the lockdep and leak failures above, which are separate.

## Consequences for the guest cells

Facts only; the decision on the cells is the project owner's.
- Explained is not fixed. The stall is present on both 2.6.16 guests (measured by log structure; kg2616-32: 1
  reproducer boot, `m8/A/runs/kg2616-32/Q-cpu/boot-001.log`, and 20 (d) boots). The EINTR is measured on kg2616-64
  (18 to 23 failed opens per 5000 or 5100); on kg2616-32 it is inferred from the shared `serial_core.c` path and was
  not run.
- On 2.6.16, results taken from the serial tty are unreliable. Output moves only when the kernel prints a log line.
- A serial redirect right after a child exits can fail with EINTR on every kernel version tested: 2.6.16, 2.6.25
  and 2.6.32.
- The image build's smoke waits up to 120 s for getty's `login:` on the serial log
  (`scripts/build_kmodcov_guest_images.py:1057-1059`). On 2.6.16 that is a tty write on the stalled path. It appeared
  in 216 of 216 kg2616-64 and 92 of 93 kg2616-32 attribution boots; on its own it was not tested.
- Stall counts on 2.6.16 must be scored by log structure (output order, spliced lines), not by time. Whether a stall
  is released within a timeout depends on the lost-tick rate. It varied about 160 times between 1-CPU boots of one
  image. On 2 CPUs the warning came in 35 of 35 boots (25 on the published kg2616-64 kernel, 10 on `plain`). Those boots
  lasted 52-116 s in all; when in the boot the warning came was not timed.

## Host load during the runs

Every boot log carries `HOST_BEFORE`/`HOST_AFTER` lines (UTC, loadavg, `free -m`). Boots inside other sessions' work,
from those timestamps:

- 12:41–13:28Z, a peer gate: kg2616-64 (b) boots 46–50, (c) 1–50, (d) 1–26.
- 13:58–14:44Z, a peer gate: kg2616-64 (d) boot 50.
- 16:46:30–16:50:07Z, short web jobs (npm ci, vitest, tsc, biome 16:48:59–16:49:01, typecheck/lint), two workers at
  most: kg2616-64 stress run 2, boots 1–3.
- 19:20:04–19:27:51Z, short jobs from another session (npm ci; pytest including serial unit runs; vitest, tsc,
  biome; lint and typecheck): kg2625-64 (x) boots 4–10, (z) 4–10, and kg2616-64 (x) boot 1. (x) boot 4 ran
  19:19:57–19:20:14Z.

None of the non-passing boots needed load to explain it. Each was classified from its own evidence: the guest halted
or powered off, so RIP and the heartbeat say nothing; the EINTR line was printed; or the lockdep or kmemleak text was
printed. The median 1-minute loadavg per set was 0.2–3.8. The 3.8 is kg2616-32 (c), 14:58–15:05Z, outside every listed
window; whatever raised the load then is not recorded, and that set had 0 stops. No stop sits in an overlapped
window.

## Reproduce

```sh
M5=/home/vagrant/build/kmodcov-old-kernels-spike/m5
$M5/tools/build-mods 2.6.16-x86_64 2.6.16-i386 2.6.25-x86_64 2.6.25-i386 2.6.32-guest   # then --clear-trees runs itself
$M5/tools/build-ctl 2.6.25-x86_64 $M5/lockctl; $M5/tools/build-ctl 2.6.32-guest $M5/lockctl
$M5/tools/build-ctl 2.6.32-guest $M5/charpctl
for s in a b c d; do $M5/tools/runset kg2616-64 $s 1 50; done          # 20 boots per set on the other guests
$M5/tools/runset <guest> s-run2 1 5 --tmo 3600                          # stress, counting script
$M5/tools/runset kg2625-64 L 1 1 --tmo 1800; $M5/tools/runset kg2625-64 o 1 1 --tmo 3600   # lockdep control / otto
$M5/tools/runset kg2632-64 P 1 1 --tmo 1800; $M5/tools/runset kg2632-64 N 1 1 --tmo 1800   # charp with / without value
$M5/tools/runset kg2625-64 e 1 20                                       # marker before kill
for n in $(seq 1 10); do for s in x y z; do $M5/tools/runset kg2632-64 $s $n $n; done; done   # amplification
$M5/tools/reeval > reeval-all.txt; $M5/tools/eval-d <guest> $M5/runs/<guest>/d/boot-NN.log
```
