"""Run one step on several hosts at once, one command at a time on each.

The rule both setup checks and ``otto tunnel`` follow: host accesses run
concurrently across hosts, and on any one host, one command after another,
since a host's shared session is not safe for two at once. Each call handed
to these helpers must therefore be for a different host.

"At once" is the run's to turn off: both helpers await through
``otto.fan_out.fan_out``, so under ``--no-concurrency`` the hosts are taken
one after another, in the order given, with the same results and the same
failure raised.

A container and its parent count as two hosts: a container's commands reach
its parent as ``exec`` calls (``docker exec``), and ``exec`` runs each one on a
pooled session no other call holds, which is what makes it safe beside the
parent's own commands. A call that uses a host's one shared session
(``run``) must still never overlap another call on that host.
"""

from collections.abc import Awaitable, Iterable
from dataclasses import dataclass
from typing import Generic, TypeVar, cast

_T = TypeVar("_T")
_U = TypeVar("_U")


async def on_every_host(
    calls: Iterable[Awaitable[_T]], *, lanes: "Iterable[object] | None" = None
) -> list[_T]:
    """Await one call per host, all at once; return their results in the order given.

    One after another instead when the run has concurrency off.

    Each call must be for a different host: a host's own commands stay one
    after another inside its call, since a host's shared session is not safe
    for two at once. Every call finishes before anything is raised, so no
    host is left mid-command, and the first failure *in the given order* is
    the one raised, so which error a run reports never depends on which host
    answered first.

    *lanes* names each call's host, in the same order, so the run's
    ``synchronous.log`` puts each host's lines together (``otto.fan_out``).
    """
    from ..fan_out import fan_out  # at the call: only a run that fans out loads it

    results = await fan_out(calls, return_exceptions=True, lanes=lanes)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return cast("list[_T]", results)


@dataclass(frozen=True)
class Both(Generic[_T, _U]):
    """The results of :func:`alongside`'s two calls, named for the order they were given."""

    first: _T
    second: _U


async def alongside(first: Awaitable[_T], second: Awaitable[_U]) -> Both[_T, _U]:
    """Await two calls on different hosts at once, as :func:`on_every_host` does.

    For two steps whose results differ in type: both finish before anything is
    raised, and *first*'s failure is the one raised when both fail.
    """
    from ..fan_out import fan_out  # at the call: only a run that fans out loads it

    one, two = await fan_out(
        cast("list[Awaitable[_T | _U]]", [first, second]), return_exceptions=True
    )
    if isinstance(one, BaseException):
        raise one
    if isinstance(two, BaseException):
        raise two
    return Both(cast("_T", one), cast("_U", two))
