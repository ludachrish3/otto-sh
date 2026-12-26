"""otto_kmodcov conformance on the old-kernel guests: real loads, exact counts, one cell at a time.

    OTTO_KMODCOV_GUEST_CELLS=kg2625-64-plain/gcc uv run pytest \\
        tests/e2e/cov/test_kmodcov_conformance_e2e.py -m kmodcov -n0 --no-cov

(`make kmodcov` sets the variable from KMODCOV_GUEST_CELLS.) A cell is one guest
and one build route (tests/e2e/cov/_kmodcov_cells.py). Per cell the library, the
demo and the second consumer are built on the dev VM against the guest's
published build tree, with the guest kernel's era gcc through kbuild or with clang 21 by the
reference's no-kbuild script, and the other family's demo with the other route;
the guest is booted once (tests/e2e/cov/_kmodcov_guests.py), the modules are
carried to it through test1, and every test loads what it needs from nothing
loaded and an empty ``cov_dir`` (``fresh_modules``), so the tests pass in any
order and alone. Every result is read over telnet, never the serial console;
counters are read from the ``.gcda`` files fetched off the guest by that gcc's gcov or,
on a clang cell, by llvm-cov 21 (also the guest's ``toolchain.gcov`` for that
cell's ``otto test --cov``).
The kernel log is read in windows that leave no line unread
(``KernelLogWatch`` in tests/e2e/cov/_kmodcov_cells.py): each test's body from its
marker; the unload of what a test left loaded, exit dumps included, by the next test's
setup before it writes its marker, named for the test that left them; and the cell's
final unload before the guest stops. Every window must hold no fault report. A debug
2.6.16 cell, named by hand, runs only while the attribution note clears it.

The demo's mix (``MIX``, the one tests/project5/tests/test_kmod_guest.py runs
too): ``limit 3``, six ``enqueue``s (three refused full) and a ``drain``, all
through the ``cmd`` parameter. The lines read are named by their statements:
``q->enqueued++;`` (3 per mix) and ``q->drained += n;`` (1) in demo_policy.c;
``err = demo_enqueue(...)`` (6), the init routine's ``pr_info("loaded``
and the exit routine's ``pr_info("unloaded after`` in demo_main.c.

What kmodcov-reference.md states, and the test that covers each statement:

- the library loads and carries ``<otto version>+kmodcov<n>``: the loaded module's
  ``version`` equals what otto's ``modinfo_version()`` reads off the built ``.ko``, with
  interface ``n``: ``test_library_loads_with_the_version_and_interface_of_its_build``
  (no otto command reads a loaded library's version; that is otto's own reading of the
  file it ships)
- registering creates the write-only ``dump`` and ``reset`` files:
  ``test_consumer_control_files_have_documented_modes``
- the module method needs no debugfs: ``test_debugfs_is_not_mounted_during_module_method_tests``
- a dump writes ``<cov_dir>/<absolute object path>.gcda``, one per instrumented unit, and
  the sentinels contribute none:
  ``test_exercise_then_dump_writes_one_file_per_unit_with_exact_counts``
- the init routine counts at load: the same test
- two dumps in one load add without double counting:
  ``test_mid_run_dump_then_unload_dump_does_not_double_count``
- ``reset`` zeroes the live counters and the accumulator:
  ``test_reset_zeroes_then_counts_are_exact`` (live counters) and
  ``test_two_consumers_keep_independent_counts`` (an accumulator already dumped)
- the exit routine's dump writes the counters at unload:
  ``test_unload_writes_counters_and_leaves_nothing``
- counts accumulate across loads: ``test_loading_again_sums_with_the_earlier_capture``
- each consumer has its own accumulator: ``test_two_consumers_keep_independent_counts``
- a consumer of the other compiler family fails ``insmod`` with ``Unknown symbol``:
  ``test_a_consumer_from_the_other_compiler_family_is_refused``
- a dump that cannot write fails the ``dump`` write with the error, names each file in
  the kernel log, and keeps the counts for the next dump:
  ``test_an_unwritable_cov_dir_reports_and_leaves_modules_working``
- on 2.6.16 the library is loaded first: every test loads it first; otto's own
  on-demand load: ``test_otto_test_cov_end_to_end_report_has_exact_hits``
- the report tracks the instrumented units and shows branches:
  ``test_otto_test_cov_end_to_end_report_has_exact_hits``

- modules built by the no-kbuild script (its ``--vermagic`` on 2.6.16, its PLT32
  rewrite) load and count: every test on a clang cell

Not stated by the reference, covered here: a library held by a consumer does not
unload (``test_library_cannot_unload_while_a_consumer_holds_it``).

Stated and covered by no test here (findings), in the order the reference gives them:

- a module registered twice without an unregister is refused with ``-EBUSY``;
- a control file that cannot be created fails the registration;
- ``cov_dir`` must be absolute (``kmodcov.c`` refuses a relative one at registration);
  one longer than 4094 bytes fails ``insmod`` with ``-ENOSPC`` and the kernel's
  parameter message;
- the seed rules of counts across loads: a reset before the first dump never reads the
  file, a file of another build is overwritten with a kernel-log line, a file that
  cannot be read is kept and retried, and the unload's last retry;
- a gcc consumer of another major is refused at ``KMODCOV_INIT()`` with ``-EPROTO`` and
  both majors in the kernel log (the guests have one gcc);
- a unit laid out differently from the library's gcc fails the load with ``-EINVAL``
  (gcc 4.7/4.8 layout check);
- on 2.6.16 a consumer's ``depends`` is empty and on 2.6.25 it names ``otto_kmodcov``
  (load order is relied on, the field is not read); the 2.6.16 modpost warnings and
  the copied ``Module.symvers`` before 2.6.26 (the build columns assert those);
- the build variables (``KDIR``, ``ARCH``, ``CC``, ``KMAKEFLAGS``), the kbuild flag
  names before 2.6.24, the ``kmodcov_local.h`` overrides and the arms of
  ``kmodcov_compat.h`` beyond the one each guest's kernel compiles in;
- the no-kbuild route's refusals (a tree that is not x86, a sub-architecture with
  its own headers, a 2.6.16 tree without ``--vermagic``) and ``--keep-plt32``;
- the init routine is lost to a module loaded before the run, and the exit routine to
  one still loaded at the fetch;
- the report's caveats for clang's header records and for optimised line counts.

Carries ``kmodcov``: excluded from every default lane, selected by `make kmodcov`.
"""

