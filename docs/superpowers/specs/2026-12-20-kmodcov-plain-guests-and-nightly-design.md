# otto_kmodcov landing 3: plain guests, the stability and chaos lane, and the nightly job

Status: approved by the owner, 2026-12-20; amended 2026-12-23 (5.4, 5.5, 5.9, 6 and 8)
and 2026-12-25 (4, 5.4, 5.5 and 8). The amendment of 2027-01-01 (4, 5.3, 5.4, 5.6, 5.7, 5.8, 6 and 8) was
approved by the owner the same day.
It refines sections 4.7, 4.13, 4.14 and 9 of `2026-12-10-kmodcov-kernels-2-6-16-design.md` (the
parent design) for the third landing, and replaces that design's "one build of each kernel" rule
with the ruling of 2026-12-18.

## 1. Intent

`otto_kmodcov` exists for kernels that have no gcov of their own and, in the field, no debugfs
and no debug options. Every guest that loads it today is a debug build with unversioned symbols.
The landing makes the certified target look like a user's kernel, then adds what no lane does
yet: many rounds, contention, and failures injected while the library works, every night.

Rulings this design carries:

- 2026-12-11: stability and chaos run at night only, never in a routine gate; the nightly runs on
  GitHub's hosted machines against the published images; images are cheap to fetch and are never
  built by a test job; nothing built is kept once published.
- 2026-12-18: each guest kernel gains a `plain` image (no debug fragment, versioned symbols, no
  debugfs, no `pci=noacpi`). **The plain image is the primary target and carries the full
  `coverage = "module"` conformance suite. The debug image is the additional certification:**
  the `coverage = "kernel"` tests, the two-method comparison, and the stability and chaos rounds
  under the lock and memory checks.

## 2. Goals, non-goals, anti-goals

Goals:

1. A `plain` image of all eleven base guests (2.6.16 and 2.6.25 in both word sizes, 2.6.32, 3.13,
   4.4, 5.4, 5.15 in both word sizes, 6.17), published and pinned.
2. The library and a consumer load on a kernel with `CONFIG_MODVERSIONS=y` by both build routes
   (era gcc with kbuild, clang 21 without kbuild), with no forced-module taint and a clean kernel log, and the
   reference says how.
3. The conformance suite's module-method cells run on the plain images.
4. A stability lane and a chaos lane, marked so that no routine gate, `make coverage` or the
   release campaign selects them, runnable by hand against test1 under the bed lease.
5. A nightly job on a hosted machine that boots the published guests under QEMU there and runs
   the conformance cells, the stability lane and the chaos lane, and opens the nightly's issue on
   failure.
6. A periodic rebuild of the published images, compared with the pins.

Non-goals: module signing, a distribution-sized configuration, a real `kmod` userland (the issue
lists them as not exercised; they stay so). Attribution runs (the parent design's 4.11) and the
per-host reset design are separate work.

Anti-goals: a lane that passes by retrying or by loosening a count; a nightly that builds
kernels; a change to a published asset in place; a guest kernel patched so that a module loads.

## 3. What exists, and what it cannot do yet (measured in the tree, 2026-12-20)

- The recipe's variant merge only appends fragments and checks. A plain image must take
  fragments away, and the builder requires `CONFIG_DEBUG_FS` of every image.
- The no-kbuild route writes no `__versions` section and gives the library's exports no CRCs.
  A versioned kernel taints or refuses such modules (5.2).
- On 2.6.16 modpost writes no `Module.symvers` for an external module, so a consumer built by
  kbuild carries no version for the library's symbols. The reference calls the resulting
  warnings harmless "without `CONFIG_MODVERSIONS`". With it, nothing has been loaded.
- No guest kernel has fault injection. The debug fragments leave it out on purpose.
- The guest lifecycle is test1's: a systemd unit, a TAP device, a console log on test1, a lab
  entry with `hop: test1`. Two places already boot a guest on the local machine with user-mode
  networking (the image builder's smoke check and the attribution harness).
- The nearest thing to a stability lane is the attribution harness's stress set: 150 rounds at
  most per boot, a background dump and reset loop, no per-round count check, no memory-growth
  check. It runs outside pytest and outside the matrix.
- The image workflow is started by hand, boots under plain emulation, and compares only the
  shared userland with its pins. No workflow uses hardware virtualization.
- Provisioning unpacks the arm64 clang 21 and hard-codes that architecture. The x86_64 packages
  of the same clang are already pinned in the inputs release; nothing selects them yet.
- The measurement the parent design asked for before landing 1 (one guest driven on a hosted
  machine, with and without hardware virtualization, timed) has no recorded result.

## 4. Approaches

**How a plain image is expressed.** (a) A variant may replace its base's fragment list and
command line instead of appending; (b) a "plain" fragment that switches every debug symbol back
off; (c) eleven new top-level kernel entries. Chosen: (a). The variant names its whole fragment
list, so the plain configuration is readable in one place and cannot inherit a debug option
added to the base later; (b) silently keeps any option the reset fragment forgets; (c) repeats
source pins, patches and build columns eleven times. The builder's required-symbol list becomes
per-variant: `CONFIG_DEBUG_FS` and `CONFIG_DEBUG_KERNEL` are required of debug images and
required absent from plain ones; `CONFIG_MODVERSIONS` is required of plain ones.

**Where the stability and chaos rounds live.** (a) pytest tests beside the conformance suite,
driving a guest through otto like every other cell, with one guest-side script per scenario; (b)
extend the attribution harness. Chosen: (a). The lane must run on test1 by hand and on a hosted
machine at night, record observations separately from the committed matrix (5.4), and report
failures through the nightly's issue; pytest cells already do all three. The attribution harness
keeps its own job (classifying a stop). The round loop itself runs inside the guest as one script
per scenario, started once and polled, because 150 rounds of one command per ssh round trip is
slower than the guest work and would hide interleavings; the script reports one line per round and
the test checks every line.

**How the nightly reaches a guest.** The netcat transfer has the guest dial back to a listener
on the controlling host in one direction and the host dial a port chosen at run time in the
other, so QEMU's user-mode networking with fixed forwards cannot carry it. (a) A second launcher
that starts QEMU as a child process on a TAP device the job creates, with a generated lab in which
each guest is a direct host with no hop; (b) user-mode networking with the shell transfer only;
(c) recreate test1's systemd arrangement on the runner itself; (d) the `test1` container that GitHub's
bed has had since then, with these guests added to it. Chosen on 2026-12-20: (a), with (b) as the
fallback. Proposed 2027-01-01 instead: (d). Both (c) and (d) were measured on GitHub's machines and
work, both transfers included; (c) would be a second way to be test1 beside the container, with its
own set-up and its own job group. (d) needs neither, and no second launcher or lab (5.7).

**Which images take fault injection.** The allocation-failure scenario needs
`CONFIG_FAULT_INJECTION` and `CONFIG_FAILSLAB` built in. The kernel gained fault injection in
2.6.20, so no configuration of 2.6.16 can have it. (a) Every debug image from 2.6.25 up gains
fault injection (2.6.32's keeps it, though no lane uses it there: 5.5) and is republished (nine
base images and their six twins, since a twin is its base plus one fragment); (b) a separate
`fault` image on a few kernels; (c) leave the scenario out. Chosen (owner, 2026-12-20): (a). It adds no image and no guest on test1, and every kernel
that can inject failures does. Its cost: the fifteen images are replaced by a new numbered
release (5.9, which adds the plain 5.15 i386 guest to it for a reason of its own), so the first
two landings' cells are measured again on the new images (the gate runs them), and attribution
runs not yet made are made on the new images. The two 2.6.16 images are not rebuilt, so the
2.6.16 clearance stands on the image it was measured on.

**Allocation failures where the kernel's injector cannot be used.** 2.6.16 has no fault
injection. The candidates were a test build of the library whose allocation macros are overridden
through the library's documented local-header override so that chosen allocations fail, or a
test-only module that fails them through a kernel probe. The override was tried first (it changes
no kernel and no product source, but it tests a library built with a test header, which the page
must say) and measured on both 2.6.16 debug guests on 2026-12-24: a failed registration returns
`-ENOMEM` and the round after it is byte-exact; a failed dump returns an error and the dump after
it is byte-exact. The owner had accepted a documented gap if neither candidate was clean (2026-12-20);
the override is clean, so there is no gap. The same measurements showed that the injector cannot be
used for every failure on every kernel that has it, so the override is also used there (5.5; owner,
2026-12-25). That widens what was approved on 2026-12-20, when the override was meant for 2.6.16
alone.

## 5. Design

### 5.1 Plain images

- Recipe: every base entry gains a `plain` variant that names its whole fragment list and
  command line (`"replace": true`). The list is the base and network fragments plus one new
  `plain.frag` (`CONFIG_MODVERSIONS=y`, `# CONFIG_DEBUG_FS is not set`,
  `# CONFIG_DEBUG_KERNEL is not set`, `CONFIG_MAGIC_SYSRQ=y` so a stuck guest can still list its
  tasks) and `i386.frag` where the base has it. SMP and preemption stay on (base fragments).
  The command line is empty. Fragments that are not about debugging stay (`clock-2.6.32.frag`,
  which prevents a calibration failure). A debugging option that rides in a shared fragment
  (`DEBUG_HIGHMEM` in `i386.frag`) stays where it is, because moving it would change the
  fragment lists of published debug images; it depends on `DEBUG_KERNEL`, so it resolves off
  on a plain image, and the builder's required-absent set holds that. From 3.1 `EXPERT`
  selects `DEBUG_KERNEL` (read in the 3.13, 4.4, 5.4 and 6.17 trees), so `CONFIG_EXPERT=y`
  lives in the modern debug fragments, not in the shared modern base, and a modern plain
  image is configured without it. That alone is not enough: the builder starts from
  `allnoconfig`, and 4.4 and 5.4 mark `EMBEDDED` to be set by it, which selects `EXPERT` (the
  first probe build of the plain 5.4 image was refused for exactly this). So the modern plain
  variants list one more fragment, `plain-modern.frag`, which turns `EMBEDDED` and `EXPERT`
  off; the 2.6 plain variants do not (their base sets `EMBEDDED` on purpose and has no such
  select). With `EXPERT` off, options the small debug configuration had switched off come
  back on those kernels (core dumps, namespaces, the event descriptors), and `KALLSYMS_ALL`
  drops out, since it needs `DEBUG_KERNEL`. The builder resolves one
  effective configuration per image (fragments, command line, symbols required present,
  symbols required absent, checks and notes) and validates the built `.config` against it:
  a plain image has no debugfs, no `DEBUG_KERNEL` and no forced module loading.
- Ids are `<base>-plain`; tree ids follow the existing rule (`2.6.16-x86_64-plain`).
- Each plain build tree must hold `Module.symvers` with non-zero CRCs and the tree's
  `genksyms`; the builder checks both (the published 2.6 debug trees do hold `Module.symvers`).
- Built by the existing workflow, in its probe mode first, then for release. Published as
  `ci-assets-kmodcov-guests-3`, a draft the owner publishes. Four pinned assets per plain guest;
  the shared initramfs and userland are unchanged.
- test1: eleven more units, console ports 2477 to 2487, TAP devices `kgeth-18` to `kgeth-28`,
  eleven /30 networks from a block the lab data shows free. The Vagrantfile table, the lab
  table, the golden `run.sh` files, the provisioning script's guest rows and the address tests
  grow by eleven rows.

### 5.2 Versioned symbols (product and reference)

"Loads cleanly" means: the load succeeds, the kernel log has none of the suite's fault markers
and no "no version for" or "No versions for exported symbols" line, and the taint value has no
forced-module bit. (From 3.2 every out-of-tree module sets the out-of-tree taint; that one is
expected.) The suite reads taint from `/proc/sys/kernel/tainted` where the kernel has it and
from the log otherwise. (Measured: the plain 2.6.16 images have no `/proc/sys`, so there the
log line "kernel tainted" or "Tainting kernel" is the evidence.)

What the loaders do on a versioned kernel without forced loading. The 2.6.16 (both word
sizes), 2.6.25 and 2.6.32 rows are measured on plain images, one fresh boot per case, and so
are the later rows: plain 3.13, 4.4, 5.4, 5.15 (both word sizes) and 6.17 probe images, with
the no-kbuild script's test aids:

| Kernel | Exports without CRCs | No `__versions` at all | One import missing | Wrong CRC |
|---|---|---|---|---|
| 2.6.16, 2.6.25 | forced taint | forced taint | forced taint | refused |
| 2.6.32, 3.13, 4.4 | refused | refused | refused | refused |
| 5.4, 5.15, 6.17 | refused | refused | warned once, accepted | refused |

Measured details the controls rely on. A forced-taint load logs
`<module>: no version for "<symbol>" found: kernel tainted.` (the layout symbol when the whole
table is absent) or `<module>: No versions for exported symbols. Tainting kernel.`, and the
module then works. A wrong CRC logs `disagrees about version of symbol <symbol>`. On 2.6.32 a
missing entry logs `no symbol version for <symbol>`, while a module with no table at all and
a library with no export CRCs are refused with "invalid module format" and **no** kernel log
line. A library whose export CRC is zero or merely different loads without a line; its
consumer is then refused. No refusal sets a taint bit.

On 3.13 to 6.17 (measured): a module with no table and a library with no export CRCs are
refused with "invalid module format" and no line of their own; the out-of-tree taint bit is
already set by then, so taint alone does not show a refusal. A missing entry is refused on
3.13 and 4.4 (`no symbol version for <symbol>`, `Unknown symbol <symbol> (err -22)`) and
accepted with that one warning from 5.4. A wrong CRC is refused everywhere with
`disagrees about version of symbol <symbol>`. The forced-module taint bit was never set.
Versioned kbuild names coverage files `.tmp_<unit>.gcno` up to 4.4 and `<unit>.gcno` from
5.4. The gcc kbuild route on 5.15 and 6.17 could not be measured on the arm64 development
machine, where the compiler images' `grep` crashes under emulation and kbuild then skips
genksyms; the harness's version check refuses such a build.

Up to 5.18 `EXPORT_SYMBOL` itself emits the CRC table entries, referring to `__crc_<symbol>`
values that genksyms and the linker normally supply. From 5.19 the export macro emits none and
modpost writes them into the generated descriptor.

The suite's kernel-log fault markers gain the version diagnostics, and the cells gain negative
controls: a module with no version table, with one entry left out, with a wrong CRC, and a
library with no export CRCs, each expected to be refused or to taint as the table says.

So, on a versioned kernel:

- **No-kbuild route.** `build.sh` in the worked example (a) gives every symbol the library
  exports a non-zero CRC, the same value on both sides (it need not be genksyms' value: the loader only
  compares; it is derived from the symbol's name and the library's interface number, not from
  the otto version, so a consumer rebuilt by a newer otto still pairs with a resident library
  of the same interface), as linker-defined `__crc_` symbols up to 5.18 and as CRC table entries in the
  descriptor it already hand-writes from 5.19; (b) writes a `Module.symvers` for the library,
  so a kbuild consumer can pair with a library built this way; (c) writes a `__versions` table
  into each module's descriptor with one entry for **every** undefined symbol, kernel and
  library, plus the loader's layout symbol (`struct_module` before 2.6.30, `module_layout`
  from it), kernel CRCs taken from the tree's `Module.symvers`. A versioned tree with no
  `Module.symvers` is refused by the script with a message. The contract section of the
  reference gains "symbol versions" beside "symbols".
- The demos and the negative controls are built by one shared builder per route, so the
  library's versions reach every consumer the same way. The other-family control is the one
  exception: a module built against the other compiler family's library cannot take the
  resident library's versions (measured: the two families' libraries export different hook
  symbols, and the no-kbuild script refuses a library file that disagrees with the library
  it builds). It stays the module a user who mixes families would really build, and its
  expected refusal is computed from the two modules: an unknown symbol for each hook, and on
  a versioned kernel a version disagreement for each registration symbol whose CRCs differ.
