"""What a per-test ``SIGALRM`` does to a test that is running an event loop.

Both of otto's per-test alarms end here: pytest-timeout's (through
:func:`pytest_timeout_set_timer`, its hook) and the retry loop's
per-attempt alarm (:mod:`otto.suite._retry`). They used to raise their failure
from the signal handler, which ends a synchronous test wherever it is. In an
async test it does not, because the handler runs in whatever frame the main
thread is executing:

- idle in the loop's ``select``, the failure leaves ``run_until_complete`` and
  ends the test, as intended;
- inside a task's step, ``Task.__step`` catches it (``Failed`` is a
  ``BaseException`` but neither ``SystemExit`` nor ``KeyboardInterrupt``) and
  stores it as THAT task's result — any task, often a background reader — and
  the test goes on waiting;
- inside a plain callback, ``Handle._run`` logs it and drops it.

The last two leave a hung test hung with its timeout spent, which is how one
stalled transfer held a bed lane until the lane's wall limit (#2036). They are
likelier exactly when the host is busy, the time a bound matters most.

So when the alarm finds an event loop running the test, it does not raise into
an arbitrary frame. It prints every task's stack (the faulthandler dump at
``faulthandler_timeout`` shows only threads, and an idle loop's thread names
no await), cancels the future ``run_until_complete`` is waiting on, which is
the test's own task, and re-arms the alarm for the run's teardown deadline. The
cancellation unwinds the test through its own cleanup, and
:func:`expired_failure` turns the ``CancelledError`` that comes out into the
timeout failure. A test whose cancellation does not end it within that
deadline gets the failure raised the old way when the alarm fires again.
"""

import asyncio
import signal
import sys
import threading
import traceback
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import FrameType
from typing import Any, TextIO

import pytest

#: The failure an expired alarm owes the item, held while its task's
#: cancellation unwinds. Its presence also marks the alarm as already spent.
_EXPIRED = pytest.StashKey[BaseException]()

_RUN_UNTIL_COMPLETE = asyncio.BaseEventLoop.run_until_complete.__code__


def _awaited_future(frame: "FrameType | None") -> "asyncio.Future[Any] | None":
    """Return the future the innermost ``run_until_complete`` in *frame*'s stack waits on."""
    while frame is not None:
        if frame.f_code is _RUN_UNTIL_COMPLETE:
            future = frame.f_locals.get("future")
            return future if asyncio.isfuture(future) else None
        frame = frame.f_back
    return None


def _await_chain(task: "asyncio.Task[Any]") -> tuple[list[FrameType], object]:
    """Return *task*'s suspended frames, outermost first, and what the innermost awaits.

    ``Task.get_stack`` stops at the outermost coroutine of a suspended task,
    which names the test and not the await it is parked on; the chain below it
    is reachable only through each coroutine's ``cr_await``.
    """
    frames: list[FrameType] = []
    awaited: object = task.get_coro()
    while awaited is not None:
        frame = getattr(awaited, "cr_frame", None) or getattr(awaited, "gi_frame", None)
        is_coroutine = hasattr(awaited, "cr_await") or hasattr(awaited, "gi_yieldfrom")
        if frame is None and not is_coroutine:
            break  # a Future, or an awaitable that is no coroutine: the end of the chain
        if frame is not None:
            frames.append(frame)
        awaited = getattr(awaited, "cr_await", None) or getattr(awaited, "gi_yieldfrom", None)
    return frames, awaited


def dump_tasks(loop: asyncio.AbstractEventLoop, out: TextIO, *, title: str) -> None:
    """Write every unfinished task on *loop*, its await chain and what it waits on, to *out*."""
    tasks = [task for task in asyncio.all_tasks(loop) if not task.done()]
    out.write(f"\n+++ {title}: {len(tasks)} pending asyncio task(s) +++\n")
    for task in tasks:
        frames, awaited = _await_chain(task)
        out.write(f"--- {task.get_name()} ({task.get_coro()!r})\n")
        out.writelines("".join(traceback.format_stack(frame, limit=1)) for frame in frames)
        out.write(f"    awaiting: {awaited!r}\n")
    out.write(f"+++ end of {title} +++\n")
    out.flush()


def _dump_uncaptured(item: pytest.Item, loop: asyncio.AbstractEventLoop, *, title: str) -> None:
    """:func:`dump_tasks` to the process's real stderr, where faulthandler's dump goes.

    Not into the test's captured output: that is printed only when the test
    reports, and the test this dump is for may never report.
    """
    capman = item.config.pluginmanager.getplugin("capturemanager")
    if capman is None:
        dump_tasks(loop, sys.stderr, title=title)
        return
    with capman.global_and_fixture_disabled():
        dump_tasks(loop, sys.stderr, title=title)