import asyncio
import json
import re
import shutil
import subprocess
import time

import pytest
import pytest_asyncio

from otto import layout
from otto.coverage.store.model import CoverageStore
from otto.kmodcov import interface_of, modinfo_version
from tests._fixtures.kmodcov_kernel_log import FORCED_MODULE, forced_taint
from tests._fixtures.kmodcov_matrix import CLEARANCE, cleared
from tests._fixtures.kmodcov_routes import conformance_guests
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e._otto_subprocess import PROJECT5, run_otto
from tests.e2e.cov._kmod_assertions import (
    DEMO_POLICY_SWITCH_LINE,
    has_a_taken_and_an_untaken_branch,
)
from tests.e2e.cov._kmodcov_cells import (
    CELL_LAB,
    CELL_REPORT_LAB,
    IN_PLACE_TREES,
    LLVM_COV,
    KernelLogWatch,
    build_cell,
    cell_overlay,
    cells_from_env,
    compiler_version,
    ottopath,
    staged_order,
    trees_kept_as_found,
    unknown_symbol,
)
from tests.e2e.cov._kmodcov_guests import RESULTS_DIR, guest_session, hop_context
from tests.e2e.cov._kmodcov_session import (
    COV,
    DEMO,
    DEMO2,
    DRAINED,
    ENQUEUE_CALLS,
    ENQUEUED,
    EXIT_LINE,
    INIT_LINE,
    LIB,
    MIX,
    RO,
    TICKS,
    UNITS,
    CellSession,
    Guest,
    final_unload,
    hits,
    host_for,
    prepare,
    unload_all,
)
from tests.e2e.cov._project5_build import (
    Toolchain,
    _hits,
    _record,
    forget_toolchain,
    note_toolchain,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.asyncio,
    pytest.mark.xdist_group("kmodcov_guests"),
]

