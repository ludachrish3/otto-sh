"""What a venue knows of the way to a host it built, read off that host and its lab entry.

The half of a route (``tests/conformance/_route.py``) that a cell does not say
itself: the host's id and class, the hosts dialed on the way, the frames, and the
accounts it logs in as. Every fact is read from a host otto built from data, and
nothing here opens one.
"""

from typing import Any

from otto.host.command_frame import frame_or_default
from otto.host.os_profile import build_os_profile
from otto.host.remote_host import RemoteHost
from tests.conformance._entry import (
    declared_chains,
    family_of,
    login_chain,
    login_on,
    switches_from,
    transfer_login_on,
)
from tests.conformance._resolved import RouteFacts

DEFAULT_FRAME = frame_or_default(None).type_name
"""The frame of a host that declares none: a local host's and a container's."""


def host_route_facts(
    host: RemoteHost, entry: "dict[str, Any]", *, venue: str, term: str, transfer: str
) -> RouteFacts:
    """The route facts of *host*, which *venue* built from *entry* for *term*.

    A host with a hop or a console server is asked inside a context whose lab holds
    them: the path is the one the host itself dials for its term
    (:meth:`~otto.host.remote_host.RemoteHost.session_dials`).
    """
    login = login_on(entry, term, family=family_of(host))
    frame = frame_or_default(host.command_frame)
    return RouteFacts(
        venue=venue,
        host_id=host.id,
        host_class=build_os_profile(name=host.os_type).base,
        path=tuple(dial.host_id for dial in host.session_dials() if dial.host_id != host.id),
        command_frame=frame.type_name,
        landing_frame=(host.landing_frame or frame).type_name,
        login_chain=None if login is None else login_chain(entry, login, term),
        declared_chains=declared_chains(entry, term),
        switches={} if login is None else switches_from(entry, login, term),
        transfer_login=transfer_login_on(entry, transfer),
    )
