"""Judge a Zephyr guest's log lines by the guest's own clock.

A guest prints a log line up to about a second after the event that caused it.
So where a line stands in the hop's journal does not say which test caused it: a
line of the test before can arrive after this one has begun. The time stamp in
the line is taken at the event, from the clock that ``kernel uptime`` reads.

A test judges a window of the log with two marks:

- the uptime when it begins. Lines that arrive later but are older are not its own.
- a control: a command that must fail, which the guest logs. The guest logs in
  order, so once the journal shows that error, it shows everything before it too.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from otto.logger.mode import LogMode
from otto.utils import Status, wait_for_async
from scripts.lab_health import UPTIME_PATTERN

# A built-in that exits 0 on every Zephyr LTS (see
# tests/integration/host/test_embedded_host_integration.py).
HEALTH_CMD = "kernel uptime"

# Zephyr prints every error-level log line with this tag.
_ERR_TAG = "<err>"

# What the guest logs when it is told to remove a file under no mount point. Every
# Zephyr LTS from 2.7 to 4.4 says it in these words, and does not name the file.
CONTROL_ERROR = "fs: mount point not found!!"

# What the BIOS of a guest prints when it starts the firmware, whose clock begins
# again there. The guests are built without Zephyr's own boot banner. The first
# log line can follow on the same line.
_BOOT = "Booting from ROM.."

# The stamp of a log line: [hh:mm:ss.mmm,uuu]
_STAMP = re.compile(r"\[(\d+):(\d\d):(\d\d)\.(\d{3}),\d{3}\]")

# The guest stamps its log with 32 bits of milliseconds, so the stamps begin again
# after 49.7 days. An uptime can be longer than that.
_CLOCK_MS = 1 << 32

# How often the guest or its journal is asked again.
_POLL_INTERVAL = 0.2

# How long the guest may take to say its uptime, and its clock to move on.
_CLOCK_TIMEOUT = 10.0


class GuestRestartedError(Exception):
    """The guest started again, so its clock says nothing about what was before."""


@dataclass(frozen=True)
class Reading:
    """The last complete reading of a guest's log.

    *error* is set when the control's error never showed, the guest started
    again, or a read failed.
    """

    lines: list[str]
    error: str | None = None


def lines_since(lines: list[str], start_ms: int) -> list[str]:
    """Return *lines* without those whose event was before *start_ms*.

    A line without a stamp stays: nothing shows that it is older. So does every
    line after a restart of the guest, whose clock then says nothing about *start_ms*.
    """
    kept: list[str] = []
    restarted = False
    for line in lines:
        restarted = restarted or _BOOT in line
        stamp = _stamp_ms(line)
        if restarted or stamp is None or not _is_before(stamp, start_ms):
            kept.append(line)
    return kept


def find_control(lines: list[str], control_ms: int) -> int | None:
    """Return the index of the control's own error, or None while *lines* do not show it.

    Raise when they show that the guest started again.
    """
    if any(_BOOT in line for line in lines):
        raise GuestRestartedError(f"the guest started again meanwhile: {lines[-20:]}")
    for index, line in enumerate(lines):
        stamp = _stamp_ms(line)
        if stamp is None or _is_before(stamp, control_ms):
            continue
        if _is_error(line) and CONTROL_ERROR in line:
            return index
    return None


def errors_beside_control(lines: list[str], start_ms: int, control_ms: int) -> list[str] | None:
    """Return the error lines since *start_ms*, except the control's own.

    None while *lines* do not show the control's error yet.
    """
    control = find_control(lines, control_ms)
    if control is None:
        return None
    others = lines[:control] + lines[control + 1 :]
    return [line for line in lines_since(others, start_ms) if _is_error(line)]


async def read_uptime(host: Any, timeout: float = _CLOCK_TIMEOUT) -> int:
    """Return the guest's uptime in milliseconds, or raise when it does not say it."""
    answer = (await host.run(HEALTH_CMD, timeout=timeout, log=LogMode.QUIET)).only
    value = str(answer.output)
    found = re.search(UPTIME_PATTERN, value)
    if not answer.status.is_ok or found is None:
        raise ValueError(
            f"{HEALTH_CMD!r} returned {answer.status} (retcode {answer.retcode}) "
            f"and no uptime: {value[:200]!r}"
        )
    return int(found.group(1))


async def run_control(host: Any) -> int:
    """Run the control on *host*, and return an uptime from right before it.

    The guest's clock has moved on since everything the host did before, so an
    error stamped at that uptime or later can only be the control's.

    It removes a file under a mount point that does not exist. The guest logs the
    same error for that whether its own file system is mounted or not: a FAT disk
    is not, from the guest's start until the first transfer.
    """
    if host.filesystem.mount is None:
        raise ValueError("the control has to remove a file, and this host has no file system")
    before = control = await read_uptime(host)

    async def moved_on() -> bool:
        nonlocal control
        control = await read_uptime(host)
        return control != before

    await wait_for_async(
        moved_on,
        _CLOCK_TIMEOUT,
        interval=_POLL_INTERVAL,
        on_timeout=f"the guest's clock stands still at {before} ms",
    )
    missing = f"/nowhere_{uuid.uuid4().hex[:8]}/missing.bin"
    result = await host.rm(missing)
    if result.status != Status.Failed:
        raise AssertionError(
            f"removing {missing}, which does not exist, has to fail on the device, "
            f"but it ended with {result.status}: {result.msg!r}"
        )
    return control


async def read_to_control(
    read: Callable[[], Awaitable[list[str]]], control_ms: int, timeout: float
) -> Reading:
    """Read the guest's log with *read* until it shows the control's error, and return it.

    When that never comes, the guest starts again or a read fails, the reading says so.

    The caller keeps the console open meanwhile. That keeps the close off the late
    line: a close landing on one is what can stop the guest's telnet backend.
    """
    lines: list[str] = []

    async def shown() -> bool:
        lines[:] = await read()
        return find_control(lines, control_ms) is not None

    try:
        await wait_for_async(
            shown,
            timeout,
            interval=_POLL_INTERVAL,
            on_timeout=lambda: (
                f"the journal showed no {CONTROL_ERROR!r} from {control_ms} ms or later within "
                f"{timeout} s, so it does not show this guest's log and proves nothing. "
                f"Its last lines: {lines[-20:]}"
            ),
        )
    except Exception as exc:  # noqa: BLE001 — whatever ended it, the lines read so far count
        return Reading(lines, f"{type(exc).__name__}: {exc}")
    return Reading(lines)


def _is_error(line: str) -> bool:
    return _ERR_TAG in line.lower()


def _is_before(stamp: int, moment: int) -> bool:
    """Whether *stamp* is older than *moment*, when less than 24 days lie between them."""
    return (stamp - moment) % _CLOCK_MS >= _CLOCK_MS // 2


def _stamp_ms(line: str) -> int | None:
    found = _STAMP.search(line)
    if found is None:
        return None
    hours, minutes, seconds, millis = (int(part) for part in found.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis
