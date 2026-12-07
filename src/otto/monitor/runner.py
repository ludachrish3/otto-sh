"""The one deadline that bounds a monitor run's collection and dashboard serving.

Live and review runs both wait here: on the collection task, on the dashboard's
``serve()``, or on both, until one of them ends or the run's duration runs out.
:func:`check_duration` is the one validation of that duration for both entries.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from otto.lifecycle import arm_stop_deadline
from otto.monitor.errors import MonitorInputError
from otto.utils import validate_duration

__all__ = ["RunOutcome", "check_duration", "run_bounded"]


@dataclass(frozen=True)
class RunOutcome:
    """Why a bounded run ended, and whether its collection died on the way.

    ``"expired"``: the duration ran out. ``"served"``: the dashboard stopped
    (``server.stop()``). ``"collection_stopped"``: a headless run's collection
    died. ``error`` is what a dead collection raised, whatever ended the run
    (under a dashboard the run serves on after the death), for the caller to
    raise after cleanup; ``None`` when collection never died.
    """

    reason: Literal["expired", "served", "collection_stopped"]
    error: BaseException | None = None


def check_duration(duration: float | None) -> None:
    """Refuse an invalid run *duration*; ``None`` (unbounded) is always valid.

    Raises:
        MonitorInputError: (``field="duration"``) *duration* is not a positive,
            finite number of seconds.
    """
    if duration is None:
        return
    try:
        validate_duration(seconds=duration)
    except ValueError as exc:
        raise MonitorInputError(str(exc), field="duration") from exc


async def _cancel_and_join(
    tasks: "set[asyncio.Future[None]]",
) -> "dict[asyncio.Future[None], BaseException]":
    """Cancel and join *tasks*; return the failures they ended with, keyed by task.

    A plain cancellation is no failure. Anything else a task raised (before
    the cancel, or while handling it) is returned, so no failure is consumed
    silently by the join.
    """
    joined = list(tasks)
    for task in joined:
        task.cancel()
    results = await asyncio.gather(*joined, return_exceptions=True)
    return {
        task: result
        for task, result in zip(joined, results, strict=True)
        if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError)
    }


async def run_bounded(
    *,
    collection: "asyncio.Task[None] | None",
    serve: "Callable[[], Awaitable[None]] | None",
    duration: float | None,
    conclude: "Callable[[], Awaitable[None]] | None" = None,
) -> RunOutcome:
    """Wait on *collection* and *serve* until one ends or *duration* runs out.

    The deadline is computed once, when this is called; every wait uses the
    time left of it. At expiry, collection is cancelled and joined, then
    *conclude* is awaited (the caller's work the teardown deadline must not
    bound, such as writing the export), then the lifecycle's teardown deadline
    is armed (:func:`otto.lifecycle.arm_stop_deadline`, also when *conclude*
    raised) and serving is cancelled and joined (cancelling ``serve()`` runs
    its graceful drain, also during startup). A task that finished is always
    inspected, even when the deadline passed in the same wait, so a failure
    that races the expiry is never reported as an expiry; so is every task
    this call stops, so a ``serve()`` that failed during *conclude*, or whose
    drain raised on the cancel, raises that failure instead.

    When ``serve()`` ends, its outcome wins: an exception it raised
    propagates, and a return is ``"served"``. A collection that dies under a
    dashboard is dropped and serving continues to the same deadline (the
    death is logged by
    :func:`~otto.monitor.session.report_stopped_collection`), and its error is
    carried in the outcome; without a dashboard it ends the run as
    ``"collection_stopped"``. No child task outlives the call, whatever ends
    it.

    Raises:
        ValueError: neither *collection* nor *serve* is given.
    """
    if collection is None and serve is None:
        raise ValueError("run_bounded needs a collection task, a serve function, or both")
    loop = asyncio.get_running_loop()
    deadline = None if duration is None else loop.time() + duration
    serving: "asyncio.Task[None] | None" = None
    collection_error: BaseException | None = None
    children: "set[asyncio.Future[None]]" = set()
    if collection is not None:
        children.add(collection)
    try:
        if serve is not None:
            serving = asyncio.ensure_future(serve())
            children.add(serving)
        pending = set(children)
        while True:
            remaining = None if deadline is None else max(0.0, deadline - loop.time())
            done, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                try:
                    if collection is not None:
                        stopped = await _cancel_and_join({collection})
                        if collection_error is None:
                            collection_error = stopped.get(collection)
                    if conclude is not None:
                        await conclude()
                finally:
                    arm_stop_deadline()
                if serving is not None:
                    # A serve() that failed meanwhile, or whose drain raised on
                    # the cancel, fails the run: never reported as an expiry.
                    stopped = await _cancel_and_join({serving})
                    if serving in stopped:
                        raise stopped[serving]
                return RunOutcome("expired", error=collection_error)
            if serving is not None and serving in done:
                serving.result()
                if collection is not None:
                    # Died in the same wait as serve() returned, or while
                    # being stopped now: still a death.
                    stopped = await _cancel_and_join({collection})
                    if collection_error is None:
                        collection_error = stopped.get(collection)
                return RunOutcome("served", error=collection_error)
            if serving is None:
                assert collection is not None  # noqa: S101 — the only other child; narrows the type
                if collection.cancelled():
                    return RunOutcome("collection_stopped", error=asyncio.CancelledError())
                error = collection.exception()
                if error is not None:
                    return RunOutcome("collection_stopped", error=error)
                return RunOutcome("served")
            # Under a dashboard a dead collection is dropped (``pending`` no
            # longer holds it) and serving continues to the same deadline; its
            # error is carried to the outcome. A cancelled one is no death.
            assert collection is not None  # noqa: S101 — serving is not done, so collection is
            if not collection.cancelled():
                collection_error = collection.exception()
    finally:
        # Every exit (expiry, serve ending, collection death, an exception,
        # an external cancellation) cancels and joins every child here.
        await _cancel_and_join(children)
