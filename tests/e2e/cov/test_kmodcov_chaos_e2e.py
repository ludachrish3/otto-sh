"""otto_kmodcov while something goes wrong: races, a full or missing directory, failed allocations.

    make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_SCENARIOS=full,read-only

One test per guest and scenario (tests/e2e/cov/_kmodcov_lanes.py), each in a boot of its
own. Carries ``kmodcov``, so every default lane excludes it, and ``kmodcov_chaos``, which
``make kmodcov`` deselects.
"""

import asyncio
import time
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_guests import release_of
from tests._fixtures.kmodcov_routes import INJECTION_METHODS
from tests.e2e.cov import _kmodcov_alloc_judge as alloc_judge
from tests.e2e.cov._kmodcov_cells import KMODCOV, check_parameters
from tests.e2e.cov._kmodcov_chaos_judge import (
    Events,
    Kept,
    event_faults,
    expected_counts,
    judge_running,
    missing_work,
    parse_events,
    places_owed,
    rare_cases,
    vacuous,
    wanted_lines,
)
from tests.e2e.cov._kmodcov_lane_boot import (
    OUT,
    POLL_S,
    LaneBoot,
    end_of_boot_faults,
    forget_earlier_losses,
    lane_boot,
    lane_guest,
    lock_prover_starts_on,
)
from tests.e2e.cov._kmodcov_lane_records import note
from tests.e2e.cov._kmodcov_lanes import (
    EPOCHS,
    chaos_cases,
    load_budget,
    round_budget_s,
    timeout_s,
)
from tests.e2e.cov._kmodcov_override import site_lines, sites
from tests.e2e.cov._kmodcov_rounds import (
    CHAOS_SCRIPTS,
    COMMANDS,
    COUNTED_UNITS,
    Decoded,
    read_counts,
)
from tests.e2e.cov._kmodcov_session import DEMO, DEMO2, REMOTE, Guest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.kmodcov_chaos,
    pytest.mark.xdist_group("kmodcov_guests"),
]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(c, id=c.id, marks=pytest.mark.timeout(timeout_s(c.guest)))
        for c in chaos_cases()
    ],
)
def test_the_library_survives_and_keeps_its_counts(
    case, request, tmp_path_factory, kmodcov_tree_stager
):
    epochs, release = EPOCHS[case.scenario], release_of(case.guest)
    note(request.node, rounds_asked=epochs)
    scratch = tmp_path_factory.mktemp("lane")
    methods = INJECTION_METHODS[case.guest] if case.scenario == "allocation-failure" else None
    # For every scenario of a guest that needs it for one, so that a guest is built for once.
    needs = INJECTION_METHODS.get(case.guest)
    override = needs is not None and "override" in {*needs.load, *needs.dump}
    with lane_boot(
        request, case, scratch, kmodcov_tree_stager, report="events", override=override
    ) as boot:
        own = sites(case.compiler)
        lines = site_lines(KMODCOV, own)
        extra: "dict[str, str]" = {}
        if methods is not None:
            check_parameters(boot.session.build.demo_ko, methods.demo_parameters)
            extra = alloc_judge.script_inputs(methods, own, lines)
        events, faults = asyncio.run(_run_and_check(boot, case.guest, case.scenario, epochs, extra))
        if methods is not None:
            log = (boot.out_dir / "kernel.log").read_text(errors="replace")
            kept = alloc_judge.kept_files(_kept_files(boot.session.scratch) / "1")
            faults += alloc_judge.allocation_faults(events, log, methods, own, lines, kept, release)
        else:
            faults += missing_work(events, places_owed(events, case.scenario, epochs))
        note(request.node, rounds_run=len(events.epochs), **rare_cases(events, case.scenario))
        faults += event_faults(events, case.scenario, release)
        faults += vacuous(events, case.scenario, release)
        faults += _count_faults(boot, events)
        assert faults == [], f"{case.id}, {len(faults)} fault(s):\n" + "\n".join(faults[:40])


