"""Expire a deadline on cue: the running loop's clock, stepped by the test.

A test that gives otto a short deadline (``deadline=0.1``) and asserts what
happened before it ran out is betting that the machine reaches that state in
time. A CI runner whose loop stalls for half a second loses the bet: the
deadline expires first and the test fails with nothing wrong (#705).

otto measures every deadline on the event loop's own clock (``loop.time()``)
and the timers the loop schedules from it. :func:`stepped_loop_clock`
shadows that clock with real time plus an offset the test controls, so a
test can pass a deadline no machine reaches on its own, wait for the state
it is about, then :meth:`SteppedClock.advance` past the deadline: the
expiry lands after that state, every time. The
``no-short-deadline-in-tests`` ast-grep rule points here.

:func:`expired_once` is that recipe for the common case: one call, one state.
It keeps a test from waiting out a deadline chosen long enough for a
loaded machine (a ``timeout=5`` that is there to let a real shell start the
command): the call expires the moment its command runs.

:func:`virtual_loop_clock` is for the other kind of test, where everything
the code talks to is a fake in the same loop. There a wait that runs out (a
recovery's five-second bound on a shell that never answers, the watch for a
password prompt that never comes) passes nothing real, so the clock jumps to
each timer instead of the test sitting it out. Every wait keeps the length it
ships with, and they expire in the order they would. A test asks for it by
requesting the ``virtual_clock`` fixture.
"""

import asyncio
import contextlib
import heapq
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any, TypeVar

import pytest_asyncio

_T = TypeVar("_T")

LONG_DEADLINE = 60.0
"""A deadline no test reaches on its own: pass it, then expire it with ``advance``."""


