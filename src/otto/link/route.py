"""Which netdev reaches an address on a host, and where a link end with no interface lands.

:func:`route_device` is the one route lookup of the package: it asks a host
``ip route get`` and reads the device it names. :func:`resolve_unnamed_end`
is the live half of "which interface" for a link end whose host declares
none. It asks the end's host which netdev reaches the other end, and refuses
with one sentence (:func:`declare_interfaces_refusal`) whenever the host
cannot answer. It never picks.
"""

from dataclasses import dataclass
from ipaddress import IPv4Address, ip_address
from typing import Any

from typing_extensions import final

from .hostio import LinkCommandFailedError, LinkHostUnreachableError, exec_read
from .model import Link
from .placement import (
    FlowDirection,
    far_end,
    is_netem_capable,
    lab_host,
    origin_end,
    route_dev,
)

LOOPBACK_NETDEV = "lo"
"""The netdev a route to one of the host's own addresses leaves by."""


def route_get_command(destination: str) -> str:
    """Return ``ip route get <destination>``, the one spelling of the lookup."""
    return f"ip route get {destination}"


async def route_device(host: Any, destination: str) -> str | None:
    """Return the netdev ``ip route get`` names on *host*, or ``None`` when the lookup failed.

    ``None`` means the command ran and named no single device. A host that
    does not answer raises :class:`~otto.link.hostio.LinkHostUnreachableError`,
    which is a different outcome and is never folded into ``None``.
    """
    try:
        result = await exec_read(host, route_get_command(destination))
    except LinkCommandFailedError:
        return None
    return route_dev(result.output)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class EndResolution:
    """Where a link end with no interface lands, or why otto cannot say."""

    netdev: str | None
    """The netdev the route names, or ``None`` when otto refuses."""
    refusal: str | None
    """Why otto cannot place the end, or ``None`` when it can."""
    destination: str | None
    """The address the lookup asked for, for the report."""


def declare_interfaces_refusal(host_id: str, reason: str) -> str:
    """Return the sentence refusing a link end on *host_id*, which declares no interface."""
    return f"'{host_id}' declares no interface and {reason}; declare interfaces on '{host_id}'"


def _refused(host_id: str, reason: str, destination: str | None = None) -> EndResolution:
    return EndResolution(
        netdev=None,
        refusal=declare_interfaces_refusal(host_id, reason),
        destination=destination,
    )


async def _session_address(lab: Any, host_id: str) -> str | None:
    """Return the IPv4 address otto's session on *host_id* arrives at, or ``None``.

    The host is asked only when the lab holds it in scope and marks it
    ``netem_capable``. A host without ``session_ends``, or whose answer is
    not a routable IPv4 literal, gives ``None``. A host that does not answer
    raises :class:`~otto.link.hostio.LinkHostUnreachableError`.
    """
    try:
        host = lab_host(lab, host_id)
    except ValueError:
        return None
    session_ends = getattr(host, "session_ends", None)
    if not is_netem_capable(host) or session_ends is None:
        return None
    try:
        ends = await session_ends()
    except (RuntimeError, OSError) as e:
        raise LinkHostUnreachableError(
            f"host {host_id!r} unreachable asking where otto's session arrives: {e!r}"
        ) from e
    address = getattr(ends, "server_address", None) if ends is not None else None
    return address if address is not None and _routable_ipv4(address) else None


def _routable_ipv4(address: str) -> bool:
    """Whether *address* is an IPv4 literal outside the loopback range."""
    try:
        parsed = IPv4Address(address)
    except ValueError:
        return False
    return not parsed.is_loopback


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class RouteTarget:
    """The address a link end's lookup asks for, from lab data alone."""

    destination: str | None
    """The far end's IPv4 address, or ``None`` when it is not known yet."""
    refusal: str | None
    """Why no address can be asked for, or ``None``.

    With both ``None`` the far end is port-forwarded or has no ``ip``, so the
    address is the one otto's session on the far host arrives at."""


def route_target(link: Link, direction: FlowDirection) -> RouteTarget:
    """Return what *direction*'s origin is asked the route to, decided from *link* alone.

    The far end's ``ip`` when it is an IPv4 literal outside loopback. A
    hostname or an IPv6 address is refused. A loopback or empty ``ip`` is
    left for the far host's session to answer.
    """
    origin = origin_end(link, direction)
    far = far_end(link, direction)
    if not far.ip:
        return RouteTarget(destination=None, refusal=None)
    try:
        parsed = ip_address(far.ip)
    except ValueError:
        return RouteTarget(
            destination=None,
            refusal=declare_interfaces_refusal(
                origin.host,
                f"otto cannot look up the route to '{far.host}' at {far.ip}: it is a hostname",
            ),
        )
    if parsed.version != 4:  # noqa: PLR2004 — the IP version
        return RouteTarget(
            destination=None,
            refusal=declare_interfaces_refusal(
                origin.host,
                f"the address of '{far.host}', {far.ip}, is IPv6, "
                "which otto does not place by route",
            ),
        )
    if parsed.is_loopback:
        return RouteTarget(destination=None, refusal=None)
    return RouteTarget(destination=far.ip, refusal=None)


async def resolve_unnamed_end(
    lab: Any,
    link: Link,
    direction: FlowDirection,
    *,
    lookups: dict[str, str | None] | None = None,
) -> EndResolution:
    """Return the netdev *direction*'s origin leaves by toward the far end, or a refusal.

    The origin's host declares no interface. The address asked for is
    :func:`route_target`'s. A loopback or empty far ``ip`` (a port-forwarded
    host) is replaced by the address otto's session on the far host arrives
    at. A lookup that names no single device, or names loopback, is refused.
    A host that does not answer raises
    :class:`~otto.link.hostio.LinkHostUnreachableError`.

    *lookups* holds the answers already read in this operation, keyed by
    host and address, so one operation asks each host each address once.
    """
    origin = origin_end(link, direction)
    far = far_end(link, direction)
    target = route_target(link, direction)
    if target.refusal is not None:
        return EndResolution(netdev=None, refusal=target.refusal, destination=None)
    destination = target.destination
    if destination is None:
        destination = await _session_address(lab, far.host)
        if destination is None:
            return _refused(origin.host, f"'{far.host}' has no address otto can route to")
    key = f"{origin.host} {destination}"
    if lookups is not None and key in lookups:
        netdev = lookups[key]
    else:
        netdev = await route_device(lab_host(lab, origin.host), destination)
        if lookups is not None:
            lookups[key] = netdev
    if netdev is None:
        return _refused(
            origin.host,
            f"'{route_get_command(destination)}' gave no device there",
            destination,
        )
    if netdev == LOOPBACK_NETDEV:
        return _refused(
            origin.host,
            f"the route to '{far.host}' at {destination} is loopback",
            destination,
        )
    return EndResolution(netdev=netdev, refusal=None, destination=destination)
