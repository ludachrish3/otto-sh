"""A guest's log lines are judged by the guest's own clock (:mod:`tests._fixtures.guest_log`)."""

import asyncio
from types import SimpleNamespace
from typing import Any

import asyncssh
import pytest

from otto.utils import Status, WaitTimeoutError
from tests._fixtures import guest_log
from tests._fixtures.guest_log import (
    GuestRestartedError,
    Reading,
    errors_beside_control,
    find_control,
    lines_since,
    read_to_control,
    read_uptime,
    run_control,
)

REFUSED = "[00:06:00.350,000] <err> shell_telnet: Telnet client already connected."
UNLINK = "<err> fs: failed to unlink path (-2)"
# The test begins at 361 s, and its control runs at 363.121 s.
START, CONTROL = 361_000, 363_121
OF_THE_PUT = f"[00:06:03.120,000] {UNLINK}"
OF_THE_CONTROL = f"[00:06:03.121,000] {UNLINK}"
NO_STAMP = "<err> os: no stamp"
WRAP = 1 << 32


@pytest.mark.parametrize(
    ("readings", "verdicts"),
    [
        ([[], [OF_THE_CONTROL]], [None, []]),
        ([[OF_THE_PUT], [OF_THE_PUT, OF_THE_CONTROL]], [None, [OF_THE_PUT]]),
        (
            [[f"{UNLINK}"], [f"{UNLINK}", OF_THE_CONTROL]],
            [None, [f"{UNLINK}"]],
        ),
        ([[NO_STAMP], [NO_STAMP, OF_THE_CONTROL]], [None, [NO_STAMP]]),
        ([[REFUSED], [REFUSED, OF_THE_CONTROL]], [None, []]),
        (
            [[OF_THE_PUT, NO_STAMP], [OF_THE_PUT, NO_STAMP, OF_THE_CONTROL]],
            [None, [OF_THE_PUT, NO_STAMP]],
        ),
        ([[OF_THE_CONTROL, OF_THE_CONTROL]], [[OF_THE_CONTROL]]),
        ([[OF_THE_CONTROL, NO_STAMP]], [[NO_STAMP]]),
        (
            [["[00:06:04.000,000] <err> os: other"], ["[00:06:04.000,000] <inf> " + UNLINK[6:]]],
            [None, None],
        ),
    ],
    ids=[
        "only the control",
        "the same error a tick before",
        "the same error without a stamp",
        "another error without a stamp",
        "a late line of the test before",
        "several",
        "the control's error twice",
        "another error after the control",
        "never the control",
    ],
)
def test_the_verdict_of_each_reading_of_the_journal(
    readings: list[list[str]], verdicts: list[list[str] | None]
) -> None:
    """Without the control there is none, and the control excuses one line only: its own."""
    assert [errors_beside_control(lines, START, CONTROL) for lines in readings] == verdicts


@pytest.mark.parametrize(
    "stamp", ["[00:06:00.999,000]", "[00:06:01.000,000]", "[00:06:01.001,000]"]
)
def test_a_line_belongs_to_the_time_of_its_event(stamp: str) -> None:
    line = f"{stamp} <inf> shell_telnet: Telnet shell backend initialized"
    assert lines_since([line], START) == ([] if "999" in stamp else [line])


def test_a_line_that_says_no_time_counts() -> None:
    assert lines_since(["uart:~$ "], START) == ["uart:~$ "]


def test_hours_count_beyond_a_day() -> None:
    line = f"[35:47:21.320,000] {UNLINK}"
    assert find_control([line], 128_841_320) == 0
    assert find_control([line], 128_841_321) is None


@pytest.mark.parametrize("uptime", [WRAP - 1000, 3 * WRAP - 1000], ids=["first", "third"])
def test_the_stamps_begin_again_after_49_days(uptime: int) -> None:
    """The stamps have 32 bits. An uptime can have more, and it can wrap as they do."""
    before = f"[1193:02:46.200,000] {UNLINK}"
    during = f"[1193:02:46.300,000] {UNLINK}"
    after = f"[00:00:00.500,000] {UNLINK}"
    assert lines_since([before, during, after], uptime) == [during, after]
    assert find_control([before, during, after], uptime + 1200) == 2
    assert find_control([before, during, after], 200) == 2


