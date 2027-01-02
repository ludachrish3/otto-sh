"""``paused_alarm``: the interval timer stops for its body and resumes with what it had left.

Each test first pauses the timer pytest-timeout armed for the test itself, so
the timers set here never replace it, and the test's own timer is back when
the outer pause ends.
"""

import signal
import threading
import time

import pytest

from otto.utils import paused_alarm


def _left() -> float:
    return signal.getitimer(signal.ITIMER_REAL)[0]


def test_the_body_runs_with_the_timer_stopped_and_it_resumes_where_it_stopped() -> None:
    with paused_alarm():
        signal.setitimer(signal.ITIMER_REAL, 50)
        try:
            with paused_alarm():
                assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
                time.sleep(0.3)
            # The 0.3 s inside did not count: well under that has gone.
            assert 49.8 < _left() <= 50
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)


def test_an_unarmed_timer_stays_unarmed() -> None:
    with paused_alarm():
        with paused_alarm():
            pass
        assert _left() == 0.0


def test_the_timer_is_put_back_when_the_body_raises() -> None:
    with paused_alarm():
        signal.setitimer(signal.ITIMER_REAL, 50)
        try:
            with pytest.raises(LookupError), paused_alarm():
                raise LookupError
            assert _left() > 49.8
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)


def test_another_thread_leaves_the_main_threads_timer_running() -> None:
    with paused_alarm():
        signal.setitimer(signal.ITIMER_REAL, 50)
        try:
            seen: list[float] = []

            def body() -> None:
                with paused_alarm():
                    seen.append(_left())

            worker = threading.Thread(target=body)
            worker.start()
            worker.join(timeout=10)
            assert len(seen) == 1
            assert seen[0] > 49.8
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
