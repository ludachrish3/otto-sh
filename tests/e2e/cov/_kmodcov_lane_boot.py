"""One boot of a guest for a stability or chaos lane test: build, boot, evidence, last checks."""

import asyncio
import contextlib
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_image_config import ImageChecks, image_checks
from tests._fixtures.kmodcov_kernel_log import checkpoint_faults, forced_taint
from tests._fixtures.kmodcov_matrix import CLEARANCE, cleared
from tests.e2e.cov import _kmodcov_guests as guests
from tests.e2e.cov._kmodcov_cells import (
    IN_PLACE_TREES,
    KernelLogWatch,
    TreeStager,
    build_cell,
    cell,
    trees_kept_as_found,
)
from tests.e2e.cov._kmodcov_evidence import collect_evidence
from tests.e2e.cov._kmodcov_lane_records import NIGHTLY_DIR, note
from tests.e2e.cov._kmodcov_memory import IDLE_NAMES, build_idle_modules
from tests.e2e.cov._kmodcov_session import (
    DEMO,
    DEMO2,
    LIB,
    REMOTE,
    CellSession,
    Guest,
    host_for,
    prepare,
)

OUT = f"{REMOTE}/out"
"""Where the lane's guest script writes, on the guest."""

LEAK_SCAN_PAUSE_S = 6
"""The leak detector reports a block only once it is five seconds old."""

LEAK_SCAN_LIMIT_S = 600
"""One scan takes 4 s, and now and then, on emulated 2.6.32, up to 119: 2 of 120 did, working
all the while (measured 2026-12-28). This is five times the longest."""

_PROVER_OFF = "turning off the locking correctness validator"


@dataclass(frozen=True)
class LaneBoot:
    """A booted guest with the library and both consumers built for it and pushed."""

    session: CellSession
    checks: ImageChecks
    out_dir: Path
    """This test's directory under ``reports/kmodcov-nightly/``."""


def _how_it_runs(guest_id: str) -> "tuple[str, str]":
    """Return QEMU's accelerator for *guest_id* and the architecture of the machine it is on."""
    unit = f"kmodcov-guest@{guest_id}.service"
    rc, said = guests._hop(
        f"uname -m; tr '\\0' ' ' < /proc/$(systemctl show -p MainPID --value {unit})/cmdline"
    )
    assert rc == 0, f"reading {guest_id}'s QEMU command line: {said!r}"
    arch, _, argv = said.strip().partition("\n")
    return ("kvm" if re.search(r"-enable-kvm|accel[= ]kvm", argv) else "tcg"), arch.strip()


@contextlib.contextmanager
def lane_boot(
    request: pytest.FixtureRequest,
    guest_id: str,
    case_id: str,
    scratch: Path,
    stager: TreeStager,
    *,
    idle: bool = False,
) -> Iterator[LaneBoot]:
    """Build for *guest_id*, boot it and push the modules; keep the evidence of a failure.

    Every fact the lane's record holds is noted as soon as it is known. The guest is
    stopped on the way out, after its evidence was taken. *idle* also builds and pushes the
    modules with no coverage.
    """
    c = cell(f"{guest_id}/gcc")
    if c.needs_attribution:
        assert cleared(c.column), f"{c.id}: {CLEARANCE[c.column]} does not clear the guest"
    checks = image_checks(guest_id)
    stager.hold([c.kernel_id])
    out_dir = NIGHTLY_DIR / case_id.replace("/", "--")
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    with trees_kept_as_found(IN_PLACE_TREES, scratch / "trees"):
        build = build_cell(c, scratch / "build")
        (out_dir / "build.log").write_text(build.output)
        kos = [build.lib_ko, build.demo_ko, build.demo2_ko]
        kos += build_idle_modules(guest_id, scratch) if idle else []
        session = CellSession(c, build, out_dir, scratch)
        with guests.hop_context(), guests.guest_session(guest_id, results_dir=out_dir) as booted:
            try:
                accelerator, arch = _how_it_runs(guest_id)
                note(
                    request.node,
                    image_sha256=booted.image_sha256,
                    accelerator=accelerator,
                    host_arch=arch,
                )
                release = asyncio.run(prepare(session, kos))
                note(request.node, kernel_release=release)
                yield LaneBoot(session, checks, out_dir)
            except BaseException:
                collect_evidence(session, out_dir / "evidence", remote=Path(OUT))
                raise