@pytest.mark.parametrize(
    "start",
    [
        [
            (
                "Booting from ROM..[00:00:00.020,000] <inf> shell_telnet: "
                "Telnet shell backend initialized"
            )
        ],
        [
            "Booting from ROM..",
            "[00:00:00.460,000] <inf> littlefs: littlefs partition at /lfs",
        ],
    ],
    ids=["2.7: on one line", "3.7 and 4.4: on its own"],
)
def test_what_follows_a_restart_counts(start: list[str]) -> None:
    """The guest's clock begins again, so every stamp looks older than the test."""
    assert lines_since([REFUSED, *start], START) == start


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["uptime: command not found", "Uptime: ms", "argc = 61", ""])
async def test_an_answer_without_an_uptime_is_an_error(answer: str) -> None:
    with pytest.raises(ValueError, match="and no uptime"):
        await read_uptime(_Guest([1], answer=answer))


def test_a_restart_is_no_verdict() -> None:
    """The error before it has a later stamp than the control, and is not the control's."""
    lines = [f"[00:06:00.000,000] {UNLINK}", "Booting from ROM..", f"[00:00:02.000,000] {UNLINK}"]
    with pytest.raises(GuestRestartedError, match="started again"):
        errors_beside_control(lines, 1_000, 3_000)


class _Guest:
    """A guest whose clock shows each of *uptimes* in turn, and that answers ``rm`` so."""

    filesystem = SimpleNamespace(mount="/RAM:")

    def __init__(
        self,
        uptimes: list[int],
        status: Status = Status.Failed,
        answer: str = "Uptime: {} ms",
    ) -> None:
        self.uptimes = uptimes
        self.shown = 0
        self.status = status
        self.answer = answer
        self.removed: list[str] = []

    async def run(self, _cmd: str, **_kw: Any) -> Any:
        self.shown = self.uptimes.pop(0) if len(self.uptimes) > 1 else self.uptimes[0]
        output = self.answer.format(self.shown)
        return SimpleNamespace(
            only=SimpleNamespace(status=Status.Success, retcode=0, output=output)
        )

    async def rm(self, path: str) -> Any:
        self.removed.append(f"at {self.shown}: {path}")
        return SimpleNamespace(status=self.status, msg="")


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guest_log, "_POLL_INTERVAL", 0.0)
    monkeypatch.setattr(guest_log, "_CLOCK_TIMEOUT", 0.05)


@pytest.mark.asyncio
@pytest.mark.usefixtures("quick")
async def test_the_control_waits_until_the_guests_clock_has_moved_on() -> None:
    guest = _Guest([363_120, 363_120, 363_121])
    assert await run_control(guest) == 363_121
    (removed,) = guest.removed
    assert removed.startswith("at 363121: /RAM:/missing_")


@pytest.mark.asyncio
@pytest.mark.usefixtures("quick")
async def test_there_is_no_control_on_a_clock_that_stands_still() -> None:
    guest = _Guest([363_120])
    with pytest.raises(WaitTimeoutError, match="stands still at 363120 ms"):
        await run_control(guest)
    assert guest.removed == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("status", [Status.Success, Status.Error])
async def test_a_control_that_does_not_fail_on_the_device_is_an_error(status: Status) -> None:
    with pytest.raises(AssertionError, match="has to fail on the device"):
        await run_control(_Guest([1, 2], status))


@pytest.mark.asyncio
@pytest.mark.usefixtures("quick")
async def test_the_log_is_read_until_it_shows_the_control() -> None:
    readings = [[], [OF_THE_PUT], [OF_THE_PUT, OF_THE_CONTROL], ["never read"]]

    async def read() -> list[str]:
        return readings.pop(0)

    assert await read_to_control(read, CONTROL, 5.0) == Reading([OF_THE_PUT, OF_THE_CONTROL])
    assert readings == [["never read"]]


@pytest.mark.asyncio
@pytest.mark.usefixtures("quick")
async def test_a_log_that_never_shows_the_control_is_an_error() -> None:
    async def read() -> list[str]:
        return [OF_THE_PUT]

    reading = await read_to_control(read, CONTROL, 0.05)
    assert reading.lines == [OF_THE_PUT]
    assert reading.error is not None
    assert "proves nothing" in reading.error


@pytest.mark.asyncio
@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("failure", [asyncssh.ConnectionLost("gone"), asyncio.TimeoutError()])
async def test_a_read_that_fails_leaves_the_last_complete_reading(failure: Exception) -> None:
    answers: list[list[str] | Exception] = [[OF_THE_PUT], failure]

    async def read() -> list[str]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    reading = await read_to_control(read, CONTROL, 5.0)
    assert reading == Reading([OF_THE_PUT], f"{type(failure).__name__}: {failure}")


@pytest.mark.asyncio
async def test_there_is_no_control_on_a_host_without_a_mount() -> None:
    guest = _Guest([1, 2])
    guest.filesystem = SimpleNamespace(mount=None)
    with pytest.raises(ValueError, match="no mount"):
        await run_control(guest)
    assert guest.removed == []
