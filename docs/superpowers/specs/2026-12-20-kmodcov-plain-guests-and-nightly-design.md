# otto_kmodcov landing 3: plain guests, the stability and chaos lane, and the nightly job

Status: approved by the owner, 2026-12-20. It refines sections 4.7, 4.13, 4.14 and 9 of
`2026-12-10-kmodcov-kernels-2-6-16-design.md` (the parent design) for the third landing, and
replaces that design's "one build of each kernel" rule with the ruling of 2026-12-18.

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
driving a guest through otto like every other cell, with one guest-side script per scenario;
(b) extend the attribution harness. Chosen: (a). The lane must run on test1 by hand and on a
hosted machine at night, record observations into the matrix, and fail in the nightly's issue;
pytest cells already do all three. The attribution harness keeps its own job (classifying a
stop). The round loop itself runs inside the guest as one script per scenario, started once and
polled, because 150 rounds of one command per ssh round trip is slower than the guest work and
would hide interleavings; the script reports one line per round and the test checks every line.

**How the nightly reaches a guest.** The netcat transfer has the guest dial back to a listener
on the controlling host in one direction and the host dial a port chosen at run time in the
other, so QEMU's user-mode networking with fixed forwards cannot carry it. (a) A second launcher
that starts QEMU as a child process on a TAP device the job creates, with the guest's own
address, and a generated lab in which each guest is a direct host with no hop; (b) user-mode
networking with the shell transfer only; (c) recreate test1's systemd arrangement. Chosen: (a),
if the hosted machine lets the job create a TAP device (measured first; the job has root), with
(b) as the fallback and the netcat proof then staying on test1. The tests do not change: a
fixture picks the launcher from one environment switch, and the lab data comes from the same
guest table.

**Which images take fault injection.** The allocation-failure scenario needs
`CONFIG_FAULT_INJECTION` and `CONFIG_FAILSLAB` built in. The kernel gained fault injection in
2.6.20, so no configuration of 2.6.16 can have it. (a) Every debug image from 2.6.25 up gains
fault injection and is republished (nine base images and their six twins, since a twin is its
base plus one fragment); (b) a separate `fault` image on a few kernels; (c) leave the scenario
out. Chosen (owner, 2026-12-20): (a). It adds no image and no guest on test1, and every kernel
that can inject failures does. Its cost: the fifteen images are replaced by a new numbered
release, so the first two landings' cells are measured again on the new images (the gate runs
them), and attribution runs not yet made are made on the new images. The two 2.6.16 images are
not rebuilt, so the 2.6.16 clearance stands on the image it was measured on.

**Allocation failures on 2.6.16.** With no fault injection in that kernel, the candidates are a
test build of the library whose allocation macros are overridden through the library's
documented local-header override so that chosen allocations fail, or a test-only module that
fails them through a kernel probe. The override route is tried first (it changes no kernel
and no product source, but it tests a library built with a test header, which the page must
say); whichever is used is measured on the 2.6.16 debug guest before it is promised, and if
neither is clean the page says 2.6.16 has no allocation-failure coverage and why (owner,
2026-12-20: measure first; a documented gap is acceptable).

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
| plain | the access tests; the conformance suite, gcc and clang cells; the stability lane |
| debug | the access tests; one short round trip per image in `make kmodcov` (see below); the stability and chaos lanes under the checks |
| debug with kernel gcov (`-gcov`) | the two-method comparison, both halves, as today |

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
files by path, and their switches (venue, rounds, scenario) are declared with the other
`OTTO_KMODCOV_*` variables.

One test per guest image (plain and debug), one boot per test:

- A round: load the library, load both consumers, exercise, dump, reset, exercise, dump, unload
  all three (the unload dump). The counter files of each of the three checkpoints are moved
  aside, so every round starts with an empty coverage directory and no round's counts add to
  another's. The guest cannot decode a counter file, so the check is in two parts: on the
  guest, every round's files must be byte-identical to the first round's at the same
  checkpoint; on the host, the first round's, the last round's and any differing round's files
  are fetched in one batch and read with the real readers against the exact expected counts.
  If a kernel's files are measured not to be byte-stable between identical rounds, that kernel
  fetches and decodes every round. The loop runs inside the guest as one script, started once
  and polled, and reports one line per round; the test checks every line.
- Each image runs at least two boots a night, so an image under the 150-round ceiling still
  sees hundreds of rounds; the chaos lane's rounds do not count towards that.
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
  2.6.16 debug image (no lock prover) have no ceiling and run 300 by default. A ceiling is
  counted in module loads per boot, so the chaos lane, whose scenarios load more often per
  round, measures its own.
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
    rounds themselves run with it unmounted);
  - memory: coverage files deleted and caches dropped, then growth between round 50 and the
    last round compared with an allowance measured on that image over ten boots, against a
    control boot that runs the same rounds with an uninstrumented module. Before an allowance
    is trusted, a test module that leaks a known amount per round must make the check fail. The page states
    the smallest per-round leak each image's check can see. On a plain image this catches a
    gross leak only; the checked images are where a small one is found (slab debugging on all
    of them, the leak detector from 2.6.32).