async def debug_locks(guest: Guest) -> int:
    """Return the lock prover's own switch: 1 while it checks, 0 once it has turned itself off."""
    stats = await guest.ok("cat /proc/lockdep_stats")
    found = re.search(r"^\s*debug_locks:\s+(\d+)\s*$", stats, re.MULTILINE)
    assert found is not None, f"/proc/lockdep_stats has no debug_locks: {stats!r}"
    return int(found.group(1))


async def lock_prover_starts_on(boot: LaneBoot, guest: Guest) -> None:
    """Load and unload the library once; the lock prover, where there is one, is still on.

    A prover that is off from the start would let every later check pass.
    """
    await guest.load(LIB)
    if boot.checks.lock_prover:
        assert await debug_locks(guest) == 1, "the lock prover is off after the first load"
    rc, said = await guest.rmmod(LIB)
    assert rc == 0, f"rmmod {LIB}: {said!r}"


async def leak_report(guest: Guest) -> str:
    """Scan twice for lost memory and return what the leak detector reports; empty for nothing.

    A detector that has turned itself off refuses the scan and reads empty, so both
    requests must be accepted, and the report is read after the second only.
    """
    await guest.ok("mount -t debugfs none /sys/kernel/debug")
    try:
        await guest.ok("echo scan > /sys/kernel/debug/kmemleak", LEAK_SCAN_LIMIT_S)
        await guest.ok(f"sleep {LEAK_SCAN_PAUSE_S}")
        await guest.ok("echo scan > /sys/kernel/debug/kmemleak", LEAK_SCAN_LIMIT_S)
        return (await guest.ok("cat /sys/kernel/debug/kmemleak")).strip()
    finally:
        with contextlib.suppress(Exception):
            await guest.sh("umount /sys/kernel/debug")


POLL_S = 10
"""How often a lane reads its script's report while the script runs."""


async def end_of_boot_faults(
    boot: LaneBoot, guest: Guest, kernel_log: str, checkpoints: int
) -> "list[str]":
    """Return everything wrong with a guest whose rounds are over and modules unloaded.

    *kernel_log* is what the rounds drained. Each check the guest's pinned configuration
    promises must be there: asking for one the guest does not offer fails.
    """
    faults = checkpoint_faults(kernel_log, checkpoints)
    ours = {LIB, DEMO, DEMO2, *IDLE_NAMES}
    left = sorted(ours & await guest.resident())
    if left:
        faults.append(f"/proc/modules still lists {', '.join(left)}")
    left = sorted(ours & set(await guest.ls("/sys/module")))
    if left:
        faults.append(f"/sys/module still holds {', '.join(left)}")
    if forced_taint(await guest.taint(), kernel_log):
        faults.append("the kernel carries the forced-module taint")
    if boot.checks.lock_prover:
        if await debug_locks(guest) != 1:
            faults.append("the lock prover turned itself off")
        faults += [line for line in kernel_log.splitlines() if _PROVER_OFF in line]
    if boot.checks.leak_detector:
        leaks = await leak_report(guest)
        if leaks:
            faults.append(f"the leak detector reports:\n{leaks}")
    after = await guest.ok("dmesg")
    (boot.out_dir / "end-of-boot.dmesg").write_text(after)
    faults += checkpoint_faults(after, 0)
    return faults


@contextlib.asynccontextmanager
async def lane_guest(session: CellSession):
    """The booted guest over telnet, closed afterwards."""
    host = await host_for(session)
    try:
        yield Guest(session, host, KernelLogWatch.marker_for("lane"))
    finally:
        await host.close()