def expire(item: pytest.Item, frame: "FrameType | None", failure: BaseException) -> bool:
    """End *item*'s test by cancelling it, for an alarm that fired in *frame*; True when it did.

    Call only from the SIGALRM handler. False tells the handler to raise its
    failure the old way: no event loop is running the test, the test's task
    has finished, or this alarm already cancelled it once and the deadline
    given to that cancellation has run out. True means the tasks were dumped,
    the test's task cancelled and the alarm re-armed, and *failure* is held
    for :func:`expired_failure`.
    """
    future = _awaited_future(frame)
    if future is None or future.done() or _EXPIRED in item.stash:
        return False
    # Imported here: otto.invocation is not wanted on the plugin's import path.
    from ..invocation import current_policy

    grace = current_policy().teardown_deadline
    _dump_uncaptured(item, future.get_loop(), title=f"{item.nodeid}: {failure}")
    item.stash[_EXPIRED] = failure
    # Through the loop, not here: the handler may have interrupted a step of
    # this very task, and a loop parked in `select` with no timeout wakes only
    # for its self-pipe, which `call_soon_threadsafe` writes.
    future.get_loop().call_soon_threadsafe(future.cancel, str(failure))
    signal.setitimer(signal.ITIMER_REAL, grace)
    return True


def expired_failure(item: pytest.Item, exc: "BaseException | None") -> "BaseException | None":
    """Return the failure that replaces *exc*, or ``None`` to keep *exc*; forgets the alarm.

    The replacement is due only when *exc* is the ``CancelledError`` that
    :func:`expire`'s cancellation produced. Called once the test body has
    ended, whichever way, so a spent alarm never outlives its run.
    """
    failure = item.stash.get(_EXPIRED, None)
    if failure is not None:
        del item.stash[_EXPIRED]
    if failure is not None and isinstance(exc, asyncio.CancelledError):
        return failure
    return None


@contextmanager
def expired_as_failure(item: pytest.Item) -> Generator[None, None, None]:
    """Run one test body, raising its alarm's failure in place of the cancellation it caused."""
    try:
        yield
    except BaseException as exc:
        failure = expired_failure(item, exc)
        if failure is None:
            raise
        raise failure from None
    expired_failure(item, None)


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    """Report a test its alarm cancelled as the alarm's failure, not as ``CancelledError``.

    ``trylast``: the innermost wrapper, so the retry wrapper
    (:mod:`otto.suite._retry`) and every other one see the timeout.
    """
    with expired_as_failure(item):
        return (yield)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_timeout_set_timer(item: pytest.Item, settings: Any) -> "bool | None":
    """pytest-timeout's signal timer, ending an async test through :func:`expire`.

    The same arming and cancel as pytest-timeout's own; only the handler
    differs. ``None`` leaves every other method, and a test off the main
    thread, to pytest-timeout. ``tryfirst`` so it answers before
    pytest-timeout's own implementation of this ``firstresult`` hook.
    """
    method = settings.method
    if method != "signal" or threading.current_thread() is not threading.main_thread():
        return None
    import pytest_timeout

    def handler(signum: int, frame: "FrameType | None") -> None:  # noqa: ARG001 — signal handler signature
        __tracebackhide__ = True
        message = pytest_timeout.PYTEST_FAILURE_MESSAGE % settings.timeout
        if not expire(item, frame, pytest.fail.Exception(message, pytrace=False)):
            # The old path, whole: its thread dump, then its own Failed.
            pytest_timeout.timeout_sigalrm(item, settings)

    def cancel() -> None:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)

    # pytest-timeout's cancel hook reads it; an attribute pytest's Item does not declare.
    setattr(item, "cancel_timeout", cancel)  # noqa: B010
    signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, settings.timeout)
    return True


def attempt_handler(
    item: pytest.Item, failure: Callable[[], BaseException]
) -> Callable[[int, "FrameType | None"], None]:
    """Return one retried attempt's SIGALRM handler: :func:`expire`, else raise *failure()*."""

    def handler(signum: int, frame: "FrameType | None") -> None:  # noqa: ARG001 — signal handler signature
        exc = failure()
        if not expire(item, frame, exc):
            raise exc

    return handler
