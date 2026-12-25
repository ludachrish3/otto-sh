"""otto's only ``@pytest.mark.retry(n)``, and the per-test alarm's async handling.

Two registration sites delegate here, both as hookwrappers around
``pytest_runtest_call``: :class:`otto.suite.plugin.OttoPlugin` (active under
``otto test``) and otto's own ``tests/conftest.py`` (active under bare
``pytest``). No current path registers both on one item — ``otto test``
builds a fresh plugin manager and its confcutdir keeps otto's root conftest
out even for the in-tree example projects — but ``pytest_runtest_call`` is not
``firstresult``, so if both ever were live the cost would be silently
multiplied attempts. Defensively, the outermost wrapper claims the item and
any inner one passes through. The previous generation had one copy per site
with divergent bugs: the plugin copy was a plain hookimpl, so pytest's
default runner executed the body once more after a successful retry, and
that extra run decided the outcome.

Semantics, each pinned by ``tests/unit/suite/test_retry_semantics.py``:

- **Every attempt is bounded, on the main thread.** The retry loop runs in
  the post-``yield`` half of the hookwrapper, and whether pytest-timeout's
  alarm is still live there depends on which timer it armed: the
  protocol-scoped default (``func_only`` off) always encloses this hook and
  is still ticking; the call-scoped timer (``func_only = true``, the dev
  ini) shares this hook, where registration order decides — the dev conftest
  registers after the entry-point plugins and wraps outside them (alarm
  already cancelled here; retries ran *unbounded* in the previous
  generation, the verified defect), while ``OttoPlugin`` registers before
  them via ``pytest.main(plugins=...)`` and wraps inside (alarm still
  live). Each retried attempt therefore re-arms its own alarm from the
  item's effective ``timeout`` (positional or keyword marker form, else
  ini), saving any live outer timer first and restoring it after — the
  outer clock pauses for the attempt; the conservative direction. A
  pytest-timeout expiry on an attempt counts as a failed attempt and is
  retried (a hang can be the flake), so a retried item's total budget
  approaches n-times the timeout. Off the main thread (``run_tests`` as a library
  call from a worker thread — a supported mode) SIGALRM is unavailable;
  attempts still retry, unbounded, and never convert an arming error into a
  fake test failure.
- **Reruns leave evidence.** ``item.user_properties`` gains
  ``("retry_attempts", k)`` — serialized through xdist and rendered into
  JUnit XML — every failed attempt logs at WARNING, and single-process runs
  print a terminal summary via :func:`report_retries`. A pass-after-retries
  (or a skip-after-retries) is a recorded event, never an erased one. (The
  JUnit property is the xdist-safe channel; the terminal summary reflects
  only the controller process.)
- **``pytest.fail()`` retries like any failure.** ``Failed`` derives from
  ``BaseException``, which the previous implementation's ``except
  Exception`` let escape mid-loop. Outcome decisions stop the loop instead:
  ``Skipped`` and ``XFailed`` force that outcome, ``Exit`` and
  ``KeyboardInterrupt`` stay session-fatal.
- **The test body alone is re-run.** Fixtures keep the failed attempt's
  state (``item.runtest()`` re-enters only the call phase), so retry is
  sound only for tests whose body is idempotent — the user-facing guidance
  lives on ``tests/project1``'s retry example.

What a per-test ``SIGALRM`` does to a test that is running an event loop
(#2036) — this module is also the pytest plugin that answers it (``otto
test`` and ``tests/conftest.py`` register it; one module, not two, so the
per-test timeout adds no import to ``otto test``'s path).

Both of otto's per-test alarms end in :func:`expire`: pytest-timeout's
(through :func:`pytest_timeout_set_timer`, its hook) and the retry loop's
per-attempt alarm (:func:`_attempt_alarm`). They used to raise their failure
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
:func:`expired_failure` turns however the test then ends (the
``CancelledError``, another error raised while it unwinds, or a return) into
the timeout failure. A test whose cancellation does not end it within that
deadline gets the failure raised the old way when the alarm fires again.
"""

import asyncio
import logging
import signal
import sys
import threading
import traceback
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from types import FrameType
from typing import Any, TextIO

import pytest
from _pytest.outcomes import Exit, Failed, Skipped, XFailed

