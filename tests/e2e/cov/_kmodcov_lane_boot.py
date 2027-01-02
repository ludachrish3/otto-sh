"""One boot of a guest for a stability or chaos lane test: build, boot, evidence, last checks."""

import asyncio
import contextlib
import dataclasses
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests._fixtures.kmodcov_image_config import ImageChecks, image_checks
from tests._fixtures.kmodcov_kernel_log import checkpoint_faults, forced_taint
from tests._fixtures.kmodcov_matrix import CLEARANCE, cleared
from tests._fixtures.kmodcov_routes import ROUTES
from tests.e2e.cov import _kmodcov_guests as guests
from tests.e2e.cov._kmodcov_cells import (
    IN_PLACE_TREES,
    Cell,
    CellBuild,
    KernelLogWatch,
    TreeStager,
    build_cell,
    build_override_library,
    cell,
    compiler_version,
    trees_kept_as_found,
)
from tests.e2e.cov._kmodcov_evidence import collect_evidence
from tests.e2e.cov._kmodcov_lane_records import NIGHTLY_DIR, note
from tests.e2e.cov._kmodcov_lanes import ChaosCase, ControlKey, StabilityCase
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
from tests.e2e.cov._project5_build import ModuleCompiler, module_compiler

OUT = f"{REMOTE}/out"
"""Where the lane's guest script writes, on the guest."""

LEAK_SCAN_PAUSE_S = 6
"""The leak detector reports a block only once it is five seconds old, by its own clock: there is
no event to wait for. The pause is made on this machine. A ``sleep`` on the guest ends just before
the second scan, and 2.6.32 had then not freed the process's credentials yet: the scan named
them in 13 of 80 series, and in none of 80 with the pause here (measured 2027-01-01)."""

LEAK_SCAN_LIMIT_S = 600
"""One scan takes 4 s, and now and then, on emulated 2.6.32, up to 119: 2 of 120 did, working
all the while (measured 2026-12-28). This is five times the longest."""

_PROVER_OFF = "turning off the locking correctness validator"


@dataclass(frozen=True)
class GuestBuild:
    """Everything one lane loads on a guest, built once in a session and kept out of place."""

    cell: CellBuild
    idle: "list[Path]"
    override: "Path | None"


_BUILDS: "dict[tuple[str, str, bool, bool], GuestBuild]" = {}
"""The session's builds, by guest, compiler and what was built beside the modules: a lane boots
each guest several times on the same modules, whatever a boot is for and however long it is."""


@dataclass(frozen=True)
class LaneBoot:
    """A booted guest with the library and both consumers built for it and pushed."""

    session: CellSession
    checks: ImageChecks
    out_dir: Path
    """This test's directory under ``reports/kmodcov-nightly/``."""


def _how_it_runs(guest_id: str) -> "dict[str, str | None]":
    """Return what the record says of the machine *guest_id* runs on, and of how QEMU runs it."""
    unit = f"kmodcov-guest@{guest_id}.service"
    # One line each, the model's an empty one where the machine does not say.
    model = "LC_ALL=C lscpu | sed -n '/^Model name: */{s///p;q;}'"
    rc, said = guests._hop(
        f'uname -m; echo "$({model})"; '
        f"tr '\\0' ' ' < /proc/$(systemctl show -p MainPID --value {unit})/cmdline"
    )
    assert rc == 0, f"reading {guest_id}'s QEMU command line: {said!r}"
    arch, processor, argv = said.lstrip().split("\n", 2)
    processor = processor.strip()
    return {
        "accelerator": "kvm" if re.search(r"-enable-kvm|accel[= ]kvm", argv) else "tcg",
        "host_arch": arch.strip(),
        # lscpu prints a dash for a processor it has no name for.
        "processor": None if processor in ("", "-") else processor,
    }


def _note_the_compiler(
    node: pytest.Item, case: "StabilityCase | ChaosCase | ControlKey", c: Cell, made: GuestBuild
) -> None:
    """Put the compiler the modules of *made* name in the record; fail if *case* names another.

    What was asked for is no evidence: a build that fell back to another compiler would pass
    every round. Nor is the compiler of *c*, the cell that was built: the modules agree with a
    wrongly chosen one.
    """
    built = made.cell
    overriding = [] if made.override is None else [made.override]
    named = module_compiler(built.lib_ko, built.demo_ko, built.demo2_ko, *overriding)
    note(node, compiler=str(named), route=c.route)
    wanted = cell(f"{case.guest}/{case.compiler}")
    asked = ModuleCompiler(ROUTES[case.compiler].suffix, compiler_version(wanted))
    assert named == asked, f"{case.id}: the modules were built by {named}, not by {asked}"


def _guest_build(
    c: Cell, scratch: Path, stager: TreeStager, *, idle: bool, override: bool
) -> GuestBuild:
    """Return the build for *c*, made at its guest's first boot of the session."""
    key = (c.guest, c.compiler, idle, override)
    if key in _BUILDS:
        return _BUILDS[key]
    stager.hold([c.kernel_id])
    kept = scratch / "modules"
    with trees_kept_as_found(IN_PLACE_TREES, scratch / "trees"):
        built = build_cell(c, scratch / "build")

        def keep(path: Path, group: str) -> Path:
            (kept / group).mkdir(parents=True, exist_ok=True)
            return Path(shutil.copy(path, kept / group / path.name))

        cell_build = dataclasses.replace(
            built,
            lib_ko=keep(built.lib_ko, "ko"),
            demo_ko=keep(built.demo_ko, "ko"),
            demo2_ko=keep(built.demo2_ko, "ko"),
            objects={
                module: {unit: keep(notes, module) for unit, notes in units.items()}
                for module, units in built.objects.items()
            },
            built_in={
                module: next(iter(units.values())).parent for module, units in built.objects.items()
            },
        )
        _BUILDS[key] = GuestBuild(
            cell_build,
            build_idle_modules(c.guest, scratch) if idle else [],
            build_override_library(c, built.library, scratch) if override else None,
        )
    return _BUILDS[key]


