"""Impairment placements: where one direction's qdisc lands (spec §4/§9).

A placement is ``(host, netdev, direction)`` and the way across that netdev.
Two resolvers map a link to placements, endpoint mode and in-path (middlebox)
mode, plus the mandatory refusal of a link with the local host as an endpoint
or middlebox. A direction is placed where its origin sends it, or, when only
the other end can be impaired, where that end receives it: :func:`link_ways`
decides. Which traffic a placement's interface must keep unimpaired is decided in
:mod:`otto.link.protect`.
"""

import enum
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Interface, IPv6Interface, ip_address, ip_interface
from typing import Any

from typing_extensions import final

from ..host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from .model import Link, LinkEndpoint, Way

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
    resolved: bool = False
    """True when *netdev* came from a route lookup, not the lab."""
    way: Way = Way.OUT
    """Whether the host sends this direction's traffic on *netdev*, or receives it there."""
    _typed: str = field(default="", compare=False, repr=False)
    """The other name of *netdev* that the lab gave, for messages only."""

    def describe(self) -> str:
        """Return ``host/netdev``, `` (resolved)`` when a route named it, `` (in)`` for received."""
        resolved = " (resolved)" if self.resolved else ""
        return f"{self.host_id}/{self._typed or self.netdev}{resolved}{self.way.mark}"


INTERRUPTED = "Dump was interrupted"
"""What ``tc`` and ``ip`` say when what they list changed under them, so a record may be missing."""


def ensure_not_interrupted(output: str) -> None:
    """Refuse a listing in which ``tc`` or ``ip`` says that it was, with a ``ValueError``.

    They say it on their standard error, which can come in the middle of a line
    of the output, also of an alias that a person wrote.
    """
    if INTERRUPTED in output:
        raise ValueError("the listing was interrupted, so it may lack something")


def _words(text: str) -> list[str]:
    """Return the words of what ``ip`` printed, for every parser of it here.

    Whether an interface carries otto's own session is decided by comparing
    the names that they read. A name may hold a character that ``str.split``
    takes for a blank, such as a no-break space, and has to come out whole.
    """
    return re.findall(r"\S+", text, re.ASCII)


def parse_ip_addr(output: str) -> dict[str, list[IPv4Interface]]:
    """Parse ``ip -o addr show`` output into netdev -> addressed interfaces."""
    table: dict[str, list[IPv4Interface]] = {}
    for line in output.split("\n"):
        fields = _words(line)
        if len(fields) >= _MIN_ADDR_FIELDS and fields[2] == "inet":
            table.setdefault(fields[1], []).append(
                ip_interface(fields[3])  # ty: ignore[invalid-argument-type]
            )
    return table


def ensure_addresses_readable(output: str) -> None:
    """Refuse an ``ip -o addr show`` answer that does not say what is there.

    For a caller that takes an address that is not in *output* for not there.
    :func:`parse_ip_addr` passes over what it cannot read. An older ``ip`` also
    prints a line for each device. That is no address, and has to be a whole
    line of :func:`parse_ip_link`'s.

    Raises:
        ValueError: a line is neither, an address is not whole or its line ends
            before its scope, or there is no address: every host has a loopback.
            Or ``ip`` says that it was interrupted.
    """
    ensure_not_interrupted(output)
    found = False
    for line in output.split("\n"):
        fields = _words(line)
        if not fields:
            continue
        numbered = re.fullmatch(r"[0-9]+:", fields[0]) is not None
        if numbered and len(fields) > 2 and fields[2].startswith("<"):  # noqa: PLR2004 — index, name, flags
            parse_ip_link(line, strict=True)
            continue
        if not numbered or len(fields) < _MIN_ADDR_FIELDS or not _token_after(fields, "scope"):
            raise ValueError(f"cannot read the line {line!r}")
        if fields[2] in ("inet", "inet6"):
            ip_interface(fields[3])
            found = True
    if not found:
        raise ValueError("it lists no address")


