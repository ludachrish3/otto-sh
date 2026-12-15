"""Inside ``installed()`` time is virtual: waits run at their value in no real time."""

import asyncio
import time

import pytest

from . import _install
from ._install import FLOAT_ROUNDING, Clock, _virtual_time, installed
from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from .scenarios_ssh import build_world


def _installed():
    ledger = Ledger()
    return installed(build_world("base"), Recorder(ledger), ledger), ledger


class _Asked:
    """The real selector's ``select``, recording the timeout it is asked with."""

    def __init__(self, real) -> None:
        self.real = real
        self.timeouts: list[float | None] = []

    def __getattr__(self, name):
        return getattr(self.real, name)

    def select(self, timeout=None):
        self.timeouts.append(timeout)
        return self.real.select(0 if timeout else timeout)


def _watch_real_selector(loop) -> _Asked:
    """Wrap the selector the virtual one asks, so a test sees every real wait asked."""
    asked = _Asked(loop._selector._real)
    loop._selector._real = asked
    return asked


@pytest.mark.asyncio
async def test_a_thirty_second_wait_never_asks_the_real_selector_to_wait():
    """The wait is a jump: the real selector is only ever polled (timeout 0), and the
    clock jumped by the whole wait."""
    loop = asyncio.get_running_loop()
    context, _ledger = _installed()
    with context as clock:
        asked = _watch_real_selector(loop)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 30)
    assert asked.timeouts
    assert set(asked.timeouts) == {0}
    assert clock.virtual_seconds == pytest.approx(30, abs=FLOAT_ROUNDING)
    assert len(clock.expired) == 1


@pytest.mark.asyncio
async def test_ready_work_runs_before_the_clock_moves():
    loop = asyncio.get_running_loop()
    context, _ledger = _installed()
    with context:
        fired: list[str] = []
        loop.call_later(5, fired.append, "timer")
        before = loop.time()
        done = loop.create_future()

        def hop(n: int) -> None:
            if n == 0:
                done.set_result(loop.time())
            else:
                loop.call_soon(hop, n - 1)

        loop.call_soon(hop, 20)
        finished = await done
        assert fired == []
        assert finished == before  # ready work moved no time
        await asyncio.sleep(6)
        assert fired == ["timer"]


@pytest.mark.asyncio
async def test_a_loop_the_harness_left_is_the_loop_it_was():
    """Its selector, ``time`` and ``run_in_executor`` are its own again, and a timer set
    before and one set after the span fire on the real clock, not early."""
    loop = asyncio.get_running_loop()
    own = (loop._selector, type(loop).time, type(loop).run_in_executor)
    before = loop.create_future()
    started = time.monotonic()
    loop.call_later(0.2, before.set_result, None)
    context, _ledger = _installed()
    with context:
        await asyncio.sleep(100)  # 100 virtual seconds: the timer set before must not fire
        assert not before.done()
    assert (loop._selector, "time" in vars(loop), "run_in_executor" in vars(loop)) == (
        own[0],
        False,
        False,
    )
    after = loop.create_future()
    loop.call_later(0.05, after.set_result, time.monotonic())
    await asyncio.gather(before, after)
    assert time.monotonic() - started >= 0.2


@pytest.mark.asyncio
async def test_each_span_has_its_own_clock_starting_from_the_real_one():
    loop = asyncio.get_running_loop()
    for _ in range(2):
        context, _ledger = _installed()
        t0 = time.monotonic()
        with context as clock:
            assert t0 <= loop.time() <= time.monotonic()
            before = loop.time()
            await asyncio.sleep(10)
            assert loop.time() - before == pytest.approx(10, abs=FLOAT_ROUNDING)
        assert clock.virtual_seconds == pytest.approx(10, abs=FLOAT_ROUNDING)


def test_a_loop_without_the_pieces_is_a_fault_at_install():
    ledger = Ledger()

    class NotASelectorLoop:
        pass

    with pytest.raises(HarnessFault, match="NotASelectorLoop is not a selector loop"):
        _virtual_time(NotASelectorLoop(), Clock(), ledger)  # type: ignore[arg-type]
    assert len(ledger.faults) == 1


def test_a_wait_with_no_deadline_and_nothing_ready_is_a_fault_not_a_hang():
    loop = asyncio.new_event_loop()
    ledger = Ledger()
    own = loop._selector

    async def hangs() -> None:
        with installed(build_world("base"), Recorder(ledger), ledger):
            await loop.create_future()

    task = loop.create_task(hangs())
    try:
        with pytest.raises(HarnessFault, match="wait forever"):
            loop.run_until_complete(task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            loop.run_until_complete(task)
        assert loop._selector is own
    finally:
        loop.close()
    assert _install._Audit.ledger is None


@pytest.mark.asyncio
async def test_a_jump_is_the_wait_asked_however_long_the_code_took_to_reach_it():
    loop = asyncio.get_running_loop()
    context, _ledger = _installed()
    with context as clock:
        before = loop.time()
        started = time.monotonic()
        sum(range(2_000_000))
        assert time.monotonic() > started
        assert loop.time() == before
        await asyncio.sleep(1.5)
    assert clock.virtual_seconds == pytest.approx(1.5, abs=FLOAT_ROUNDING)
