"""Which traffic an interface must keep unimpaired so otto keeps its hosts.

otto depends on connections into and out of a host: its own session, the
login a later repair would use, and the connections a host makes or answers
for the hosts behind it. Each is a leg. :func:`protected_traffic` lists the
legs of one host, reads the host's addresses, devices and routes, and judges
for one interface which legs it carries. The rule is "when in doubt, guard":
a leg is protected on an interface unless otto can show it leaves by another
one. The answer is a :class:`~otto.link.params.Guard` naming the ports to keep
unimpaired, ``None`` when the interface carries no leg, or a refusal when no
guard can be trusted.

The legs come from the rule otto connects by,
:meth:`~otto.host.remote_host.RemoteHost.session_dials`, walked over the whole
lab. The hosts are duck typed: a host without the session methods has no
session evidence and no dials.
"""

import enum
from dataclasses import dataclass, field, replace
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import final

from ..host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from ..host.shell_quote import shell_operand
from .hostio import LinkCommandFailedError, exec_read, whole_listing
from .model import Way
from .params import Guard
from .placement import (
    ADDR_SHOW_COMMAND,
    LINK_SHOW_COMMAND,
    LinkInfo,
    device_named,
    ensure_addresses_readable,
    missing_from,
    parse_ip6_addr,
    parse_ip_addr,
    parse_ip_link,
    stacked_below,
)
from .receive import parsing_answer
from .route import route_device

if TYPE_CHECKING:
    from ipaddress import IPv4Interface, IPv6Interface

    from ..host.connections import SessionEnds
    from .site import Site


class LegKind(enum.Enum):
    """What a leg is, in the order legs are judged."""

    SESSION = "session"
    """otto's own session on the host."""
    DEFAULT_TERM = "default-term"
    """The host's default login, when the session runs under another term."""
    HOP_LISTENER = "hop-listener"
    """The host's ssh listener, which another host's hop chain dials."""
    CONSOLE_LISTENER = "console-listener"
    """A console port the host serves to a host that dials it directly."""
    DIALS_HOST = "dials-host"
    """A connection the host opens to the next host of a chain."""
    DIALS_CONSOLE = "dials-console"
    """A connection the host opens to a console server's console port."""


_KIND_ORDER = {kind: index for index, kind in enumerate(LegKind)}
_LISTENERS = frozenset(
    {LegKind.SESSION, LegKind.DEFAULT_TERM, LegKind.HOP_LISTENER, LegKind.CONSOLE_LISTENER}
)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ManagementAddress:
    """Where otto's session arrives on a host, as the host sees it."""

    address: str
    """The server address of the session."""
    port: int | None
    """The server port, or ``None`` when the lab cannot say."""
    client: str | None
    """The client address the session reported, or ``None``."""
    source: Literal["session", "lab"]
    """``"session"`` when the term reported it, ``"lab"`` when it is the lab's ``ip``."""

    def describe(self) -> str:
        """Return the address, its port when known, and where otto learned it."""
        where = "from the session" if self.source == "session" else "from the lab's ip"
        at = f"{self.address}:{self.port}" if self.port is not None else self.address
        return f"{at} ({where})"


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Leg:
    """One connection otto depends on, as seen at one host."""

    kind: LegKind
    seen_at: str
    """The id of the host the leg is seen at."""
    peer: str | None
    """The id of the lab host at the other end, when there is one."""
    address: str | None
    """The server address for a listener, the destination for a dial."""
    family: Literal[4, 6] | None
    """4 or 6 when the address is a literal, else ``None``."""
    port: int | None
    """The TCP port that applies at this host, or ``None`` when otto cannot tell."""
    field: Literal["source", "destination"]
    """The port field a guard matches on traffic leaving the host."""

    def describe(self) -> str:
        """Return a short phrase naming the leg, for reports and refusals."""
        what = {
            LegKind.SESSION: "otto's session",
            LegKind.DEFAULT_TERM: "the host's default login",
            LegKind.HOP_LISTENER: f"the login otto hops through to reach {self.peer!r}",
            LegKind.CONSOLE_LISTENER: f"the console of {self.peer!r}",
            LegKind.DIALS_HOST: f"otto's path to {self.peer!r}",
            LegKind.DIALS_CONSOLE: f"otto's path to the console server {self.peer!r}",
        }[self.kind]
        return f"{what} (TCP port {self.port})" if self.port is not None else what


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HostFacts:
    """What otto read on a host to judge its legs."""

    addresses4: "dict[str, list[IPv4Interface]]"
    addresses6: "dict[str, list[IPv6Interface]]"
    links: dict[str, LinkInfo]
    routes: dict[str, str | None] = field(default_factory=dict)
    """``"<destination>"`` or ``"<client> from <server>"`` -> the device a route
    leaves by, or ``None`` when the lookup failed."""
    resolved: dict[str, str | None] = field(default_factory=dict)
    """A hostname -> its first IPv4 answer on the host, or ``None``."""


