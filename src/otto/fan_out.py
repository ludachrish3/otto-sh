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

Instruction and test code reaches the same helper through :func:`gather`
(``otto.gather``), which has ``asyncio.gather``'s shape, and through
``Results.gather``, which also combines the results.

What is not fan-out stays on asyncio, deliberately. Awaited one at a time,
each of these would deadlock or change meaning:

- a task that runs *alongside* its caller: a session's or a child process's
  output reader, the interactive pumps, a monitor loop or server, a progress
  display, a keepalive, a listener beside its sender;
- a race: a call against a deadline, a signal, a typed key or a dry-run stop
  (``asyncio.wait`` on the first to finish);
- a start-then-return helper, whose caller gets the running task back;
- a join of tasks that are already running: ``gather(task,
  return_exceptions=True)`` after a cancel collects the outcome and starts
  nothing;
- a tick's sleep beside its collection, where the period is the longer of the
  two, not their sum;
- the invocation's host sweep, which closes each host as its turn comes under
  the one teardown deadline.

``tests/unit/test_fan_out_sites.py`` names every such site with its reason
and fails on a new ``gather``, ``create_task``, ``ensure_future`` or
``TaskGroup`` in ``src/otto`` that it does not name.

Deadlines. otto's time limits are per branch (a host command's timeout, a
dial's timeout), so they mean the same in both modes. A limit that bounds a
whole fan-out is sized for its branches run one after another; without
concurrency a run simply takes up to the sum of its branches' limits, and no
limit is scaled by the mode.

A leaf below ``otto.host``: it imports ``otto.invocation`` (the policy)
and ``otto.cancel_safe``, nothing else of otto's.

Callers import it inside the function that fans out, as readers import
``otto.invocation``: a command that never fans out then never loads this
module, which the import budget counts on every surface.
"""

import asyncio
import inspect
from collections.abc import AsyncIterator, Awaitable, Iterable
from contextlib import asynccontextmanager
from typing import Any, Literal, TypeVar, overload

from .cancel_safe import gather_cancelling, in_argument_order, outcome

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


@asynccontextmanager
async def ordered_results(branches: Iterable[Awaitable[_T]]) -> AsyncIterator[AsyncIterator[_T]]:
    """Read lazy probes in order until the caller has its answer.

    Concurrent probes are cancelled and joined on exit. In serial mode the
    caller never constructs a probe beyond the deciding one.
    """
    if concurrency_enabled():
        async with in_argument_order(branches) as answers:
            yield (answer.result() async for answer in answers)
    else:
        yield (await branch for branch in branches)


async def _together(
    branches: "list[Awaitable[_T]]", *, return_exceptions: bool
) -> "list[_T | BaseException]":
    """Gather *branches*; on a raise, cancel the others once and wait for them to finish."""
    if return_exceptions:
        async with in_argument_order(branches) as answers:
            return [outcome(answer) async for answer in answers]
    tasks = [asyncio.ensure_future(branch) for branch in branches]
    try:
        return list(await asyncio.gather(*tasks))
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
    raise (``otto.cancel_safe.gather_cancelling``), for branches that can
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
    # One awaitable named twice is one piece of work, as it is to
    # ``asyncio.gather``: it runs once and its result fills each of its slots.
    slots: dict[int, int] = {}
    once: list[Awaitable[_T]] = []
    for branch in given:
        if id(branch) not in slots:
            slots[id(branch)] = len(once)
            once.append(branch)
    order = [slots[id(branch)] for branch in given]
    if not resolve_concurrency(concurrency):
        results = await _in_order(once, return_exceptions=return_exceptions)
    elif recancel:
        results = await gather_cancelling(once)
    else:
        results = await _together(once, return_exceptions=return_exceptions)
    return [results[slot] for slot in order]


@overload
async def gather(
    *aws: Awaitable[_T],
    return_exceptions: Literal[False] = False,
    concurrency: "bool | None" = None,
) -> "list[_T]": ...


@overload
async def gather(
    *aws: Awaitable[_T],
    return_exceptions: Literal[True],
    concurrency: "bool | None" = None,
) -> "list[_T | BaseException]": ...


async def gather(
    *aws: Awaitable[_T],
    return_exceptions: bool = False,
    concurrency: "bool | None" = None,
) -> "list[_T] | list[_T | BaseException]":
    """Await *aws* and return their results in argument order, as the run's concurrency says.

    Use it in place of ``asyncio.gather`` in an instruction or a test::

        first, second = await otto.gather(host.exec("a"), other.exec("b"))

    With the run's concurrency on (the default) the awaits run together. In
    a run with ``--no-concurrency`` each is awaited before the next starts,
    in argument order. *concurrency* decides for this call alone: ``True`` or
    ``False`` wins over the run's setting, ``None`` follows it.

    Pass coroutines (``host.exec("a")``), not tasks. A task made with
    ``asyncio.create_task`` is already running when it gets here, so it
    cannot be held back until its turn; ``--no-concurrency`` then only orders
    the waiting, not the work.

    *return_exceptions* is ``asyncio.gather``'s: left false, the first
    failure propagates and no other await is left running; set, a failure
    comes back in its slot.

    Two differences from ``asyncio.gather`` follow from "no other await is
    left running". When one await fails, the others are cancelled, and that
    includes a task you made yourself and passed in: do not pass a task you
    mean to keep. And with *return_exceptions* set, a cancellation is never
    returned in a slot when the awaits run in order; it propagates.

    This is ``otto.fan_out.fan_out`` with ``asyncio.gather``'s signature, not a second
    implementation. The result is a list, as ``asyncio.gather``'s is.

    Raises:
        TypeError: an argument is not awaitable. Nothing is started.
    """
    return await fan_out(aws, return_exceptions=return_exceptions, concurrency=concurrency)