### 5.5 The chaos lane

Marker `kmodcov_chaos`, carried with `kmodcov` only (same reasoning as 5.4). Runs on the debug
images; the writers and churn scenarios also run on the plain images. One boot per scenario,
each with its own round count under the image's ceiling.

Exactness under concurrency is defined, not assumed. One mutex serializes dump, reset,
registration and unregistration; the exercise does not take it, and a dump adds the live
counters and clears them in two steps, so an increment that lands between them, or a reset
that lands mid-exercise, changes a total by design. So each scenario runs in epochs: the
contending work starts and stops at barriers, counts how many of its operations overlapped the
rounds (an epoch with no overlap fails as vacuous), and exact totals are checked only at
quiescent checkpoints, after the contenders stop. What may differ during an epoch is stated per
scenario; a total that is wrong at a quiescent checkpoint is a lost update and a failure.

A scenario passes when every operation either completed or failed with an error the reference
lists for that operation, the end state below holds at the checkpoint, and the end-of-boot
checks of 5.4 hold.

| Scenario | What runs against the rounds | Expected end state |
|---|---|---|
| writers | four processes writing `dump` and `reset` in a loop | counts exact after the writers stop and one reset |
| two consumers | both consumers loaded at the same moment; then the second loads and unloads in a loop while the first dumps | both register; the first consumer's counts exact at each checkpoint |
| unload races | `rmmod` of the consumer while a `dump` write is in flight; `insmod` while the previous `rmmod` finishes | the write returns success or `-ENODEV`; the unload dump holds the totals |
| churn | eight writers creating, filling and deleting files beside the coverage directory, on a sized tmpfs so the guest's memory is not exhausted | counts exact |
| full | the coverage tmpfs filled to the last byte before a dump | the dump fails with `-ENOSPC`, the counts in memory are kept, the earlier file is lost (below) |
| read-only | remounted read-only before a dump, read-write after | the dump fails with `-EROFS`, counts are kept, the next dump holds the totals |
| removed | the coverage directory removed while a dump is writing | the library recreates it; the next dump holds the totals |
| allocation failure | allocations of the loading and dumping tasks made to fail (debug images from 2.6.25; 2.6.16 per section 4) | load or dump fails with `-ENOMEM` or completes; nothing leaks; a later round is exact |

- **The error list.** The reference has prose for three errors and no table. The lanes'
  pull request writes the table, per operation (load, dump, reset, unload), including the
  errors that are the module loader's and not the library's, before any scenario is judged
  against it. An errno outside the table is a finding in the reference or the library, decided
  per case.
- **A dump onto a full filesystem.** The library truncates a counter file before writing it,
  so a dump that then fails leaves the previous good file destroyed; if the unload dump fails
  too, that load's counts are gone. This landing documents that as the behaviour and the
  scenario checks exactly it (the `full` row's end state: the failed dump reports its error,
  the counts in memory are kept, and after space is freed the next dump holds the totals since
  the last successful dump). Keeping the old file until the new one is complete is a separate
  product change (section 8).
- **Allocation failures.** They need `CONFIG_FAULT_INJECTION_DEBUG_FS` and debugfs mounted for
  the scenario: the per-task filter, failing allocations that may sleep (every allocation the
  library makes may), and silencing the injector's own stack dump are debugfs settings, and a
  boot parameter alone would fail allocations of the whole system or none of the library's. The
  large buffers are `vmalloc` below 4.12, which needs page-allocation failures as well. From
  4.14 the scenario sweeps deterministically with the per-task fail-nth file; below, a
  probability with the task filter. The scenario must show at least one injected failure in a
  registration and one in a dump, separately, or it fails as vacuous.
- **Interleaving.** Every guest has two CPUs and preemption. Under emulation on the arm64 dev
  VM the two virtual CPUs take turns on one thread; on the hosted x86_64 machine they run in
  parallel. A night's failure may therefore not reproduce on test1. Every observation records
  the accelerator and the host architecture.
- The removed and full scenarios state how the fault is witnessed (the script confirms the
  directory was gone, or the filesystem full, while a dump was in flight) and end by restoring
  writable storage, dumping again and checking the kept counts.
- A failing scenario keeps the console log (drained continuously), the kernel log and where
  each task was: a task listing through sysrq where the image has it (plain images and the
  rebuilt debug images gain `MAGIC_SYSRQ`; the 2.6.16 debug images do not have it), and on
  every image the QEMU monitor's register samples, as the attribution harness already takes
  them. The evidence is collected before teardown and uploaded even when the job fails.

### 5.6 Running the lanes, and where their results go