# Every cell of one build tree runs back to back: one staging of the tree serves them.
CELLS = staged_order(cells_from_env())
KMODCOV_H = CHECKOUT_ROOT / "src" / "otto" / "kmodcov" / "kmodcov.h"
KMODCOV_N = int(
    re.search(r"^#define KMODCOV_INTERFACE (\d+)$", KMODCOV_H.read_text(), re.MULTILINE).group(1)  # type: ignore[union-attr]
)


@pytest.fixture(scope="module", params=[c.column for c in CELLS], ids=[c.id for c in CELLS])
def kmodcov_guest(request, tmp_path_factory, kmodcov_tree_stager, kmodcov_cell_builds):
    """The cell, built on the dev VM, its guest booted once, the modules pushed to it."""
    forget_toolchain(request.config, request.param)
    (c,) = [c for c in CELLS if c.column == request.param]
    kmodcov_tree_stager.hold([c.kernel_id])
    if c.needs_attribution:
        assert cleared(c.column), (
            f"{c.id}: the cell runs only while the first line of its clearance note, "
            f"{CLEARANCE[c.column]}, clears it"
        )
    results = RESULTS_DIR / "cells" / c.column
    if results.exists():
        shutil.rmtree(results)
    results.mkdir(parents=True)
    scratch = tmp_path_factory.mktemp(c.column)
    # The cell builds in project5's own trees, which other lanes share: its modules
    # stay at the products' paths while it runs, and the trees read back as found
    # once it is over, or its build failed.
    with trees_kept_as_found(IN_PLACE_TREES, tmp_path_factory.mktemp(f"{c.column}-trees")):
        t0 = time.monotonic()
        build = build_cell(c, scratch)
        (results / "build.log").write_text(build.output)
        # The version controls of this cell build from these copies, not again.
        kmodcov_cell_builds.put(c.column, build, scratch / "cached")
        built = time.monotonic()
        session = CellSession(c, build, results, scratch)
        session.timings["build_s"] = built - t0
        started = time.monotonic()
        with hop_context(), guest_session(c.guest, results_dir=results) as booted:
            session.timings["boot_to_login_s"] = booted.boot_to_login_s
            session.timings["start_to_login_s"] = time.monotonic() - started
            pushed = time.monotonic()
            other = scratch / "otto_kmod_demo_other.ko"
            shutil.copy(build.control.ko, other)
            release = asyncio.run(
                prepare(session, [build.lib_ko, build.demo_ko, build.demo2_ko, other])
            )
            session.timings["push_s"] = time.monotonic() - pushed
            note_toolchain(
                request.config,
                Toolchain(
                    c.column,
                    {},
                    compiler_version=compiler_version(c),
                    kernel_release=release,
                    image_sha256=booted.image_sha256,
                ),
            )
            tests_begin = time.monotonic()
            yield session
            session.timings["tests_s"] = time.monotonic() - tests_begin
            asyncio.run(final_unload(session))
            stop_begins = time.monotonic()
        session.timings["stop_s"] = time.monotonic() - stop_begins
        session.timings["session_s"] = time.monotonic() - started
    with (RESULTS_DIR / "cell-timings.txt").open("a") as log:
        log.write(f"{c.id} " + " ".join(f"{k}={v:.1f}" for k, v in session.timings.items()) + "\n")


@pytest_asyncio.fixture
async def guest(kmodcov_guest, request):
    host = await host_for(kmodcov_guest)
    yield Guest(kmodcov_guest, host, KernelLogWatch.marker_for(request.node.name))
    await host.close()


