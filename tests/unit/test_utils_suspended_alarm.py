"""``suspended_alarm``: the one quiesce-and-restore of an outer ``ITIMER_REAL``.

Each test arms a timer of its own far in the future, with a handler that
fails the test rather than killing the worker. It runs inside an outer
``suspended_alarm()``, so pytest-timeout's timer for this test is set aside
and put back afterwards, by the very helper under test. The block's elapsed
time is a fake clock's (``otto.utils.time``) that jumps hundreds of seconds,
so pausing and charging differ by far more than any stall of a loaded
runner, and no test sleeps for it.
"""

import signal
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

import otto.utils as utils_mod
from otto.utils import suspended_alarm

pytestmark = pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="no setitimer")

_OUTER = 1000.0


def _fired(_signum: int, _frame: object) -> None:
    pytest.fail("a timer this test armed fired")


@contextmanager
def _outer_timer(seconds: float = _OUTER) -> Iterator[None]:
    """Arm an outer timer of *seconds* for the block, this test's own timer set aside."""
    with suspended_alarm():
        previous = signal.signal(signal.SIGALRM, _fired)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


def _left() -> float:
    return signal.getitimer(signal.ITIMER_REAL)[0]


class _Clock:
    """``otto.utils``'s monotonic clock, moved by hand."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(utils_mod, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


def test_the_block_runs_with_no_timer_and_the_outer_one_resumes_what_it_had_left(
    clock: _Clock,
) -> None:
    with _outer_timer():
        before = _left()
        with suspended_alarm() as owned:
            assert owned is True
            assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
            clock.now += 400  # not spent: the clock is stopped
        after = _left()
    # Resumed with what it had left: no more than before, and nowhere near 400 s less.
    assert before - 60 < after <= before


def test_charge_elapsed_takes_the_block_off_the_outer_budget(clock: _Clock) -> None:
    with _outer_timer():
        before = _left()
        with suspended_alarm(charge_elapsed=True):
            clock.now += 400
        after = _left()
    assert after <= before - 400


def test_a_charged_timer_that_ran_out_meanwhile_still_fires(clock: _Clock) -> None:
    fired: list[int] = []
    with suspended_alarm():
        previous = signal.signal(signal.SIGALRM, lambda signum, _frame: fired.append(signum))
        try:
            signal.setitimer(signal.ITIMER_REAL, 30)
            with suspended_alarm(charge_elapsed=True):
                clock.now += 60  # past the 30 s it had
            # Re-armed for a millisecond (0 once it fired), not resumed with 30 s.
            assert _left() <= 0.001
            # Not wait_for: otto.utils' clock is the fake one here. This module's is real.
            deadline = time.monotonic() + 30
            while not fired and time.monotonic() < deadline:
                time.sleep(0.01)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    assert fired == [signal.SIGALRM]


def test_with_no_outer_timer_nothing_is_armed_afterwards() -> None:
    with suspended_alarm():
        with suspended_alarm():
            pass
        assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
        with suspended_alarm(charge_elapsed=True):
            pass
        assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_the_outer_timer_is_put_back_when_the_block_raises() -> None:
    with _outer_timer():
        with pytest.raises(RuntimeError), suspended_alarm():
            raise RuntimeError
        assert _OUTER - 120 < _left() <= _OUTER


def test_off_the_main_thread_it_touches_nothing() -> None:
    seen: list[object] = []

    def body() -> None:
        with suspended_alarm() as owned:
            seen.append(owned)
            seen.append(_left())

    with _outer_timer():
        worker = threading.Thread(target=body)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive()
        assert _left() > _OUTER - 120
    owned, left_inside = seen
    assert owned is False
    assert left_inside > _OUTER - 120  # the outer timer kept running through the block


def test_an_alarm_pending_at_the_disarm_still_gets_the_old_handler_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A nested timer whose alarm lands as it is disarmed leaves the outer handler in place.

    The alarm is injected exactly there: the disarm after the nested timer was
    armed raises, as its handler would if the signal were already pending.
    """
    from otto.utils import nested_alarm

    class ExpiredError(Exception):
        pass

    real_setitimer = signal.setitimer
    armed: list[float] = []

    def setitimer(which: int, seconds: float, interval: float = 0.0) -> tuple[float, float]:
        old = real_setitimer(which, seconds, interval)
        if seconds:
            armed.append(seconds)
        elif armed == [30]:
            armed.append(0)
            raise ExpiredError  # the pending alarm, handled as setitimer returns
        return old

    with _outer_timer():
        outer_handler = signal.getsignal(signal.SIGALRM)
        monkeypatch.setattr(signal, "setitimer", setitimer)
        with pytest.raises(ExpiredError), nested_alarm(30, lambda _s, _f: None):
            pass
        monkeypatch.undo()
        assert signal.getsignal(signal.SIGALRM) is outer_handler
        assert _left() > _OUTER - 120  # and the outer timer was re-armed
