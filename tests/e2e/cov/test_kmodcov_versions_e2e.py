"""otto_kmodcov symbol versions on the plain guests: a defective module is refused or flagged.

    OTTO_KMODCOV_GUEST_CELLS=kg2625-64-plain/gcc uv run pytest \\
        tests/e2e/cov/test_kmodcov_versions_e2e.py -m kmodcov -n0 --no-cov

The negative controls of the version checks the conformance cells rely on: a
conformance test passes only when its modules load cleanly (no version diagnostic,
no forced-module taint), and these show that a module whose versions are wrong does
not. Per plain cell (``OTTO_KMODCOV_GUEST_CELLS``, the conformance suite's cells; a
debug cell named there has no versions to damage and is not run here) the library and
the demo are the conformance cell's (``kmodcov_cell_builds``; the conftest runs every
item of one build tree together, so the tree is staged once), built here only when that
cell did not run in the session, and four defective modules are made from them:

- the demo with no version table at all;
- the demo whose table has no entry for ``kmodcov_register``;
- the demo whose entry for ``kmodcov_register`` carries a wrong CRC;
- the library with no export CRC table, which the cell's demo is then loaded against.

On a clang cell the no-kbuild script's test aids build them (``--no-versions``,
``--drop-version``, ``--break-version``, ``--no-export-crcs``); on a gcc cell kbuild
has no such switches, so the built modules are rewritten (``without_version_tables``
and its siblings in tests/e2e/cov/_kmodcov_cells.py: a table renamed away, an entry
removed from its table).

Each control boots its own guest: the forced-module taint is sticky, and before 2.6.32
the loader prints a missing version only while the kernel is not yet tainted. The
control loads its modules in order and asserts exactly what the measured loader table
(``LOADER_ON_VERSIONED`` in tests/_fixtures/kmodcov_loader.py) says for the guest's
kernel: which load succeeds (``insmod``'s exit status is only judged zero or not: the
32-bit and 64-bit BusyBox builds differ), whether the forced-module taint is set after
(read from ``/proc/sys/kernel/tainted``, or from the log on a 2.6.16 guest,
which has no such file), and every version diagnostic and fault line in the kernel
log from the first load to the final unload, nothing more and nothing less. After a
refusal that left the kernel untainted, the cell's undamaged modules are loaded on the
same boot and must load with no line.

Carries ``kmodcov``: excluded from every default lane, selected by `make kmodcov`.
"""

import contextlib
import dataclasses
import shutil
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_kernel_log import (
    FORCED_MODULE,
    forced_taint,
)
from tests._fixtures.kmodcov_loader import (
    LIBRARY_WITHOUT_EXPORT_CRCS,
    NO_TABLE,
    ONE_ENTRY_MISSING,
    WRONG_CRC,
    expected_loads,
    insmod_refusal_wording,
    insmod_refused_with,
    load_plan,
    loader_outcome,
    positive_loads,
    refusal_errno,
)
from tests._fixtures.kmodcov_matrix import CLEARANCE, cleared
from tests._fixtures.kmodcov_routes import conformance_guests
from tests.e2e.cov._kmodcov_cells import (
    IN_PLACE_TREES,
    CachedBuild,
    Cell,
    CellBuild,
    KernelLogWatch,
    assert_version_controls,
    build_cell,
    build_consumer,
    cells_from_env,
    compiler_version,
    layout_symbol,
    staged_order,
    taken_from,
    trees_kept_as_found,
    with_wrong_version,
    without_export_crcs,
    without_version_entry,
    without_version_tables,
)
from tests.e2e.cov._kmodcov_guests import RESULTS_DIR, guest_session, hop_context
from tests.e2e.cov._kmodcov_session import (
    COV,
    DEMO,
    LIB,
    CellSession,
    Guest,
    host_for,
    push_on_clean_boot,
    unload_all,
)
from tests.e2e.cov._project5_build import (
    DEMO_SRC,
    Toolchain,
    forget_toolchain,
    note_image,
    note_toolchain,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.asyncio,
    pytest.mark.xdist_group("kmodcov_guests"),
]

CELLS = [c for c in staged_order(cells_from_env()) if c.guest in conformance_guests()]
SYMBOL = "kmodcov_register"
"""The library export whose version entry the controls damage."""


@dataclasses.dataclass(frozen=True)
class VersionCell:
    """One plain cell's version controls: each control's library and consumer, and the facts
    its expectation is filled in with."""

    cell: Cell
    release: str
    layout: str
    """The loader's layout symbol on this kernel."""
    taken: "tuple[str, ...]"
    """The library exports the demo takes, sorted."""
    controls: "dict[str, tuple[Path, Path]]"
    """Each control's library and consumer, in directories of their own."""
    good: "dict[str, Path]"
    """The cell's undamaged library and demo, under names of their own (:data:`GOOD`), for
    the loads that follow a refusal."""
    results: Path
    scratch: Path