@contextlib.contextmanager
def lane_boot(
    request: pytest.FixtureRequest,
    case: "StabilityCase | ChaosCase | ControlKey",
    scratch: Path,
    stager: TreeStager,
    *,
    report: str,
    idle: bool = False,
    override: bool = False,
) -> Iterator[LaneBoot]:
    """Build for *case*'s guest, boot it and push the modules; keep the evidence of a failure.

    Every fact the lane's record holds is noted as soon as it is known. The guest is
    stopped on the way out, after its evidence was taken, the lane's *report* file among it. *idle*
    also builds and pushes the modules with no coverage, and *override* the library whose
    allocations fail on request.
    """
    guest_id = case.guest
    c = cell(f"{guest_id}/{case.compiler}")
    if c.needs_attribution:
        assert cleared(c.column), f"{c.id}: {CLEARANCE[c.column]} does not clear the guest"
    checks = image_checks(guest_id)
    out_dir = NIGHTLY_DIR / case.id.replace("/", "--")
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    made = _guest_build(c, scratch, stager, idle=idle, override=override)
    (out_dir / "build.log").write_text(made.cell.output)
    _note_the_compiler(request.node, case, c, made)
    session = CellSession(c, made.cell, out_dir, scratch)
    with guests.hop_context(), guests.guest_session(guest_id, results_dir=out_dir) as booted:
        try:
            note(request.node, image_sha256=booted.image_sha256, **_how_it_runs(guest_id))
            kos = [made.cell.lib_ko, made.cell.demo_ko, made.cell.demo2_ko, *made.idle]
            release = asyncio.run(prepare(session, kos))
            note(request.node, kernel_release=release)
            if made.override is not None:
                asyncio.run(_push_override(session, made.override))
            yield LaneBoot(session, checks, out_dir)
        except KeyboardInterrupt:
            # Told to end: there is time to stop the guest, and none for asking it things.
            raise
        except BaseException:
            collect_evidence(session, out_dir / "evidence", remote=Path(OUT), report=report)
            raise


async def _push_override(session: CellSession, ko: Path) -> None:
    """Put the second library in a directory of its own: it has the first one's name."""
    async with lane_guest(session) as guest:
        await guest.ok(f"mkdir -p {REMOTE}/override")
        put = await guest.host.put(ko, Path(f"{REMOTE}/override"))
        assert put.status.is_ok, f"pushing the override library: {put}"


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


async def leak_report(guest: Guest, *, forget: bool = False) -> str:
    """Scan twice for lost memory and return what the leak detector reports; empty for nothing.

    A detector that has turned itself off refuses the scan and reads empty, so both
    requests must be accepted, and the report is read after the second only. With *forget*
    later reports leave out what this one names.
    """
    await guest.ok("mount -t debugfs none /sys/kernel/debug")
    try:
        await guest.ok("echo scan > /sys/kernel/debug/kmemleak", LEAK_SCAN_LIMIT_S)
        await asyncio.sleep(LEAK_SCAN_PAUSE_S)
        await guest.ok("echo scan > /sys/kernel/debug/kmemleak", LEAK_SCAN_LIMIT_S)
        report = (await guest.ok("cat /sys/kernel/debug/kmemleak")).strip()
        if forget:
            await guest.ok("echo clear > /sys/kernel/debug/kmemleak")
    except BaseException:
        with contextlib.suppress(Exception):
            await guest.sh("umount /sys/kernel/debug")
        raise
    await guest.ok("umount /sys/kernel/debug")
    return report


_NEW_LEAKS = "new suspected memory leaks"

POLL_S = 10
"""How often a lane reads its script's report while the script runs."""


async def forget_earlier_losses(boot: LaneBoot, guest: Guest) -> None:
    """Set aside what the kernel lost before it ever saw the library; call it before any load.

    4.4 loses the process id of a login shell now and then (seen twice by 2026-12-30, the second
    time by this very scan; 450 connections in a row lost none). Such a loss is kept in the
    boot's records, and the check at the end is left with what was lost since.
    """
    if not boot.checks.leak_detector:
        return
    earlier = await leak_report(guest, forget=True)
    # One mounted before the scan would still be there, and the rounds are to run without it.
    assert "debugfs" not in await guest.ok("cat /proc/mounts"), "debugfs is still mounted"
    if not earlier:
        return
    (boot.out_dir / "lost-before-the-library.txt").write_text(earlier + "\n")
    # The detector tells the kernel log too, where the script's first checkpoint would find it.
    said = await guest.ok("dmesg -c")
    (boot.out_dir / "log-before-the-library.txt").write_text(said)
    others = [f for f in checkpoint_faults(said, 0) if _NEW_LEAKS not in f]
    assert others == [], f"the kernel log before the library's first load: {others}"


async def end_of_boot_faults(
    boot: LaneBoot, guest: Guest, kernel_log: str, checkpoints: int, *, injected: bool = False
) -> "list[str]":
    """Return everything wrong with a guest whose rounds are over and modules unloaded.

    *kernel_log* is what the rounds drained. Each check the guest's pinned configuration
    promises must be there: asking for one the guest does not offer fails. *injected* says
    that allocations were made to fail while that log was written.
    """
    faults = checkpoint_faults(kernel_log, checkpoints, injected=injected)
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
