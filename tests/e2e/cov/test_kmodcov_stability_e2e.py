"""otto_kmodcov over hundreds of loads: the same counts every round, and nothing left behind.

    make kmodcov-nightly KMODCOV_GUESTS=kg54-64 KMODCOV_ROUNDS=20

One test per guest and boot (tests/e2e/cov/_kmodcov_lanes.py), on every plain and debug
guest behind test1. Carries ``kmodcov``, so every default lane excludes it, and
``kmodcov_stability``, which ``make kmodcov`` deselects.
"""

import asyncio
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.e2e.cov._kmodcov_lane_boot import (
    OUT,
    POLL_S,
    LaneBoot,
    end_of_boot_faults,
    forget_earlier_losses,
    lane_boot,
    lane_guest,
    leak_report,
    lock_prover_starts_on,
)
from tests.e2e.cov._kmodcov_lane_records import note
from tests.e2e.cov._kmodcov_lanes import (
    BYTE_UNSTABLE,
    leak_asked,
    round_budget_s,
    stability_cases,
    timeout_s,
)
from tests.e2e.cov._kmodcov_memory import (
    FIRST_SAMPLE,
    IDLE_NAMES,
    MIN_ROUNDS,
    growth_kb,
    memory_fault,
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
    slowest_round_s,
)
from tests.e2e.cov._kmodcov_session import DEMO, DEMO2, REMOTE, Guest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.kmodcov,
    pytest.mark.kmodcov_stability,
    pytest.mark.xdist_group("kmodcov_guests"),
]

LEAK_BYTES = 4096
"""What each load of the leaking module loses, for the leak detector to find."""

LOSSES = 4
"""How often it is loaded. The detector reads the stacks of all tasks too, and a new task's
can still hold the pointer the last ``insmod`` left there, which hides that block. The next
load writes over it."""


@dataclass
class Rounds:
    """One boot's rounds: what was asked of the script, and what it left."""

    boot: LaneBoot
    guest_id: str
    rounds: int
    idle: bool = False
    """Modules with no coverage take the places of the library and both consumers."""
    report: str = ""
    kernel_log: str = ""
    kept: Path = field(init=False)
    """The counter files the script kept, gathered off the guest."""

    def __post_init__(self) -> None:
        self.kept = self.boot.session.scratch / "kept"

    @property
    def sampled(self) -> bool:
        """Whether the boot is long enough for the memory check."""
        return self.rounds >= MIN_ROUNDS

    @property
    def options(self) -> "list[str]":
        return [
            *(["keep-all"] if self.guest_id in BYTE_UNSTABLE else []),
            *([f"sample={FIRST_SAMPLE}"] if self.sampled else []),
            *([] if self.boot.checks.drop_caches else ["keep-caches"]),
            *(["idle"] if self.idle else []),
            *self._leak,
        ]

    @property
    def _leak(self) -> "list[str]":
        """In a run that loses memory on purpose, the control boot loads the same module: some
        kernels lose memory in every load, whatever is loaded."""
        leak = leak_asked()
        if leak is None:
            return []
        return ["leak=0" if self.idle else f"leak={leak}"]


@pytest.fixture(scope="session")
def control_boots() -> "dict[str, int | str]":
    """Per guest, what its control boot lost in KiB, or how that boot failed."""
    return {}


@pytest.fixture
def control_kb(case, request, tmp_path_factory, kmodcov_tree_stager, control_boots) -> "int | None":
    """Return what the kernel loses over the same rounds with modules that have no coverage.

    None for a boot too short for the memory check. One control boot serves both boots of a
    guest. Its end is also where the leak detector must find a leak: a detector that finds
    none proves nothing about the boots it calls clean.
    """
    if case.rounds < MIN_ROUNDS:
        return None
    if case.guest not in control_boots:
        control_boots[case.guest] = "the control boot did not finish"
        scratch = tmp_path_factory.mktemp("control")
        with lane_boot(
            request,
            case.guest,
            f"{case.guest}/control",
            scratch,
            kmodcov_tree_stager,
            report="progress",
            idle=True,
        ) as boot:
            run = Rounds(boot, case.guest, case.rounds, idle=True)
            faults = asyncio.run(_run_and_check(run))
            faults += asyncio.run(_leak_detector_faults(boot))
            assert faults == [], f"{case.guest}, control boot:\n" + "\n".join(faults[:40])
            control_boots[case.guest] = growth_kb(run.report, run.rounds)
    lost = control_boots[case.guest]
    assert isinstance(lost, int), f"{case.guest}: {lost}"
    return lost


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(c, id=c.id, marks=pytest.mark.timeout(timeout_s(c.guest)))
        for c in stability_cases()
    ],
)
def test_every_round_counts_the_same_and_leaves_nothing_behind(
    case, request, tmp_path_factory, kmodcov_tree_stager, control_kb
):
    note(request.node, rounds_asked=case.rounds, memory_control_kb=control_kb)
    scratch = tmp_path_factory.mktemp("lane")
    # The control boot's modules too, so that a guest is built for once.
    idle = case.rounds >= MIN_ROUNDS
    with lane_boot(
        request, case.guest, case.id, scratch, kmodcov_tree_stager, report="progress", idle=idle
    ) as boot:
        run = Rounds(boot, case.guest, case.rounds)
        try:
            faults = asyncio.run(_run_and_check(run))
        finally:
            seen = parse_progress(run.report)
            note(request.node, rounds_run=len(seen.rounds), slowest_round_s=slowest_round_s(seen))
        faults += _count_faults(run)
        if control_kb is not None:
            grown = growth_kb(run.report, case.rounds)
            note(request.node, memory_growth_kb=grown)
            lost = memory_fault(case.guest, grown, control_kb)
            faults += [lost] if lost else []
        assert faults == [], f"{case.id}, {len(faults)} fault(s):\n" + "\n".join(faults[:40])