- **kbuild route.** From 2.6.26 the documented `KBUILD_EXTRA_SYMBOLS` carries the library's
  CRCs; on 2.6.25 the documented copy of the library's `Module.symvers` does (kernels between
  2.6.16 and 2.6.25 were not measured). On
  2.6.16 modpost writes none for an external module, so the reference gains the measured way:
  the library and the consumer built in one external-module invocation (a top-level Kbuild
  naming both directories), a different layout for that one kernel, said plainly; the
  library's CRCs are then readable only from the built module's absolute `__crc_<symbol>`
  symbols. The sentence that calls the warnings harmless
  is corrected. Each era's genksyms must parse the library's sources; a parse failure yields a
  zero CRC silently, so the builder asserts non-zero CRCs for the library's exports.

This is the landing's largest unknown: four export eras in one hand-written script.

### 5.3 Which suite runs where

| Image | Runs |
|---|---|
| plain | the access tests; the conformance suite, gcc and clang cells; the stability lane; two scenarios of the chaos lane, writers and churn |
| debug | the access tests; one short round trip per image in `make kmodcov` (see below); the stability lane and all eight scenarios of the chaos lane, under the checks |
| debug with kernel gcov (`-gcov`) | the access tests; the two-method comparison, both halves, as today |

- Four lists replace the one `module_guests()`: images a module can be built for (plain and
  debug), the default conformance targets (the eleven plain images: exactly 22 default cells,
  asserted), the comparison pairs (debug base and twin, unchanged), and the images each nightly
  lane takes. Cell ids become `kg2625-64-plain/gcc`. The route-support table, the fixture
  project's settings and the provisioning inventory gain the plain trees; a tree missing from
  the route-support table is an error, never a silently absent clang cell. Modules are built
  once per image: a plain and a debug kernel of one version lay structures out differently.
- With the conformance cells on plain images, `make kmodcov` (which the release runs) would no
  longer load the library on a kernel with the lock prover, the address checker or the leak
  detector, except through the twins; the three 2.6 debug images have no twin. So each debug
  base image keeps one short round trip in `make kmodcov` with the era gcc: load, exercise,
  dump, exact counts, unload, clean log. Accepted by the owner, 2026-12-20 (the ruling
  lists kernel-method tests, the comparison and stability rounds for the debug image; this adds
  one cheap cell so a release never ships without a load under the checks).
- The matrix schema gains the plain guest ids and a `debug round trip` surface. The debug
  columns' conformance results stay, as measured on the date they ran: they become profiles
  with their own membership (today profiles are derived from the live guest list, and
  regenerating would drop them), marked as no longer run by the lane. The page says which
  image each column is. The release's refuse-a-downgrade check is not loosened.
- The test that asserts debugfs is not mounted stays; on a plain kernel it also asserts the
  kernel has no debugfs at all.
- Lane time: eleven more boots, eleven more staged build trees and a second module build per
  kernel. It is measured before the lane's time limit is touched; if `make kmodcov` no longer
  fits, the limit is raised or the lane is split, decided on the numbers.
- The 2.6.16 clearance note is about a stop seen on the debug kernel. The plain 2.6.16 cells are
  new images with no such record; they are claimed when they pass, and the page says the note
  belongs to the debug columns.

### 5.4 The stability lane