@final
@dataclass(frozen=True, slots=True)
class HostObservation:
    """What otto saw of a host's session, addresses and devices, whichever interface is asked."""

    facts: HostFacts
    """The addresses and the devices. No route is read yet."""
    management: ManagementAddress | None
    """Where otto's session arrives, or ``None`` when nothing tells."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ProtectedTraffic:
    """What one interface of one host must keep unimpaired."""

    host_id: str
    netdev: str
    legs: list[Leg]
    """The legs protected on this interface, in judging order."""
    guard: Guard | None
    """The guard to build, or ``None`` when no leg is protected or the interface is refused."""
    refusal: str | None
    """Why the interface cannot be impaired, or ``None``."""
    management: ManagementAddress | None
    way: Way = Way.OUT
    """The way across the interface that :attr:`guard` is for."""
    links: dict[str, LinkInfo] = field(default_factory=dict, compare=False, repr=False)
    """The host's devices, by which this was judged."""

    def for_way(self, way: Way) -> "ProtectedTraffic":
        """Return the same answer for traffic that crosses the interface the *way* given.

        The connections to keep are the same ones. On what the interface
        receives, their ports are in each other's place.
        """
        if way is self.way:
            return self
        guard = None if self.guard is None else self.guard.received()
        return replace(self, way=way, guard=guard)

    def exempt(self) -> list[str]:
        """Return the traffic the guard keeps unimpaired, one line each, or ``[]``."""
        return self.guard.describe() if self.guard is not None else []


def _family(address: str | None) -> Literal[4, 6] | None:
    """Return 4 or 6 for an address literal, ``None`` for a hostname or nothing."""
    if address is None or "%" in address:
        return None  # a scoped address may carry any text after the "%": never a literal here
    try:
        parsed = ip_address(address)
    except ValueError:
        return None
    return 6 if isinstance(parsed, IPv6Address) else 4


def on_host(address: str, facts: HostFacts) -> list[str]:
    """Return the devices *address* sits on, IPv4 or IPv6: none, one or several."""
    try:
        parsed = ip_address(address)
    except ValueError:
        return []
    tables: dict[str, list[Any]] = facts.addresses4 if parsed.version == 4 else facts.addresses6  # noqa: PLR2004 — the IP version
    return [dev for dev, addrs in tables.items() if any(a.ip == parsed for a in addrs)]


def management_address(
    host: Any, facts: HostFacts, session: "SessionEnds | None"
) -> ManagementAddress | None:
    """Return where otto's session arrives on *host*, or ``None`` when otto cannot tell.

    The ends the term reported win: they are right behind NAT, a port forward
    and a hop. Without them, the lab's ``ip`` is used when it is an IPv4
    address found on the host, with the port the lab gives for the host's
    term. A host on the ``console`` term has no network session.
    """
    if getattr(host, "term", None) == "console":
        return None
    if session is not None:
        return ManagementAddress(
            address=session.server_address,
            port=session.server_port,
            client=session.client_address,
            source="session",
        )
    ip = getattr(host, "ip", "") or ""
    try:
        IPv4Address(ip)
    except ValueError:
        return None
    if not on_host(ip, facts):
        return None
    dial_port = getattr(host, "dial_port", None)
    port = dial_port() if dial_port is not None else None
    return ManagementAddress(address=ip, port=port, client=None, source="lab")


def _dials_of(host: Any) -> list[Any]:
    """Return *host*'s session dials, or ``[]`` when it has none or otto cannot reach it.

    A host whose hops form a cycle, or whose console server is not in the
    lab, cannot be reached by otto at all, so nothing otto does depends on it.
    """
    session_dials = getattr(host, "session_dials", None)
    if session_dials is None:
        return []
    try:
        return list(session_dials())
    except (ValueError, KeyError, ConnectionError):
        return []


