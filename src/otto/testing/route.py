"""The way a behaviour reached a device, named so that two of them can be compared.

A :class:`Route` states every choice between a caller and the shell that ran the
command: the device, the connection, the hosts dialed on the way, the shell found
there, the call, the login and the transfer. :func:`whole_key` names the one
route. :func:`route_key` names only the axes a behaviour can see, so that two
routes which differ in nothing it observes have one key and need one answer.

A route is data: nothing here opens a host or imports a test runner.

Internal for now: only otto's own conformance suite uses this module, its names are not
exported by :mod:`otto.testing`, and an axis or the spelling of a key may still change.
"""

from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from typing_extensions import final

AXES: tuple[str, ...] = (
    "specimen",
    "profile",
    "host_class",
    "connection",
    "path",
    "command_frame",
    "landing",
    "entry",
    "login",
    "terminal",
    "transfer",
)
"""Every axis of a route, in the order a key names them."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Route:
    """One whole way of reaching one device: a value for each of :data:`AXES`.

    An axis that has no value on a device says so (``none``) rather than being
    left empty: an empty value cannot be told from one nobody filled in.
    """

    specimen: str
    """The device, as ``<element>/<host id>``."""

    profile: str
    """The published group the device belongs to, or ``none``."""

    host_class: str
    """The name of the host class otto builds for it, never a profile of that class."""

    connection: str
    """How the session is carried (``ssh``, ``telnet``, ``console``)."""

    path: tuple[str, ...]
    """The hosts dialed before the device, in order; empty when it is dialed directly.
    A container's is ``("parent", <the specimen that runs it>)``."""

    command_frame: str
    """The registered name of the frame commands are typed in."""

    landing: str
    """The shell the session lands in, as a frame's name, then ``+`` and the declared name of
    the session hook that ran there, if one did."""

    entry: str
    """The call that sent the command (``run``, ``exec``, ``login``), or ``none``."""

    login: str
    """The accounts the login goes through, or ``none``. The first is logged in to
    directly; each later one is ``<proxy>:<account>``, all joined by ``>``."""

    terminal: str
    """The terminal the call asked for, one of ``unset``, ``on`` and ``off``."""

    transfer: str
    """The transfer backend, or ``none``; ``+login:<account>`` follows where it logs in with
    an account of its own."""

    venue: str
    """Where the measurement is made. It is recorded, and is no axis, so no key holds it."""


def route_key(route: Route, observes: AbstractSet[str]) -> str:
    """Return the key of *route* over the axes in *observes*: ``axis=value`` pairs joined by ``;``.

    The pairs come in :data:`AXES` order whatever the order of *observes*. ``%``,
    ``;``, ``=`` and ``>`` inside a value are percent-encoded, so no value can
    read as another axis; the hosts of a path are encoded one by one and joined
    by ``>``.

    Raises:
        ValueError: *observes* names something that is not an axis.
    """
    unknown = sorted(observes - set(AXES))
    if unknown:
        raise ValueError(f"no axis of a route: {unknown}; the axes are {list(AXES)}")
    return ";".join(f"{axis}={_spelled(route, axis)}" for axis in AXES if axis in observes)


def whole_key(route: Route) -> str:
    """Return the key of *route* over every axis: the identity of the one route."""
    return route_key(route, frozenset(AXES))


def _spelled(route: Route, axis: str) -> str:
    """Return the value of *axis* as a key holds it."""
    if axis == "path":
        return ">".join(_encoded(hop) for hop in route.path)
    return _encoded(getattr(route, axis))


def _encoded(value: str) -> str:
    """Return *value* with the characters a key is built from percent-encoded, ``%`` first."""
    for char in "%;=>":
        value = value.replace(char, f"%{ord(char):02X}")
    return value
