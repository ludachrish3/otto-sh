"""Expire the completion deadline on cue: once the worker reaches the state a test is about.

The completion cache bounds each project's enumeration with a wall-clock
deadline (``otto.config.completion_cache._bounded``). A test that sets a
short deadline and asserts what the worker had reached by then is betting
that everything before that point fits in the window, and a loaded runner
loses the bet. :func:`expire_when` replaces the wait itself
(``_await_worker``): the deadline passes the moment *reached* is set, so
the worker is past exactly that point, every time. The same idea for the
event loop's deadlines is :mod:`tests._fixtures.clock`.
"""

import threading
import time
from collections.abc import Callable

import pytest

import otto.config.completion_cache as cc

WAIT = 60.0
"""How long the expiry waits for *reached*; never reached when the code is right."""


def expire_when(
    monkeypatch: pytest.MonkeyPatch, reached: "threading.Event | Callable[[], bool]"
) -> list[float]:
    """Make the completion deadline pass as soon as *reached* is set (at most :data:`WAIT`).

    *reached* is an event, or a predicate for a cue an event alone cannot
    state (a read that is held and not yet released).

    A worker that finishes before *reached* is set is not given up on: one
    enumeration runs a bounded names step before its host summaries, and that
    step must finish however slow the runner is, not time out on the clock.

    Returns the deadlines the waits were given, in order, so a test can check
    each was the configured one.
    """
    is_reached = reached.is_set if isinstance(reached, threading.Event) else reached
    deadlines: list[float] = []

    def wait(thread: threading.Thread, deadline: float) -> None:
        deadlines.append(deadline)
        give_up = time.monotonic() + WAIT
        while thread.is_alive() and not is_reached():
            assert time.monotonic() < give_up, (
                "the worker never reached the point the deadline waits for"
            )
            thread.join(0.01)

    monkeypatch.setattr(cc, "_await_worker", wait)
    return deadlines