async def _start(guest: Guest, run: Rounds) -> None:
    """Push the script and what it reads, and start it; it outlives the command that did."""
    inputs = run.boot.session.scratch / "inputs"
    inputs.mkdir()
    place = dict(zip((DEMO, DEMO2), IDLE_NAMES, strict=False)) if run.idle else {}
    (inputs / "files").write_text("".join(f"{guest.gcda_path(m, u)}\n" for m, u in COUNTED_UNITS))
    (inputs / "commands").write_text("".join(f"{place.get(m, m)} {c}\n" for m, c in COMMANDS))
    await guest.ok(f"mkdir -p {OUT}")
    for local, remote in (
        *((s, REMOTE) for s in SCRIPTS),
        *((inputs / n, OUT) for n in ("files", "commands")),
    ):
        put = await guest.host.put(local, Path(remote))
        assert put.status.is_ok, f"pushing {local.name} to {run.guest_id}: {put}"
    await guest.ok(
        f"sh {REMOTE}/{SCRIPTS[-1].name} {run.rounds} {OUT} {' '.join(run.options)} "
        f"> {OUT}/script.log 2>&1 < /dev/null &"
    )


async def _run_and_check(run: Rounds) -> "list[str]":
    """Run the rounds to their end and return what is wrong with the guest afterwards.

    The first fault of a round fails the test at once, while the guest still shows it.
    """
    budget = round_budget_s(run.guest_id)
    async with lane_guest(run.boot.session) as guest:
        await forget_earlier_losses(run.boot, guest)
        await lock_prover_starts_on(run.boot, guest)
        await _start(guest, run)
        grew, sent_on = time.monotonic(), None
        while (seen := parse_progress(run.report)).end is None:
            # Once a pause: the script goes on before its report says so, and what it logs
            # from then on must not be deleted.
            if seen.waiting not in (None, sent_on):
                await _take_away(guest, run)
                await guest.ok(f"touch {OUT}/go-{seen.waiting}")
                grew, sent_on = time.monotonic(), seen.waiting
            await asyncio.sleep(POLL_S)
            more = await _new_lines(guest, seen=run.report.count("\n"))
            if more:
                run.report, grew = run.report + more, time.monotonic()
                (run.boot.out_dir / "progress").write_text(run.report)
            verdict = judge_progress(run.report, time.monotonic() - grew, budget, run.rounds)
            if verdict is not None:
                said = await guest.ok(f"tail -n 20 {OUT}/script.log")
                pytest.fail(f"{run.guest_id}: {verdict}\n{said}")
        await _take_away(guest, run)
        checkpoints = 1 + len(CHECKPOINTS) * run.rounds
        return await end_of_boot_faults(run.boot, guest, run.kernel_log, checkpoints)


async def _take_away(guest: Guest, run: Rounds) -> None:
    """Move the script's kernel log and kept counter files here: on the guest they use memory."""
    into = run.boot.session.scratch / "fetched"
    shutil.rmtree(into, ignore_errors=True)
    tree = await guest.fetch_tree(OUT, into)
    await guest.ok(f"rm -rf {OUT}/kernel.log {OUT}/kept")
    log = tree / "kernel.log"
    run.kernel_log += log.read_text(errors="replace") if log.exists() else ""
    (run.boot.out_dir / "kernel.log").write_text(run.kernel_log)
    if (tree / "kept").exists():
        shutil.copytree(tree / "kept", run.kept, dirs_exist_ok=True)


async def _new_lines(guest: Guest, *, seen: int) -> str:
    """Return the report's complete lines after the first *seen*.

    The dot marks where the file ended: a command's output loses its last newline on the
    way here, and with it the difference between a whole line and one still being written.
    """
    said = await guest.ok(f"tail -n +{seen + 1} {OUT}/progress 2>/dev/null; echo .")
    text = said.rstrip().removesuffix(".")
    return text[: text.rfind("\n") + 1]


def _count_faults(run: Rounds) -> "list[str]":
    """Return what is wrong with the counter files of a boot whose rounds all ended well."""
    session = run.boot.session
    report = parse_progress(run.report)
    differ = rounds_that_differ(report)
    if run.guest_id in BYTE_UNSTABLE:
        faults, decode = [], [r.number for r in report.rounds]
    else:
        faults = [f"rounds {differ} left other counter files than round 1"] if differ else []
        decode = sorted({1, run.rounds, *differ})
    return faults + count_faults(
        session.build, run.kept, decode, session.cell.gcov, session.scratch / "gcov"
    )


async def _leak_detector_faults(boot: LaneBoot) -> "list[str]":
    """Lose some memory on purpose; return a fault unless the leak detector reports it."""
    if not boot.checks.leak_detector:
        return []
    leaker = IDLE_NAMES[2]
    async with lane_guest(boot.session) as guest:
        for _ in range(LOSSES):
            await guest.ok(f"insmod {REMOTE}/{leaker}.ko leak={LEAK_BYTES}")
            await guest.ok(f"rmmod {leaker}")
        report = await leak_report(guest)
    if f"size {LEAK_BYTES}" in report:
        return []
    return [f"the leak detector does not report {LEAK_BYTES} bytes lost on purpose: {report!r}"]