def enumerate_legs(
    lab: Any | None,
    host: Any,
    management: ManagementAddress | None,
    *,
    lab_ip_on_host: bool,
) -> list[Leg]:
    """Return every leg otto depends on at *host*, in judging order.

    otto's own session is a leg unless the host is on the ``console`` term;
    with no *management* address its address and port are unknown. With a
    lab, every host of the whole lab is walked (past any project scope) and
    each connection of its session that *host* dials or answers is a leg. A
    host running under a term other than its lab entry's adds the lab term's
    login. A port the lab names for one of the host's listeners is trusted
    only when *lab_ip_on_host*: the lab's ``ip`` for the host is one of the
    host's own addresses, so nothing translates it. Legs with the same port field, port and address
    are one leg.

    A host built outside a lab (*lab* ``None``) has only its session leg.
    """
    host_id = getattr(host, "id", "")
    term = getattr(host, "term", None)
    legs: list[Leg] = []
    if term != "console":
        address = management.address if management is not None else None
        legs.append(
            Leg(
                kind=LegKind.SESSION,
                seen_at=host_id,
                peer=None,
                address=address,
                family=_family(address),
                port=management.port if management is not None else None,
                field="source",
            )
        )
    if lab is None:
        return legs
    from ..lab_view import whole_lab

    hosts = whole_lab(lab).hosts
    ip = getattr(host, "ip", "") or ""
    trusted = lab_ip_on_host
    entry = hosts.get(host_id)
    lab_term = getattr(entry, "term", None)
    dial_port = getattr(entry, "dial_port", None)
    if lab_term not in (None, term, "console") and dial_port is not None:
        legs.append(
            Leg(
                kind=LegKind.DEFAULT_TERM,
                seen_at=host_id,
                peer=None,
                address=ip,
                family=_family(ip),
                port=dial_port(lab_term) if trusted else None,
                field="source",
            )
        )
    for other_id, other in hosts.items():
        if other_id in (host_id, BUILTIN_LOCAL_HOST_ID):
            continue
        for dial in _dials_of(other):
            leg = _dial_leg(dial, host_id, other_id, term=term, trusted=trusted)
            if leg is not None:
                legs.append(leg)
    return _collapse(legs)


def _dial_leg(
    dial: Any, host_id: str, owner: str, *, term: str | None, trusted: bool
) -> Leg | None:
    """Return the leg *dial*, made for host *owner*, puts on *host_id*, or ``None``."""
    if dial.dialer == host_id:
        return Leg(
            kind=LegKind.DIALS_CONSOLE if dial.kind == "console" else LegKind.DIALS_HOST,
            seen_at=host_id,
            peer=dial.host_id,
            address=dial.address,
            family=_family(dial.address),
            port=dial.port,
            field="destination",
        )
    if dial.host_id != host_id:
        return None
    if dial.kind != "console" and term == "ssh":
        return None  # the session's own listener: its observed port is the answer
    return Leg(
        kind=LegKind.CONSOLE_LISTENER if dial.kind == "console" else LegKind.HOP_LISTENER,
        seen_at=host_id,
        peer=owner,
        address=dial.address,
        family=_family(dial.address),
        port=dial.port if trusted else None,
        field="source",
    )


def _collapse(legs: list[Leg]) -> list[Leg]:
    """Order *legs* by kind then port, keeping the first of each port field, port and address."""
    ordered = sorted(
        legs, key=lambda leg: (_KIND_ORDER[leg.kind], -1 if leg.port is None else leg.port)
    )
    seen: set[str] = set()
    kept: list[Leg] = []
    for leg in ordered:
        key = f"{leg.field} {leg.port} {leg.address}"
        if key not in seen:
            seen.add(key)
            kept.append(leg)
    return kept


def _reply_key(client: str, server: str) -> str:
    return f"{client} from {server}"


async def _resolve(host: Any, name: str) -> str | None:
    """Return the IPv4 address *name* resolves to on *host*, or ``None`` when otto cannot be sure.

    Every answer is read, not only the IPv4 ones: the connection is opened to
    the name, so a name that also has an IPv6 answer may be reached over
    IPv6, which a guard cannot exempt. Such a name gives ``None``, and so
    does a name with no answer, and the leg's address family is then unknown.
    """
    try:
        result = await exec_read(host, f"getent ahosts {shell_operand(name)}")
    except LinkCommandFailedError:
        return None
    answers = [line.split()[0] for line in result.output.splitlines() if line.split()]
    if not answers or any(_family(answer) != 4 for answer in answers):  # noqa: PLR2004 — the IP version
        return None
    return answers[0]


