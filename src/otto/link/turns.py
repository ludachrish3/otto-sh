"""One change at a time on an interface, among the tasks of this otto.

A change reads the interface, then sends several commands, and judges what is
there at its end. A second change in between would take what is half built for
somebody else's. Nothing keeps another otto out, of a host's network or of a container's, because
neither has a lock.
"""

from collections.abc import AsyncGenerator, Collection
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from weakref import WeakValueDictionary

from ..host.host import _LineTurn
from .site import Site
from .target import changed_from_parent

_TURNS: "WeakValueDictionary[tuple[str, str], _LineTurn]" = WeakValueDictionary()
"""The turns that somebody holds or waits for, by the host's id and the interface's own name."""

_WHOLE_CONTAINER = ""
"""In place of a name: a container has one turn for all its interfaces."""


def _turn(interface: tuple[str, str]) -> _LineTurn:
    return _TURNS.setdefault(interface, _LineTurn())


@asynccontextmanager
async def _turns(interfaces: Collection[tuple[str, str]]) -> AsyncGenerator[None, None]:
    """Hold the turns of *interfaces*, taken in the order of their names."""
    async with AsyncExitStack() as held:
        for interface in sorted(interfaces):
            await held.enter_async_context(_turn(interface).held())
        yield


@asynccontextmanager
async def turns_of_containers(*hosts: Any) -> AsyncGenerator[None, None]:
    """Hold the turn of each of *hosts* that is a container, and none for any other host.

    Which network a container has is only known once docker was asked, and it can be another
    one after a wait. So these turns are taken before that, and :func:`turns_on` enters them again.
    """
    async with _turns({(host.id, _WHOLE_CONTAINER) for host in hosts if changed_from_parent(host)}):
        yield


@asynccontextmanager
async def turns_on(*sites: Site) -> AsyncGenerator[None, None]:
    """Hold the turn of each interface of *sites* for one change of them all.

    Both ways across an interface share its turn, because what is received there
    needs its receive hook. A site has the interface's own name, so
    whoever asks by another name waits for the same turn. The host was asked for the
    names before that. What a change is based on it reads after that, in its turn.

    The turns are taken in the order of their names, whatever the order of *sites*. So two
    changes of the same interfaces never wait for each other. A task that is
    cancelled while it waits holds none. The turn is never held for the body of
    a block, which can change the same interface.
    """
    named = {
        (site.host_id, site.netdev if site.target is None else _WHOLE_CONTAINER) for site in sites
    }
    async with _turns(named):
        yield