@pytest_asyncio.fixture(autouse=True)
async def fresh_modules(guest):
    """No otto module loaded, no ``cov_dir`` left, the log read and marked: every test starts here.

    Unloading what the previous test left runs its exit dumps; this test's marker is
    then written and the log read once, and a fault before the marker is named for that
    test.
    """
    await unload_all(guest.host)
    await guest.ok(f"rm -rf {COV[DEMO]} {COV[DEMO2]}")
    faults = await guest.open_window()
    assert faults == [], (
        f"{guest.session.cell.guest}'s kernel log while unloading what "
        f"{guest.session.watch.owner_of_last_window} left loaded:\n" + "\n".join(faults)
    )
    yield


@pytest_asyncio.fixture(autouse=True)
async def kernel_log_is_clean(fresh_modules, guest):
    """After the test: the module loaded cleanly, and its log is kept either way.

    The kernel log since the marker holds no fault report and no version diagnostic
    but those the test predicted (``guest.expected``), and the forced-module taint is
    not set: read from the kernel, or from the log where it has no taint file.
    """
    yield
    log = await guest.ok("dmesg")
    name = guest.marker.split(" ", 1)[1]
    kept = guest.session.results / f"{name.replace('/', '-')}.dmesg"
    tail = KernelLogWatch.keep(kept, log, guest.marker)
    faults = guest.session.watch.end(log, guest.expected)
    assert faults == [], f"{guest.session.cell.guest}'s kernel log during {name}:\n" + "\n".join(
        faults
    )
    taint = await guest.taint()
    assert not forced_taint(taint, tail), (
        f"{guest.session.cell.guest}: the forced-module taint ({FORCED_MODULE}) is set "
        f"after {name}: taint {taint}"
    )


async def test_library_loads_with_the_version_and_interface_of_its_build(kmodcov_guest, guest):
    await guest.load(LIB)
    on_guest = await guest.ok(f"cat /sys/module/{LIB}/version")
    version = modinfo_version(kmodcov_guest.build.lib_ko)
    assert version is not None
    assert on_guest == version
    assert version.endswith(f"+kmodcov{KMODCOV_N}")
    assert interface_of(version) == 2