async def gather_host_facts(
    host: Any, legs: list[Leg], management: ManagementAddress | None, *, known: HostFacts
) -> HostFacts:
    """Return *known* with the routes and names *legs* need read on *host*.

    *known* holds the host's address and device tables, already read. A
    listener leg needs the route back to the session's client from its
    address, when the session reported the client. A dial leg needs the
    route to its destination; a destination given as a hostname is resolved
    on the host first. Every read is unprivileged, and a lookup that fails is
    recorded as ``None``.
    """
    routes = dict(known.routes)
    resolved = dict(known.resolved)
    client = management.client if management is not None else None
    for leg in legs:
        if leg.address is None:
            continue
        if leg.kind in _LISTENERS:
            if client is None or _family(client) is None or _family(leg.address) is None:
                continue  # no literal pair to ask about: the leg then counts as using every device
            key = _reply_key(client, leg.address)
            if key not in routes:
                routes[key] = await route_device(host, key)
            continue
        destination: str | None = leg.address
        if _family(leg.address) is None:
            if leg.address not in resolved:
                resolved[leg.address] = await _resolve(host, leg.address)
            destination = resolved[leg.address]
        if destination is not None and destination not in routes:
            routes[destination] = await route_device(host, destination)
    return replace(known, routes=routes, resolved=resolved)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class _Carriers:
    """The devices a leg is known to leave or arrive by, and whether that is all of them."""

    devices: list[str]
    """Every device otto knows the leg uses."""

    complete: bool
    """False when a lookup failed, so the leg may use any other device as well."""


def _carriers(leg: Leg, facts: HostFacts, management: ManagementAddress | None) -> _Carriers:
    if leg.address is None:
        return _Carriers(devices=[], complete=False)
    if leg.kind in _LISTENERS:
        devices = on_host(leg.address, facts)
        if not devices:
            return _Carriers(devices=[], complete=False)
        client = management.client if management is not None else None
        if client is None:
            return _Carriers(devices=devices, complete=True)
        reply = facts.routes.get(_reply_key(client, leg.address))
        if reply is None:
            return _Carriers(devices=devices, complete=False)
        return _Carriers(devices=[*devices, reply], complete=True)
    destination = leg.address if _family(leg.address) is not None else None
    destination = destination or facts.resolved.get(leg.address)
    routed = facts.routes.get(destination) if destination is not None else None
    if routed is None:
        return _Carriers(devices=[], complete=False)
    return _Carriers(devices=[routed], complete=True)


def _leg_family(leg: Leg, facts: HostFacts) -> Literal[4, 6] | None:
    if leg.family is not None:
        return leg.family
    if leg.address is not None and facts.resolved.get(leg.address) is not None:
        return 4
    return None


def judge(
    host_id: str,
    netdev: str,
    legs: list[Leg],
    facts: HostFacts,
    management: ManagementAddress | None,
) -> ProtectedTraffic:
    """Return what *netdev* on *host_id* must keep unimpaired, from *legs* and *facts*.

    A leg is protected on *netdev* unless otto can show it does not use it:
    each device the leg's address sits on, and the route it leaves by, is
    another device not stacked with *netdev*. A lookup that failed counts as
    using it. A protected leg that is IPv6, whose family, port or session
    address otto cannot tell, or that a device stacked above *netdev* carries,
    refuses the interface. So does one whose device is not in the host's list of
    them: nothing shows then what is beneath it. The first refusal in leg order wins.
    *netdev* may be another name of the device (:func:`~otto.link.placement.device_named`).
    """
    device = device_named(netdev, facts.links)
    protected: list[Leg] = []
    for leg in legs:
        carriers = _carriers(leg, facts, management)
        known = carriers.devices
        upper = next((d for d in known if stacked_below(device, d, facts.links)), None)
        # A device above the leg's own (a VLAN on it) does not carry the leg:
        # only the leg's device and the devices beneath it do.
        uses = device in known
        missing = missing_from([*known, device], facts.links) if known else None
        if carriers.complete and upper is None and missing is None and not uses:
            continue
        protected.append(leg)
        refusal = _refusal(host_id, netdev, leg, facts, upper=upper, missing=missing)
        if refusal is not None:
            return ProtectedTraffic(
                host_id=host_id,
                netdev=netdev,
                legs=protected,
                guard=None,
                refusal=refusal,
                management=management,
                links=facts.links,
            )
    guard = None
    if protected:
        guard = Guard(
            source_ports=frozenset(
                leg.port for leg in protected if leg.field == "source" and leg.port is not None
            ),
            destination_ports=frozenset(
                leg.port for leg in protected if leg.field == "destination" and leg.port is not None
            ),
        )
    return ProtectedTraffic(
        host_id=host_id,
        netdev=netdev,
        legs=protected,
        guard=guard,
        refusal=None,
        management=management,
        links=facts.links,
    )


