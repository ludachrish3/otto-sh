"""One round trip of otto_kmodcov on each debug guest, under the kernel's checks.

    uv run pytest tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py \\
        -m kmodcov -n0 --no-cov -k kg2632-64

The conformance cells run on the plain images. So that a release never ships without
the library loaded under the lock prover, the address checker and the leak detector,
each published debug base guest (``round_trip_cells()``: the guest with its era gcc
through kbuild) keeps this one test: the library and the demo built as a conformance
cell builds them, the guest booted once, then load, exercise (the demo's mix), dump,
exact counts, unload (its exit dump counted), and a kernel log with no fault report
from the first load to the last unload, nor a forced-module taint. No clearance note
gates a round trip: the 2.6.16 note belongs to the retired debug columns. The debug kernels
are built without ``CONFIG_MODVERSIONS``: no version is checked here.

Carries ``kmodcov``: excluded from every default lane, selected by `make kmodcov`.
"""

import asyncio
import shutil

import pytest

from tests._fixtures.kmodcov_kernel_log import FORCED_MODULE, forced_taint
from tests.e2e.cov._kmodcov_cells import (
    IN_PLACE_TREES,
    KernelLogWatch,
    build_cell,
    cell,
    compiler_version,
    round_trip_cells,
    staged_order,
    trees_kept_as_found,
)
from tests.e2e.cov._kmodcov_guests import RESULTS_DIR, guest_session, hop_context
from tests.e2e.cov._kmodcov_session import (
    COV,
    DEMO,
    DRAINED,
    ENQUEUE_CALLS,
    ENQUEUED,
    EXIT_LINE,
    INIT_LINE,
    LIB,
    MIX,
    CellSession,
    Guest,
    final_unload,
    hits,
    host_for,
    prepare,
    unload_all,
)
from tests.e2e.cov._project5_build import Toolchain, note_toolchain

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.asyncio,
    pytest.mark.xdist_group("kmodcov_guests"),
]

ROUND_TRIPS = staged_order([cell(spec) for spec in round_trip_cells()])


def _column(c) -> str:
    """The round-trip column the cell measures: ``<guest>-roundtrip``."""
    return f"{c.guest}-roundtrip"


@pytest.fixture(
    scope="module", params=[_column(c) for c in ROUND_TRIPS], ids=[c.id for c in ROUND_TRIPS]
)
def kmodcov_round_trip_guest(request, tmp_path_factory, kmodcov_tree_stager):
    """The debug guest's library and demo, built on the dev VM, its guest booted once."""
    (c,) = [c for c in ROUND_TRIPS if _column(c) == request.param]
    kmodcov_tree_stager.hold([c.kernel_id])
    results = RESULTS_DIR / "round-trips" / request.param
    if results.exists():
        shutil.rmtree(results)
    results.mkdir(parents=True)
    scratch = tmp_path_factory.mktemp(request.param)
    with trees_kept_as_found(IN_PLACE_TREES, tmp_path_factory.mktemp(f"{request.param}-trees")):
        build = build_cell(c, scratch)
        (results / "build.log").write_text(build.output)
        session = CellSession(c, build, results, scratch)
        with hop_context(), guest_session(c.guest, results_dir=results) as booted:
            release = asyncio.run(prepare(session, [build.lib_ko, build.demo_ko]))
            note_toolchain(
                request.config,
                Toolchain(
                    request.param,
                    {},
                    compiler_version=compiler_version(c),
                    kernel_release=release,
                    image_sha256=booted.image_sha256,
                ),
            )
            yield session
            asyncio.run(final_unload(session))


async def test_library_round_trips_under_the_checks(kmodcov_round_trip_guest, request):
    session = kmodcov_round_trip_guest
    host = await host_for(session)
    # The item's own name: one item repeated on this boot marks each of its runs apart.
    guest = Guest(session, host, KernelLogWatch.marker_for(request.node.name))
    try:
        await unload_all(host)
        await guest.ok(f"rm -rf {COV[DEMO]}")
        faults = await guest.open_window()
        assert faults == [], f"{session.cell.guest}'s kernel log before the round trip:\n" + (
            "\n".join(faults)
        )
        await guest.load(LIB, DEMO)
        await guest.cmd(DEMO, *MIX)
        await guest.dump(DEMO)
        counts = await guest.counts(DEMO)
        assert hits(counts, ENQUEUED) == 3
        assert hits(counts, DRAINED) == 1
        assert hits(counts, ENQUEUE_CALLS) == 6
        assert hits(counts, INIT_LINE) == 1
        assert hits(counts, EXIT_LINE) == 0
        for module in (DEMO, LIB):
            rc, out = await guest.rmmod(module)
            assert rc == 0, f"rmmod {module} on {session.cell.guest}: {out!r}"
        assert not {DEMO, LIB} & await guest.resident()
        counts = await guest.counts(DEMO)
        assert hits(counts, EXIT_LINE) == 1
        assert hits(counts, ENQUEUED) == 3
        log = await guest.ok("dmesg")
        tail = KernelLogWatch.keep(session.results / "round-trip.dmesg", log, guest.marker)
        faults = session.watch.end(log)
        assert faults == [], f"{session.cell.guest}'s kernel log during the round trip:\n" + (
            "\n".join(faults)
        )
        taint = await guest.taint()
        assert not forced_taint(taint, tail), (
            f"{session.cell.guest}: the forced-module taint ({FORCED_MODULE}) is set: {taint}"
        )
    finally:
        await host.close()