GOOD = {LIB: "otto_kmodcov_good.ko", DEMO: "otto_kmod_demo_good.ko"}
"""What the undamaged modules are pushed as, beside a control's own files."""


def _kept_as(ko: Path, path: Path) -> Path:
    """*ko* copied to *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy(ko, path))


def _kept(ko: Path, directory: Path) -> Path:
    """*ko* copied into *directory* under its own name."""
    directory.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy(ko, directory / ko.name))


def build_controls(
    c: Cell, build: "CellBuild | CachedBuild", scratch: Path
) -> "dict[str, tuple[Path, Path]]":
    """The four controls of *c*, each beside its library, kept under *scratch*.

    The cell's library and demo are copied out first: they live in project5's trees,
    which read back as found once the cell's build is over.
    """
    lib = _kept(build.lib_ko, scratch / "cell")
    demo = _kept(build.demo_ko, scratch / "cell")
    if c.compiler == "gcc":
        no_table = without_version_tables(demo, scratch / "no-table" / demo.name)
        missing = without_version_entry(demo, SYMBOL, scratch / "missing" / demo.name)
        wrong = with_wrong_version(demo, SYMBOL, scratch / "wrong" / demo.name)
        bare_lib = without_export_crcs(lib, scratch / "no-crcs" / lib.name)
    else:

        def aided(*aids: str, out: str) -> Path:
            return build_consumer(c, build.library, DEMO_SRC, aids=aids, out=scratch / out).ko

        no_table = aided("--no-versions", out="no-table")
        missing = aided("--drop-version", SYMBOL, out="missing")
        wrong = aided("--break-version", SYMBOL, out="wrong")
        bare_lib = aided("--no-export-crcs", out="no-crcs").parent / lib.name
    assert_version_controls(
        library=lib,
        consumer=demo,
        symbol=SYMBOL,
        no_table=no_table,
        missing=missing,
        wrong=wrong,
        bare_library=bare_lib,
    )
    return {
        NO_TABLE: (lib, no_table),
        ONE_ENTRY_MISSING: (lib, missing),
        WRONG_CRC: (lib, wrong),
        LIBRARY_WITHOUT_EXPORT_CRCS: (bare_lib, demo),
    }


def _version_cell(
    c: Cell, build: "CellBuild | CachedBuild", results: Path, scratch: Path
) -> VersionCell:
    """The cell's controls built from *build*, the conformance cell's or this module's own."""
    (results / "build.log").write_text(build.output)
    assert build.versioned, f"{c.id}: a plain guest's tree is configured with MODVERSIONS"
    assert build.kernel_symvers is not None
    controls = build_controls(c, build, scratch)
    lib, demo = controls[NO_TABLE][0], controls[LIBRARY_WITHOUT_EXPORT_CRCS][1]
    return VersionCell(
        cell=c,
        release=build.release,
        layout=layout_symbol(build.kernel_symvers),
        taken=tuple(sorted(taken_from(demo, lib))),
        controls=controls,
        good={
            module: _kept_as(ko, scratch / "good" / GOOD[module])
            for module, ko in ((LIB, lib), (DEMO, demo))
        },
        results=results,
        scratch=scratch,
    )


def prepare_cell(
    config: pytest.Config,
    c: Cell,
    cached: "CachedBuild | None",
    results: Path,
    scratch: Path,
    backup: Path,
) -> VersionCell:
    """*c*'s controls, from the conformance cell's build, or from one made here without it.

    The records' provenance (the tree's release, which every boot is checked against)
    is noted once the undamaged build is in hand and before any control is made from
    it, so a control that cannot be built is recorded the same way in both cases.
    """
    kept = (
        contextlib.nullcontext()
        if cached is not None
        else trees_kept_as_found(IN_PLACE_TREES, backup)
    )
    with kept:
        build = cached if cached is not None else build_cell(c, scratch)
        note_toolchain(
            config,
            Toolchain(
                c.column, {}, compiler_version=compiler_version(c), kernel_release=build.release
            ),
        )
        return _version_cell(c, build, results, scratch)


@pytest.fixture(scope="module", params=[c.column for c in CELLS], ids=[c.id for c in CELLS])
def kmodcov_guest(request, tmp_path_factory, kmodcov_tree_stager, kmodcov_cell_builds):
    """The cell's controls, built on the dev VM; each test boots the guest for itself."""
    # The conformance cell notes the same column: its provenance is not this setup's.
    forget_toolchain(request.config, request.param)
    (c,) = [c for c in CELLS if c.column == request.param]
    kmodcov_tree_stager.hold([c.kernel_id])
    if c.needs_attribution:
        assert cleared(c.column), (
            f"{c.id}: the cell runs only while the first line of its clearance note, "
            f"{CLEARANCE[c.column]}, clears it"
        )
    results = RESULTS_DIR / "versions" / c.column
    if results.exists():
        shutil.rmtree(results)
    results.mkdir(parents=True)
    scratch = tmp_path_factory.mktemp(f"{c.column}-versions")
    backup = tmp_path_factory.mktemp(f"{c.column}-trees")
    return prepare_cell(
        request.config, c, kmodcov_cell_builds.get(c.column), results, scratch, backup
    )