def _refusal(
    host_id: str,
    netdev: str,
    leg: Leg,
    facts: HostFacts,
    *,
    upper: str | None,
    missing: str | None,
) -> str | None:
    """Return why protected *leg* refuses *netdev*, or ``None`` when a guard can keep it."""
    head = f"refusing to impair {netdev!r} on {host_id!r}"
    if leg.kind is LegKind.SESSION and leg.address is None:
        return (
            f"{head}: otto cannot tell which address its own session arrives on, so it "
            'cannot guard it; give the host\'s "ip" as an IPv4 address'
        )
    family = _leg_family(leg, facts)
    if family == 6:  # noqa: PLR2004 — the IP version
        return f"{head}: {leg.describe()} arrives over IPv6, which the guard cannot exempt"
    unknown = "the address family" if family is None else "the port" if leg.port is None else None
    if unknown is not None:
        return f"{head}: otto cannot tell {unknown} of {leg.describe()}, so it cannot guard it"
    if upper is not None:
        return (
            f"{head}: it is a lower device of {upper!r}, which carries {leg.describe()}; "
            "a guard cannot be trusted beneath it"
        )
    if missing is not None:
        return (
            f"{head}: the list of its devices lacks {missing!r}, so otto cannot tell "
            f"whether {netdev!r} carries {leg.describe()}"
        )
    return None


async def observe_host(
    host: Any, *, addr_output: str | None = None, complete: bool = False
) -> HostObservation:
    """Ask *host*'s term where otto's session arrives, and read its addresses and devices.

    *addr_output* is the ``ip -o addr show`` text a caller already holds. With
    *complete* an answer that was cut off is a failed read. Without it, what is
    not in the answer is not there, and an interface under the session's own
    could pass for one that does not carry it. One that the kernel interrupted
    is asked for again, and is a failed read in both cases if it never gets whole.

    Raises:
        LinkCommandFailedError: a read failed, or was not *complete*.
        LinkHostUnreachableError: the host did not answer.
    """
    session_ends = getattr(host, "session_ends", None)
    session = await session_ends() if session_ends is not None else None
    addresses = (
        addr_output
        if addr_output is not None
        else (await whole_listing(host, ADDR_SHOW_COMMAND, exec_read)).output
    )
    link_output = (await whole_listing(host, LINK_SHOW_COMMAND, exec_read)).output
    with parsing_answer(host, ADDR_SHOW_COMMAND, strict=complete):
        if complete:
            ensure_addresses_readable(addresses)
        addresses4, addresses6 = parse_ip_addr(addresses), parse_ip6_addr(addresses)
    with parsing_answer(host, LINK_SHOW_COMMAND, strict=complete):
        links = parse_ip_link(link_output, strict=complete)
    known = HostFacts(addresses4=addresses4, addresses6=addresses6, links=links)
    return HostObservation(known, management_address(host, known, session))


async def protection_on(
    lab: Any | None, host: Any, netdev: str, seen: HostObservation
) -> ProtectedTraffic:
    """Return what *netdev* must keep unimpaired of what it sends, from what was *seen* of *host*.

    It lists the legs otto depends on there (:func:`enumerate_legs`), reads the
    routes they need, and judges *netdev* (:func:`judge`). For what *netdev*
    receives, the caller turns the answer with :meth:`ProtectedTraffic.for_way`.
    """
    lab_ip = getattr(host, "ip", "") or ""
    legs = enumerate_legs(
        lab,
        host,
        seen.management,
        lab_ip_on_host=_family(lab_ip) == 4 and bool(on_host(lab_ip, seen.facts)),  # noqa: PLR2004 — the IP version
    )
    facts = await gather_host_facts(host, legs, seen.management, known=seen.facts)
    return judge(getattr(host, "id", ""), netdev, legs, facts, seen.management)


async def protected_traffic(
    lab: Any | None,
    host: Any,
    netdev: str,
    *,
    addr_output: str | None = None,
    complete: bool = False,
) -> ProtectedTraffic:
    """Return what *netdev* on *host* must keep unimpaired so otto keeps its hosts.

    The one answer to that question: :func:`observe_host` reads the host, or takes
    *addr_output* for its addresses, and :func:`protection_on` judges *netdev*.
    Every read is unprivileged. *lab* ``None`` is a host built outside a lab:
    only its own session is protected. *complete* is :func:`observe_host`'s.
    """
    seen = await observe_host(host, addr_output=addr_output, complete=complete)
    return await protection_on(lab, host, netdev, seen)


async def protected_now(lab: Any | None, host: Any, site: "Site") -> ProtectedTraffic:
    """Return what *site* of *host* must keep unimpaired by now, from a read that was not cut off.

    It is for whoever impairs an interface again that was judged earlier: otto's
    login can have come to it since.
    """
    sent = await protected_traffic(lab, host, site.netdev, complete=True)
    return sent.for_way(site.way)
