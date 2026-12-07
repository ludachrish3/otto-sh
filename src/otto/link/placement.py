"""Impairment placements: where one direction's qdisc lands (spec §4/§9).

A placement is ``(host, netdev, direction)``. Two resolvers map a link to
placements — endpoint mode and in-path (middlebox) mode — plus the two
mandatory refusals: never a management interface, never a link with the local
host as an endpoint.
"""

import enum
from collections.abc import Collection
from dataclasses import dataclass
from ipaddress import IPv4Interface, IPv6Interface, ip_address, ip_interface
from typing import Any

from typing_extensions import final

from ..host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from .model import Link, LinkEndpoint

# `ip -o addr show` field count for an addressed line: index, netdev, "inet", cidr, ...
_MIN_ADDR_FIELDS = 4

ADDR_SHOW_COMMAND = "ip -o addr show"
"""The read of a host's address table, one line per address."""

LINK_SHOW_COMMAND = "ip -o link show"
"""The read of a host's devices, one line per device."""


class FlowDirection(enum.Enum):
    """One direction of a link's traffic, in endpoint order."""

    A_TO_B = "a->b"
    B_TO_A = "b->a"


BOTH_DIRECTIONS = frozenset(FlowDirection)
"""Every direction — what a bare ``impair``/``repair``/``list`` asks for."""


@final
@dataclass(frozen=True, slots=True)
class Placement:
    """Where one direction's impairment lands: a netdev on a host."""

    host_id: str
    netdev: str
    direction: FlowDirection


def parse_ip_addr(output: str) -> dict[str, list[IPv4Interface]]:
    """Parse ``ip -o addr show`` output into netdev -> addressed interfaces."""
    table: dict[str, list[IPv4Interface]] = {}
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= _MIN_ADDR_FIELDS and fields[2] == "inet":
            table.setdefault(fields[1], []).append(
                ip_interface(fields[3])  # ty: ignore[invalid-argument-type]
            )
    return table


def parse_ip6_addr(output: str) -> dict[str, list[IPv6Interface]]:
    """Parse the ``inet6`` lines of ``ip -o addr show`` output into netdev -> interfaces.

    The IPv6 twin of :func:`parse_ip_addr`, which reads only the IPv4 lines.
    """
    table: dict[str, list[IPv6Interface]] = {}
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= _MIN_ADDR_FIELDS and fields[2] == "inet6":
            table.setdefault(fields[1], []).append(IPv6Interface(fields[3]))
    return table


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LinkInfo:
    """One device of ``ip -o link show``: what it is stacked on, and its queue length."""

    name: str
    """The device's name, without the ``@lower`` suffix."""
    lower: str | None
    """The device it sits on, ``eth0`` for ``eth0.100@eth0``, or ``None``."""
    master: str | None
    """The bond or bridge it is enslaved to, or ``None``."""
    qlen: int
    """Its transmit queue length, or 0 when the line names none."""


def parse_ip_link(output: str) -> dict[str, LinkInfo]:
    """Parse ``ip -o link show`` output into device name -> :class:`LinkInfo`.

    ``-o`` joins a device's lines with a backslash, which can touch the
    ``qlen`` value, so only the text before the first backslash is read.
    """
    links: dict[str, LinkInfo] = {}
    for line in output.splitlines():
        fields = line.split("\\", 1)[0].split()
        if len(fields) < 2:  # noqa: PLR2004 — index and name
            continue
        name, _, lower = fields[1].rstrip(":").partition("@")
        links[name] = LinkInfo(
            name=name,
            lower=lower if lower and lower != "NONE" else None,
            master=_token_after(fields, "master"),
            qlen=int(_token_after(fields, "qlen") or 0),
        )
    return links


def _token_after(fields: list[str], key: str) -> str | None:
    """Return the field after *key* in *fields*, or ``None`` when *key* is absent or last."""
    return fields[fields.index(key) + 1] if key in fields[:-1] else None


def stacked_below(netdev: str, upper: str, links: dict[str, LinkInfo]) -> bool:
    """Whether *netdev* lies beneath *upper*, so traffic on *upper* also crosses it.

    True when *netdev* is, directly or through other devices, the lower device
    of *upper* (the parent of a VLAN), or is enslaved to *upper* or to a device
    beneath it (a bond slave, a bridge port). A device is not beneath itself.
    """
    below: set[str] = set()
    pending = [upper]
    while pending:
        current = pending.pop()
        info = links.get(current)
        under = [info.lower] if info is not None and info.lower is not None else []
        under += [name for name, dev in links.items() if dev.master == current]
        for name in under:
            if name not in below and name != upper:
                below.add(name)
                pending.append(name)
    return netdev in below