def parse_ip6_addr(output: str) -> dict[str, list[IPv6Interface]]:
    """Parse the ``inet6`` lines of ``ip -o addr show`` output into netdev -> interfaces.

    The IPv6 twin of :func:`parse_ip_addr`, which reads only the IPv4 lines.
    """
    table: dict[str, list[IPv6Interface]] = {}
    for line in output.split("\n"):
        fields = _words(line)
        if len(fields) >= _MIN_ADDR_FIELDS and fields[2] == "inet6":
            table.setdefault(fields[1], []).append(IPv6Interface(fields[3]))
    return table


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class LinkInfo:
    """One device of ``ip -o link show``."""

    name: str
    """The device's name, without the ``@lower`` suffix."""
    lower: str | None
    """The device it sits on, ``eth0`` for ``eth0.100@eth0``, or ``None``."""
    master: str | None
    """The bond or bridge it is enslaved to, or ``None``."""
    qlen: int
    """Its transmit queue length, or 0 when the line names none."""
    index: int
    """The number the kernel gave it, which it keeps when it gets a new name."""
    up: bool
    """Whether it is set up. A device that is down loses what is sent to it."""
    address: str | None
    """Its Ethernet address, or ``None``."""
    altnames: tuple[str, ...] = ()
    """Its other names (``altname``). ``ip`` takes them, and ``tc`` one of up to 15 characters."""


def device_named(name: str, links: Mapping[str, LinkInfo]) -> str:
    """Return the device of *links* that *name* is, by its own name or by another one of it.

    A name that no device has comes back as it is, so it is not in *links*. The
    addresses, the routes and the stacked devices of a host have the device's
    own name only. So this is for whoever looks a name of the lab up among them.
    """
    if name in links:
        return name
    named = [device for device, info in links.items() if name in info.altnames]
    return named[0] if len(named) == 1 else name


MAX_NAME = 15
"""How long the own name of an interface can be. ``tc`` cuts a longer one there."""

_NUMBER_RE = re.compile(r"if([+-]?\d+)", re.ASCII)
"""How a name starts that ``tc`` takes for an index when no interface has the name."""


def may_be_a_number(name: str) -> bool:
    """Whether ``tc`` can take *name* for the index of an interface."""
    return _NUMBER_RE.match(name) is not None


def taken_for(name: str, links: Mapping[str, LinkInfo] | None) -> str:
    """Return the device of *links* that a ``tc`` command with *name* acts on, by its own name.

    This is the one answer to whose an expire timer is: an earlier otto wrote
    the name that the lab had into it. ``tc`` cuts the name first. Then it looks for
    a device that has it, as its own name or as another one, which the kernel gives
    out only once. Then it reads ``if3`` as the number 3, whatever follows.

    The cut name comes back when no device is meant. So does a number when *links* is
    ``None``, because then nothing tells whose it is.
    """
    number, cut = _NUMBER_RE.match(name), name[:MAX_NAME]
    if links is None:
        return name if number else cut
    device = device_named(cut, links)
    if device in links or number is None:
        return device
    index = int(number[1]) % 2**32  # tc keeps it in 32 bits
    return next((own for own, info in links.items() if info.index == index), cut)


def parse_ip_link(output: str, *, strict: bool = False) -> dict[str, LinkInfo]:
    """Parse ``ip -o link show`` output into device name -> :class:`LinkInfo`.

    ``-o`` joins a device's lines with a backslash, which can touch the
    ``qlen`` value. The address is on the second of those lines.

    A line that is no device is passed over. With *strict* it is an error, and
    so is one without its whole address, which says whose the device is. So
    is an answer without any device: every host has a loopback. And so are two
    devices of one name: a name may hold an ``@``, which reads as the device below.
    And so is an answer in which ``ip`` says that it was interrupted.

    Raises:
        ValueError: a number in a line is none, or *strict* found one of these.
    """
    if strict:
        ensure_not_interrupted(output)
    links: dict[str, LinkInfo] = {}
    # A name may hold a backslash, and characters at which ``splitlines`` cuts, but no blank.
    # One blank comes after a name, and four after the backslash that joins two lines.
    for line in output.split("\n"):
        head, *rest = _LINE_BREAK_RE.split(line, maxsplit=1)
        fields, tail = _words(head), _words("".join(rest))
        no_device = len(fields) < 2 or not fields[0][:-1].isdigit()  # noqa: PLR2004 — index and name
        if strict and line.strip() and (no_device or not _says_whose(tail)):
            raise ValueError(f"cannot read the line {line!r}")
        if no_device:
            continue
        name, _, lower = fields[1].rstrip(":").partition("@")
        if strict and name in links:
            raise ValueError(f"it lists two devices that read as {name!r}")
        links[name] = LinkInfo(
            name=name,
            lower=lower if lower and lower != "NONE" else None,
            master=_token_after(fields, "master"),
            qlen=int(_token_after(fields, "qlen") or 0),
            index=int(fields[0].rstrip(":")),
            up="UP" in "".join(fields[2:3]).strip("<>").split(","),
            address=_token_after(tail, _ETHER),
            altnames=tuple(_altnames("".join(rest))),
        )
    if strict and not links:
        raise ValueError("it lists no device")
    return links