Marker `kmodcov_stability`, carried together with `kmodcov` and with neither `stability` nor
`chaos`: the bed's stability and chaos targets select those two markers positively, and every
other selector already excludes `kmodcov`. `make kmodcov` adds
`and not kmodcov_stability and not kmodcov_chaos`; the marker-invariant tests gain the rule
and a tested nightly-only exception to "every positive kmodcov lane runs at release". The lanes
run serially with their own measured timeouts (the suite's default is 180 s), select their test
files by path, and their switches (guests, compiler, boots, rounds, scenario) are declared with the other
`OTTO_KMODCOV_*` variables. The selectors may not narrow with `-k`: guests and scenarios are
chosen by those variables, read at collection, and with none set every scenario is collected on
every guest it applies to (5.5). Every end-to-end test carries exactly one of `hostless`,
`integration` and `embedded`; the lanes' tests carry `integration`.

One test per guest image (plain and debug), one boot per test:

- A round: load the library, load both consumers, exercise, dump, reset, exercise, dump, unload all
  three (the unload dump). The counter files of each of the three checkpoints are moved aside, so
  every round starts with an empty coverage directory and no round's counts add to another's. The
  guest cannot decode a counter file, so the check is in two parts: on the guest, every round's
  files must be byte-identical to the first round's at the same checkpoint; on the host, the first
  round's, the last round's and any differing round's files are fetched in one batch and read with
  the real readers against the exact expected counts. Measured 2026-12-23: the files are
  byte-identical between identical rounds. Six rounds from one boot gave one digest per checkpoint
  (dump, dump after a reset, unload dump) on the 2.6.16, 2.6.32, 4.4 and 6.17 debug guests with
  their era gcc and on the plain 6.17 guest with clang 21. The guests not measured get the same
  check in the lane itself, since a differing round is fetched and decoded; a kernel whose files
  turn out not to be byte-stable fetches and decodes every round. The loop runs inside the guest as
  one script, started once and polled, and reports one line per round; the test checks every line.
- Each image runs at least two boots a night, one with each compiler (5.7), so an image under the
  150-round ceiling still sees hundreds of rounds; the chaos lane's rounds do not count towards that.
- Rounds per boot are a setting, `OTTO_KMODCOV_ROUNDS`, with a per-image ceiling on every
  image that has the lock prover. Measured on 2026-12-20 with this lane's round (load both
  modules, exercise, dump, reset, unload both), each guest from a fresh boot:

  | Debug image | Table that fills | Lock prover turned off at | Ceiling |
  |---|---|---|---|
  | 2.6.25 | direct dependencies (8,192) | round 306 | 150 |
  | 2.6.32 | stack-trace entries (262,144) | round 320 | 150 |
  | 3.13 | direct dependencies (16,384) | round 260 | 150 |
  | 4.4 | direct dependencies (32,768) | not in 400 rounds; about 494 by straight line | 300 |
  | 5.4 | chain locks (327,680) | not in 400 rounds; about 860 by straight line | 300 |

  The table that fills differs by kernel and is never the class table, so the end-of-boot check
  reads `debug_locks` and no class count. From 5.1 the prover reuses classes, dependencies and
  chains, but 5.4 still grows its chain-lock table by about 368 entries a round, so later debug
  images get the same measurement before their ceiling is written down; until then they take
  300. Loading and unloading kept working after the prover turned off. Plain images and the
  2.6.16 debug images (no lock prover) have no ceiling of this kind and run 300 by default; two
  exceptions are in 5.7 (64-bit 2.6.16, and 6.17's plain guest). A ceiling is
  counted in module loads per boot, so the chaos lane, whose scenarios load more often per
  round, measures its own.
- The kernel log is drained during the rounds, because hundreds of rounds write more than the
  ring holds. At every checkpoint the guest script reads and clears the ring in one call
  (`dmesg -c`, one system call, so no message falls between the read and the clear), appends
  what it read to a file on the guest and writes a numbered marker. After the final unload there
  is a last drain. The test requires every marker exactly once and in order, so a wrap between
  two checkpoints is a failure, and checks the whole file for faults. The taint check on images
  without `/proc` taint flags keeps its evidence, since the file holds the whole log. The file
  is deleted before the memory measurement.
- The fault patterns gain the old allocator's `Slab corruption` report, which the 2.6 debug
  images print without `BUG:`.
- The lanes keep their own records. `make kmodcov`'s observation directory is emptied by a run's
  first record and feeds the committed matrix, so the lanes write to their own directory with
  their own record kind, which the matrix collator never reads. There is one record per test,
  guest, scenario and boot, and its name carries all four, so two boots of one image do not
  overwrite each other. It adds the accelerator, the host architecture, the image digest, and
  the rounds asked and run.
- At the end of the boot:
  - none of our modules in `/proc/modules` or `/sys/module`, the kernel log clean, no
    forced-module taint;
  - which checks an image has is derived from its pinned configuration, and a check the
    configuration promises but the guest does not offer fails the test;
  - on images with the lock prover: the `debug_locks` field of `/proc/lockdep_stats` is 1 after
    the first load and still 1 at the end (parsed as a field; the line is padded), and no
    message that it disabled itself appears in between;
  - on images with the leak detector: debugfs is mounted for the purpose after the last unload,
    two scans more than five seconds apart report nothing, and it is unmounted again (the
    rounds themselves run with it unmounted, except during the allocation-failure scenario of
    5.5). On 3.13 and 4.4 the leak detector switches itself off for the rest of the boot when
    one of its own records cannot be allocated, so on those two the injector spares the
    detector's caches (5.5) and the scan runs there as elsewhere. A detector that has switched
    itself off refuses the scan request and its file reads empty (measured on 3.13 and 4.4), so
    both requests must succeed and the file is read only after the second; a refused request is a
    failure, never a pass. On every image with the detector the test module that leaks a known
    amount (next item) must also make this check fail, once per night. It is loaded four
    times: the detector also reads every task's stack, where an old copy of the pointer can hide
    one block (2.6.32 missed single blocks often, 5.4 one in 20). From 5.4 the detector
    keeps a reserve and stayed on. What the kernel lost before the library's first load is
    scanned for, kept in the boot's records and then cleared (the detector's own command for
    testing one section): 4.4 now and then loses the process id of a login shell. It was seen
    twice, the second time by this scan, before any load of the library; 450 connections in a row
    lost none (2026-12-30);
  - memory: coverage files deleted and caches dropped (not on the 2.6.16 images, which were
    built without `/proc/sys`; their control boot keeps its caches too), then growth between round 50 and the
    last round compared with an allowance measured on that image, against a control boot that
    runs the same rounds with uninstrumented modules in the places of the library and both consumers. Its script writes and handles as many
    files as a round's dumps leave: over 600 rounds on 6.17 a boot with the library lost 716 KiB
    after round 50, a control boot with that file work 732 and one without it 360, slowed down
    to last as long; on 5.4 it was 372, 352 and, not slowed down, 96 (measured 2026-12-29).
    A figure is read once free memory has
    stopped rising: the older kernels' allocator gives its empty blocks back over the 40 seconds
    after the last round (measured on 2.6.25, 2026-12-28), and it includes the free pages each
    processor keeps for itself, which `MemFree` leaves out. From 2.6.28 on a test module first has
    the kernel give back the vmalloc areas already freed: it gathers them until 64 MB of
    addresses are waiting, and their records grew to about 6,000 over some 300 loads of the demo
    before they went at once (measured on 2.6.32, 2026-12-28). From 3.13 on each reading
    also has the allocator give back its empty and per-processor blocks. A debug guest's kernel
    gives back over a megabyte in up to a dozen readings, with pauses between, and single
    readings differ by 100 KiB and more (measured on 5.4, 4.4 and 5.15, 2026-12-29). The figure is
    therefore the highest reading, taken once six in a row bring no clear rise. The allowance
    comes from the first full run of the lane: the larger loss of the image's two boots times 1.5, and at least 256 KiB.
    An image whose two boots differ by more than 100 KiB is booted six times in all, and the
    largest of the six losses counts. That was so for four of the 22 images, and the result is
    324 KiB for the 4.4 debug guest and 256 KiB for every other (measured 2026-12-30). The run that sets an allowance cannot also judge the library, so a loss
    that keeps growing with the rounds is investigated and never allowed for. Before an allowance
    is trusted, a test module that leaks a known amount per round must make the check fail. The page states
    the smallest per-round leak each image's check can see. On a plain image, and on
    the debug images before 2.6.32, this catches a gross leak only; from 2.6.32 the debug images'
    leak detector finds a small one.

### 5.5 The chaos lane

Marker `kmodcov_chaos`, carried beside `integration` and `kmodcov`, with no `stability` and no
`chaos` (same reasoning as 5.4). Runs on the debug images; the writers and churn scenarios also run
on the plain images. One boot per scenario, each with its own round count under the image's
ceiling.

Exactness under concurrency is defined, not assumed. One mutex serializes dump, reset,
registration and unregistration; the exercise does not take it, and a dump adds the live
counters and clears them in two steps, so an increment that lands between them, or a reset
that lands mid-exercise, changes a total by design. So each scenario runs in epochs: the
contending work starts and stops at barriers, counts how many of its operations overlapped the
rounds (an epoch with no overlap fails as vacuous; the guest's clock has steps of 10 ms and an old
kernel dumps or loads in less, so an epoch contends in bursts of a second until an overlap was seen, looking
only when the contenders have stopped, up to a fixed number of bursts, and an answer that only a race can give counts as overlap: `ENODEV` (before 2.6.23 also `EINVAL`) to a dump, `EEXIST` to a load that began with the unload
and ended before the module was back), and exact totals are checked only at
quiescent checkpoints, after the contenders stop. What may differ during an epoch is stated per
scenario; a total that is wrong at a quiescent checkpoint is a lost update and a failure.

A scenario passes when every operation either completed or failed with an error the reference
lists for that operation, the end state below holds at the checkpoint, and the end-of-boot
checks of 5.4 hold. The allocation-failure scenario's kernel-log check differs in one way: it
expects the reports that 5.5 names for a failed allocation, and only those.

What a later dump holds is the same in every scenario. The library adds the live counters into a
running total per unit and writes that total. A write, successful or not, does not clear it;
only a reset does. So after any failed dump the next successful dump holds every count since
load or the last reset, together with what an earlier load's file contributed. A reset discards
that contribution too, and it is not read again in that load. "The totals" in the table means
this.

| Scenario | What runs against the rounds | Expected end state |
|---|---|---|
| writers | four processes writing `dump` and `reset` in a loop | counts exact after the writers stop and one reset |
| two consumers | both consumers loaded at the same moment; then the second loads and unloads in a loop while the first dumps | both register; the first consumer's counts exact at each checkpoint |
| unload races | `rmmod` of the consumer while a `dump` write is in flight; `insmod` while the previous `rmmod` finishes | the write returns success or `-ENODEV`, or opening `dump` fails with `ENOENT`, `EACCES`, `ENODEV` or, before 2.6.23, `EINVAL`; the unload dump holds the totals |
| churn | eight writers creating, filling and deleting files beside the coverage directory, on a sized tmpfs so the guest's memory is not exhausted | counts exact |
| full | a filler that keeps the coverage tmpfs full while a dump rewrites valid files | a dump succeeds, or fails with `-ENOSPC` and may lose the unit's earlier file (below); the counts in memory are kept; after space is freed the next dump is exact for every unit |
| read-only | remounted read-only before a dump, read-write after | the dump fails with `-EROFS`, the files are untouched, counts are kept, the next dump holds the totals |
| removed | the coverage directory removed by one process while another dumps | the dump succeeds, with or without a file left, or fails with `-ENOENT` (below); the next dump recreates the directory and holds the totals |
| allocation failure | allocations of the loading and dumping tasks made to fail (every debug image; the method per kernel is in 5.5) | load or dump fails with `-ENOMEM` or completes, or a dump fails with `-ENOSPC` or `-ENFILE` where the report explains it (5.5); nothing leaks; a later round is exact |