def route_dev(output: str) -> str | None:
    """Read the device ``ip route get`` names (``… dev <name> …``); ``None`` if it names none."""
    fields = output.split()
    return fields[fields.index("dev") + 1] if "dev" in fields[:-1] else None


def origin_end(link: Link, direction: FlowDirection) -> LinkEndpoint:
    """Return the endpoint *direction*'s traffic leaves from."""
    return link.a if direction is FlowDirection.A_TO_B else link.b


def far_end(link: Link, direction: FlowDirection) -> LinkEndpoint:
    """Return the endpoint *direction*'s traffic travels toward."""
    return link.b if direction is FlowDirection.A_TO_B else link.a


def lab_host(lab: Any, host_id: str) -> Any:
    """Look up *host_id* in *lab*; a miss is a rich :class:`ValueError`.

    A host that is in the lab and outside the run's scope keeps its refusal's
    text, which names the fix; any other miss says the lab does not hold it.
    Endpoints, the in-path middlebox and ``otto link check`` all look their
    hosts up here.
    """
    from ..host.targeting import host_or_value_error

    return host_or_value_error(
        lab, host_id, unknown_message=f"link references host {host_id!r} not in the loaded lab"
    )


def is_netem_capable(host: object) -> bool:
    """Whether otto may impair links through *host*: its ``netem_capable`` field is true.

    The one answer to "may otto send this host an impairment command", asked
    from lab data alone before any command. A host without the field (one
    built outside otto's host classes) is not capable.
    """
    return getattr(host, "netem_capable", False) is True


def not_netem_capable(host: object, *, lab: object) -> str:
    """Return the sentence that refuses to impair *host*, which lacks ``netem_capable``.

    It names the lab the entry is in: the host's own ``source_lab`` when it has
    one, otherwise *lab*'s name. A host with neither was built in Python, so
    the sentence says what to pass instead.
    """
    host_id = getattr(host, "id", "")
    lab_name = getattr(host, "source_lab", "") or getattr(lab, "name", "") or ""
    head = f"host '{host_id}' is not marked netem_capable"
    if lab_name:
        return f"{head}; add \"netem_capable\": true to its entry in lab '{lab_name}'"
    return f"{head}; pass netem_capable=True when building it"


def placement_host_ids(link: Link, directions: Collection[FlowDirection]) -> list[str]:
    """Return the hosts that would carry *link*'s impairment in *directions*, from lab data.

    An in-path link is impaired on its middlebox alone, whatever the
    directions. An endpoint link places each direction on its origin's host,
    ``a->b`` first. Each host is named once.
    """
    if link.impair:
        return [link.impair]
    ids = [
        origin_end(link, d).host
        for d in (FlowDirection.A_TO_B, FlowDirection.B_TO_A)
        if d in directions
    ]
    return list(dict.fromkeys(ids))


def first_unflagged_host(lab: Any, link: Link, directions: Collection[FlowDirection]) -> Any | None:
    """Return the first placement host of *link* without ``netem_capable``, else ``None``.

    Every placement host is looked up first (:func:`lab_host`), so a host the
    lab does not hold, or one outside the run's scope, raises its own
    :class:`ValueError` before any flag is judged: that reason wins, the same
    way from every entry point.
    """
    hosts = [lab_host(lab, host_id) for host_id in placement_host_ids(link, directions)]
    return next((h for h in hosts if not is_netem_capable(h)), None)


class LocalRole(enum.Enum):
    """The part the local host plays in a link: none, an endpoint, or its middlebox."""

    NONE = "none"
    ENDPOINT = "endpoint"
    MIDDLEBOX = "middlebox"


def local_role(link: Link) -> LocalRole:
    """Return the part the local host plays in *link*; an endpoint wins over the middlebox.

    The local host's connectivity to the bed is otto's management path in
    every placement mode, so every refusal of a local link asks this function.
    """
    if BUILTIN_LOCAL_HOST_ID in (link.a.host, link.b.host):
        return LocalRole.ENDPOINT
    if link.impair == BUILTIN_LOCAL_HOST_ID:
        return LocalRole.MIDDLEBOX
    return LocalRole.NONE