def names_by_index(output: str) -> dict[int, str]:
    """Return the name of each device in *output* of ``ip -o link show`` by its index.

    Also of a listing that :func:`parse_ip_link` refuses, up to where it was cut off.
    """
    named: dict[int, str] = {}
    for line in output.split("\n"):
        fields = _words(_LINE_BREAK_RE.split(line, maxsplit=1)[0])
        if len(fields) < 2 or not re.fullmatch(r"[0-9]+:", fields[0]):  # noqa: PLR2004 — index and name
            continue
        name, whole, _lower = fields[1].rstrip(":").partition("@")
        if whole or fields[1].endswith(":"):
            named[int(fields[0][:-1])] = name
    return named


def names_listed(output: str) -> list[str]:
    """Return every name, other names too, that a device has in *output* of ``ip -o link show``.

    Also in a listing that :func:`parse_ip_link` refuses, up to where it was cut off.
    """
    names: list[str] = []
    for line in output.split("\n"):
        head, *rest = _LINE_BREAK_RE.split(line, maxsplit=1)
        fields = _words(head)
        if len(fields) < 2 or not re.fullmatch(r"[0-9]+:", fields[0]):  # noqa: PLR2004 — index and name
            continue
        name, whole, _lower = fields[1].rstrip(":").partition("@")
        if whole or fields[1].endswith(":"):
            names.append(name)
        names += _altnames("".join(rest))
    return names


_LINE_BREAK_RE = re.compile(r"\\(?=\s{2}|\s*$)", re.ASCII)
"""What stands for the end of a line in the output of ``ip -o``."""


def _altnames(lines: str) -> list[str]:
    """Return the other names of a device from its *lines* after the first one, one on each."""
    each = (_words(line) for line in _LINE_BREAK_RE.split(lines))
    return [words[1] for words in each if words[:1] == ["altname"] and len(words) == 2]  # noqa: PLR2004 — the word and the name


_ETHER = "link/ether"
_ADDRESS_RE = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


def _says_whose(tail: list[str]) -> bool:
    """Whether *tail*, a device's second line in words, has its kind and an Ethernet's address."""
    kind, address = "".join(tail[:1]), "".join(tail[1:2])
    if kind == _ETHER:
        return _ADDRESS_RE.fullmatch(address) is not None
    return kind.startswith("link/") and not _ETHER.startswith(kind)


def _token_after(fields: list[str], key: str) -> str | None:
    """Return the field after *key* in *fields*, or ``None`` when *key* is absent or last."""
    return fields[fields.index(key) + 1] if key in fields[:-1] else None


def _beneath(upper: str, links: dict[str, LinkInfo]) -> list[str]:
    """Return the devices that carry what *upper* does, as far as *links* names them."""
    below: list[str] = []
    pending = [upper]
    while pending:
        current = pending.pop()
        info = links.get(current)
        under = [info.lower] if info is not None and info.lower is not None else []
        under += [name for name, dev in links.items() if dev.master == current]
        for name in under:
            if name not in below and name != upper:
                below.append(name)
                pending.append(name)
    return below


def stacked_below(netdev: str, upper: str, links: dict[str, LinkInfo]) -> bool:
    """Whether *netdev* lies beneath *upper*, so traffic on *upper* also crosses it.

    True when *netdev* is, directly or through other devices, the lower device
    of *upper* (the parent of a VLAN), or is enslaved to *upper* or to a device
    beneath it (a bond slave, a bridge port). A device is not beneath itself.
    """
    return netdev in _beneath(upper, links)


_ELSEWHERE_RE = re.compile(r"if\d+")
"""What stands for a lower device that is in another network namespace."""