async def _run_and_check(
    boot: LaneBoot, guest_id: str, scenario: str, epochs: int, extra: "dict[str, str]"
) -> "tuple[Events, list[str]]":
    """Run the scenario's epochs; return what the script saw and the end-of-boot faults."""
    inputs = boot.session.scratch / "inputs"
    inputs.mkdir()
    async with lane_guest(boot.session) as guest:
        await forget_earlier_losses(boot, guest)
        await lock_prover_starts_on(boot, guest)
        paths = "".join(f"{guest.gcda_path(m, u)}\n" for m, u in COUNTED_UNITS)
        commands = "".join(f"{m} {c}\n" for m, c in COMMANDS)
        pushed = {"files": paths, "commands": commands, **extra}
        for name, text in pushed.items():
            (inputs / name).write_text(text)
        await guest.ok(f"mkdir -p {OUT}")
        for local, remote in (
            *((s, REMOTE) for s in CHAOS_SCRIPTS),
            *((inputs / n, OUT) for n in pushed),
        ):
            put = await guest.host.put(local, Path(remote))
            assert put.status.is_ok, f"pushing {local.name} to {guest_id}: {put}"
        await guest.ok(
            f"sh {REMOTE}/{CHAOS_SCRIPTS[-1].name} {scenario} {epochs} {OUT} "
            f"{load_budget(guest_id) or ''} "
            f"> {OUT}/script.log 2>&1 < /dev/null &"
        )
        await _wait_for_the_end(guest, guest_id, epochs)
        tree = await guest.fetch_tree(OUT, boot.session.scratch / "fetched")
        for name in ("events", "kernel.log", "script.log"):
            (boot.out_dir / name).write_bytes((tree / name).read_bytes())
        events = parse_events((tree / "events").read_text())
        log = (tree / "kernel.log").read_text(errors="replace")
        return events, await end_of_boot_faults(
            boot, guest, log, events.checkpoints, injected=scenario == "allocation-failure"
        )


async def _wait_for_the_end(guest: Guest, guest_id: str, epochs: int) -> None:
    """Return once the script has ended as asked; its silence or its own stop fails the test."""
    budget = round_budget_s(guest_id)
    size, grew = "", time.monotonic()
    while True:
        await asyncio.sleep(POLL_S)
        now = await guest.ok(f"wc -c < {OUT}/events 2>/dev/null; true")
        if now != size:
            size, grew = now, time.monotonic()
        tail = (await guest.ok(f"tail -n 1 {OUT}/events 2>/dev/null; true")).strip()
        ended = tail.startswith(("done", "stopped"))
        # Only the end matters here; what lies before it is judged once it is fetched.
        verdict = judge_running(
            f"{tail}\n" if ended else "", time.monotonic() - grew, budget, epochs
        )
        if verdict is not None:
            said = await guest.ok(f"tail -n 20 {OUT}/events; tail -n 20 {OUT}/script.log")
            pytest.fail(f"{guest_id}: {verdict}\n{said}")
        if ended:
            return


def _count_faults(boot: LaneBoot, events: Events) -> "list[str]":
    """Return every named line of every kept counter file whose count is not the expected one."""
    session = boot.session
    module = {"demo": DEMO, "demo2": DEMO2}
    faults = []
    decoded: Decoded = {}
    for kept, runs in expected_counts(events).items():
        where = f"epoch {kept.epoch}, {kept.consumer} {kept.place}"
        if runs is None:
            faults.append(f"{where}: what ran beside it leaves its counts open")
            continue
        counts = read_counts(
            session.build,
            _taken(session.scratch, kept),
            module[kept.consumer],
            session.cell.gcov,
            session.scratch / "gcov" / str(kept.epoch) / kept.place,
            decoded,
        )
        for (name, line), want in wanted_lines(kept, runs).items():
            if name in counts and counts[name].get(line) not in want:
                got, may = counts[name].get(line), " or ".join(map(str, sorted(want)))
                faults.append(f"{where}: {name}:{line} counts {got}, not {may}")
    return faults


def _kept_files(scratch: Path) -> Path:
    return scratch / "fetched" / "out" / "kept"


def _taken(scratch: Path, kept: Kept) -> Path:
    return _kept_files(scratch) / str(kept.epoch) / kept.place
