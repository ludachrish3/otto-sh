"""The test suite's two loop clocks (``tests/_fixtures/clock.py``) expire waits and hide nothing.

:func:`~tests._fixtures.clock.expired_once` expires one call's deadline once a
state holds; :func:`~tests._fixtures.clock.virtual_loop_clock` jumps every wait
of a test whose peers are all fakes. A test on either must fail wherever the
same test in real time would have failed, so what each refuses is pinned here
beside what it does.
"""

import asyncio
import socket
import time

import pytest

from tests._fixtures.clock import (
    LONG_DEADLINE,
    VirtualClockError,
    expired_once,
    stepped_loop_clock,
    virtual_loop_clock,
)

# --- expired_once -------------------------------------------------------------


async def _runs_until(deadline: float, log: "list[str]") -> str:
    """A call that starts something, waits its deadline out, then takes a moment to stop it."""
    log.append("started")
    try:
        await asyncio.wait_for(asyncio.Event().wait(), deadline)
    except asyncio.TimeoutError:
        await asyncio.sleep(0.01)
        log.append("stopped")
        return "timed out"
    raise AssertionError("an event nobody sets was set")


@pytest.mark.asyncio
async def test_the_deadline_expires_only_once_the_state_holds():
    log: list[str] = []
    ready = asyncio.Event()

    async def state() -> None:
        await ready.wait()
        log.append("ready")

    asyncio.get_running_loop().call_later(0.05, ready.set)
    assert await expired_once(state(), _runs_until(LONG_DEADLINE, log)) == "timed out"
    assert log == ["started", "ready", "stopped"]


@pytest.mark.asyncio
async def test_a_call_that_ends_first_is_returned_and_its_cue_is_stopped():
    async def ends() -> str:
        return "ended"

    cue = asyncio.ensure_future(asyncio.Event().wait())
    assert await expired_once(cue, ends()) == "ended"
    assert cue.cancelled()


@pytest.mark.asyncio
async def test_a_call_that_raises_raises():
    async def refuses() -> None:
        raise LookupError("no such command")

    with pytest.raises(LookupError, match="no such command"):
        await expired_once(asyncio.Event().wait(), refuses())


@pytest.mark.asyncio
async def test_a_state_that_never_comes_stops_the_call_and_says_so():
    async def never() -> None:
        raise TimeoutError("the pid file was never written")

    log: list[str] = []
    call = asyncio.ensure_future(_runs_until(LONG_DEADLINE, log))
    with pytest.raises(TimeoutError, match="never written"):
        await expired_once(never(), call)
    assert call.cancelled()
    assert log == ["started"], "the deadline expired without its state"


@pytest.mark.asyncio
async def test_the_loop_has_its_own_clock_back_after_the_call():
    loop = asyncio.get_running_loop()
    await expired_once(asyncio.sleep(0), _runs_until(LONG_DEADLINE, []))
    assert "time" not in vars(loop)


# --- virtual_loop_clock ---------------------------------------------------------


@pytest.mark.asyncio
async def test_waits_run_out_in_the_order_they_would_and_take_no_time(virtual_clock):
    loop = asyncio.get_running_loop()
    before, real = loop.time(), time.monotonic()
    ended: list[tuple[str, float]] = []

    async def waits(name: str, seconds: float) -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), seconds)
        ended.append((name, loop.time() - before))

    await asyncio.gather(waits("long", 3600), waits("short", 5), waits("middle", 600))
    assert [name for name, _at in ended] == ["short", "middle", "long"]
    assert [at for _name, at in ended] == pytest.approx([5, 600, 3600], abs=0.001)
    assert time.monotonic() - real < 600, "the test sat a wait out"


@pytest.mark.asyncio
async def test_an_answer_due_before_the_deadline_still_arrives_before_it(virtual_clock):
    answered = asyncio.Event()
    asyncio.get_running_loop().call_later(4.9, answered.set)
    await asyncio.wait_for(answered.wait(), 5)


@pytest.mark.asyncio
async def test_a_wait_on_a_real_file_is_refused():
    """A jump would expire the wait for an answer that is on its way."""
    ours, theirs = socket.socketpair()
    ours.setblocking(False)
    loop = asyncio.get_running_loop()
    try:
        loop.add_reader(ours, lambda: None)
        with virtual_loop_clock(), pytest.raises(VirtualClockError, match="waits on real files"):
            loop._selector.select(5.0)
    finally:
        loop.remove_reader(ours)
        ours.close()
        theirs.close()


@pytest.mark.asyncio
async def test_a_wait_nothing_can_end_is_refused_not_hung():
    loop = asyncio.get_running_loop()
    with virtual_loop_clock(), pytest.raises(VirtualClockError, match="wait forever"):
        loop._selector.select(None)


@pytest.mark.asyncio
async def test_a_job_for_a_thread_is_refused(virtual_clock):
    with pytest.raises(VirtualClockError, match="overtake the thread"):
        await asyncio.to_thread(time.monotonic)


def test_a_refused_wait_fails_the_whole_run():
    """The refusal leaves the loop itself, so a test cannot catch it as its own timeout."""

    async def reads_a_real_socket() -> None:
        ours, theirs = socket.socketpair()
        ours.setblocking(False)
        try:
            with virtual_loop_clock():
                await asyncio.wait_for(asyncio.get_running_loop().sock_recv(ours, 1), 5)
        finally:
            ours.close()
            theirs.close()

    with pytest.raises(VirtualClockError, match="waits on real files"):
        asyncio.run(reads_a_real_socket())


@pytest.mark.asyncio
async def test_the_loop_is_the_loop_it_was_and_an_earlier_timer_was_not_jumped():
    loop = asyncio.get_running_loop()
    selector, fired = loop._selector, []
    earlier = loop.call_later(LONG_DEADLINE, fired.append, "earlier")
    with virtual_loop_clock():
        await asyncio.sleep(2 * LONG_DEADLINE)
    assert fired == []
    assert loop._selector is selector
    assert not {"time", "run_in_executor"} & set(vars(loop))
    assert earlier in loop._scheduled
    earlier.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("inner", [stepped_loop_clock, virtual_loop_clock])
async def test_nested_clocks_restore_the_outer_loop_overrides(inner):
    loop = asyncio.get_running_loop()
    with virtual_loop_clock():
        outer_time = loop.time
        outer_executor = loop.run_in_executor
        with pytest.raises(LookupError), inner():
            raise LookupError("inner call failed")
        assert loop.time is outer_time
        assert loop.run_in_executor is outer_executor