def missing_from(names: list[str], links: dict[str, LinkInfo]) -> str | None:
    """Return the first of *names*, or of the devices beneath them, that *links* lacks.

    With one missing, :func:`stacked_below` can say no for a device that is beneath it.
    A lower device in another network namespace is not one: no list here has it.
    """
    lost = [name for name in names if name not in links]
    beneath = [device for name in names for device in _beneath(name, links)]
    lost += [d for d in beneath if d not in links and not _ELSEWHERE_RE.fullmatch(d)]
    return next(iter(lost), None)


def route_dev(output: str) -> str | None:
    """Read the device ``ip route get`` names (``… dev <name> …``).

    ``None`` when it names none, or more than one (a multipath answer): otto
    never picks one device of several.
    """
    fields = _words(output)
    if fields[:-1].count("dev") != 1:
        return None
    return fields[fields.index("dev") + 1]


def origin_end(link: Link, direction: FlowDirection) -> LinkEndpoint:
    """Return the endpoint *direction*'s traffic leaves from."""
    return link.a if direction is FlowDirection.A_TO_B else link.b


def far_end(link: Link, direction: FlowDirection) -> LinkEndpoint:
    """Return the endpoint *direction*'s traffic travels toward."""
    return link.b if direction is FlowDirection.A_TO_B else link.a


def seen_from_placed(direction: FlowDirection, way: Way) -> FlowDirection:
    """Return the direction that originates at the end *direction* is placed on.

    An end that sends a direction's traffic is its origin. One that receives
    it is the origin of the opposite direction.
    """
    if way is Way.OUT:
        return direction
    return FlowDirection.B_TO_A if direction is FlowDirection.A_TO_B else FlowDirection.A_TO_B


def placed_end(link: Link, direction: FlowDirection, way: Way) -> LinkEndpoint:
    """Return the endpoint whose interface carries *direction*'s impairment."""
    return origin_end(link, seen_from_placed(direction, way))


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


def sending_ways() -> dict[FlowDirection, Way]:
    """Return the ways of a link that places each direction where its origin sends it."""
    return dict.fromkeys(FlowDirection, Way.OUT)


def link_ways(lab: Any, link: Link) -> dict[FlowDirection, Way]:
    """Return which way each of *link*'s directions is impaired at the end it is placed on.

    The one decision about which end of a link carries a direction, from lab
    data alone. Each direction is impaired where its origin sends it. When
    exactly one end is marked ``netem_capable``, that end carries both, and
    the direction it does not send is impaired where it receives it.

    The flag is judged per endpoint, so a link between two interfaces of one
    host is sent at both. An in-path link is sent at its middlebox, and a
    link with the local host is refused elsewhere. When *lab* cannot look an
    end up, otto does not know whether it could be impaired, so nothing is
    moved to the other end.
    """
    ways = sending_ways()
    if link.impair or local_role(link) is not LocalRole.NONE:
        return ways
    try:
        a, b = (is_netem_capable(lab_host(lab, end.host)) for end in (link.a, link.b))
    except ValueError:
        return ways
    if a and not b:
        ways[FlowDirection.B_TO_A] = Way.IN
    elif b and not a:
        ways[FlowDirection.A_TO_B] = Way.IN
    return ways


