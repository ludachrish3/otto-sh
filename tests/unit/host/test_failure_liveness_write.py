"""The handshake's liveness probe ends at its deadline when a write never returns.

A double row: ``confirm_live`` over a wire whose ``send`` blocks forever at
one stated send, the first probe's or the closing probe's. The wire records
every text it was handed and every read, and before any judge runs the test
proves the block was delivered at that send and nowhere else.

The clock moves only when told (:func:`stepped_loop_clock`). The judge moves
it just past the probe's deadline and lets the loop run: a probe bounded by
its deadline has ended by then. Only then does a watchdog move the clock
again, and a probe still running is :class:`WriteOutlivedDeadline`; an
exception the probe raised fails the test as itself.
"""

import asyncio
import contextlib

import pytest

from otto.host.shell_liveness import Liveness, confirm_live
from tests._fixtures.clock import LONG_DEADLINE, SteppedClock, stepped_loop_clock
from tests.unit.host._liveness_io import FakeIO, fixed_markers, pattern, render

DEADLINE = 5.0
PASSES = 20
"""Loop passes given to a probe whose timers are due, before the watchdog."""


class WriteOutlivedDeadline(AssertionError):  # noqa: N818 - named for what was found
    """The probe was still running at its deadline; raised only by
    :func:`ends_by_its_deadline`."""


async def ends_by_its_deadline(probe, clock: SteppedClock, started: asyncio.Event) -> object:
    """What *probe* returns, once the clock was moved to exactly its deadline.

    *started* is set once the probe reached the state under test; the clock
    moves only then. A probe still running is moved on to a watchdog: an
    exception it then raises is raised as itself; a late return or no return
    is :class:`WriteOutlivedDeadline`.
    """
    task = asyncio.ensure_future(probe)
    await asyncio.wait_for(started.wait(), LONG_DEADLINE)
    clock.advance(DEADLINE)
    for _ in range(PASSES):
        if task.done():
            return task.result()
        await asyncio.sleep(0)
    watchdog = asyncio.ensure_future(asyncio.wait({task}, timeout=LONG_DEADLINE))
    await asyncio.sleep(0)  # the watchdog's timer is set before the clock moves
    clock.advance(LONG_DEADLINE)
    await watchdog
    task.cancel()  # a no-op on a task that ended: awaiting it raises its exception as itself
    with contextlib.suppress(asyncio.CancelledError):
        await task
    raise WriteOutlivedDeadline(f"the probe was still running at {DEADLINE}s")


def _probe(wire: FakeIO, new_markers=fixed_markers):
    return confirm_live(
        wire.send,
        wire.expect,
        render,
        pattern,
        new_markers,
        settle=0.0,
        probe_timeout=1.0,
        deadline=DEADLINE,
    )


def assert_blocked_at(wire: FakeIO, sends: "list[str]", reads: int) -> None:
    """The wire blocked at its last send, after exactly *sends* and *reads* reads."""
    assert wire.blocked.is_set(), f"no send blocked: {wire.sent}"
    assert wire.sent == sends, f"the wire was handed {wire.sent}, not {sends}"
    assert len(wire.timeouts) == reads, f"{len(wire.timeouts)} reads before the block, not {reads}"


_WRITE_UNBOUNDED = pytest.mark.xfail(
    strict=True,
    raises=WriteOutlivedDeadline,
    reason="the liveness probe's write is bounded by no deadline (#2000)",
)


@pytest.mark.asyncio
@_WRITE_UNBOUNDED
async def test_a_blocked_probe_write_ends_at_the_deadline():
    wire = FakeIO(fail_times=999, sleep_on_fail=True, block=1)
    with stepped_loop_clock() as clock:
        probing = asyncio.ensure_future(_probe(wire))
        await asyncio.wait_for(wire.blocked.wait(), LONG_DEADLINE)
        assert_blocked_at(wire, [render(fixed_markers())], reads=0)
        got = await ends_by_its_deadline(probing, clock, wire.blocked)
    assert got is Liveness.DEAD


@pytest.mark.asyncio
@_WRITE_UNBOUNDED
async def test_a_blocked_closing_probe_write_ends_at_the_deadline():
    """The first probe is answered only on its resend, so a closing probe follows; it blocks."""
    wire = FakeIO(fail_times=1, block=3)
    with stepped_loop_clock() as clock:
        probing = asyncio.ensure_future(_probe(wire))
        await asyncio.wait_for(wire.blocked.wait(), LONG_DEADLINE)
        assert_blocked_at(wire, [*[render(fixed_markers())] * 2, wire.sent[2]], reads=2)
        assert fixed_markers().end_prefix not in wire.sent[2], (
            "the third send is not the closing probe"
        )
        got = await ends_by_its_deadline(probing, clock, wire.blocked)
    assert got is Liveness.UNSETTLED


# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_control_a_write_that_returns_at_once_is_judged_by_the_read_alone():
    wire = FakeIO(fail_times=999, sleep_on_fail=True)
    with stepped_loop_clock() as clock:
        got = await ends_by_its_deadline(_probe(wire), clock, wire.reading)
    assert got is Liveness.DEAD
    assert len(wire.sent) == len(wire.timeouts) == 1


async def _returns(started: asyncio.Event, after: "float | None") -> object:
    """Return after *after* seconds (``None``: never); *started* is set as its timer is armed."""
    started.set()
    if after is None:
        await asyncio.get_running_loop().create_future()
    await asyncio.sleep(after)
    return "done"


async def _raises_after(started: asyncio.Event, after: float) -> None:
    started.set()
    await asyncio.sleep(after)
    raise RuntimeError("a wire fault")


async def _judged(probe, after: "float | None") -> object:
    started = asyncio.Event()
    with stepped_loop_clock() as clock:
        return await ends_by_its_deadline(probe(started, after), clock, started)


@pytest.mark.asyncio
async def test_control_the_judge_takes_a_probe_that_ends_by_the_deadline():
    assert await _judged(_returns, 0.0) == "done"
    assert await _judged(_returns, DEADLINE) == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after", [None, DEADLINE + 0.25, DEADLINE + 1.0], ids=["never", "just-late", "late"]
)
async def test_control_the_judge_refuses_a_probe_that_ends_late_or_never(after):
    with pytest.raises(WriteOutlivedDeadline):
        await _judged(_returns, after)


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [0.0, DEADLINE + 1.0], ids=["at-once", "after-the-deadline"])
async def test_control_an_exception_inside_the_probe_is_raised_as_itself(after):
    with pytest.raises(RuntimeError, match="a wire fault"):
        await _judged(_raises_after, after)


def _planted(blocked: bool, reads: int) -> FakeIO:
    wire = FakeIO(fail_times=0, block=1)
    wire.sent = ["probe"]
    wire.timeouts = [0.0] * reads
    if blocked:
        wire.blocked.set()
    return wire


@pytest.mark.parametrize(
    ("wire", "sends", "clause"),
    [
        pytest.param(_planted(False, 0), ["probe"], "no send blocked", id="never-blocked"),
        pytest.param(_planted(True, 0), ["other"], "was handed", id="another-send"),
        pytest.param(_planted(True, 1), ["probe"], "reads before the block", id="a-read-too-many"),
    ],
)
def test_control_the_delivery_check_refuses_each_wrong_delivery(wire, sends, clause):
    with pytest.raises(AssertionError, match=clause):
        assert_blocked_at(wire, sends, 0)
    assert_blocked_at(_planted(True, 0), ["probe"], 0)
