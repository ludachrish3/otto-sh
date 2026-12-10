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

Lanes. ``lanes=`` names each branch (a host id, for a per-host fan-out), and
the branch runs with that name as its *lane*: ``parent/child`` for a fan-out
started inside a named branch, :data:`MAIN_LANE` outside any. The lane is a
context variable, so a task started inside a branch inherits it. This module
is the only code that sets it, since a branch of a fan-out is the one thing
otto calls a lane. The variable itself is the logger's
(:data:`otto.logger.formatters.LANE`): the logging sinks read it to tag each
record, which is how ``synchronous.log`` puts one host's lines together, and
they must not load this module to do so.

A leaf below ``otto.host``: it imports :mod:`otto.invocation` (the policy),
:mod:`otto.cancel_safe` and the logger's lane variable
(:data:`otto.logger.formatters.LANE`), nothing else of otto's.

Callers import it inside the function that fans out, as readers import
:mod:`otto.invocation`: a command that never fans out then never loads this
module, which the import budget counts on every surface.
"""

import asyncio
import inspect
import re
from collections.abc import Awaitable, Generator, Iterable
from typing import Any, Generic, Literal, TypeVar, overload

from .cancel_safe import gather_cancelling
from .logger.formatters import LANE, LANE_SEPARATOR, MAIN_LANE, current_lane

_T = TypeVar("_T")

_NOT_IN_A_LANE = re.compile(r"[\[\]\s]+")


def lane_segment(name: object) -> str:
    r"""Return *name* as one segment of a lane: no brackets and no white space.

    A lane is written between brackets on a ``verbose.log`` line and read back
    from there, so the characters that would end it early become ``_``. An
    empty name is ``_`` too.

    >>> from otto.fan_out import lane_segment
    >>> lane_segment("router1"), lane_segment("rack [2]\tleft"), lane_segment("")
    ('router1', 'rack_2_left', '_')
    """
    return _NOT_IN_A_LANE.sub("_", str(name)) or "_"


def child_lane(parent: str, name: object) -> str:
    """Return the lane of branch *name* of a fan-out started in lane *parent*.

    >>> from otto.fan_out import child_lane
    >>> child_lane("main", "router1"), child_lane("router1", "app")
    ('router1', 'router1/app')
    """
    segment = lane_segment(name)
    return segment if parent == MAIN_LANE else f"{parent}{LANE_SEPARATOR}{segment}"


def concurrency_enabled() -> bool:
    """Whether the run fans out concurrently: the installed policy's settled ``concurrency``."""
    from .invocation import current_policy  # read at call time, as every policy reader does

    return current_policy().settled_concurrency()


def resolve_concurrency(explicit: "bool | None") -> bool:
    """Answer a per-call ``concurrency=``: *explicit* when given, else the run's setting."""
    return concurrency_enabled() if explicit is None else explicit


class _InLane(Generic[_T]):
    """A branch that runs with *lane* as its log lane, in whichever task awaits it.

    The lane is set as the branch starts and put back as it ends, so a branch
    awaited in order leaves its caller's lane as it found it. A branch run as
    a task of its own has its own copy of the context from the start.
    """

    __slots__ = ("branch", "lane")

    def __init__(self, branch: Awaitable[_T], lane: str) -> None:
        self.branch = branch
        self.lane = lane

    async def _run(self) -> _T:
        token = LANE.set(self.lane)
        try:
            return await self.branch
        finally:
            LANE.reset(token)

    def __await__(self) -> Generator[Any, None, _T]:
        return self._run().__await__()


def _discard(branch: Awaitable[Any]) -> None:
    """Drop a branch that will never be awaited: close a coroutine, cancel a future."""
    if isinstance(branch, _InLane):
        branch = branch.branch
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
    lanes: "Iterable[object] | None" = None,
) -> "list[_T]": ...


@overload
async def fan_out(
    branches: Iterable[Awaitable[_T]],
    *,
    return_exceptions: Literal[True],
    concurrency: "bool | None" = None,
    recancel: bool = False,
    lanes: "Iterable[object] | None" = None,
) -> "list[_T | BaseException]": ...


async def fan_out(
    branches: Iterable[Awaitable[_T]],
    *,
    return_exceptions: bool = False,
    concurrency: "bool | None" = None,
    recancel: bool = False,
    lanes: "Iterable[object] | None" = None,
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

    *lanes* names the branches, one name per branch in the same order: a
    host id for a per-host fan-out. Each branch then logs in the lane of its
    name (``parent/name`` inside another named branch), which is how
    ``synchronous.log`` groups a run's lines. Pass coroutines: a task started
    before the call has its context already and keeps the lane it started in.
    Left out, the branches log in the caller's lane.

    Raises:
        TypeError: a branch is not awaitable. Nothing is started, and each
            coroutine among the branches is closed.
        ValueError: *recancel* together with *return_exceptions*, or *lanes*
            that does not name each branch once. Nothing is started.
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
    names = None if lanes is None else list(lanes)
    misnamed = names is not None and len(names) != len(given)
    if refused is not None or (recancel and return_exceptions) or misnamed:
        for branch in given:
            _discard(branch)
        if refused is not None:
            raise TypeError(f"fan_out takes awaitables; got {type(refused).__name__}")
        if names is not None and misnamed:
            raise ValueError(
                f"fan_out: {len(names)} lanes for {len(given)} branches; name each branch once"
            )
        raise ValueError("fan_out: recancel takes no return_exceptions")
    if names is not None:
        parent = current_lane()
        given = [
            _InLane(branch, child_lane(parent, name))
            for branch, name in zip(given, names, strict=True)
        ]
    if not resolve_concurrency(concurrency):
        return await _in_order(given, return_exceptions=return_exceptions)
    if recancel:
        return await gather_cancelling(given)
    return await _together(given, return_exceptions=return_exceptions)