def placement_host_ids(
    link: Link, directions: Collection[FlowDirection], ways: Mapping[FlowDirection, Way]
) -> list[str]:
    """Return the hosts that would carry *link*'s impairment in *directions*, from lab data.

    An in-path link is impaired on its middlebox alone, whatever the
    directions. An endpoint link places each direction on the host that
    *ways* (:func:`link_ways`) names, ``a->b`` first. Each host is named once.
    """
    if link.impair:
        return [link.impair]
    ids = [
        placed_end(link, d, ways[d]).host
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
    ids = placement_host_ids(link, directions, link_ways(lab, link))
    hosts = [lab_host(lab, host_id) for host_id in ids]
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


def ensure_not_local_link(link: Link, *, advice: str = "") -> None:
    """Refuse any link with the local host as an endpoint OR its middlebox (spec §9).

    The local host's connectivity to the bed IS otto's management path, in
    EVERY mode — as an endpoint, or (``link.impair``) as the in-path middlebox
    that would service the impairment on otto's own machine.

    The refusal ends with *advice*, for a caller that can say what to do
    instead (:func:`~otto.link.manage.advice_on_own_machine`).
    """
    role, more = local_role(link), advice and f"; {advice}"
    if role is LocalRole.ENDPOINT:
        raise ValueError(
            f"link {link.id!r} has the local host as an endpoint — otto's own "
            f"path to the bed; refusing to impair it in any placement mode{more}"
        )
    if role is LocalRole.MIDDLEBOX:
        raise ValueError(
            f"link {link.id!r} has the local host as its in-path middlebox (impair) — "
            f"otto's own path to the bed; refusing to impair it in any placement mode{more}"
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
    (:func:`local_role` and :func:`first_unflagged_host`), so the rule can be
    ASKED rather than only discovered by catching the ValueError. It reads lab
    data only, with no await and no host command, so a table renderer can call it.

    It exists because "``find_link`` resolves it" and "a command can act on
    it" are different questions: a hop-less host's implicit edge goes to the
    local host, so a lab resolves ids that no command can act on, whatever it
    declares. Answering that from a function means ``otto link list`` can
    print the reason, and any future caller gets the same answer as the
    placement layer instead of its own approximation.

    An end that names no interface is not refused here. Its host's one
    declared interface places it, or the route toward the other end does
    (:func:`otto.link.route.resolve_unnamed_end`), and a route that names no
    netdev is refused by the read, which only a host can answer.

    *directions* is not decoration: the ``netem_capable`` rule is judged per
    direction, on the host each direction asked for is placed on. When *lab*
    cannot look one end up, each direction is placed on its origin, and only
    the direction of the end it knows can be impaired.

    After the local-host rule, every placement host must be marked
    ``netem_capable`` in *lab* (:func:`first_unflagged_host`): the hosts
    :func:`link_ways` places the directions on, or an in-path link's
    middlebox alone. A link with one marked end is placed there both ways. The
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
    """Return the link-shape half of :func:`impairment_refusal`: the local host.

    Decided from the link alone, with no lab: what makes a link one no
    command can act on whatever its hosts declare. :func:`impairment_refusal`
    asks it after the ``netem_capable`` rule. An end that names no interface
    is not refused here: its host's interfaces, or the route to the other
    end, place it.
    """
    del directions  # every link shape is judged alike in each direction
    return _local_reason(link)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class EndpointPlan:
    """Endpoint mode from the link alone: the named placements, and the ends left to the host."""

    placements: list[Placement]
    unnamed: list[FlowDirection]
    """Directions whose placed end declares no interface. The live half places them."""
    refused: dict[FlowDirection, str] = field(default_factory=dict)
    """Directions otto cannot place from lab data, each with the sentence saying why."""
    ways: Mapping[FlowDirection, Way] = field(default_factory=sending_ways)
    """The :func:`link_ways` the plan was made with."""


def endpoint_plan(
    link: Link, directions: Collection[FlowDirection], ways: Mapping[FlowDirection, Way]
) -> EndpointPlan:
    """Split *directions* into placements on a named interface and ends that name none.

    Each direction lands on the interface of the end *ways* places it on
    (:func:`placed_end`), ``a->b`` first.
    """
    placements: list[Placement] = []
    unnamed: list[FlowDirection] = []
    for direction in (FlowDirection.A_TO_B, FlowDirection.B_TO_A):
        if direction not in directions:
            continue
        way = ways[direction]
        end = placed_end(link, direction, way)
        if end.interface is None:
            unnamed.append(direction)
        else:
            placements.append(Placement(end.host, end.interface, direction, way=way))
    return EndpointPlan(placements=placements, unnamed=unnamed, ways=ways)


def unnamed_end_error(link: Link, direction: FlowDirection, way: Way = Way.OUT) -> str:
    """Return the sentence a caller that cannot place an unnamed end raises."""
    return (
        f"link {link.id!r}: endpoint {placed_end(link, direction, way).host!r} has no named "
        "interface — not impairable (spec §4)"
    )


def endpoint_placements(link: Link, directions: Collection[FlowDirection]) -> list[Placement]:
    """Endpoint mode from the link alone: each direction lands on its ORIGIN endpoint's interface.

    An origin that names no interface raises: only the lab and the host can
    place it (:func:`otto.link.resolve.lab_endpoint_plan`).
    """
    plan = endpoint_plan(link, directions, sending_ways())
    if plan.unnamed:
        raise ValueError(unnamed_end_error(link, plan.unnamed[0]))
    return plan.placements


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