async def test_consumer_control_files_have_documented_modes(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    for name in ("dump", "reset"):
        assert await guest.ok(f"stat -c %a /sys/module/{DEMO}/kmodcov/{name}") == "200"


async def test_exercise_then_dump_writes_one_file_per_unit_with_exact_counts(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    await guest.cmd(DEMO, *MIX)
    await guest.dump(DEMO)
    listing = await guest.ok(f"find {COV[DEMO]} -name '*.gcda' -type f")
    paths = sorted(listing.split())
    assert paths == sorted(guest.gcda_path(DEMO, u) for u in UNITS[DEMO])
    # A versioned kbuild names each object, and so its .gcda, .tmp_<unit>.
    gcda_names = [p.rsplit("/", 1)[1].removeprefix(".tmp_") for p in paths]
    assert sorted(gcda_names) == ["demo_main.gcda", "demo_parse.gcda", "demo_policy.gcda"]
    sizes = [int(s) for s in (await guest.ok(f"stat -c %s {' '.join(paths)}")).split()]
    assert all(size > 0 and size % 4 == 0 for size in sizes), sizes
    counts = await guest.counts(DEMO)
    assert hits(counts, ENQUEUED) == 3
    assert hits(counts, DRAINED) == 1
    assert hits(counts, ENQUEUE_CALLS) == 6
    assert hits(counts, INIT_LINE) == 1
    assert hits(counts, EXIT_LINE) == 0


async def test_reset_zeroes_then_counts_are_exact(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    await guest.cmd(DEMO, *MIX)
    rc, out = await guest.write(f"/sys/module/{DEMO}/kmodcov/reset", "1")
    assert rc == 0, out
    await guest.cmd(DEMO, "enqueue 1", "drain")
    await guest.dump(DEMO)
    counts = await guest.counts(DEMO)
    assert (hits(counts, ENQUEUED), hits(counts, DRAINED), hits(counts, ENQUEUE_CALLS)) == (1, 1, 1)


async def test_mid_run_dump_then_unload_dump_does_not_double_count(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    await guest.cmd(DEMO, *MIX)
    await guest.dump(DEMO)
    rc, out = await guest.rmmod(DEMO)
    assert rc == 0, out
    counts = await guest.counts(DEMO)
    assert hits(counts, ENQUEUED) == 3
    assert hits(counts, ENQUEUE_CALLS) == 6
    assert hits(counts, EXIT_LINE) == 1


async def test_unload_writes_counters_and_leaves_nothing(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    await guest.cmd(DEMO, *MIX)
    for module in (DEMO, LIB):
        rc, out = await guest.rmmod(module)
        assert rc == 0, out
    counts = await guest.counts(DEMO)
    assert hits(counts, EXIT_LINE) == 1
    assert hits(counts, ENQUEUED) == 3
    loaded = await guest.ls("/sys/module")
    assert DEMO not in loaded
    assert LIB not in loaded


RMMOD_EXIT_AFTER_A_REFUSAL = {
    # Keyed by version as a proxy: the cause is the build option (BusyBox's small
    # modutils or its full rmmod), which these two guests' builds pair with these
    # versions. Another build of either version may differ, and then fails here, loudly.
    # The 32-bit guests' BusyBox is built with the small modutils: modprobe-small.c
    # prints the refusal and jumps to its end (1.21.1 modutils/modprobe-small.c:592-595),
    # process_module returns nothing (:648-652, "TODO: return load attempt result"),
    # and modprobe_main returns EXIT_SUCCESS whatever happened (:875-882).
    "1.21.1": 0,
    # The 64-bit guests' rmmod is modutils/rmmod.c, which dies on the failed
    # delete_module (1.35.0 modutils/rmmod.c:71-74, bb_perror_msg_and_die).
    "1.35.0": 1,
}
"""The exit status of the guest's ``rmmod`` after the kernel refuses an unload, by BusyBox
version: a fact about the host's tool, recorded so a guest whose tool changes fails loudly."""


async def test_library_cannot_unload_while_a_consumer_holds_it(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    rc, out = await guest.rmmod(LIB)
    # The kernel's refusal: the library stays, held by the consumer, and the tool says why.
    loaded = await guest.ls("/sys/module")
    assert LIB in loaded
    assert DEMO in loaded
    modules = (await guest.ok("cat /proc/modules")).splitlines()
    (row,) = [line.split() for line in modules if line.split()[0] == LIB]
    assert int(row[2]) >= 1, row
    assert DEMO in row[3].split(","), row
    assert LIB in out, out
    assert "Resource temporarily unavailable" in out, out
    # The host tool's exit status, read against the table for this guest's BusyBox.
    banner = await guest.ok("busybox | head -n 1")
    version = banner.split()[1].removeprefix("v")
    assert version in RMMOD_EXIT_AFTER_A_REFUSAL, f"no recorded rmmod exit status for {banner!r}"
    assert rc == RMMOD_EXIT_AFTER_A_REFUSAL[version], (version, rc, out)


async def test_loading_again_sums_with_the_earlier_capture(kmodcov_guest, guest):
    await guest.load(LIB)
    for _load in range(2):
        await guest.load(DEMO)
        await guest.cmd(DEMO, *MIX)
        rc, out = await guest.rmmod(DEMO)
        assert rc == 0, out
    counts = await guest.counts(DEMO)
    assert hits(counts, ENQUEUED) == 3 + 3
    assert hits(counts, INIT_LINE) == 2
    assert hits(counts, EXIT_LINE) == 2


async def test_two_consumers_keep_independent_counts(kmodcov_guest, guest):
    await guest.load(LIB, DEMO, DEMO2)
    await guest.cmd(DEMO, *MIX)
    await guest.cmd(DEMO2, "tick 4")
    await guest.dump(DEMO)
    await guest.dump(DEMO2)
    demo, demo2 = await guest.counts(DEMO), await guest.counts(DEMO2)
    assert hits(demo, ENQUEUE_CALLS) == 6
    assert hits(demo2, TICKS) == 4

    rc, out = await guest.write(f"/sys/module/{DEMO2}/kmodcov/reset", "1")
    assert rc == 0, out
    await guest.cmd(DEMO2, "tick 2")
    await guest.dump(DEMO)
    await guest.dump(DEMO2)
    demo, demo2 = await guest.counts(DEMO), await guest.counts(DEMO2)
    assert hits(demo, ENQUEUE_CALLS) == 6
    assert hits(demo2, TICKS) == 2

    md5_of_demo_files_before = await guest.md5(DEMO)
    await guest.dump(DEMO2)
    md5_of_demo_files_after = await guest.md5(DEMO)
    assert md5_of_demo_files_before == md5_of_demo_files_after

    rc, out = await guest.rmmod(DEMO2)
    assert rc == 0, out
    await guest.cmd(DEMO, "enqueue 1")
    rc, out = await guest.write(f"/sys/module/{DEMO}/kmodcov/dump", "1")
    assert rc == 0, out
    assert hits(await guest.counts(DEMO), ENQUEUED) == 3 + 1


def other_family_refusal(control, attempts: int) -> "tuple[str, ...]":
    """The kernel-log lines the refused other-family control prints, and only those.

    One ``Unknown symbol`` per symbol the library does not give it (its coverage
    hooks, and on a versioned tree each registration symbol it takes at another
    CRC), and one ``disagrees about version of symbol`` per such registration symbol,
    all of it once per time ``insmod`` asks the kernel (*attempts*).
    """
    return attempts * (
        *(f"{DEMO}: Unknown symbol {s}" for s in sorted(control.expected_unresolved)),
        *(
            f"{DEMO}: disagrees about version of symbol {s}"
            for s in sorted(control.version_mismatches)
        ),
    )


async def test_a_consumer_from_the_other_compiler_family_is_refused(kmodcov_guest, guest):
    attempts = await guest.insmod_attempts()
    guest.expected = other_family_refusal(kmodcov_guest.build.control, attempts)
    await guest.load(LIB)
    rc, out = await guest.insmod("otto_kmod_demo_other.ko", COV[DEMO])
    assert rc != 0, out
    dmesg_tail = await guest.dmesg_tail()
    refusals = [line for line in dmesg_tail.splitlines() if "Unknown symbol" in line]
    assert any(DEMO in line for line in refusals), dmesg_tail
    # The symbols named are exactly the other family's hooks the control's own
    # `nm -u` lists, none of which this library exports.
    missing = {unknown_symbol(line) for line in refusals if DEMO in line}
    control = kmodcov_guest.build.control
    assert missing == control.expected_unresolved, dmesg_tail
    # On a versioned tree, built against a library of its own family, the control
    # may take a registration symbol at another CRC: one "disagrees" line for each
    # such symbol, and no other version line. Unversioned, there is none.
    versions = [
        line
        for line in dmesg_tail.splitlines()
        if DEMO in line
        and (
            "version of symbol" in line
            or "no version for" in line
            or "no symbol version for" in line
        )
    ]
    disagreeing = sorted(
        line.rsplit(" ", 1)[1] for line in versions if "disagrees about version of symbol" in line
    )
    assert disagreeing == sorted(list(control.version_mismatches) * attempts), dmesg_tail
    assert len(versions) == len(disagreeing), dmesg_tail
    assert DEMO not in await guest.ls("/sys/module")


async def test_an_unwritable_cov_dir_reports_and_leaves_modules_working(kmodcov_guest, guest):
    cov_dir = f"{RO}/cov"
    await guest.ok(f"mkdir -p {RO} && mount -t tmpfs tmpfs {RO} && mkdir {cov_dir}")
    await guest.ok(f"mount -o remount,ro {RO}")
    await guest.load(LIB)
    await guest.load(DEMO, cov_dir=cov_dir)
    await guest.cmd(DEMO, *MIX)
    rc, out = await guest.write(f"/sys/module/{DEMO}/kmodcov/dump", "1")
    assert rc != 0, out
    assert "Read-only file system" in out
    dmesg_tail = await guest.dmesg_tail()
    assert f"{DEMO}: writing {cov_dir}/" in dmesg_tail, dmesg_tail
    assert "failed: -30" in dmesg_tail, dmesg_tail
    loaded = await guest.ls("/sys/module")
    assert DEMO in loaded
    assert LIB in loaded
    await guest.ok(f"mount -o remount,rw {RO}")
    rc, out = await guest.write(f"/sys/module/{DEMO}/kmodcov/dump", "1")
    assert rc == 0, out
    assert hits(await guest.counts(DEMO, cov_dir), ENQUEUE_CALLS) == 6


async def test_debugfs_is_not_mounted_during_module_method_tests(kmodcov_guest, guest):
    await guest.load(LIB, DEMO)
    await guest.cmd(DEMO, *MIX)
    await guest.dump(DEMO)
    assert "debugfs" not in await guest.ok("cat /proc/mounts")
    if kmodcov_guest.cell.guest in conformance_guests():
        # A plain kernel is built without debugfs at all.
        assert "debugfs" not in await guest.ok("cat /proc/filesystems")


async def test_otto_test_cov_end_to_end_report_has_exact_hits(kmodcov_guest, tmp_path):
    """``otto test --cov`` on the guest: load, the mix, unload (its exit dump), fetch; report."""
    c = kmodcov_guest.cell
    overlay = cell_overlay(
        tmp_path / "overlays", c.guest, gcov=LLVM_COV if c.compiler == "clang21" else None
    )
    # The coverage tool this cell's lab names for the guest, recorded with its banner:
    # llvm-cov 21.1.8 for a clang cell (another llvm-cov is on PATH), the gcov wrapper of
    # the guest's build column under this run's kernels directory for a gcc cell.
    lab_doc = json.loads((tmp_path / "overlays" / "kmodcov_cell_lab.json").read_text())
    (element,) = [e for e in lab_doc["elements"] if e["name"] == c.guest]
    (gcov,) = {h["toolchain"]["gcov"] for h in element["hosts"]}
    banner = await asyncio.to_thread(
        subprocess.run, [gcov, "--version"], check=False, capture_output=True, text=True
    )
    (kmodcov_guest.results / "coverage-tool.txt").write_text(
        f"toolchain.gcov = {gcov}\n$ {gcov} --version\nexit {banner.returncode}\n"
        f"{banner.stdout}{banner.stderr}"
    )
    assert gcov == c.gcov[0], gcov
    assert banner.returncode == 0, banner.stderr
    assert compiler_version(c) in banner.stdout.splitlines()[0], banner.stdout
    xdir = tmp_path / "xdir"
    xdir.mkdir()
    report_dir = tmp_path / "report"

    def otto(argv: "list[str]", timeout: int) -> None:
        lab = CELL_REPORT_LAB if argv[0] == "cov" else CELL_LAB
        result = run_otto(
            argv,
            xdir=xdir,
            roots=PROJECT5,
            lab=lab,
            extra_env={"OTTOPATH": ottopath(overlay)},
            timeout=timeout,
        )
        (
            kmodcov_guest.results / f"otto-{argv[0]}{argv[1] if argv[0] == 'cov' else ''}.log"
        ).write_text(
            f"$ otto --lab {lab} {' '.join(argv)}\nexit {result.returncode}\n"
            f"{result.stdout}\n{result.stderr}"
        )
        assert result.returncode == 0, (
            f"otto --lab {lab} {' '.join(argv)} exited {result.returncode}\n"
            f"{result.stdout}\n{result.stderr}"
        )

    started = time.monotonic()
    otto(["test", "--cov", "--cov-clean", "TestKmodGuest"], 900)
    (log_dir,) = sorted(layout.command_output_dir(xdir, "test").glob("*"))
    otto(["cov", "report", str(log_dir), "--dir", str(report_dir)], 300)
    kmodcov_guest.timings["otto_test_cov_and_report_s"] = time.monotonic() - started
    store = CoverageStore.load(path=report_dir / "store.json")
    policy = _record(store, "demo_policy.c")
    assert _hits(policy, ENQUEUED[1]) == 3
    assert _hits(_record(store, "demo_main.c"), ENQUEUE_CALLS[1]) == 6
    assert has_a_taken_and_an_untaken_branch(policy, DEMO_POLICY_SWITCH_LINE)