def unnamed_origins(link: Link, directions: Collection[FlowDirection]) -> list[FlowDirection]:
    """Return the *directions* whose origin endpoint names no interface, ``a->b`` first.

    Endpoint mode places each direction on its origin endpoint's interface,
    so these are the directions endpoint mode has no placement for.
    """
    return [
        d
        for d in (FlowDirection.A_TO_B, FlowDirection.B_TO_A)
        if d in directions and origin_end(link, d).interface is None
    ]


def ensure_not_local_link(link: Link) -> None:
    """Refuse any link with the local host as an endpoint OR its middlebox (spec §9).

    The local host's connectivity to the bed IS otto's management path, in
    EVERY mode — as an endpoint, or (``link.impair``) as the in-path middlebox
    that would service the impairment on otto's own machine.
    """
    role = local_role(link)
    if role is LocalRole.ENDPOINT:
        raise ValueError(
            f"link {link.id!r} has the local host as an endpoint — otto's own "
            "path to the bed; refusing to impair it in any placement mode"
        )
    if role is LocalRole.MIDDLEBOX:
        raise ValueError(
            f"link {link.id!r} has the local host as its in-path middlebox (impair) — "
            "otto's own path to the bed; refusing to impair it in any placement mode"
        )


def ensure_not_mgmt(
    placement: Placement, addr_table: dict[str, list[IPv4Interface]], mgmt_ip: str
) -> None:
    """Refuse a placement on the netdev carrying the host's management ip (§9).

    Only a POSITIVE match refuses: a mgmt ip invisible in the table (e.g. a
    NAT-fronted host) cannot be on the placement netdev.
    """
    for netdev, addrs in addr_table.items():
        if any(str(a.ip) == mgmt_ip for a in addrs) and netdev == placement.netdev:
            raise ValueError(
                f"refusing to impair {placement.netdev!r} on {placement.host_id!r} — "
                "it is the management interface otto reaches the host through "
                "(self-lockout)"
            )


def ensure_not_hop_transit(
    placement: Placement,
    addr_table: dict[str, list[IPv4Interface]],
    dependent_mgmt_ips: Collection[tuple[str, str]],
) -> None:
    """Refuse a placement whose netdev carries another host's hop/management transit (§9).

    Where :func:`ensure_not_mgmt` protects the placement host's OWN management
    interface, this protects a MIDDLEMAN's forwarding interface. If some lab
    host reaches otto only by hopping THROUGH the placement host, degrading the
    netdev that carries that host's management subnet severs otto → that host —
    a self-lockout one indirection out. *dependent_mgmt_ips* are the
    ``(host_id, mgmt_ip)`` pairs whose hop chain includes this placement's host;
    a positive subnet match on the placement netdev refuses.
    """
    subnets = addr_table.get(placement.netdev, [])
    for dependent_id, mgmt_ip in dependent_mgmt_ips:
        if not mgmt_ip:
            continue
        addr = ip_address(mgmt_ip)
        if any(addr in a.network for a in subnets):
            raise ValueError(
                f"refusing to impair {placement.netdev!r} on {placement.host_id!r} — "
                f"it carries the management path to {dependent_id!r} "
                "(hop transit; self-lockout)"
            )


def flag_refusal(
    lab: Any, link: Link, directions: Collection[FlowDirection] = BOTH_DIRECTIONS
) -> str | None:
    """Return the sentence refusing *link* for a placement host without ``netem_capable``.

    The flag rule of :func:`impairment_refusal` on its own, so a caller can
    tell that refusal by its kind. ``None`` for a local link (that refusal
    comes first) and when a placement host *lab* cannot resolve (the lab's
    own reason wins, at the read).
    """
    if local_role(link) is not LocalRole.NONE:
        return None
    try:
        unflagged = first_unflagged_host(lab, link, directions)
    except ValueError:
        return None
    return None if unflagged is None else not_netem_capable(unflagged, lab=lab)


