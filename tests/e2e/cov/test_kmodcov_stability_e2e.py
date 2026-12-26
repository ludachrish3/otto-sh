"""otto_kmodcov over hundreds of loads: the same counts every round, and nothing left behind.

    make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_ROUNDS=20

One test per guest and boot (tests/e2e/cov/_kmodcov_lanes.py), on every plain and debug
guest behind test1. Carries ``kmodcov``, so every default lane excludes it, and
``kmodcov_stability``, which ``make kmodcov`` deselects.
"""

import asyncio
import time
from pathlib import Path

import pytest

from tests.e2e.cov._kmodcov_lane_boot import (
    OUT,
    LaneBoot,
    end_of_boot_faults,
    lane_boot,
    lane_guest,
    lock_prover_starts_on,
)
from tests.e2e.cov._kmodcov_lane_records import note
from tests.e2e.cov._kmodcov_lanes import (
    BYTE_UNSTABLE,
    round_budget_s,
    stability_cases,
    timeout_s,
)
from tests.e2e.cov._kmodcov_rounds import (
    CHECKPOINTS,
    COMMANDS,
    COUNTED_UNITS,
    SCRIPTS,
    count_faults,
    judge_progress,
    parse_progress,
    rounds_that_differ,
)
from tests.e2e.cov._kmodcov_session import REMOTE, Guest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.kmodcov_stability,
    pytest.mark.xdist_group("kmodcov_guests"),
]

POLL_S = 10
"""How often the script's report is read while it runs."""


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(c, id=c.id, marks=pytest.mark.timeout(timeout_s(c.guest)))
        for c in stability_cases()
    ],
)
def test_every_round_counts_the_same_and_leaves_nothing_behind(
    case, request, tmp_path_factory, kmodcov_tree_stager
):
    note(request.node, rounds_asked=case.rounds)
    scratch = tmp_path_factory.mktemp("lane")
    with lane_boot(request, case.guest, case.id, scratch, kmodcov_tree_stager) as boot:
        progress = asyncio.run(_run_rounds(boot, case))
        note(request.node, rounds_run=len(parse_progress(progress).rounds))
        (boot.out_dir / "progress").write_text(progress)
        asyncio.run(_judge_the_boot(boot, case, progress))


async def _start(guest: Guest, boot: LaneBoot, case) -> None:
    """Push the script and what it reads, and start it; it outlives the command that did."""
    inputs = boot.session.scratch / "inputs"
    inputs.mkdir()
    (inputs / "files").write_text("".join(f"{guest.gcda_path(m, u)}\n" for m, u in COUNTED_UNITS))
    (inputs / "commands").write_text("".join(f"{m} {c}\n" for m, c in COMMANDS))
    await guest.ok(f"mkdir -p {OUT}")
    for local, remote in (
        *((s, REMOTE) for s in SCRIPTS),
        *((inputs / n, OUT) for n in ("files", "commands")),
    ):
        put = await guest.host.put(local, Path(remote))
        assert put.status.is_ok, f"pushing {local.name} to {case.guest}: {put}"
    keep = " keep-all" if case.guest in BYTE_UNSTABLE else ""
    await guest.ok(
        f"sh {REMOTE}/{SCRIPTS[-1].name} {case.rounds} {OUT}{keep} "
        f"> {OUT}/script.log 2>&1 < /dev/null &"
    )


async def _run_rounds(boot: LaneBoot, case) -> str:
    """Run the script to its end, and return its report; its first fault fails the test."""
    budget = round_budget_s(case.guest)
    async with lane_guest(boot.session) as guest:
        await lock_prover_starts_on(boot, guest)
        await _start(guest, boot, case)
        report, grew = "", time.monotonic()
        while True:
            await asyncio.sleep(POLL_S)
            whole = await _new_lines(guest, seen=report.count("\n"))
            if whole:
                report, grew = report + whole, time.monotonic()
            verdict = judge_progress(report, time.monotonic() - grew, budget, case.rounds)
            if verdict is not None:
                said = await guest.ok(f"tail -n 20 {OUT}/script.log")
                pytest.fail(f"{case.id}: {verdict}\n{said}")
            if parse_progress(report).end is not None:
                return report


async def _new_lines(guest: Guest, *, seen: int) -> str:
    """Return the report's complete lines after the first *seen*.

    The dot marks where the file ended: a command's output loses its last newline on the
    way here, and with it the difference between a whole line and one still being written.
    """
    said = await guest.ok(f"tail -n +{seen + 1} {OUT}/progress 2>/dev/null; echo .")
    text = said.rstrip().removesuffix(".")
    return text[: text.rfind("\n") + 1]


async def _judge_the_boot(boot: LaneBoot, case, progress: str) -> None:
    session = boot.session
    async with lane_guest(session) as guest:
        tree = await guest.fetch_tree(OUT, session.scratch / "fetched")
        kernel_log = (tree / "kernel.log").read_text(errors="replace")
        (boot.out_dir / "kernel.log").write_text(kernel_log)
        faults = await end_of_boot_faults(boot, guest, kernel_log, len(CHECKPOINTS) * case.rounds)
    report = parse_progress(progress)
    differ = rounds_that_differ(report)
    if differ and case.guest not in BYTE_UNSTABLE:
        faults.append(f"rounds {differ} left other counter files than round 1")
    decode = (
        [r.number for r in report.rounds]
        if case.guest in BYTE_UNSTABLE
        else sorted({1, case.rounds, *differ})
    )
    faults += count_faults(
        session.build, tree / "kept", decode, session.cell.gcov, session.scratch / "gcov"
    )
    assert faults == [], f"{case.id}, {len(faults)} fault(s):\n" + "\n".join(faults[:40])