@pytest.fixture
def control_boot(kmodcov_guest, request):
    """The cell's guest, booted for this one control and stopped after it."""
    c = kmodcov_guest.cell
    results = kmodcov_guest.results / request.node.originalname
    note_image(request.config, c.column, "")
    with hop_context(), guest_session(c.guest, results_dir=results) as booted:
        note_image(request.config, c.column, booted.image_sha256)
        yield CellSession(c, None, results, kmodcov_guest.scratch)


async def start_clean(guest: Guest, release: str, kos: "list[Path]") -> None:
    """Push *kos* and open the control's window, nothing reported since the boot."""
    name = guest.session.cell.guest
    boot = await push_on_clean_boot(guest, kos)
    found = await guest.ok("uname -r")
    assert found == release, (found, release)
    faults = await guest.open_window()
    assert faults == [], f"{name}'s kernel log after pushing the modules: {faults}"
    assert not forced_taint(await guest.taint(), boot + "\n" + await guest.ok("dmesg")), (
        f"{name} is force-tainted before the first load"
    )


async def run_control(cell: VersionCell, session: CellSession, control: str) -> None:
    """Load *control*'s modules on the fresh boot and assert what the loader table says."""
    outcome = loader_outcome(cell.release, control)
    loads = expected_loads(
        outcome, module=DEMO, symbol=SYMBOL, layout=cell.layout, library=LIB, taken=cell.taken
    )
    host = await host_for(session)
    guest = Guest(session, host, KernelLogWatch.marker_for(control))
    try:
        plan = load_plan(loads, library=LIB, attempts=await guest.insmod_attempts())
        undamaged = positive_loads(plan, library=LIB, consumer=DEMO, forced=outcome.forced)
        pushed = [*cell.controls[control], *(cell.good[module] for module in undamaged)]
        await start_clean(guest, cell.release, pushed)
        expected: "list[str]" = []
        busybox = await guest.busybox_version()
        for module, loads_cleanly, lines in plan:
            rc, out = await guest.insmod(module, COV[DEMO] if module == DEMO else None)
            resident = await guest.resident()
            if loads_cleanly:
                assert rc == 0, f"insmod {module} ({control}) exited {rc}: {out!r}"
                assert module in resident, f"{module} ({control}) is not loaded"
            else:
                assert rc != 0, f"insmod {module} ({control}) was not refused: {out!r}"
                assert module not in resident, f"{module} ({control}) is loaded"
                # insmod names the refusal: a silent refusal is told from any other.
                errno = refusal_errno(cell.release, lines)
                assert insmod_refused_with(out, busybox, errno), (
                    f"insmod {module} ({control}): {out!r}, not "
                    f"{insmod_refusal_wording(busybox, errno)!r}"
                )
            expected.extend(lines)
        for module in undamaged:
            # The cell's undamaged modules load, with no line, on the same boot.
            rc, out = await guest.insmod(GOOD[module], COV[DEMO] if module == DEMO else None)
            assert rc == 0, f"insmod of the undamaged {module} after {control}: {rc}, {out!r}"
            assert module in await guest.resident(), f"the undamaged {module} after {control}"
        if DEMO in await guest.resident():
            # The module the loader took works.
            await guest.cmd(DEMO, "limit 3", "enqueue 1")
        taint = await guest.taint()
        tail = await guest.dmesg_tail()
        assert forced_taint(taint, tail) is outcome.forced, (
            f"{cell.cell.guest} after {control}: the forced-module taint ({FORCED_MODULE}) "
            f"should be {'set' if outcome.forced else 'clear'}; taint {taint}\n{tail}"
        )
        await unload_all(host)
        log = await guest.ok("dmesg")
        tail = KernelLogWatch.keep(session.results / f"{control}.dmesg", log, guest.marker)
        faults = session.watch.end(log, expected)
        assert faults == [], (
            f"{cell.cell.guest} {control}: the kernel log since the first load holds an "
            f"unexpected line or lacks one: {faults}\n{tail}"
        )
    finally:
        await host.close()


async def test_a_module_with_no_version_table_is_refused_or_taints(kmodcov_guest, control_boot):
    await run_control(kmodcov_guest, control_boot, NO_TABLE)


async def test_a_module_missing_one_version_is_refused_or_warned(kmodcov_guest, control_boot):
    await run_control(kmodcov_guest, control_boot, ONE_ENTRY_MISSING)


async def test_a_module_with_a_wrong_version_is_refused(kmodcov_guest, control_boot):
    await run_control(kmodcov_guest, control_boot, WRONG_CRC)


async def test_a_library_without_export_versions_is_refused_or_taints(kmodcov_guest, control_boot):
    await run_control(kmodcov_guest, control_boot, LIBRARY_WITHOUT_EXPORT_CRCS)