- **The error list.** The reference has prose for three errors and no table. The lanes'
  pull request writes the table, per operation (load, dump, reset, unload), including the
  errors that are the module loader's and not the library's, before any scenario is judged
  against it. An errno outside the table is a finding in the reference or the library, decided
  per case.
- **A dump that fails part-way.** A dump goes on past a unit that failed and returns the first
  error, so some units' files are then new and some are not. No count is lost in memory.
- **A dump onto a full filesystem.** The library opens a counter file with `O_TRUNC` before
  writing it, so a dump that then fails leaves the previous good file destroyed; if the unload
  dump fails too, that load's counts are gone. This landing documents that as the behaviour.
  Keeping the old file until the new one is complete is a separate product change (section 8).

  A full filesystem alone does not make a rewrite fail. Measured 2026-12-23 on the 2.6.16, 2.6.32 and
  6.17 debug guests with a 256 KiB tmpfs and nothing else writing, the dump succeeds, also when the
  filesystem is refilled to the last byte just before it: each counter file is under one page, and
  truncating it frees the page the rewrite then takes. Two ways a write can run out of space are:
  - The files do not exist yet or are empty. Measured on the 2.6.16, 2.6.32, 4.4 and 6.17 debug
    guests, this is deterministic: the write to `dump` fails with `ENOSPC`, the library logs
    `failed: -28` for each of the three units, and each file is left at 0 bytes. A second dump
    fails the same way, since an empty file holds no page to free. After the filler is removed the
    next dump writes all three files at full size, and so does the unload dump.
  - Another writer takes the freed page between the truncation and the write. This is a race.

  The scenario checks the second case, the one that destroys a good file. It starts from valid files,
  keeps a filler writing while the dump runs, and records per unit which of three things happened:
  the dump succeeded, it failed and the file is untouched (a dump can also fail before the
  truncation, at the directory or the open), or it failed and the file is short or empty. Every loss
  is checked: it must come with `-ENOSPC`, and the next dump after space is freed must be exact.

  Changed by the owner on 2027-01-01: a run no longer fails because no file happened to be lost. That
  needs another writer to take the freed page in the instant before the library does, and 3 of 44
  jobs on GitHub's machines never met it. Each run records how many files were lost, and how many
  dumps in `removed` ended in `ENOENT`, so it stays visible how often these cases are reached. The
  first case above stays required in every epoch, and so is the attempt: each epoch rewrites three
  valid files on a disk that is full when the rewrite begins.
- **A dump onto a read-only filesystem.** Measured 2026-12-23 on the 2.6.16, 2.6.32 and 6.17
  debug guests: the write to `dump` fails with `EROFS`, the library logs `failed: -30` per unit,
  the files are untouched, and the dump after remounting read-write succeeds.
- **A removed directory.** The library recreates the directory and then opens the file, and the
  directory can vanish between the two or after the open. A dump in this scenario may succeed
  with the file present, succeed with no file left (unlinked after the open), or fail with
  `-ENOENT`. The end state is the same for all three. An epoch counts when a removal and a dump
  overlapped by the clock. That shows two commands at work at once, not a directory that went
  between the library's steps: in the runs up to 2026-12-30 a dump failed with `ENOENT` in 5 of
  55 epochs, too few to require one. Measured 2026-12-23 on the same three
  guests, with the directory removed between dumps and not during one: the next dump recreates
  the directory and all three files.
- **Unload.** The unload dump's result is discarded. A failure to write is logged; a failed
  allocation on that path is not. A clean kernel log and an absent module therefore do not prove
  that the last counts were captured: after every unload both lanes read the files and check the
  counts, the exit line among them. The old BusyBox `rmmod` exits 0 when the loader refused, so
  `/proc/modules` is read, never `rmmod`'s status alone.
- **Unload races.** Once the module's sysfs group is gone, opening `dump` fails in the shell with
  `ENOENT`; the error table lists it beside `-ENODEV`. A dump beside the unload may add the live
  counters and then clear them around the exit line, so after each such unload that line may count
  0 or 1; every other line there is exact. The exit line is proven exactly in every other unload.
- **Allocation failures.** The kernel's injector needs `CONFIG_FAULT_INJECTION_DEBUG_FS` and
  debugfs mounted: the per-task filter and failing allocations that may sleep (every allocation the
  library makes may) are debugfs settings, and a boot parameter alone would fail allocations of the
  whole system or none of the library's. What the injector can fail without the kernel itself
  breaking was measured on 2026-12-24, on probe images of every debug base guest:

  | Kernel | A load (registration) | A dump | What the kernel does with other failures |
  |---|---|---|---|
  | 5.4, 5.15 (both word sizes), 6.17 | injector | injector | nothing found in the kernel (the lock prover's report on 5.4 is the library's, 8) |
  | 4.4 | injector, slab only, leak detector's caches spared, switched on by the test module | injector, slab only, leak detector's caches spared; override for the large buffers | the OOM killer ends the `insmod` whose page fault failed |
  | 3.13 | injector, slab only, leak detector's caches spared, switched on by the test module | injector, slab only, leak detector's caches spared; override for the large buffers | the OOM killer ends the shell, the session's among them |
  | 2.6.25 (both word sizes) | injector, slab only, switched on by the test module | injector, slab only; override for the large buffers | the module loader dereferences a null pointer after a failed allocation of its own |
  | 2.6.32 | override | override | a failed allocation inside `vmalloc` leaves the kernel writing to a structure it has freed; a slab failure reaches it too, and the guest stops |
  | 2.6.16 (both word sizes) | override | override | no injector |

  - From 4.14 the scenario sweeps deterministically with the kernel's per-task count (fail-nth),
    slab and page allocations, and then runs a probability. For a dump the shell that writes
    `dump` sets both for itself, once it has the file open. A dump is swept twice, each time from
    one state: a consumer just loaded with no files yet, and a seeded one over valid files. For a
    load the test module sets them around its registration
    call (next item but one). The sweep ends when the count holds a remainder after the
    operation: from 6.0 the injector fails an allocation that asks for no warning without a
    report, so the log cannot tell the end. Measured on 2026-12-27: a sweep of the whole
    `insmod` passed on 5.4 and 5.15 (460 to 550 loads), but on 6.17 more than 25 loads in a row
    brought no report; and with a probability of 10% on the whole `insmod` none of 40 loads on
    5.4 reached the library. An injected failure can also cost the shell its own error message
    after the library has failed; the check accepts a bare exit status only when the last
    report is the shell's.
  - On 2.6.25, 3.13 and 4.4 the injector fails slab allocations only, with a probability and the
    task filter on the shell that writes `dump`, and nothing else is injected in that task. Measured:
    300 rounds or more on each, 98 to 212 injected failures reported, every dump after a failed
    one returned success, the lock prover still on. The probe did not compare the files; the
    scenario does. The large buffers are `vmalloc` below 4.12. A slab failure inside `vmalloc`'s
    own bookkeeping fails the buffer too, so the injector reaches the large buffers by chance; the
    override fails each of them on purpose.
  - On the same three kernels a registration fails the same way, but the task filter cannot be
    set from the shell: the loader's own allocations in that `insmod` would fail too. The test
    module, which is a fixture, takes a module parameter, compiled in only where the kernel has
    fault injection. When it is set, the module marks its own task for injection just before it
    registers and clears the mark just after. Without the parameter the module loads as before,
    and the round that must be exact after a failed load is loaded without it. Measured on
    2026-12-25 with a probability of 5%, slab only, on 4.4, 3.13 and 2.6.25 (both word sizes),
    with a probe module that injected on every load: 75 to 200 rounds per kernel, a round being a
    load and, when it failed, up to two more. All but 3 to 12 first loads failed. The kernel log wrapped, so the counts are lower bounds: 142 to 248 injector
    reports survived, every one with the library's registration in its stack, and allocations
    inside the kernel's sysfs and kobject functions were among those that failed. Every failed
    load left the module absent and nothing was killed. A later load of a round that succeeded
    (10 to 21 rounds per kernel) dumped and unloaded with success; the files were not compared. Beside
    the injector's reports the log held the kernel's own report of a failed `vmalloc` (4.4), its
    report of a failed `kobject_add` with a stack (4.4 and 2.6.25), and the lock prover's report of the
    library (4.4 and 3.13, see 8), at which the probe stopped: hence 75 rounds on 3.13. The override
    stays the fallback for registration on these kernels, only when the method or the guest's kernel is
    diagnosed as the cause; a leak, a lock report or a wrong count is treated as the library's
    until its evidence shows otherwise.
  - 4.4 refuses `-1` in the injector's `times` file; the scenario writes a large count on every
    kernel.
  - The override is a `kmodcov_local.h` that the lane puts beside a copy of the library's sources:
    it replaces every allocation name of the library (`KMODCOV_ALLOC`, `KMODCOV_ALLOC_ARRAY`,
    `KMODCOV_STRDUP`, `KMODCOV_MEMDUP`, `KMODCOV_ASPRINTF`, `KMODCOV_BIG_ALLOC`), and for one task
    it fails every allocation at one call site and logs the file, the line and the operation. The
    header carries its own copies of the two names whose stock definitions on old kernels are
    compatibility code, since replacing a name drops that code. The scenario names the call sites it
    expects, by file, operation and order in the file, and fails if one is not reported or another
    is. Where the table names the override for a load it fails the registration's counter storage;
    where it names it for a dump it fails the dump's seed buffer (allocated by each dump while an
    object is still unseeded; the dump after the failed one must allocate it again and be exact) and
    its output buffer each on their own, and it checks afterwards that the files a dump creates have
    mode `0644`. A control round with the same build and no failure selected must pass. The page
    says which rows ran a library built with this header; that build is a second build of the
    library for the image.
  - The override does not reach allocations inside the kernel functions the library calls (sysfs,
    the file operations); only the injector does, on the kernels where it is used.
  - The scenario must show at least one failed allocation in a registration and one in a dump,
    separately, on every kernel, by each method the table names in that operation's column for
    that kernel, or it fails as vacuous. A failure the override made never stands in for one the injector owes, and the
    reverse. The injector's proof is its report with a library function in the stack; the
    override's is its own log line.
  - Under the injector a load attempt counts as a failed registration only when a report has
    the library's registration in its stack, and after any attempt the module is either absent
    or loaded and exact.