def impairment_refusal(
    *, lab: Any, link: Link, directions: Collection[FlowDirection] = BOTH_DIRECTIONS
) -> str | None:
    """Why *link* cannot be impaired in *directions*, or ``None`` if it can.

    It words the same predicates the placement resolvers raise on
    (:func:`local_role`, :func:`first_unflagged_host` and
    :func:`unnamed_origins`), so the rule can be ASKED rather than only
    discovered by catching the ValueError — lab data only, no await, no
    host command, so it is callable from a table renderer.

    It exists because "``find_link`` resolves it" and "a command can act on
    it" are different questions, and the gap is not small: EVERY implicit link
    fails here. ``implicit_links`` builds endpoints with no named interface,
    and a hop-less host's edge goes to the local host — so an N-host lab
    resolves at least N ids that no command can act on, whatever it declares.
    Answering that from a docstring cost one wrong turn already; answering it
    from a function means ``otto link list`` can print the reason, and any
    future caller gets the same answer as the placement layer instead of its
    own approximation.

    *directions* is not decoration: :func:`~otto.link.placement.endpoint_placements`
    refuses per
    direction, so a link between one interfaced host and one bare host is
    refused for ``--all`` yet impairable with ``--from`` the interfaced end.
    Dropping the parameter would make this predicate say "never" about a link
    ``impair`` accepts.

    After the local-host rule, every placement host must be marked
    ``netem_capable`` in *lab* (:func:`first_unflagged_host`): the origin of
    each direction asked for, or an in-path link's middlebox alone. The
    reason is then :func:`not_netem_capable`'s sentence. When a placement
    host is one *lab* cannot resolve, the flag gives no verdict here: the
    read that follows raises the lab's own reason for it, which wins over
    the flag.

    In-path links (``link.impair`` set) are judged only on those two rules.
    Their placements come from the middlebox's live address table, so every
    other refusal they face — including the empty-``ip`` endpoint that
    :func:`~otto.link.placement.inpath_placements` rejects — needs data this
    function does not have.
    """
    local = _local_reason(link)
    if local is not None:
        return local
    flagged = flag_refusal(lab, link, directions)
    if flagged is not None:
        return flagged
    return structural_refusal(link=link, directions=directions)


def _local_reason(link: Link) -> str | None:
    """Why *link* is otto's own path to the bed, or ``None``."""
    role = local_role(link)
    if role is LocalRole.ENDPOINT:
        end = link.a if link.a.host == BUILTIN_LOCAL_HOST_ID else link.b
        return f"{end.host!r} is otto's own path to the bed"
    if role is LocalRole.MIDDLEBOX:
        return f"the middlebox {link.impair!r} is otto's own path to the bed"
    return None


def structural_refusal(
    *, link: Link, directions: Collection[FlowDirection] = BOTH_DIRECTIONS
) -> str | None:
    """Return the link-shape half of :func:`impairment_refusal`: local host, unnamed origin.

    Decided from the link alone, with no lab: what makes a link one no
    command can act on whatever its hosts declare. :func:`impairment_refusal`
    asks it after the ``netem_capable`` rule.
    """
    local = _local_reason(link)
    if local is not None:
        return local
    if link.impair:
        return None
    unnamed = unnamed_origins(link, directions)
    if unnamed:
        hosts = ", ".join(repr(origin_end(link, d).host) for d in unnamed)
        return f"{hosts} has no named interface"
    return None


def endpoint_placements(link: Link, directions: Collection[FlowDirection]) -> list[Placement]:
    """Endpoint mode: each direction lands on its ORIGIN endpoint's interface."""
    unnamed = unnamed_origins(link, directions)
    if unnamed:
        raise ValueError(
            f"link {link.id!r}: endpoint {origin_end(link, unnamed[0]).host!r} has no named "
            "interface — not impairable (spec §4)"
        )
    out: list[Placement] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        if direction in directions:
            end = origin_end(link, direction)
            out.append(Placement(end.host, end.interface or "", direction))
    return out


def inpath_placements(
    link: Link,
    impair_host_id: str,
    addr_table: dict[str, list[IPv4Interface]],
    directions: Collection[FlowDirection],
) -> list[Placement]:
    """In-path mode: each direction lands on the middlebox netdev FACING it.

    The facing netdev is the one toward the direction's target endpoint,
    auto-resolved by subnet match (spec §4).
    """
    out: list[Placement] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        if direction not in directions:
            continue
        toward = far_end(link, direction)
        netdev = _facing_netdev(addr_table, toward)
        if netdev is None:
            raise ValueError(
                f"{impair_host_id!r} has no interface on {toward.host!r}'s subnet "
                f"({toward.ip}) — it is not in this link's path"
            )
        out.append(Placement(impair_host_id, netdev, direction))
    return out


def _facing_netdev(
    addr_table: dict[str, list[IPv4Interface]], endpoint: LinkEndpoint
) -> str | None:
    if not endpoint.ip:
        raise ValueError(
            f"endpoint {endpoint.host!r} has an unresolved ip — cannot resolve the "
            "middlebox's facing interface"
        )
    target = ip_address(endpoint.ip)
    for netdev, addrs in addr_table.items():
        if any(target in a.network for a in addrs):
            return netdev
    return None