class SteppedClock:
    """The loop's clock plus an offset that only :meth:`advance` moves."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._real = loop.time
        self.offset = 0.0

    def time(self) -> float:
        return self._real() + self.offset

    def advance(self, seconds: float = LONG_DEADLINE) -> None:
        """Move the loop's clock forward: every timer now due fires on the loop's next pass."""
        self.offset += seconds


@contextlib.contextmanager
def stepped_loop_clock(loop: "asyncio.AbstractEventLoop | None" = None) -> Iterator[SteppedClock]:
    """Shadow *loop*'s clock (default: the running loop) with a :class:`SteppedClock`.

    Two rules follow from moving the clock every timer is measured on:

    - An advance makes EVERY pending timer that much nearer, not only the
      deadline under test. An await that is still pending when the clock
      advances -- a ``wait_for(..., 5)`` around a sweep that a callback
      expires mid-wait -- needs a bound longer than the advance, or it comes
      due at the advance too and cancels what it was waiting for. Prefer
      advancing first and starting the bounded wait after.
    - Keep every await that can schedule a timer inside the block: a timer set
      while the clock is advanced is due at an advanced time, and once the
      block restores the real clock it would fire late by the offset.
    """
    loop = loop if loop is not None else asyncio.get_running_loop()
    clock = SteppedClock(loop)
    loop.time = clock.time  # type: ignore[method-assign]  # the instance shadows the method
    try:
        yield clock
    finally:
        del loop.time


async def expired_once(ready: Awaitable[Any], call: Awaitable[_T]) -> _T:
    """Await *call*, expiring the :data:`LONG_DEADLINE` it was given once *ready* completes.

    *ready* awaits the state the deadline must not beat (the command's pid
    file written, its first output read). The clock stays advanced until
    *call* has returned, so the waits its stop makes are timed as they ship.

    It decides nothing about the outcome. A *call* that ends before *ready*
    is returned as it ended, for the test's own assertions to refuse, and so
    is one that ran its whole deadline out in real time because *ready* never
    came. A *ready* that raises (a bounded wait of its own ran out) cancels
    *call* and is raised here.
    """
    with stepped_loop_clock() as clock:
        running = asyncio.ensure_future(call)
        cue = asyncio.ensure_future(ready)
        try:
            await asyncio.wait({running, cue}, return_when=asyncio.FIRST_COMPLETED)
            if not running.done():
                cue.result()
                clock.advance()
            return await running
        finally:
            for task in (cue, running):
                task.cancel()
            await asyncio.gather(cue, running, return_exceptions=True)


FLOAT_ROUNDING = 1e-6
"""Equal to float rounding, for a virtual time read back: each jump lands on the clock's
float sum one ``math.ulp`` step past its timer (:meth:`VirtualTime.jump`), and that step
grows with the base (``time.monotonic()``, the machine's uptime): about 2e-9 at 100 days,
1.2e-7 at a base of 1e9 seconds. 1e-6 holds to a base of about 8e9 seconds (250 years)."""


class VirtualClockError(AssertionError):
    """A test on the virtual clock did something only real time can end."""


def _ignore_jump(_seconds: float) -> None:
    """What a :class:`VirtualTime` nobody measures does with its jumps."""


class VirtualTime:
    """One installed span's clock on its loop: a held real base plus the jumps made.

    The real part is held at the moment the span began: time moves only by jumps. A
    loop with nothing ready and a timer due later does not wait: the clock jumps by
    the wait and the timer is due at once. So every jump is the distance between
    deadlines the code asked for, never shortened by the real time the code took, and
    the sum of the jumps is a function of the code (to float rounding). The state is
    this span's own; :meth:`restore` gives the loop back its own selector and ``time``.
    Timers the loop had before the span are set aside for it and put back after, so no
    jump fires them. ``time.monotonic`` itself is not changed.

    A jump is right only while nothing real can happen during it, so a loop that
    waits on a file of its own (a socket, a process's pipe) is a fault, and so is a wait
    with no timer at all. *fault* makes the exception raised for either from what
    went wrong. *jumped* is told each jump, in seconds.
    """

    NEEDS = ("_selector", "_ready", "_scheduled", "_run_once", "_ssock")

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        fault: Callable[[str], Exception] = VirtualClockError,
        jumped: Callable[[float], None] = _ignore_jump,
    ) -> None:
        from asyncio.selector_events import BaseSelectorEventLoop

        if not isinstance(loop, BaseSelectorEventLoop) or not all(
            hasattr(loop, n) for n in self.NEEDS
        ):
            raise fault(f"{type(loop).__name__} is not a selector loop with {self.NEEDS}")
        self.loop = loop
        self.fault = fault
        self.jumped = jumped
        self.held = time.monotonic()
        self.offset = 0.0
        self._real_selector: Any = None
        self._own_time: Any = None
        self._stashed: list[Any] = []
        """The loop's timers from before the span, set aside so no jump reaches them."""

    def jump(self, timeout: float) -> None:
        """Move the clock to the timer the loop waits for (or *timeout* on, where the loop
        capped its wait), landing on or past it: at a large base, adding *timeout* to the
        offset can round to a moment just short of the timer (or onto it, which the loop
        does not count as due), which the loop would then
        wait for again and again."""
        before = self.now()
        target = before + timeout
        scheduled = getattr(self.loop, "_scheduled", None)
        if scheduled and scheduled[0].when() <= target + 1.0:
            target = max(target, scheduled[0].when())
        self.offset = target - self.held
        # Strictly past it: the loop runs a timer only once ``when < time() + resolution``,
        # and at a large base the resolution rounds away.
        while self.now() <= target:
            self.offset += math.ulp(self.now())  # one step of the sum's own grid
        self.jumped(self.now() - before)

    def now(self) -> float:
        """The virtual time: what the loop's ``time()`` returns while installed."""
        return self.held + self.offset

    def install(self) -> None:
        """Give the loop this clock: its selector and ``time``."""
        loop = self.loop
        # Timers set before the span are on the real clock: a jump must not fire them.
        self._stashed = list(loop._scheduled)  # type: ignore[attr-defined]
        loop._scheduled.clear()  # type: ignore[attr-defined]
        self._own_time = vars(loop).get("time")
        self._real_selector = loop._selector  # type: ignore[attr-defined]
        loop._selector = _VirtualSelector(self, self._real_selector)  # type: ignore[attr-defined]
        loop.time = self.now  # type: ignore[method-assign]

    def restore(self) -> None:
        """Put the loop's own two back: a loop the span left is the loop it was.

        Nothing to do for a clock that was never installed.
        """
        if self._real_selector is None:
            return
        loop = self.loop
        loop._selector = self._real_selector  # type: ignore[attr-defined]
        self._real_selector = None
        for handle in self._stashed:
            if not handle.cancelled():
                heapq.heappush(loop._scheduled, handle)  # type: ignore[attr-defined]
        self._stashed = []
        if self._own_time is None:
            vars(loop).pop("time", None)
        else:
            loop.time = self._own_time  # type: ignore[method-assign]


class _VirtualSelector:
    """The loop's selector while installed: real readiness, virtual waiting.

    The real selector is only ever asked with a timeout of 0: nothing waits for real.
    """

    def __init__(self, virtual: VirtualTime, selector: Any) -> None:
        self._virtual = virtual
        self._real = selector

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def select(self, timeout: "float | None" = None) -> Any:
        events = self._real.select(0)
        if events or timeout == 0:
            return events
        fault = self._virtual.fault
        if timeout is None:
            raise fault("the loop would wait forever: nothing is ready and no timer is due")
        # The loop's own wake-up pipe is always registered; anything else is the test's.
        own = self._virtual.loop._ssock.fileno()  # type: ignore[attr-defined]
        watched = [key.fileobj for key in self._real.get_map().values() if key.fd != own]
        if watched:
            raise fault(f"the loop waits on real files {watched}: a jump would overtake them")
        self._virtual.jump(timeout)
        return []


@contextlib.contextmanager
def virtual_loop_clock(loop: "asyncio.AbstractEventLoop | None" = None) -> Iterator[VirtualTime]:
    """Run *loop* (default: the running loop) on a :class:`VirtualTime` for the block.

    For a test whose every peer is a fake in the same loop. A socket or a
    process it waits on raises :class:`VirtualClockError`, and so does a job
    handed to a thread: the clock would jump past what they were about to do.
    Use :func:`stepped_loop_clock` for those.
    """
    loop = loop if loop is not None else asyncio.get_running_loop()

    def refuse(_executor: Any, func: Any, *_args: Any) -> Any:
        raise VirtualClockError(f"run_in_executor({func!r}): a jump would overtake the thread")

    virtual = VirtualTime(loop)
    virtual.install()
    loop.run_in_executor = refuse  # type: ignore[method-assign]
    try:
        yield virtual
    finally:
        del loop.run_in_executor
        virtual.restore()


@pytest_asyncio.fixture
async def virtual_clock() -> AsyncIterator[VirtualTime]:
    """Run the test on :func:`virtual_loop_clock`: its waits run out at their value, unwaited."""
    with virtual_loop_clock() as clock:
        yield clock