- **Where an allocation failed.** Where the injector is used, the scenario leaves its stack dump
  on. Several of the library's allocation failures are not logged, and the newer BusyBox makes two
  load calls per `insmod`, so the injector's report, with a library function in its stack, is the
  only attempt-specific proof that an allocation failed in a registration or in a dump. The
  scenario reads and clears the kernel log after every attempt (the probe's log wrapped within 25
  rounds), and its check expects exactly those reports and the two the kernel adds of its own: its
  allocation-failure report for a failed `vmalloc`, and its report of a failed `kobject_add`.
  From 5.4 it also expects the leak detector's message that it cannot allocate a scan area and
  scans the whole object. On 3.13 and 4.4 any message from the detector during the
  rounds is a failure (next item). Anything else the fault patterns match is a failure. 2.6.25 on x86_64 prints a module's frame as `:otto_kmodcov:function`, the others as
  `function [otto_kmodcov]`. Where the override is used, its own log line is that proof. A failed
  `vmalloc` prints the kernel's allocation-failure report with a call trace whatever the injector's
  setting, and a slab failure alone can fail one, so the check expects that report wherever the
  injector is used.
- **Other errors under injection.** The kernel turns some failed allocations into another error, and
  the library passes that on. In the probes a dump failed with `ENOSPC` when the coverage
  filesystem could not allocate an inode (2.6.25, 2.6.32, 3.13), and with `ENFILE` when 2.6.25 could
  not allocate the open file. In this scenario a dump may end with one of these two only when an
  injector's report inside that dump explains it: a stack below the library's dump that holds the
  creation of a directory or file for `ENOSPC`, the opening of a file for `ENFILE` (2.6.25 only).
  Without that report it is a failure, and the file and recovery checks apply unchanged.
- **Sparing the leak detector on 3.13 and 4.4.** The slab injector's `cache-filter` is switched on,
  and every cache under `/sys/kernel/slab` is opened to failures except `kmemleak_object` and
  `kmemleak_scan_area`, which are written 0 and read back. This is done once, before the first
  injected attempt. The scenario fails if either of the two is missing, or if any other cache has no
  `failslab` file or refuses the write. It depends on the guests' allocator being SLUB with its
  debug option, as their configuration has it, and on page failures staying off there.
  Measured on 2026-12-25 on the probe images (5%, slab only): registration, 50 rounds on 4.4 and 175
  on 3.13; dump, 325 rounds on each. Of the injector's reports that survived in the log, these had
  the library's registration or dump in their stack: 54 of 54 (4.4) and 373 of 373 (3.13) for a
  registration, 270 of 393 and 193 of 359 for a dump. The first load failed in 47 of 50 and 170 of
  175 rounds, the injected write to `dump` in 323 and 295 of 325. At the end two scan requests were
  made six seconds apart; the first returned success and the file read after the second was empty. Two controls: without the filter the same
  dump rounds ended with the scan refused on both kernels; with the filter, a leak planted in the
  test module's load was reported on both (registration rounds only, 25 on 4.4 and 200 on 3.13). The
  registration rounds ended early because the lock prover had switched itself off: on 3.13 with the
  report of 8, on 4.4 no report survived the wrapped log.
- **Interleaving.** Every guest has two CPUs and preemption. Under emulation on the arm64 dev
  VM the two virtual CPUs take turns on one thread; on the hosted x86_64 machine they run in
  parallel. A night's failure may therefore not reproduce on test1. Every observation records
  the accelerator and the host architecture.
- The removed and full scenarios state how the fault is witnessed (for the full one the script
  confirms that the filesystem was full while a dump was in flight; for the removed one that a
  removal and a dump overlapped) and end by restoring
  writable storage, dumping again and checking the kept counts.
- A failing scenario keeps the console log (drained continuously), the kernel log and where
  each task was: a task listing through sysrq where the image has it (plain images and the
  rebuilt debug images gain `MAGIC_SYSRQ`; the 2.6.16 debug images do not have it), and on
  every image the QEMU monitor's register samples, as the attribution harness already takes
  them. The evidence is collected before teardown and uploaded even when the job fails.

### 5.6 Running the lanes, and where their results go

- By hand: `make kmodcov-nightly` (bed lease, test1's guests), with `KMODCOV_GUESTS`,
  `KMODCOV_ROUNDS` and selectors for scenario, compiler and boots. The nightly's jobs use the same
  selectors, and a record names them, so a hosted failure is repeated here by copying them. Not part of `gate-tip`, `make coverage` or
  `make release`.
- The committed matrix does not take the lanes' results: it must equal what the tree
  generates, and a hosted job cannot commit. The nightly uploads the lanes' observation records
  as an artifact, and the matrix page links to the nightly workflow for them. The committed
  matrix keeps what `make kmodcov` measures.

### 5.7 The nightly job

Rewritten 2027-01-01 from measurements on GitHub's machines. It replaces the earlier text (a
local launcher, the default CPU model, one leg per kernel, chaos on alternate nights).

#### What was measured

`ubuntu-24.04`, 4 CPUs, hardware virtualization (KVM). Times from different processor models do
not compare; eight models were met, and the same work took 26 minutes on one and 38 on another.

- **Boots:** a boot probe of all 28 images, with KVM and without, and some 490 boots in the lanes'
  runs with KVM: every guest came up. 2.3 to 6.2 s from start to login with KVM.
- **Clang:** modules built with it load on all 22 guests that take modules (the other 6 images are the
  kernel-gcov twins). "Every guest" below means these 22.
- **The ordinary tests** (conformance with both compilers, version controls, comparison of the
  methods, debug round trip, guest access): 559 passed, none failed.
- **The stability and chaos lanes** ran on all 22 guests with each compiler. Of 44 jobs 14 failed,
  from the four causes under "What must be put right first".
- **In the bed's `test1` container** (GCC, all 11 kernels, one job each with the ordinary tests, both
  stability boots and every scenario): the same 559 ordinary tests passed, and of the 154 lane tests
  3 failed: `full` on 3.13 and on 32-bit 2.6.25, which met no lost file (point 2 below), and the
  memory check on 3.13's debug guest. 30 to 45 minutes a job, 4 of them set-up.

