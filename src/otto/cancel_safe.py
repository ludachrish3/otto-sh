"""Bounded awaits that never drop the caller's cancellation.

On Python 3.10 and 3.11, ``asyncio.wait_for`` returns the inner result when
the inner await completes in the same loop turn the caller is cancelled, and
the cancellation is lost: the caller carries on as if nobody had cancelled it.
That turn is not rare on a session: one packet from a host can complete a read
in one task and, in another, the read whose answer makes that task cancel the
first.

:func:`result_within` is the replacement where ``wait_for``'s result or
:exc:`asyncio.TimeoutError` is wanted, :func:`await_within` where the caller
reads the finished future itself. :func:`gather_cancelling` is the
replacement for ``asyncio.gather``, which re-raises the first failure while
leaving the other awaits running with nothing holding them.
:func:`in_argument_order` runs awaits at once like it but hands each back as
it is reached, so a reader can stop at the first answer that decides it.

A leaf below ``otto.host``: it imports none of otto's modules, so
``otto.result`` (whose ``Results.gather`` runs on it) may use it too.
"""

import asyncio
import inspect
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from typing import Any, Generic, TypeVar

_R = TypeVar("_R")


async def await_within(
    awaitable: Awaitable[Any], timeout: float | None
) -> "asyncio.Future[Any] | None":
    """Await *awaitable* for up to *timeout*: its finished future, or None on a timeout.

    A *timeout* of None waits for as long as *awaitable* runs, so only its
    end or the caller's cancellation ends the wait. A *timeout* of zero or
    less never starts *awaitable*: unless it is already done, it is cancelled
    before its first step, as ``asyncio.wait_for`` does.

    The caller's cancellation always propagates. On a timeout or a
    cancellation the inner await is cancelled and awaited, so nothing stays
    pending behind the call. It is cancelled again for as long as it keeps
    running (see :func:`cancel_until_done`). The caller reads the outcome
    with ``.result()``, which re-raises the inner await's own error.
    """
    inner = asyncio.ensure_future(awaitable)
    if timeout is not None and timeout <= 0 and not inner.done():
        await cancel_until_done(inner)
        return None if inner.cancelled() else inner
    try:
        done, _ = await asyncio.wait({inner}, timeout=timeout)
    except asyncio.CancelledError:
        await cancel_until_done(inner)
        raise
    if not done:
        await cancel_until_done(inner)
        if inner.cancelled():
            return None
    return inner


async def result_within(awaitable: Awaitable[_R], timeout: float | None) -> _R:
    """Return *awaitable*'s result, or raise :exc:`asyncio.TimeoutError` after *timeout*.

    What ``asyncio.wait_for`` does, through :func:`await_within`: a
    cancellation of the caller is raised even when the inner await finished
    in the same loop turn, and its result is then dropped. An inner await
    that finishes while the timeout cancels it keeps its result. With no
    time left (a *timeout* of zero or less) it is never started.
    """
    finished = await await_within(awaitable, timeout)
    if finished is None:
        raise asyncio.TimeoutError
    return finished.result()


RECANCEL_INTERVAL: float = 0.05
"""How long :func:`cancel_until_done` waits on a cancelled await before cancelling it again."""


async def cancel_until_done(inner: "asyncio.Future[Any]") -> None:
    """Cancel *inner* until it has finished, then retrieve its outcome.

    One cancel is not always enough: a library's own ``asyncio.wait_for``
    (telnetlib3's opener runs its TCP setup under one) can drop a cancel on
    Python 3.10 and 3.11 and carry on into a long wait. So *inner* is
    cancelled again every :data:`RECANCEL_INTERVAL` while it keeps running. A
    cancellation of the caller that arrives meanwhile is held until *inner*
    has finished, then raised, so nothing is left pending behind the call. An
    *inner* whose own cancellation cleanup awaits longer than
    :data:`RECANCEL_INTERVAL` is cancelled again mid-cleanup, so a new caller
    whose await cleans up that way must check it can bear that.
    """
    held: asyncio.CancelledError | None = None
    while not inner.done():
        inner.cancel()
        try:
            await asyncio.wait({inner}, timeout=RECANCEL_INTERVAL)
        except asyncio.CancelledError as exc:
            held = exc
    if not inner.cancelled():
        inner.exception()  # retrieved, so the loop never reports it as unhandled
    if held is not None:
        raise held


def close_unawaited(awaitable: object) -> None:
    """Close *awaitable* when it is a coroutine it will never run, so none is left never awaited."""
    if inspect.iscoroutine(awaitable):
        awaitable.close()


