"""What a failing lane test keeps of its guest, taken before the guest is stopped.

A guest that hung or crashed is gone once its unit stops, and with it where each CPU was.
:func:`collect_evidence` therefore runs inside the ``guest_session`` block. It never
raises: a guest in trouble may answer nothing, and the failure under way is the one that
matters. What could not be had is named in ``evidence.txt``, beside what was.
"""

import asyncio
import contextlib
import re
import shlex
from collections.abc import Callable
from pathlib import Path

from tests._fixtures import kmodcov_monitor
from tests._fixtures.kmodcov_image_config import image_checks
from tests.e2e.cov import _kmodcov_guests as guests
from tests.e2e.cov._kmodcov_session import CellSession, host_for

MONITOR_BUDGET_S = 60.0
_TASKS = re.compile(
    r"sysrq ?: show state.*?^(?:\[[^]\n]*\] ?)?(?:task:)?\S+\s+(?:state:)?[A-Z]\s+\S",
    re.IGNORECASE | re.DOTALL | re.MULTILINE,
)
"""A task list: its heading and at least one task, by name and state, old style or new."""
_BOOT = "=== kmodcov-guest "
"""What the console log has before each boot of its guest."""

GUEST_BUDGET_S = 60.0
"""How long the guest gets to hand over one file: a hung one must not hold the test."""


def monitor_command(guest_id: str, *, sysrq: bool) -> str:
    """Return the command that samples *guest_id*'s CPUs, to run on the machine that hosts it."""
    source = Path(kmodcov_monitor.__file__).read_text(encoding="utf-8")
    argv = ["python3", "-c", source, f"/run/kmodcov-guests/{guest_id}.mon"]
    return " ".join(shlex.quote(a) for a in [*argv, *(["sysrq"] if sysrq else [])])


def _registers(session: CellSession, out_dir: Path) -> None:
    guest = session.cell.guest
    command = monitor_command(guest, sysrq=image_checks(guest).sysrq)
    rc, out = guests._hop(command, timeout=MONITOR_BUDGET_S)
    (out_dir / "registers.txt").write_text(out)
    if rc != 0:
        raise RuntimeError(f"reading the monitor exited {rc}: {out[-300:]!r}")


def _console(session: CellSession, out_dir: Path) -> None:
    guest = session.cell.guest
    guests._copy_console_log(guest, out_dir / f"{guest}.serial")


def _task_list(session: CellSession, out_dir: Path) -> None:
    guest = session.cell.guest
    if not image_checks(guest).sysrq:
        raise RuntimeError("the kernel is built without the key that prints it")
    log = (out_dir / f"{guest}.serial").read_text(errors="replace")
    if not _TASKS.search(log.rsplit(_BOOT, 1)[-1]):
        raise RuntimeError("the console log of this boot has none")


def _guest_file(session: CellSession, remote: Path, out_dir: Path) -> None:
    async def fetch() -> None:
        host = await host_for(session)
        try:
            got = await host.get(remote, out_dir)
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(host.close(), 10)
        if not got.status.is_ok:
            raise RuntimeError(str(got))

    asyncio.run(asyncio.wait_for(fetch(), GUEST_BUDGET_S))


def collect_evidence(
    session: CellSession, out_dir: Path, *, remote: Path, report: str
) -> "list[str]":
    """Keep what can still be had of *session*'s guest under *out_dir*; return what could not.

    *remote* is the directory on the guest where the lane's script writes its *report* and
    ``kernel.log``. The CPUs and the task list come first, since asking the guest for a file
    changes what it is doing, and the console log last, since the task list is printed there.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    steps: "list[tuple[str, Callable[[], None]]]" = [
        ("the CPUs' registers", lambda: _registers(session, out_dir)),
        (f"the guest's {report}", lambda: _guest_file(session, remote / report, out_dir)),
        ("the guest's kernel.log", lambda: _guest_file(session, remote / "kernel.log", out_dir)),
        ("the console log", lambda: _console(session, out_dir)),
        ("the task list in it", lambda: _task_list(session, out_dir)),
    ]
    said, missing = [], []
    for what, step in steps:
        try:
            step()
        except Exception as exc:  # noqa: BLE001, PERF203 -- named in the evidence, never raised
            missing.append(f"{what}: {exc!r}")
            said.append(f"missing {what}: {exc!r}")
        else:
            said.append(f"kept {what}")
    (out_dir / "evidence.txt").write_text("\n".join(said) + "\n")
    return missing