Minutes of test time per kernel, added up from jobs that ran one guest each (the nightly runs a
kernel's guests in one job); the two right-hand columns are one stability boot and its control
boot on the plain and on the debug guest, and the chaos scenarios each of them takes (5.3). The Clang column counts
the chaos lane at no less than GCC's time, because Clang's `allocation-failure` stopped early.

| Kernel | Ordinary tests (processor) | GCC lanes | Clang lanes |
| --- | --- | --- | --- |
| 2.6.16 i386 | 4.1 (Xeon 6975P-C) | 18.8 | 19.7 |
| 2.6.16 x86_64 | 3.7 (EPYC 9V45) | 18.4 | 17.8 |
| 2.6.25 i386 | 4.2 (EPYC 9V74) | 21.3 | 22.2 |
| 2.6.25 x86_64 | 3.7 (Xeon 6975P-C) | 21.0 | 20.7 |
| 2.6.32 | 3.0 (EPYC 9V74) | 23.8 | 18.9 (its control boot stopped early) |
| 3.13 | 5.7 (EPYC 9V45) | 20.7 | 20.0 |
| 4.4 | 6.2 (EPYC 9V74) | 22.3 | 23.4 |
| 5.4 | 6.7 (EPYC 7763) | 25.1 | 24.9 |
| 5.15 i386 | 5.6 (Xeon 6975P-C) | 22.0 | 22.2 |
| 5.15 x86_64 | 6.6 (EPYC 7763) | 26.5 | 27.1 |
| 6.17 | 6.8 (EPYC 7763) | 29.0 | 28.0 |

A second stability boot adds 2 to 5.5 minutes on a debug guest and 2 to 3.5 on a plain one. Set-up
takes 1 to 3 minutes a job. The lanes' figures join guests that ran on different processors.
In all that is 9.2 machine hours of tests a night, and about 11 with set-up: the baseline. With
6.17's longer boots and the two nightly leak proofs a night is about 12, and the weekly night, with
the second boots and 3.13's long ones, about 14.

#### What runs when

- **Every night, every kernel:** the ordinary tests, and both lanes with GCC and with Clang. No
  compiler alternates and nothing moves to a weekly run but the item below.
- **Stability boots, counted per compiler:** every night one boot and its control boot with GCC and
  one with Clang, on plain and debug guests alike. Once a week a debug guest has two with each. The
  owner confirmed this reading on 2027-01-01. A plain
  guest keeps its two boots, one of each compiler.
- Clang on every guest is a requirement (decided 2027-01-01): a guest where it does not build, load
  or pass is a failure, never a skip.

#### Shape

- **33 jobs a night:** for each of the 11 kernels one with the ordinary tests, one with the lanes
  under GCC and one under Clang. They do not cancel each other.
- **One plan.** A single resolver over the published recipe, the routes and the scenario table says
  which kernel has which images, compilers, boots and scenarios. Job rows, test collection and
  provisioning all read it, and it says "no twin" for the five kernels that have none. The compiler
  and the number of boots become inputs of the lanes, with the local defaults of today; the build
  cache of a session is keyed by compiler too. A test asserts that the eleven ordinary jobs are
  disjoint and together hold every guest test (559 today). The toolchain and kernel-build proofs and
  the matrix check of `make kmodcov` stay out of them (#2471).
- **The jobs are rows of `RUNNER_LANES`,** the one table of what a runner can run, generated from the
  plan, each with a unique name, its command and its time limit, and marked both `nightly` and
  `by_hand`, so that no pull request draws them. They run in `bed.yml`'s existing group of guest
  lanes, with its set-up, tree check, lease and diagnostics steps. Their lab view is the old-kernel
  lab alone, which brings up the `test1` container and no other, so the reap does not look for
  machines the runner has not got. The nightly's failure report needs no change. They are not in
  `HOSTED_LANES`: nothing waits for them. Several copies by hand would exceed GitHub's 256 jobs a
  matrix, so a selection that large is refused.
- **The guests run in the bed's own `test1` container,** like the BusyBox and Ubuntu guests. The
  provisioning now inside the `Vagrantfile` becomes a guest script, `scripts/bed/guests/kmodcov.sh`
  with the verbs of the others, which the VM and the container both run; its row in `GUEST_SCRIPTS`
  tells the bed who serves these guests. It installs them and starts none: the suite starts each
  on demand, as today. A lane's record names its kernel and the run file passes it on, as it does
  the accelerator; with no kernel named, as on the VM, every guest is installed. Lab, hop, transfers
  and service units are the local bed's, and there is no second way to start a guest or to be test1.
  This takes the place of the local launcher of 2026-12-20, which was never built. Four parts of the
  bed have to learn of it; the measurement went around them (it brought up the Unix hosts, installed
  the guests afterwards and called pytest itself):
  - **The image:** a target of `runner_bed`'s `TARGETS` and of the Dockerfile that holds the script,
    what it reads (`kmodcov_guests.py`, the recipe and the pins) and the x86 QEMU package.
  - **Readiness:** the bed waits for every guest of its view to answer. A guest script's row gains
    the fact that its guests start on demand; the bed then checks that the named kernel's guests are
    installed, and does not wait for any to answer.
  - **The lease:** `make kmodcov-nightly` takes the whole bed today, and that lease refuses a
    narrower view. The nightly's targets take the lease of their lab view (`bed_acquire_lab`).
  - **The job's group:** a row counts as a guest lane when it downloads firmware or guest files. The
    guests' assets come as guest files, fetched for the kernel the row names, so the rule holds.
- **The weekly run.** `nightly.yml` has two schedule lines, one for six nights and one for the
  seventh. `bed.yml` is then called with `lanes: weekly` instead of `nightly`: the same jobs, with
  two stability boots on the debug guests and the long memory boot of 3.13's. The schedule is the only place that knows the day.
- **KVM is asked for, never assumed.** `test1_run_sh` takes the accelerator, which the guest
  script reads from `BED_ACCEL` like the others. With KVM it names the
  CPU and its vendor, `qemu32,vendor=GenuineIntel` or `qemu64,vendor=AuthenticAMD`: otherwise
  the vendor is the host's, and a 32-bit guest on an AMD host logs an SMP warning and is tainted. A
  job fails if `/dev/kvm` cannot be used. The local bed keeps emulation as it is.
- **Architecture:** provisioning compares the host's with the target's in one place. That decides
  whether foreign binaries need emulation, and which clang 21 packages and library directory are
  used. Those packages need `libxml2.so.2`, so the runner stays `ubuntu-24.04`.
- **Inputs:** a job fetches only its kernel's assets, checked against their pins on every use and
  cached by pin file and kernel in one place that the account and the runner's own user share. The
  era containers are built on the machine; 2.6.32's also installs packages, as in the image workflow,
  whose staging steps are reused. One step a night, without a cache, asks both releases (guests and
  inputs) for every pinned asset and fails on one that is missing or differs.
- **Time limits.** Each limit lies inside the next, so there is time left to save evidence: a test's
  in its `make` leg's, the legs' in their step's, the step's in the job's. Today's (up to 2 hours a
  test and 10 a leg, measured under emulation) stay for the local bed. The first nights use twice
  the time planned for each leg (the table above and what this section adds to that job); the step
  adds what the target does around its legs, and the job the limits of its other steps: 10 minutes
  for the files, 10 for the build trees and the compilers, 20 for the bed, 5 for the rest of the
  set-up, 5 to get the kernel's files from the cache and 5 to keep them there, 5 for the
  diagnostics and 5 for each of the two uploads. Those stop a step that hangs; the set-up is
  planned with 4 minutes. The job's limit is rounded up to 10 minutes. The
  stability and the chaos lane do not divide a job alike on every kernel, so their shares are
  planned to overlap. The weekly night has its own limits. After a week they are set again from the
  finished jobs in the same way. (Changed on 2027-01-02: twice the planned time for the whole job,
  with the other limits cut out of it, left two of the short jobs less time than they had needed.)
- **Evidence:** the records are uploaded always, guest logs and evidence when a job fails. A lane's
  record names the compiler, the route and the processor model, and so does its artifact by the job's
  name and the processor. An ordinary job builds with both compilers: its records name the profile and
  the compiler, and its artifact the processor.

#### What must be put right first

1. **Clang and `allocation-failure`.** Four things stand in the way, the last of them in the library:
   - The library whose allocations fail on request is always built with GCC and lacks the symbols a
     Clang consumer needs. It is built by the tested compiler's route. Exactly one object,
     `kmodcov.o`, defines the selector (`KMODCOV_OVERRIDE_HOME`); today only the copy's Kbuild file
     says so, and the build without Kbuild must do the same. Clang allocates in other
     places (`kmodcov_clang.c`), so there is one list of sites per compiler, read by the script, the
     judge and the load budget.
   - The build without Kbuild leaves out the demo's fault injection file. It links that file without
     coverage and redirects the registration in `demo_main.c` alone, as Kbuild does.
   - 3.13 and later ignore an unknown parameter. The scenario first checks those the guest must
     have, derived from the table of injection methods: none on 2.6.16 and 2.6.32; `fail_register` on 2.6.25, 3.13 and 4.4; `fail_nth` too from 5.4.
   - **#2108:** under Clang a failed allocation during registration is not reported. A lost unit goes
     unnoticed, and a lost function makes the next call write into the wrong record. It is fixed as
     a product change before the scenario runs: such a registration fails with `-ENOMEM`, is rolled
     back, and the next one counts exactly, as with GCC.
2. **The loss of a file in `full` depends on luck.** A valid file is lost only if another process
   takes a block between the dump's truncation and its write, and 3 of 44 jobs never met that. The
   demand is dropped (decided 2027-01-01; 5.5), every other check of `full` and `removed` stays, and
   the losses are counted in the record. A pause inside the dump that forces the moment was designed
   and not taken: it needs hook points in `kmodcov.c` and a protocol of its own, for a case few users
   can meet. When the library learns to keep the old file until the new one is complete, that
   promise gets a test that does not depend on luck.
3. **The leak detector named a process of our own.** On 2.6.32 the pause between two scans was a
   `sleep` in the guest. It ends just before the second scan, when the kernel has not yet freed its
   credentials. In the same boots the scan reported something in 13 of 80 series with the pause in
   the guest and in none of 80 with it on the host, and nothing was left two seconds later. The
   pause moves to the host; its length is the detector's own rule, which names a block only once it
   is five seconds old. Checked with that change: 8 jobs, no report.
4. **The memory check** judged one guest too early. See below.

#### The memory check

**Changed by the owner on 2027-01-02, after the trial on GitHub: only the debug guests' memory is
compared.** What follows about the plain guests is how it stood before, and why.

- The plain guests run the same library code, and the debug guests find more. Seven of the eleven have
  the kernel's leak detector, which named a planted leak of 32 bytes a module in all nine tests of
  5.4's. The comparison stays there: it sees what grows and is still in use, and any loss on the four
  older guests without a detector.
- Of 204 comparisons on GitHub's machines two were over the limit, both on plain guests: 2.6.16's
  64-bit one (480 KiB, its control boot's first reading was low) and 6.17's after 300 rounds.
- On 2.6.32, 3.13 and 5.15 the plain guests lost about 95 KiB more than their controls after 300
  rounds, in nearly every boot. It is no leak: after 1,200 rounds the mean of six boots each was -38,
  -4 and -17 KiB.
- So no plain guest has a control boot, 6.17's runs 300 rounds like the others, and the nightly proof
  moves to two debug guests without a leak detector, which would report the loss as well: 2.6.16's
  32-bit one (4 KiB a round) and 2.6.25's 64-bit one (8 KiB a round).
- What is given up: a leak that only a plain kernel has.

The check takes what the kernel lost between round 50 and the last round, less what the control
boot lost, and holds it against the guest's limit. The verdict and the limits stay as they are;
what is measured gets better.

- **6.17's plain guest is measured too early.** At 300 rounds with Clang it was over its limit of
  256 KiB in 3 of 14 boots (276, 316 and 320). Of the other 21 guests only 3.13's debug guest was
  ever over (below); the remaining 20 were not in 174 boots (at most 256). Ten more jobs, each with its own control boot and two boots of the library, were then
  read at rounds 50, 300, 600 and 1,200, with the kernel's own account of its memory:
  - **Cause.** This kernel maps its memory in pages of 2 MiB and splits them as the rounds go on,
    most likely for the modules it loads. Each split costs a page table of 4 KiB; the cost is
    calculated from the kernel's own count of the split pages (`DirectMap4k`). It is the main cause:
    without it the differences from the control spread by 103 KiB at round 300 instead of 172. Between round 50 and round 300 that took 384 to
    732 KiB, at a pace that differs from boot to boot, with and without the library. By round 1,200
    nearly every page is split, and the cost is almost the same in all 30 boots of these jobs, controls
    included (700 to 748 KiB).
  - **No leak was found.** Without the splits the library's boots lost less than the controls: 199
    (Clang) and 146 (GCC) against 250 KiB by round 300, and 271 and 252 against 323 by round 1,200.
    With 12 earlier ones, 32 boots of the library have now run 1,200 rounds, 18 of them with Clang.
    None was over the limit; the highest was 132.
  - **What it cannot see.** On average a control boot of 1,200 rounds loses 60 to 80 KiB more than a
    boot with the library, so a leak below about 0.3 KiB a round could typically pass, and in the
    least favourable boot one of 0.43. At 300 rounds the typical bound is about 1 KiB. The debug guests' leak detector looks for smaller ones.

  So this guest runs 1,200 rounds. It costs about 1.5 minutes more a job. The comment in `_kmodcov_memory.py`, that the caches have their size by
  round 50, is corrected.
- **The remaining spread is between boots.** For the other guests the difference from the control
  has a standard deviation of about 100 KiB. Taken as a normal distribution, that puts one of a
  night's 40 comparisons over the limit in roughly one night in four, with nothing wrong. A reading
  every 50 rounds and a line through the six hardly changed the spread (8 series, six boots each).
- **3.13's debug guest cannot be judged after 150 rounds.** With GCC it was over its limit in 4 of 22
  boots, 165 KiB on average; with Clang in none of 20. It stops at 150 rounds because its lock prover
  gives up later on (at about 260 rounds when the ceiling was set). Eight jobs, each with its own control boot, then ran it for 1,000:

  | Lost since round 50, KiB, mean | 150 | 240 | 400 | 600 | 800 | 1,000 |
  |---|---|---|---|---|---|---|
  | control | 176 | 247 | 429 | 667 | 820 | 982 |
  | GCC | 384 | 585 | 622 | 822 | 924 | 1,072 |
  | Clang | 153 | 552 | 693 | 748 | 858 | 958 |

  - **It is not a steady leak.** One that explains round 240 would stand about 1,500 KiB above the
    control at round 1,000. The difference is 90 (GCC) and -24 (Clang) against all eight controls,
    and 140 and -74 against each job's own. A smaller leak is not excluded: without the leak
    detector's own, the live objects in the kernel's caches rose by 285 with GCC, 226 with Clang and
    132 in the controls, which is within the noise of those counts.
  - **Even then it is not safely under the limit:** against its own control 1 of the 8 GCC boots was
    over after 1,000 rounds (264 KiB), and none of the 8 Clang boots (at most 144).
  - **Cause, in part.** At round 150 GCC's surplus is in half-empty pages of the leak detector's own
    records. What makes up the rest of the surplus at round 240 is not known.
  - **Tried and dropped:** leaving the detector's records out of the reading. In 36 boots of the
    seven guests with the detector the spread was 165 KiB, and 4 were over. The ordinary reading had
    106 KiB in 60 other boots of these guests. That shows no gain.
  - **The lock prover cannot run that long.** With the library loaded, its dependency table was full
    after 199 to 233 rounds in all 16 long boots, and in none of the 8 control boots; it then logs
    `BUG: MAX_LOCKDEP_ENTRIES too low!` with a call trace and switches itself off, which the log check
    rightly fails. The kernel has a switch for lock proving (`/proc/sys/kernel/prove_locking`). With it
    off from before the first round, in the control boots too, 8 more jobs ran 1,000 rounds and 8 ran
    700. Lost since round 50, KiB, mean, and the difference from each job's own control:

    | Rounds | Control | GCC | Clang | GCC, largest difference | Clang, largest difference |
    |---|---|---|---|---|---|
    | 700 | 590 | 406 | 634 | 24 | 360 |
    | 1,000 | 714 | 564 | 452 | -124 | 124 |

    - At 1,000 rounds every GCC boot passed every check. All 8 Clang boots filled another table of the
      lock prover, at about round 912 (`MAX_STACK_TRACE_ENTRIES`). At 700 rounds no boot logged a fault.
    - Over the limit of 256 KiB: 1 of these 32 boots, with Clang at 700 rounds. The Clang mean was
      lower at 1,000 rounds than at 700, which argues against a steady leak common to these boots. The
      cause of the one excess remains unknown.
  - **Decided 2027-01-01:** this guest's memory is compared once a week instead, in a memory boot of its own of
    700 rounds with each compiler and lock proving off, at the same limit of 256 KiB. Nominally that
    limit then catches a leak about a sixth of the size (650 rounds measured instead of 100). The boots
    of 150 rounds stay nightly with every other check, lock proving included, and so does their control
    boot, because the proof that the leak detector finds a planted leak runs in it. The ceiling of 150
    stays for them and for chaos. The log check stays as it is, and no report is excused. The plain
    3.13 guest, with the same library code, keeps its nightly comparison.
  - **Cost and odds:** about 20 minutes of tests a week, as measured, and set-up. At 700 rounds 1 of 16
    comparisons was over, so a run may be red with nothing wrong about one week in eight. The number of
    rounds was not tuned further: that would be looking for a length that passes.
- **One control boot, kept apart by workload.** A control belongs to one guest, compiler, number of
  rounds and workload (ordinary, or with the leaking module loaded beside the others). Today it is
  kept by guest alone, which would compare unlike boots.
- **Not now: a second control boot.** By the model above the mean of two would bring one red night in
  four down to one in ten, for 2 to 2.5 machine hours a night. But none of the 174 boots was in fact
  over, so the nightly's own records come first (decided 2027-01-01). A guest that turns out to need
  it can get one later. That changes later runs only; a failure that has happened stays one.
- **Not taken:** more boots after one over the limit, all judged together. That is a retry. A
  boot over the limit fails the job and stays failed; boots after it only help to find the cause.
- **The check is proved every night.** A test of its own boots a guest with a module that leaks a
  known amount a round and passes only if the memory check, and nothing else, reports it. It runs in
  the GCC lanes job of 6.17 (plain guest, 1,200 rounds) and of 5.4 (plain guest, 300 rounds). Today
  such a run is made by hand with `KMODCOV_LEAK` and turns the whole target red. The amount, as the
  kernel allocates it, must exceed the limit even in the boot that lost least against its control
  (236 KiB less at 1,200 rounds, 256 less at 300, both on 6.17's plain guest; 5.4's were at most 48
  less): 512 bytes a round on the first (575 KiB in all),
  4 KiB a round on the second (1,000).

#### Smaller items

- 64-bit 2.6.16, debug and plain, gets a ceiling of 300 rounds: it leaves 9 finished kernel threads a round, with or
  without the library, and can start no process after about 450. `CEILINGS` then holds two kinds of
  reason, and says which applies. The 32-bit guest frees them and ran 600 rounds. The
  chaos lane's budget of loads comes from the same table, so it applies there too.
- The evidence text of the 11 plain entries in `kmodcov_route_support.json` still says that their
  guest column is not measured; it is brought up to date.

### 5.8 Rebuild and compare

A compare mode of the image workflow, monthly and by hand: rebuild published guests from their
recipe, upload nothing, and compare kernel image, configuration, build tree, source archive and
userland with the pins. A difference fails the run, names the asset and opens an issue.

Found on 2027-01-01, before building it:

- There are 28 published images. One guest per kernel era and run does not rebuild them all within a
  quarter. The list is split into three fixed parts of 10, 9 and 9, one a month, and a test asserts
  that every image is in exactly one.
- The source archive holds the id of the container image it was built in, and that id is new each
  time the container is built. It cannot come out identical as it is.
- The first guest release carries a tag from before the builder was in the tree. Each release in
  use needs a recorded revision from which it can be rebuilt.

So it starts with a measurement: one guest of each release in use, rebuilt by hand from that
revision, to learn which assets come out identical. An asset that cannot is compared member by
member and its known differences are recorded; a published release is never changed for it.
The mode runs with read-only rights, cannot reach the step that drafts a release, and opens its
issue from a separate job.

Decided 2027-01-01: this is a pull request of its own after the nightly job, because it shares no
code with it and its measurement is still to be made. #1972 then closes with the second of the two.

### 5.9 Rebuilding a published guest

`guests-4` republishes guests whose ids are already published: every debug base from 2.6.25
with each of its `-gcov` twins (fault injection, and `MAGIC_SYSRQ` for the task listing), and
all three 5.15 i386 guests, the plain one included (`CONFIG_COMPAT_32BIT_TIME`, without which
the guest's `sleep` returns at once). That is 16 guests and 64 assets. Before this section's
changes the image workflow cannot do it: release mode builds only guests with no pins, and the
upload guard refuses any asset name that a guests release already holds.

Rules that do not change: a published release is never edited or deleted; an old commit's pin
file keeps verifying against the releases it names; the workflow never names a guest itself.

#### The rebuild list is committed

- The pin file gains `rebuild`: guest ids, each with the release its assets are pinned to when
  the rebuild is asked for. It is empty except between the commit that asks for a rebuild and
  the commit that pins its result, and is reviewed like any other change.
- The plan of a release-mode run is the unpinned guests and the listed ones
  (`ids --unpublished` becomes `ids --to-build`, or keeps its name and gains the list; the
  builder's choice). No new dispatch input.
- A list is refused, in a unit test and again by the builder, when it names an id that is not
  in the recipe, an id that has no pins, a base without every twin that inherits its fragments,
  or a twin without its base. Both halves of a comparison pair are therefore always rebuilt
  together.
- A listed guest whose assets are no longer pinned to the release recorded beside it is refused
  by a unit test: the commit that pinned its result did not empty the list.
- The pin commit moves all four assets of every rebuilt guest (image, configuration, build
  tree, source archive) to the new release with their new digests, and empties the list. A
  guest whose four assets do not name one release is refused by a unit test.

#### The guard

- An asset of a listed guest, by its exact asset name, passes only when the release the pin
  file names for it holds it and no guests release with a higher number does, drafts included.
  (Earlier releases keep the superseded copies for good, so a guest can be rebuilt more than
  once.) An asset of any other guest is refused wherever it is held, as today.
- So a draft `guests-4` that already holds the rebuild stops a second run for `guests-5`, as a
  draft stops a second run today. The rule for an abandoned draft is unchanged: the maintainer
  deletes it first.
- Both guard calls (before the build and before the upload) and the workflow's own check that
  the target number is unused stay. That check also refuses a number that is not higher than
  every existing guests release, drafts included: a rebuild sent to a number left free below the
  pinned release would escape the "no higher number" rule and block every later rebuild of the
  guest (added in review, 2026-12-23).
- Added in review, 2026-12-23, for the owner to confirm with the pull request:
  - Release mode runs only on `main`. A probe runs on any ref; a release built from a branch
    would publish an unreviewed recipe, or leave a draft that blocks the run from `main`.
  - A release number has at most six digits, requested or existing, so no comparison of
    numbers can overflow and pass.
  - The draft is run on the bed before the owner publishes it: its assets downloaded, the pin
    commit prepared locally, test1 and the trees provisioned, `make kmodcov` green. A published
    release is never deleted and the guard refuses a later rebuild while a higher-numbered
    release holds the asset, so a bad published release could be superseded only by pinning it
    first; a bad draft is deleted.
  - The installed image is hashed again once the guest has logged in, and the guest is stopped
    if it is no longer the pin: the image could be replaced between the first hash and QEMU
    reading it.
  - The provisioning script holds a lock per tree while it clears, unpacks and stamps, so two
    runs cannot leave one's stamp on the other's tree.
- The shared userland is not a guest's asset; it is still checked byte-identical to its pin and
  is not uploaded again.

#### One build path

- All 16 guests, the 2.6.25 and 2.6.32 debug guests included, are built by the workflow. The
  plain 2.6.16 and 2.6.32 guests of `guests-3` were built there, so "never builds a 2.6 guest
  on a hosted machine" is no longer true and the provisioning page stops saying it. The debug
  2.6 builds on a hosted machine are measured in probe mode first. If one cannot be built
  there, a by-hand path is designed and reviewed then (how the run's plan leaves that guest
  out, the guard call, the upload into the same draft, and the check that the release is
  complete before it is published); this design does not assume one.
- The workflow's five-hour limit is a limit, not a measured duration: the probe run says
  whether 16 guests fit one run, and if not the release is built in two runs into one draft,
  which needs a stated exception to two rules kept above (the target number is unused; a draft
  that holds the asset refuses the run). That exception is designed, and reviewed, only if the
  measurement needs it; this design does not assume it.

#### Where the options go

- A published image's fragments are never edited unless that image is on the rebuild list.
  Fault injection is a new fragment listed by each debug base from 2.6.25 (the twins inherit
  it). `COMPAT_32BIT_TIME` is a new fragment listed by the three 5.15 i386 entries only; the
  shared i386 fragment, which older guests use, is not touched. The plain 5.15 i386 entry
  replaces its base's fragments, so it lists the new fragment itself and requires the symbol.
- The new symbols go under `required`, not `checks`: `checks` is copied into the matrix's
  column descriptions, and fault injection is not a check.
- After the re-pin the three 5.15 i386 lab entries drop their `timeout_style` override, and a
  bed test shows `sleep 2` taking two seconds on each.

#### The bed must run what the checkout pins

The ids were unique per image until now, so an installed image could not be the wrong one.
After a rebuild it can: test1 holds one image per id, replaced only when provisioning is run
again, and a peer checkout on older pins shares the bed. Debug images have no symbol versions,
so a module built against the old tree would load into the new kernel without complaint.

- Before a guest's unit is started, the suite compares the digest of the kernel image installed
  on test1 with the pin and fails, naming the provisioning command, on a difference. The shared
  userland is installed the same way but is never rebuilt, so it is not compared.
- A build tree on the development machine is used only when its stamp is the pinned digest of
  the tree's archive; the stager's shortcut for a tree that is already there checks the stamp,
  with staging on or off.
- The download cache is shared by every checkout and keyed by name. The provisioning script
  hashes and unpacks one private copy of what it fetched, and refuses it unless that digest is
  the pin (today it stamps whatever it hashed, and another checkout can replace the cached file
  between the hash and the unpacking). Keying the cache by digest is left to the builder if two
  checkouts on different pins are seen to refetch in turn.
- Provisioning does not restart a running unit; the lane refuses a unit that is already active,
  as today.

#### What is rerun, and what else moves

- The pull request that re-pins runs `make kmodcov` again and regenerates the matrix. An
  observation record gains the digest of the image it ran on (both images for a comparison of a
  guest with its twin; each is the digest the suite compared with the pin before starting that
  guest, and the collator refuses a record without them), kept through collation, so a
  regenerated matrix shows what it measured.
- Unit fixtures that describe a past release by its members keep doing so from data of their
  own, not from the current pins.
- The workflow's header and the provisioning page's release procedure are rewritten to this
  section.

Considered and not taken: new ids for the rebuilt guests (every lab entry, unit, golden and
matrix column renamed for an image that replaces the old one in every use); a rebuild list as
a dispatch input (unreviewed, and the workflow would name guests itself); uploading the whole
guest set into each release.

## 6. Landing shape

Three pull requests, each leaving the tree releasable. Splitting the second into 2a and 2b is a
change proposed after the approval of 2026-12-23, which the owner is asked to confirm:

1. **Plain guests** (closes #2212): 5.1, 5.2, 5.3, the matrix and docs for them. Needs
   `guests-3` published before its bed cells can pass.
2. **The lanes**, proposed in two parts. The reason for the split: the image workflow builds the
   revision it is dispatched on, and a branch is pushed only after a full gate, so the recipe that
   builds `guests-4` has to be gated and merged before the lanes that need its images can be.
   - **2a, rebuilding a published guest** (refs #1972, #2293): this amended spec, the bed
     safeguards, the rebuild list and its guard, and the recipe changes with the rebuild asked
     for (5.9). Probe runs are dispatched on its branch after its first gated push; the release
     run is dispatched on main after it merges.
   - **2b, the lanes** (refs #1972, closes #2293): starts with the commit that pins `guests-4`,
     the rebuilt images with fault injection, once the owner has published it; then 5.4, 5.5, 5.6
     and the error table.
3. **The nightly job and rebuild-and-compare** (closes #1972): 5.7, 5.8, provisioning for an x86_64
   host. Two pull requests, 5.7 first (decided 2027-01-01).

Measured first, because each can change the shape above:

1. A plain 2.6.16 and a plain 6.17 built in the workflow's probe mode (versioned symbols with
   gcc 4.7 on 2.6.16 are unproven), then what each loader does with each kind of module (5.2).
2. The hosted-machine measurements of 5.7.
3. One debug image with fault injection and the debugfs settings of 5.5, and the two 2.6.16
   candidates of section 4. Which fault-injection symbols each debug kernel resolves, and whether
   a failed `vmalloc` under page-allocation injection prints a call trace of its own, beside the
   injector's report, that the fault patterns would match.
4. Module loads until the lock prover stops, per debug kernel, under each chaos scenario.
5. One guest of each published release rebuilt from its recorded commit, before monthly byte
   comparisons are promised.
6. Whether the 2.6.25 and 2.6.32 debug guests build on a hosted machine, and how long 16 guests
   take (5.9).
7. The memory allowance per image, from the first full run, and that a known leak fails the
   check (5.4).
8. A removal of the coverage directory during a dump, and a filler racing a dump on a full
   filesystem (5.5).

Measured 2026-12-23 and no longer open: whether counter files are byte-identical between
identical rounds (5.4), and what a dump does on a read-only filesystem and on a full one with
nothing else writing (5.5).

## 7. Left to the builder

File and function names, the guest scripts' text, the allowances and ceilings (measured), the
free address block, the per-leg time limits (measured).

## 8. Decisions

Made by the owner, 2026-12-20:

- Every debug image from 2.6.25 gains fault injection; 2.6.16's allocation-failure coverage is
  measured first and may end as a documented gap.
- The design is approved as written, with its recommendations:
  1. If a dump truncates a valid counter file and the write that follows fails, the previous
     file is lost (5.5; worded from the measurement of 2026-12-23, since a full filesystem alone
     does not cause it). This landing documents it, and the chaos lane checks this outcome with
     a competing writer. Keeping the old file until the new one
     is complete, so counts keep accumulating in the filesystem across a failed dump, is wanted
     eventually and is filed as its own product change.
  2. Each debug base image keeps one short round trip in `make kmodcov` (5.3).
  3. Plain 2.6.16 cells are claimed when they pass, without the debug columns' attribution
     note (5.3).
  4. Three pull requests (6); a split of the second is proposed below.
  5. Two releases for the owner to publish when their drafts are ready:
     `ci-assets-kmodcov-guests-3` (plain images) and `ci-assets-kmodcov-guests-4` (debug images
     with fault injection).

Rebuilding a published guest: approved 2026-12-23 (5.9), with the corrections to 5.4 and 5.5 that
came with it. `ci-assets-kmodcov-guests-4` therefore also holds the plain 5.15 i386 guest.

Two facts measured on 2026-12-23 that those sections rest on:

- Counter files are byte-identical between identical rounds, at each of the three checkpoints, on
  the five guests measured (5.4).
- A dump that rewrites existing files on a full tmpfs succeeds when nothing else is writing. A
  first dump onto a full tmpfs fails with `ENOSPC` every time and leaves empty files (5.5). So on
  the guests measured, the loss described in decision 1 above needs another writer to take the
  freed page.

Made by the owner on 2026-12-24 and 2026-12-25, from the probe measurements (5.5):

- Which failures the kernel's injector makes and which the override makes, per kernel, is the
  table in 5.5. The override is used beyond 2.6.16, which the approval of 2026-12-20 did not
  foresee: on 2.6.32 for everything, and on 2.6.25, 3.13 and 4.4 for what the injector cannot fail
  there without the kernel breaking (the large buffers).
- On 2.6.25, 3.13 and 4.4 a registration is failed by the kernel's injector, switched on by the
  test module around its own registration call. The probe of that method ran without the
  kernel breaking (5.5); it did not compare files or reload without injection, which the lane
  does. The override is the fallback there only under the rule of 5.5, and with the
  owner's agreement.
- The lock prover reports the library's registration when the creation of its sysfs files fails:
  the files are created and rolled back under the lock their handlers take. The prover then
  switches itself off for the rest of the boot. That is a defect of the library, and it is fixed as
  a product change in the lanes' pull request; the lanes do not tolerate the report. It was seen
  on 5.4, 4.4 and 3.13; its absence elsewhere is not evidence that the path is sound there. The
  fix is committed before the scenario, and the `debug_locks` check of 5.4 fails if it regresses.

Made by the owner on 2026-12-26: the memory allowances are set from the first full run of the
stability lane, not from ten boots per image (5.4). Two boots of the 5.4 debug guest at 100 rounds
lost 220 and 224 KiB beyond their control. The rule that a loss growing with the rounds is
investigated was added while writing this down. On 2026-12-31 the owner approved six boots for an
image whose first two differ by more than 100 KiB, and the allowances that came of it.

Two changes made after that approval, to be pointed out to the owner in the pull request:

- The allocation-failure scenario leaves the injector's stack dump on and uses it as evidence
  (5.5).
- The lanes' work is proposed as two pull requests, 2a and 2b (6). The owner is asked to confirm
  the split.

Made by the owner on 2027-01-01, for 5.7:

- Nothing is cut before GitHub's machines are measured. One stability boot per debug guest a night
  and both weekly.
- Clang in the stability and chaos lanes on every guest. "All kernels should be able to build and
  insert a Clang module. That is the main purpose for all of the Kmodcov work."

Also made by the owner on 2027-01-01, after Astra had given its own choice on each:

1. One stability boot a night is counted per compiler: one with GCC and one with Clang (5.7).
2. 6.17's plain guest runs 1,200 rounds instead of 300. The limit stays.
3. 3.13's debug guest has its memory compared weekly, over 700 rounds with lock proving off, instead of
   nightly over 150. The limit stays. In the measurement 1 of 16 boots was over, with Clang (360 KiB
   against 256).
4. One control boot for the memory check for now, not two.
5. `full` no longer fails when no file was lost, and nothing is built to force the loss: no hook points
   in `kmodcov.c`, no held dump. "I'm not really convinced that it's that likely, and we seem to be
   putting a lot of work into it." This changes what decision 1 of 2026-12-20 asked of the chaos
   lane.
6. #2108, a fault of the library under Clang, is fixed in this pull request, before the rest.
7. Rebuild-and-compare is a pull request of its own (5.8).
8. The guests run in the bed's own `test1` container on GitHub, in place of the local launcher (4, 5.7).
