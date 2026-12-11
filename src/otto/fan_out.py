"""The one place otto decides whether a fan-out runs at once or one branch at a time.

A *fan-out* is a set of independent awaits otto could run in any order: one
call per host, one transfer per file, one probe per port. :func:`fan_out`
runs them, and it alone reads the run's ``concurrency`` setting
(``--concurrency/--no-concurrency``, :attr:`otto.context.RunPolicy.concurrency`):
on, the branches run together under ``asyncio.gather``; off, they are awaited
in the order given. No caller reads the setting or picks between the two
itself, so the switch reaches every fan-out or none.

A per-call ``concurrency=`` (``do_for_all_hosts``, ``run_on_all_hosts``,
``put``/``get``) is ``bool | None``: an explicit value wins, ``None`` follows
the run's setting. :func:`resolve_concurrency` is that rule, for the few
callers that size something from the answer before the fan-out starts.

Tasks that must run *alongside* their caller are not fan-out and never come
here: a session's reader, a monitor loop, a progress display, a keepalive.
Awaited in order, the first of them would never return.

Deadlines. otto's time limits are per branch (a host command's timeout, a
dial's timeout), so they mean the same in both modes. A limit that bounds a
whole fan-out is sized for its branches run one after another; without
concurrency a run simply takes up to the sum of its branches' limits, and no
limit is scaled by the mode.

A leaf below ``otto.host``: it imports :mod:`otto.invocation` (the policy)
and :mod:`otto.cancel_safe`, nothing else of otto's.

Callers import it inside the function that fans out, as readers import
:mod:`otto.invocation`: a command that never fans out then never loads this
module, which the import budget counts on every surface.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Iterable
from typing import Any, Literal, TypeVar, overload

from .cancel_safe import gather_cancelling

_T = TypeVar("_T")


def concurrency_enabled() -> bool:
    """Whether the run fans out concurrently: the installed policy's settled ``concurrency``."""
    from .invocation import current_policy  # read at call time, as every policy reader does

    return current_policy().settled_concurrency()


def resolve_concurrency(explicit: "bool | None") -> bool:
    """Answer a per-call ``concurrency=``: *explicit* when given, else the run's setting."""
    return concurrency_enabled() if explicit is None else explicit


def _discard(branch: Awaitable[Any]) -> None:
    """Drop a branch that will never be awaited: close a coroutine, cancel a future."""
    if inspect.iscoroutine(branch):
        branch.close()
    elif isinstance(branch, asyncio.Future):
        branch.cancel()


async def _in_order(
    branches: "list[Awaitable[_T]]", *, return_exceptions: bool
) -> "list[_T | BaseException]":
    """Await *branches* one after another; the branches not reached are discarded on a raise."""
    results: list[_T | BaseException] = []
    try:
        while branches:
            branch = branches.pop(0)
            try:
                results.append(await branch)
            except Exception as exc:
                if not return_exceptions:
                    raise
                results.append(exc)
    finally:
        for branch in branches:
            _discard(branch)
    return results


async def _together(
    branches: "list[Awaitable[_T]]", *, return_exceptions: bool
) -> "list[_T | BaseException]":
    """Gather *branches*; on a raise, cancel the others once and wait for them to finish."""
    tasks = [asyncio.ensure_future(branch) for branch in branches]
    try:
        return list(await asyncio.gather(*tasks, return_exceptions=return_exceptions))
    except BaseException:
        # A raise (a branch's own, or the caller's cancellation) must not
        # leave the other branches running detached: cancel them, then drain
        # with return_exceptions so each one's CancelledError is collected
        # here rather than reported later as never retrieved.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


@overload
async def fan_out(
    branches: Iterable[Awaitable[_T]],
    *,
    return_exceptions: Literal[False] = False,
    concurrency: "bool | None" = None,
    recancel: bool = False,
) -> "list[_T]": ...


@overload
async def fan_out(
    branches: Iterable[Awaitable[_T]],
    *,
    return_exceptions: Literal[True],
    concurrency: "bool | None" = None,
    recancel: bool = False,
) -> "list[_T | BaseException]": ...


async def fan_out(
    branches: Iterable[Awaitable[_T]],
    *,
    return_exceptions: bool = False,
    concurrency: "bool | None" = None,
    recancel: bool = False,
) -> "list[_T] | list[_T | BaseException]":
    """Await *branches*, together or in order, and return their results in the order given.

    *concurrency* is the caller's per-call wish: ``None`` (the default) follows
    the run's ``concurrency`` setting, an explicit value wins over it.
    Together, the branches run under ``asyncio.gather``; in order, each is
    awaited before the next starts, so pass coroutines rather than tasks
    already started.

    *return_exceptions* is ``asyncio.gather``'s. Left false, the first failure
    propagates, and no branch outlives the call: together, the others are
    cancelled and have finished first; in order, the ones not reached never
    start. Set, every branch runs and a failure comes back in its slot. In
    order, that holds for an ``Exception``; a ``CancelledError`` (the caller's
    or a branch's own) always propagates, since nothing tells the two apart
    there.

    *recancel* cancels a branch again for as long as it keeps running after a
    raise (:func:`otto.cancel_safe.gather_cancelling`), for branches that can
    drop a cancellation. It takes no *return_exceptions*. Leave it off for a
    branch whose own cancellation cleanup awaits: a second cancel would cut
    that cleanup short.

    Raises:
        TypeError: a branch is not awaitable. Nothing is started, and each
            coroutine among the branches is closed.
        ValueError: *recancel* together with *return_exceptions*.
    """
    given: list[Awaitable[_T]] = []
    try:
        given.extend(branches)
    except BaseException:
        # Building a later branch raised: the ones already made never run,
        # so discard them rather than leave them never awaited.
        for branch in given:
            _discard(branch)
        raise
    refused = next((b for b in given if not inspect.isawaitable(b)), None)
    if refused is not None or (recancel and return_exceptions):
        for branch in given:
            _discard(branch)
        if refused is not None:
            raise TypeError(f"fan_out takes awaitables; got {type(refused).__name__}")
        raise ValueError("fan_out: recancel takes no return_exceptions")
    if not resolve_concurrency(concurrency):
        return await _in_order(given, return_exceptions=return_exceptions)
    if recancel:
        return await gather_cancelling(given)
    return await _together(given, return_exceptions=return_exceptions)