- By hand: `make kmodcov-nightly` (bed lease, test1's guests), with `KMODCOV_GUESTS`,
  `KMODCOV_ROUNDS` and a scenario selector. Not part of `gate-tip`, `make coverage` or
  `make release`.
- The committed matrix does not take the lanes' results: it must equal what the tree
  generates, and a hosted job cannot commit. The nightly uploads the lanes' observation records
  as an artifact, and the matrix page links to the nightly workflow for them. The committed
  matrix keeps what `make kmodcov` measures.

### 5.7 The nightly job

Measured before it is sized (the parent design's outstanding measurement), on `ubuntu-latest`:
whether `/dev/kvm` is usable; ten boots each of an SMP 2.6.16, 2.6.25 and 6.17 guest under
hardware virtualization, watching timer calibration and soft-lockup reports (neither old kernel
has run under it in this project); boot to login and one conformance cell with and without it;
and 150 rounds on one address-checker debug image, which is what sizes a leg.

- Launcher: `OTTO_KMODCOV_VENUE=local` makes the guest fixture start QEMU as a child process:
  a TAP device with the guest's own address (user-mode networking with forwarded telnet and ssh
  if the hosted machine refuses a TAP), the serial console on a socket with a log file, a
  monitor socket, the two-socket CPU topology the guests need, the default CPU model on every accelerator, and
  hardware virtualization when the leg asks for it. A leg sized for hardware virtualization
  fails if it is not there; it never falls back silently. The lab for that venue is generated
  from the guest table: each guest a direct host, no hop. On the TAP arrangement both transfers work
  as on test1; on the fallback only the shell transfer is offered and the page says the netcat
  proof is test1's.
- Inputs: guest images and build trees from the guest releases; the era containers' packages
  and compilers from the inputs release. The x86_64 clang 21 packages are already pinned there:
  provisioning learns to pick the packages and library directory of the host's architecture.
  No new inputs release is expected; the measurement confirms the packages run on the hosted
  machine.
- Caching: the fetched assets, keyed on the pin file and the leg, as the BusyBox artifacts are.
  A cached asset is still checked against its pin on every use, and one step per night checks
  that the release still serves every pinned asset unchanged.
- Legs do not cancel each other (`fail-fast: false`); evidence uploads run on failure.
- Shape: a matrix job, one leg per guest kernel (its plain, debug and twin images), each with a
  time limit set from the measurement; added to the nightly's failure report. A leg runs that
  kernel's conformance cells, comparison, stability lane and chaos lane.
- If a leg cannot fit, that kernel's chaos lane moves to alternate nights before any round count
  is cut, and the page says so.
- The parent design's fallback (a published builder image) is taken only if old userlands are
  measured to misbehave in containers on the hosted kernel.

### 5.8 Rebuild and compare

The image workflow gains a compare mode, on a monthly schedule and by hand: rebuild published
guests from the recipe at the commit that pinned them, upload nothing, and compare each kernel
image, configuration, build tree, source archive and the shared userland with the pins. The
compare mode is separate from publishing (today an empty selector means publish). Each release
records its build commit, inputs release and asset list, so the right recipe is rebuilt.
Each run takes one guest per kernel era and
rotates, so every guest is rebuilt within a quarter without a five-hour run. A difference fails
the run, names the asset, and opens an issue. Whether each image rebuilds byte-identical has
not been measured: the first runs are the measurement, and an image that cannot be made
identical is recorded with its differing members, per the parent design.

## 6. Landing shape

Three pull requests, each leaving the tree releasable:

1. **Plain guests** (closes #2212): 5.1, 5.2, 5.3, the matrix and docs for them. Needs
   `guests-3` published before its bed cells can pass.
2. **The lanes** (refs #1972): 5.4, 5.5, 5.6, the error table, and the debug images with fault
   injection (`guests-4`).
3. **The nightly job and rebuild-and-compare** (closes #1972): 5.7, 5.8, provisioning for an x86_64 host.

Measured first, because each can change the shape above:

1. A plain 2.6.16 and a plain 6.17 built in the workflow's probe mode (versioned symbols with
   gcc 4.7 on 2.6.16 are unproven), then what each loader does with each kind of module (5.2).
2. The hosted-machine measurements of 5.7.
3. One debug image with fault injection and the debugfs settings of 5.5, and the two 2.6.16
   candidates of section 4.
4. Module loads until the lock prover stops, per debug kernel, under the chaos scenarios.
5. One guest of each published release rebuilt from its recorded commit, before monthly byte
   comparisons are promised.

## 7. Left to the builder

File and function names, the guest scripts' text, the allowances and ceilings (measured), the
free address block, the per-leg time limits (measured).

## 8. Decisions

Made by the owner, 2026-12-20:

- Every debug image from 2.6.25 gains fault injection; 2.6.16's allocation-failure coverage is
  measured first and may end as a documented gap.
- The design is approved as written, with its recommendations:
  1. A dump onto a full filesystem destroys the previous counter file (5.5). This landing
     documents it and the chaos lane checks exactly it. Keeping the old file until the new one
     is complete, so counts keep accumulating in the filesystem across a failed dump, is wanted
     eventually and is filed as its own product change.
  2. Each debug base image keeps one short round trip in `make kmodcov` (5.3).
  3. Plain 2.6.16 cells are claimed when they pass, without the debug columns' attribution
     note (5.3).
  4. Three pull requests (6).
  5. Two releases for the owner to publish when their drafts are ready:
     `ci-assets-kmodcov-guests-3` (plain images) and `ci-assets-kmodcov-guests-4` (debug images
     with fault injection).
