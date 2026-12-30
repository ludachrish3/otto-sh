"""One change at a time on an interface, among the tasks of this otto.

A change reads the interface, then sends several commands, and judges what is
there at its end. A second change in between would take what is half built for
somebody else's. Nothing keeps out another otto, because the host has no lock.
"""

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from weakref import WeakValueDictionary

from ..host.host import _LineTurn
from .site import Site

_TURNS: "WeakValueDictionary[tuple[str, str], _LineTurn]" = WeakValueDictionary()
"""The turns that somebody holds or waits for, by the host's id and the interface's own name."""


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
    async with AsyncExitStack() as held:
        for interface in sorted({(site.host_id, site.netdev) for site in sites}):
            await held.enter_async_context(_TURNS.setdefault(interface, _LineTurn()).held())
        yield