from otto.errors import OttoError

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
    """Return the failure that replaces *exc*, or ``None`` to keep it; forgets the alarm.

    The one verdict on a body that :func:`expire` cancelled, however it then
    ended (#2036): ``CancelledError`` (the cancellation itself), another error
    (raised while it unwound) or a normal return, *exc* ``None`` (the body
    swallowed its cancellation). Each is the timeout. Only a session-fatal
    signal (``KeyboardInterrupt``, ``SystemExit``, pytest's ``Exit``) keeps
    its own way out. Called once the body has ended, so a spent alarm never
    outlives its run.
    """
    failure = item.stash.get(_EXPIRED, None)
    if failure is None:
        return None
    del item.stash[_EXPIRED]
    if isinstance(exc, (KeyboardInterrupt, SystemExit, Exit)):
        return None
    return failure


@contextmanager
def expired_as_failure(item: pytest.Item) -> Generator[None, None, None]:
    """Run one test body; raise its alarm's failure if the alarm cancelled it, however it ended."""
    try:
        yield
    except BaseException as exc:
        failure = expired_failure(item, exc)
        if failure is None:
            raise
        # The cancellation is the alarm's own doing; anything else raised while
        # it unwound stays visible as the failure's context.
        raise failure from (None if isinstance(exc, asyncio.CancelledError) else exc)
    failure = expired_failure(item, None)
    if failure is not None:
        raise failure


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    """Report a test its alarm cancelled as the alarm's failure, not as ``CancelledError``.

    ``trylast``: the innermost wrapper, so the retry wrapper
    (:func:`retry_hookwrapper`) and every other one see the timeout.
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
        # pytest-timeout's own path, whole: its debugger check, its thread
        # dump and its Failed, whose message differs between its versions
        # (the module holds no constant for it before 2.4). Caught here only
        # to hand it to the test's task when one is awaited.
        try:
            pytest_timeout.timeout_sigalrm(item, settings)
        except pytest.fail.Exception as failure:
            if not expire(item, frame, failure):
                raise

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


_logger = logging.getLogger(__name__)

#: Claimed by the outermost wrapper for the duration of ONE hook invocation;
#: an inner wrapper sees the claim and passes through.
_RETRY_OWNED = pytest.StashKey[bool]()

#: Per-session record of retried items, rendered by :func:`report_retries`.
_RETRY_EVENTS = pytest.StashKey[list[str]]()


class RetryAttemptTimeoutError(OttoError, TimeoutError):
    """A retried attempt exceeded the item's per-test timeout budget."""


class _AttemptTimeout(BaseException):
    """In-flight alarm signal for a retried attempt's timeout.

    ``BaseException``-derived so a test body's ``except Exception:`` (the
    standard flaky-network shape retry exists for) cannot swallow its own
    timeout; pytest-timeout's ``Failed`` earns its unswallowability the
    same way. Converted to the public :class:`RetryAttemptTimeoutError` in
    the retry loop.
    """


def _effective_timeout(item: pytest.Item) -> float | None:
    """Resolve the item's per-test timeout: closest ``timeout`` marker, else ini.

    pytest-timeout accepts both marker forms — ``timeout(5)`` and
    ``timeout(timeout=5)`` (the keyword shape is how ``func_only``/``method``
    are combined with a budget) — so both are honored here; reading only
    ``args`` silently un-bounded every keyword-marked retry (interim review,
    finding 1).
    """
    marker = item.get_closest_marker("timeout")
    candidate: Any = None
    if marker is not None:
        candidate = marker.args[0] if marker.args else marker.kwargs.get("timeout")
    if candidate is None:
        try:
            candidate = item.config.getini("timeout")
        except (KeyError, ValueError):
            return None
    try:
        timeout = float(candidate) if candidate is not None else None
    except (TypeError, ValueError):
        return None
    return timeout if timeout and timeout > 0 else None


@contextmanager
def _attempt_alarm(item: pytest.Item) -> Generator[None, None, None]:
    """Arm SIGALRM for one retried attempt, preserving any live outer timer.

    pytest-timeout's protocol-scoped timer (its default) is still ticking
    here, and under ``otto test`` even its call-scoped timer is (see the
    module docstring for why registration order decides) — so the outer
    timer is quiesced FIRST, then the handler swapped, then our budget
    armed. Restore runs in the opposite order: disarm ours, restore the
    handler, then re-arm the outer remainder — a pending alarm must never
    reach a half-restored handler (``SIG_DFL`` on SIGALRM kills the
    process). Off the main thread ``signal.signal`` raises ``ValueError``,
    so arming is skipped entirely — a retried attempt must never fail on
    the harness's own arming call (interim review, finding 2).
    """
    timeout = _effective_timeout(item)
    if (
        timeout is None
        or not hasattr(signal, "setitimer")
        or threading.current_thread() is not threading.main_thread()
    ):
        yield
        return

    _on_alarm = attempt_handler(
        item, lambda: _AttemptTimeout(f"retried attempt exceeded the {timeout}s timeout")
    )

    outer_remaining, outer_interval = signal.getitimer(signal.ITIMER_REAL)
    signal.setitimer(signal.ITIMER_REAL, 0)
    previous_handler = signal.signal(signal.SIGALRM, _on_alarm)
    # A budget the itimer cannot represent (timeout=1e300, the plausible
    # "disable it" idiom) must not become the attempt's failure — run the
    # attempt unarmed; the finally below still restores everything.
    with suppress(OverflowError, OSError, ValueError):
        signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if outer_remaining > 0:
            signal.setitimer(signal.ITIMER_REAL, outer_remaining, outer_interval)