def require_awaitables(
    given: Sequence[object], *, taker: str, discard: Callable[[Any], None] = close_unawaited
) -> None:
    """Refuse *given* when any member is not awaitable, before anything is started.

    The one check behind every fan-out's entry (:func:`gather_cancelling`,
    ``otto.fan_out.fan_out``): what counts as malformed, and what the refusal
    says, is decided here. ``None`` is as malformed as any other value.
    On a refusal *discard* is called on every member first, so none of the
    work is left never awaited, and *taker* names the caller in the message.

    Raises:
        TypeError: a member is not awaitable; it names the first one's type.
    """
    for member in given:
        if not inspect.isawaitable(member):
            for each in given:
                discard(each)
            raise TypeError(f"{taker} takes awaitables; got {type(member).__name__}")


async def gather_cancelling(awaitables: Iterable[Awaitable[_R]]) -> list[_R]:
    """Await *awaitables* concurrently; return their results in argument order.

    What ``asyncio.gather`` does, except that no await outlives the call. The
    first exception propagates once every other await has been cancelled and
    has finished (:func:`cancel_until_done`, so one that drops a cancel is
    cancelled again); so does the caller's cancellation. Python 3.10 has no
    ``TaskGroup``; this is otto's.

    Raises:
        TypeError: an argument is not awaitable. Nothing is started, and each
            coroutine among the arguments is closed, so none is left never
            awaited.
    """
    tasks = _started(awaitables, "gather_cancelling")
    try:
        return list(await asyncio.gather(*tasks))
    finally:
        await _cancel_and_join(tasks)


class _InArgumentOrder(Generic[_R]):
    """The iterator :func:`in_argument_order` hands out: each task once it has finished."""

    def __init__(self, tasks: "list[asyncio.Future[_R]]") -> None:
        self._pending = iter(tasks)

    def __aiter__(self) -> "_InArgumentOrder[_R]":
        return self

    async def __anext__(self) -> "asyncio.Future[_R]":
        task = next(self._pending, None)
        if task is None:
            raise StopAsyncIteration
        await asyncio.wait({task})
        return task


def outcome(finished: "asyncio.Future[_R]") -> "_R | BaseException":
    """*finished*'s result, or the exception it ended with, as a value.

    What ``asyncio.gather(..., return_exceptions=True)`` puts in its list: a
    cancelled future answers its :exc:`asyncio.CancelledError`.
    """
    if finished.cancelled():
        return asyncio.CancelledError()
    error = finished.exception()
    return finished.result() if error is None else error


@asynccontextmanager
async def in_argument_order(
    awaitables: Iterable[Awaitable[_R]],
) -> "AsyncGenerator[AsyncIterator[asyncio.Future[_R]], None]":
    """Start *awaitables* at once; hand each back finished, in argument order.

    Each item the iterator yields is the finished future of the next
    argument, reached once that one is done, however the others finished:
    the reader takes its outcome with ``.result()``, which re-raises the
    await's own error. A reader that has its answer stops reading; leaving
    the block cancels every await still running and joins it, as
    :func:`gather_cancelling` does, so none outlives the block. The caller's
    cancellation propagates the same way.

    Raises:
        TypeError: an argument is not awaitable, as :func:`gather_cancelling`
            refuses it.
    """
    tasks = _started(awaitables, "in_argument_order")
    try:
        yield _InArgumentOrder(tasks)
    finally:
        await _cancel_and_join(tasks)


def _started(awaitables: Iterable[Awaitable[_R]], caller: str) -> "list[asyncio.Future[_R]]":
    """Start every one of *awaitables*, or none if one is not awaitable.

    Each coroutine among them is closed on a refusal, so none is left never
    awaited.
    """
    given = list(awaitables)
    require_awaitables(given, taker=caller)
    return [asyncio.ensure_future(a) for a in given]


async def _cancel_and_join(tasks: "list[asyncio.Future[Any]]") -> None:
    """Cancel every one of *tasks* still running and wait until each has finished."""
    for task in tasks:
        task.cancel()
    # A cancel of the caller meanwhile is held until EVERY task has
    # finished: raised after the first, it would leave the rest unjoined.
    held: asyncio.CancelledError | None = None
    for task in tasks:
        try:
            await cancel_until_done(task)
        except asyncio.CancelledError as exc:  # noqa: PERF203 — every task must be joined
            held = exc
    if held is not None:
        raise held
