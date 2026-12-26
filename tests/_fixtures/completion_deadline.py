"""The completion deadline in tests: generous by default, or expired on cue.

The completion cache bounds each project's enumeration with a wall-clock
deadline (``otto.config.completion_cache._bounded``). A test that sets a
short deadline and asserts what the worker had reached by then is betting
that everything before that point fits in the window, and a loaded runner
loses the bet. A test about what completion offers bets the same way on
the 2 s default, so the test process gets :data:`GENEROUS_DEADLINE` instead
(the root conftest's ``_generous_completion_deadline``). So does an otto
started under the environment of the e2e launcher, of ``warm_tab.cli_env`` or
of ``entry_runner.clear_ambient_otto_env``. A test that strips the ``OTTO_*``
variables by hand leaves its child the 2 s default.

For a test about the deadline, :func:`expire_when` replaces the wait itself
(``_await_worker``): the deadline passes the moment *reached* is set, so
the worker is past exactly that point, every time. The same idea for the
event loop's deadlines is :mod:`tests._fixtures.clock`.
"""

import threading
import time
from collections.abc import Callable

import pytest

import otto.config.completion_cache as cc

GENEROUS_DEADLINE = "60"
"""The ``OTTO_COMPLETION_HOST_TIMEOUT`` of a test that is not about the deadline.

A loaded runner misses the 2 s default, and so does a cold enumeration under
a slow coverage tracer (3.14's ``sysmon`` core: a 30 s+ seed). A test that
probes the deadline sets its own, or unsets this one for the default."""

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