def retry_hookwrapper(item: pytest.Item) -> Generator[None, Any, None]:
    """Post-yield body for a ``pytest_runtest_call`` hookwrapper.

    Both registration sites use exactly::

        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_call(item):
            yield from retry_hookwrapper(item)

    The last-registered (outermost) wrapper claims the item pre-``yield``;
    the earlier-registered inner one sees the claim and passes through, so
    a double registration cannot multiply attempts. The claim is released
    on the way out because ownership is per *invocation*, not per item —
    ``OttoPlugin``'s stability loop re-enters this hook once per iteration,
    and every iteration must retry.
    """
    if item.stash.get(_RETRY_OWNED, False):
        yield
        return
    item.stash[_RETRY_OWNED] = True
    try:
        outcome = yield
        marker = item.get_closest_marker("retry")
        if marker is None or outcome.excinfo is None:
            return
        # Both marker forms, symmetric with _effective_timeout: retry(3)
        # and retry(n=3). An unparseable n must not replace the real test
        # failure with the wrapper's own ValueError.
        try:
            n = int(marker.args[0]) if marker.args else int(marker.kwargs.get("n", 1))
        except (TypeError, ValueError):
            _logger.warning(f"retry: {item.nodeid} has an unusable retry marker; not retrying")
            return
        if n <= 1:
            return  # a degenerate marker is not a retry; leave the outcome alone
        first_exc = outcome.excinfo[1]
        if isinstance(first_exc, (Skipped, XFailed, Exit)) or not isinstance(
            first_exc, (Exception, Failed)
        ):
            # Outcome decisions and session-fatal signals are never retried.
            # Exit derives from Exception, so it needs naming explicitly;
            # KeyboardInterrupt fails the isinstance and falls out naturally.
            return
        _logger.warning(f"retry: {item.nodeid} attempt 1/{n} failed: {first_exc}")
        extra_attempts = 0
        for attempt in range(1, n):
            extra_attempts = attempt
            try:
                with _attempt_alarm(item), expired_as_failure(item):
                    item.runtest()
            except _AttemptTimeout as alarm:
                timeout_exc = RetryAttemptTimeoutError(str(alarm))
                _logger.warning(
                    f"retry: {item.nodeid} attempt {attempt + 1}/{n} failed: {timeout_exc}"
                )
                outcome.force_exception(timeout_exc)
            except (Skipped, XFailed, Exit) as decision_exc:
                # Skip/xfail force that outcome; Exit stays session-fatal.
                outcome.force_exception(decision_exc)
                break
            except (Exception, Failed) as retry_exc:  # noqa: BLE001 — a retry loop must absorb whatever the test body raises
                _logger.warning(
                    f"retry: {item.nodeid} attempt {attempt + 1}/{n} failed: {retry_exc}"
                )
                outcome.force_exception(retry_exc)
            else:
                _logger.warning(
                    f"retry: {item.nodeid} passed on attempt {attempt + 1}/{n} — "
                    f"{attempt} failed attempt(s) recorded"
                )
                outcome.force_result(None)
                break
        if extra_attempts:
            item.user_properties.append(("retry_attempts", extra_attempts))
            events = item.config.stash.setdefault(_RETRY_EVENTS, [])
            events.append(f"{item.nodeid}: {extra_attempts + 1} attempts")
    finally:
        item.stash[_RETRY_OWNED] = False


def report_retries(terminalreporter: Any) -> None:
    """Terminal-summary companion: name every retried test of this process.

    Under xdist this reflects only items the controller ran (workers stash
    into their own config); the JUnit ``retry_attempts`` property is the
    aggregation-safe record.
    """
    events = terminalreporter.config.stash.get(_RETRY_EVENTS, [])
    if events:
        terminalreporter.write_sep("=", f"retried tests ({len(events)})")
        for line in events:
            terminalreporter.write_line(line)
