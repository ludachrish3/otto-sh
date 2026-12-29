"""What a unix host's own impairment verbs do, on that host alone.

:mod:`otto.link.host_slot` hands this module to :class:`~otto.host.UnixHost`
when a verb first runs. No lab is needed: otto's own marks say what is otto's,
and the host's ``netem_capable`` field says whether otto may look.
"""

import functools
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from typing_extensions import final

from ..errors import InvalidOptionError, OttoError
from ..host.host import is_dry_run
from ..host.remote_host import resolved_lab
from .derive import SeveralInterfacesError, addressing_of_host, declared_interface
from .host_reads import (
    SiteReading,
    is_failed_read,
    is_ottos_tree,
    read_received,
    read_sent,
    unproven_effect,
)
from .host_slot import HostImpairment, HostImpairments, HostImpairReport
from .hostio import (
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
)
from .manage import (
    HOST_WORDS,
    DryRunPlan,
    ensure_can_launch,
    ensure_capable,
    first_failure,
    impairer_for,
    launch_timer,
    preview_impair,
    preview_request,
    unchecked_of_impair,
)
from .options import ImpairRequest
from .params import ImpairmentParams, LinkImpairer, Selector, selector_order
from .placement import is_netem_capable, not_netem_capable
from .protect import HostObservation, ProtectedTraffic, observe_host, on_host, protection_on
from .receive import (
    NOT_CREATED,
    HookKind,
    interface_index,
    own_devices,
    read_links,
    why_not_listed_alone,
    why_reserved,
)
from .roots import Ownership
from .route import LOOPBACK_NETDEV
from .sentinel import ImpairTimer
from .site import HostOwner, Site, SiteRecord, Way, host_repair_line
from .sitecore import SiteChange, SiteView, exempt_of, impair_sites, site_timers, timer_tag
from .timers import scan_timers

_SERVES_NONE = "a device of otto's that serves no interface"
_GUARD_ALONE = "a guard with no impairment behind it"
_NO_MATCH = "an expire timer for which no impairment with otto's mark was found"
_MATCH_UNKNOWN = "an expire timer whose impairment could not be checked"

_USE_UNKNOWN = "whose use could not be determined"
_NOT_RECOGNIZED = "otto does not recognize as its own"
_UNPRINTED = "an impairment with otto's mark, whose parameters could not be read: tc shows none"

_UNLISTED = {
    Way.OUT: "could not say which interfaces send through a tree of otto's",
    Way.IN: "could not list otto's devices for what its interfaces receive",
}


async def impairments(host: Any, *, interface: str | None) -> HostImpairments:
    """Read everything of otto's on *host*, for :meth:`~otto.host.unix_host.UnixHost.impairments`.

    Raises:
        ImpairmentRefusedError: *host* is not marked ``netem_capable``, or its
            impairer does not support being looked for. No command was sent.
        LinkHostUnreachableError: both listings failed, and the first one, of
            what the interfaces send, got no answer.
        LinkCommandFailedError: both listings failed, and the first one did so
            with an answer. Either error has the text of both.
    """
    impairer = _scannable_impairer(host)
    if is_dry_run():
        return HostImpairments(host_id=host.id, interface=interface, dry_run=True)
    found = _Findings(host.id)
    await _read_sites(host, impairer, found)
    # Last, so that a timer that has cleared its impairment since is not reported alone.
    try:
        timers = await scan_timers(host, lambda _timer: True)
    except Exception as e:  # noqa: BLE001 - _failed_read raises a bug again
        why = found.reason(_failed_read(host, e))
        found.unread.append(f"{host.id} could not list its expire timers: {why}")
    else:
        found.add_timers(timers)
    entries = sorted(found.entries.values(), key=_position)
    return HostImpairments(
        host_id=host.id,
        entries=tuple(entry for entry in entries if interface in (None, entry.netdev)),
        interface=interface,
        unread=tuple(found.unread),
    )


def _scannable_impairer(host: Any) -> LinkImpairer:
    """Return *host*'s impairer when otto may look for its trees there, or refuse."""
    if not is_netem_capable(host):
        raise ImpairmentRefusedError(not_netem_capable(host, lab=None))
    impairer = impairer_for(host)
    if not impairer.supports_host_scan:
        raise ImpairmentRefusedError(
            f"otto cannot find the impairments of impairer {host.impairer!r} on host "
            f"{host.id!r}: the impairer does not set supports_host_scan"
        )
    return impairer


async def _read_sites(host: Any, impairer: LinkImpairer, found: "_Findings") -> None:
    """Add what the interfaces of *host* send and receive through to *found*.

    One failed listing leaves the other's answer; two leave nothing to report.
    """
    readings: list[SiteReading] = []
    failed: dict[Way, Exception] = {}
    try:
        readings += await read_sent(host, impairer, host_scan=True)
    except Exception as e:  # noqa: BLE001 - _failed_read raises a bug again
        failed[Way.OUT] = _failed_read(host, e)
    try:
        owned = own_devices(await read_links(host, strict=True))
        readings += await read_received(host, impairer, owned, host_scan=True)
    except Exception as e:  # noqa: BLE001 - _failed_read raises a bug again
        failed[Way.IN] = _failed_read(host, e)
    if len(failed) == len(Way):
        raise first_failure([failed[Way.OUT], failed[Way.IN]])
    for way, why in failed.items():
        found.unlisted.add(way)
        found.unread.append(f"{host.id} {_UNLISTED[way]}: {found.reason(why)}")
    for reading in readings:
        found.add_reading(reading)


def _failed_read(host: Any, error: Exception) -> Exception:
    """Return *error* as an error of otto's own, whatever the host stack raised for a failed read.

    Anything that is no failure of the host is raised again.
    """
    if not is_failed_read(error, host_scan=True):
        raise error
    if isinstance(error, OttoError):
        return error
    failed = LinkCommandFailedError if isinstance(error, RuntimeError) else LinkHostUnreachableError
    named = failed(f"{host.id}: {_text(error)}")
    named.__cause__ = error
    return named


def _text(error: Exception) -> str:
    """Return *error*'s text, or its type when it has none, as a bare timeout has."""
    return str(error) or type(error).__name__


class _Key(NamedTuple):
    """What there is one entry for."""

    netdev: str
    way: Way | None
    selector: Selector | None


@final
@dataclass(slots=True)
class _Findings:
    """What was found on one host so far."""

    host_id: str
    entries: dict[_Key, HostImpairment] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)

    unlisted: set[Way] = field(default_factory=set)
    """The ways whose listing failed, so nothing is known of any interface."""

    hidden: set[Site] = field(default_factory=set)
    """The sites whose own read did not say what is impaired there."""

    def reason(self, error: Exception, where: str = "") -> str:
        """Return *error*'s text in one line, without the names the sentence starts with."""
        text = _text(error).removeprefix(f"{self.host_id}: ")
        return " ".join(text.removeprefix(f"{where} could not be read: ").split())

    def add_reading(self, reading: SiteReading) -> None:
        """Add what one read gave."""
        site = reading.site
        if reading.failure is not None:
            self.hidden.add(site)
            where = site.describe()
            read = where if reading.own is None else f"{self.host_id}/{reading.own.name}"
            self.unread.append(f"{where} could not be read: {self.reason(reading.failure, read)}")
            if reading.own is not None:
                left = f"otto's device {reading.own.name}, {_USE_UNKNOWN}"
                self._add(HostImpairment(netdev=site.netdev, way=site.way, leftover=left))
        elif reading.serves_none:
            self._add(HostImpairment(netdev=site.netdev, way=None, leftover=_SERVES_NONE))
        elif reading.view is not None:
            if unproven_effect(reading.view):
                self.hidden.add(site)
            for entry in _entries_of(site, reading.view):
                self._add(entry)

    def add_timers(self, timers: list[ImpairTimer]) -> None:
        """Mark the impairments that have a timer, and add each timer that has no impairment."""
        for key, entry in self.entries.items():
            if entry.way is None or (entry.params is None and entry.leftover != _UNPRINTED):
                continue
            owns = site_timers(Site(self.host_id, entry.netdev, entry.way), entry.selector)
            if any(owns(timer) for timer in timers):
                self.entries[key] = replace(entry, timer_seen=True)
                timers = [timer for timer in timers if not owns(timer)]
        for key in dict.fromkeys(_Key(t.netdev, t.way, t.selector) for t in timers):
            unknown = key.way in self.unlisted or (
                Site(self.host_id, key.netdev, key.way or Way.OUT) in self.hidden
            )
            warnings = [e.warning for e in self.entries.values() if (e.netdev, e.way) == key[:2]]
            self._add(
                HostImpairment(
                    netdev=key.netdev,
                    way=key.way,
                    selector=key.selector,
                    timer_seen=True,
                    leftover=_MATCH_UNKNOWN if unknown else _NO_MATCH,
                    warning=next(iter(warnings), ""),
                )
            )

    def _add(self, entry: HostImpairment) -> None:
        """Add *entry*, or what a leftover says to the entry that is already there."""
        key = _Key(entry.netdev, entry.way, entry.selector)
        there = self.entries.get(key)
        if there is not None:
            entry = replace(
                there,
                timer_seen=there.timer_seen or entry.timer_seen,
                leftover="; ".join(filter(None, [there.leftover, entry.leftover])),
            )
        self.entries[key] = entry


def _entries_of(site: Site, view: SiteView) -> list[HostImpairment]:
    """Return the entries for what one read found on *site*."""
    tree = view.tree
    of_site = HostImpairment(
        netdev=site.netdev,
        way=site.way,
        exempt=tuple(exempt_of(tree)),
        warning=_warning(view),
    )
    unproven = unproven_effect(view)
    if unproven:
        entries = [replace(of_site, leftover=unproven, exempt=())]
    elif tree.kind == "scoped":
        entries = [
            _with_params(replace(of_site, selector=selector), params)
            for selector, (_band, params) in tree.selectors.items()
        ]
        entries.sort(key=_position)
    elif tree.whole is not None and is_ottos_tree(tree):
        entries = [_with_params(of_site, tree.whole)]
    else:
        left = _received_leftover(view) if site.way is Way.IN else ""
        if site.way is Way.OUT and is_ottos_tree(tree):
            left = _GUARD_ALONE
        entries = [replace(of_site, leftover=left)] if left else []
    return entries


def _with_params(entry: HostImpairment, params: ImpairmentParams) -> HostImpairment:
    """Return *entry* as the impairment *params*, or as a leftover when ``tc`` printed none.

    otto never applies an impairment without parameters. A ``tc`` that does not
    know netem prints the qdisc, and in place of its parameters that it has some.
    """
    if params.is_empty():
        return replace(entry, leftover=_UNPRINTED)
    return replace(entry, params=params)


def _warning(view: SiteView) -> str:
    """Return what is wrong with how the interface receives, or ``""``.

    :attr:`~otto.link.sitecore.SiteView.kept` says of anything else there that
    otto did not create it. A clear that stopped half-way leaves a qdisc of
    otto's that reads like that, and here no link says that otto had none there.
    """
    return view.kept.replace(NOT_CREATED, _NOT_RECOGNIZED) or view.lost


def _received_leftover(view: SiteView) -> str:
    """Say what otto has for a receiving site on which it finds no impairment of its own."""
    if view.device is None:
        # Gone since it was listed. The redirect to it may still be there.
        return "a redirect to a device that is gone" if view.lost else ""
    if view.side is not None and view.side.hook in (HookKind.NONE, HookKind.EMPTY):
        state = "to which nothing is redirected"
    elif view.tree.kind == "foreign":
        state = f"whose qdisc {_NOT_RECOGNIZED}"
    else:
        state = "which impairs nothing"
    return f"otto's device {view.device}, {state}"


def _position(entry: HostImpairment) -> list[Any]:
    """Return where *entry* is sorted: by interface, what it sends first, and by selector."""
    port = [] if entry.selector is None else selector_order(entry.selector)
    return [entry.way is None, entry.netdev, entry.way is Way.IN, port]


####################
#  What a verb's options say
####################


def _ways(direction: Way | str | None) -> tuple[Way, ...]:
    """Return the ways across an interface that *direction* leaves, what it sends first."""
    if direction is None:
        return (Way.OUT, Way.IN)
    try:
        return (Way(direction),)
    except ValueError:
        ways = f"{Way.IN.value} or {Way.OUT.value}"
        raise InvalidOptionError(f"--direction {str(direction)!r} must be {ways}") from None


def _ensure_can_be_a_name(interface: str | None) -> None:
    """Refuse an *interface* that the kernel gives to no interface."""
    if interface is not None and (interface in ("", ".", "..") or "/" in interface):
        raise InvalidOptionError(f"--interface {interface!r} cannot be the name of an interface")


def _change(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    selector: Selector | None,
    protection: ProtectedTraffic | None = None,
) -> SiteChange:
    """Return the change of one *site* that the host itself asks for.

    otto's mark alone says what is otto's, and every read has to be whole,
    because no link says what to expect there. *protection* is what the
    interface sends; here it is turned to the way of *site*.
    """
    return SiteChange(
        host,
        impairer,
        site,
        HostOwner(site),
        selector,
        None if protection is None else protection.for_way(site.way),
        ownership=Ownership.MARK,
        complete=True,
    )


####################
#  Impair
####################

MANAGEMENT_NETDEV = "<management netdev>"
"""What stands for the interface otto logs in through before the host has named it."""


async def impair(
    host: Any, *, request: ImpairRequest, interface: str | None, direction: Way | str | None
) -> HostImpairReport:
    """Impair one interface of *host*, for :meth:`~otto.host.unix_host.UnixHost.impair`.

    What the options, the lab and the impairer's class decide is refused before
    the first command. Then one observation of the host says which interface it
    is, whether it is there, and what it must keep unimpaired.

    Raises:
        InvalidOptionError: *interface* or *direction* cannot be meant.
        ImpairmentRefusedError: otto declines.
        LinkCommandFailedError: a command or a read failed, or did not take. The
            interface is as it was, or the log says what is not.
        UnfinishedCleanupError: the interface was impaired, and something old may be left.
    """
    ways = _ways(direction)
    _ensure_can_be_a_name(interface)
    impairer = _scannable_impairer(host)
    named = _named_interface(host, interface)
    if named is not None:
        _ensure_impairable(named)
    owners = {site: HostOwner(site) for site in _sites_before_asking(host, named, ways)}
    ensure_capable(host, impairer, request.selector, owners)
    if is_dry_run():
        plan = _plan_impair(host, impairer, named, ways, request)
        return HostImpairReport(host_id=host.id, plan=plan)
    seen = await observe_host(host, complete=True)
    netdev = _interface_on(host, named, seen)
    _ensure_impairable(netdev)
    interface_index(host, netdev, seen.facts.links)
    protection = await protection_on(resolved_lab(host), host, netdev, seen)
    records = await impair_sites(
        [
            _change(host, impairer, Site(host.id, netdev, way), request.selector, protection)
            for way in ways
        ],
        request.params,
        expire=request.expire,
        launch=functools.partial(
            launch_timer, instead=_instead_of_a_timer(host, netdev, ways, request.selector)
        ),
        made=f"{host.id}/{netdev} was impaired as asked",
    )
    return HostImpairReport(host_id=host.id, applied=tuple(map(_applied, records)))


def _sites_before_asking(host: Any, named: str | None, ways: tuple[Way, ...]) -> list[Site]:
    """Return what an impair of *named* is about, before *host* was asked which one it is."""
    return [Site(host.id, named or MANAGEMENT_NETDEV, way) for way in ways]


def _named_interface(host: Any, interface: str | None) -> str | None:
    """Return the *interface* given, or the one *host* declares; ``None`` when nothing names one."""
    if interface is not None:
        return interface
    try:
        return declared_interface(host.id, addressing_of_host(host))
    except SeveralInterfacesError as several:
        raise ImpairmentRefusedError(
            f"host {host.id!r} declares several interfaces: {', '.join(several.names)}; "
            "name one with -i"
        ) from several


def _ensure_impairable(netdev: str) -> None:
    """Refuse a name that otto cannot use for an interface it impairs."""
    why = why_reserved(netdev) or why_not_listed_alone(netdev)
    if why:
        raise ImpairmentRefusedError(why)


def _interface_on(host: Any, named: str | None, seen: HostObservation) -> str:
    """Return the interface to impair: the one *named*, or the one otto logs in through.

    One that the host does not declare is only taken when otto logs in through
    it. Any other may be the one that a neighbour of the host depends on, and
    nobody has said that it is there for tests.
    """
    declared = sorted(addressing_of_host(host).interfaces)
    if named in declared:
        return named
    session = seen.management
    arrives = [] if session is None else sorted(on_host(session.address, seen.facts))
    if named in arrives:
        return named
    declare = 'declare it under "interfaces" on the host'
    if named is None:
        head = f"host {host.id!r} declares no interface and otto"
        declare = 'declare "interfaces" on the host'
    else:
        head = f"host {host.id!r} does not declare {named!r}, and otto"
    if session is None or not arrives:
        which = "one" if named is None else "interface"
        said = f"{head} cannot tell which {which} its session arrives on; {declare}"
    elif named is not None:
        known = ", ".join(declared) or "none"
        said = (
            f"{head} does not log in through it (declared: {known}; "
            f"otto logs in through {', '.join(arrives)}); {declare}"
        )
    elif len(arrives) > 1:
        said = (
            f"{head}'s session address {session.address} is on several: {', '.join(arrives)}; "
            "name one with -i"
        )
    elif arrives == [LOOPBACK_NETDEV]:
        said = f"{head}'s session arrives on loopback; {declare}"
    else:
        return arrives[0]
    raise ImpairmentRefusedError(said)


def _instead_of_a_timer(
    host: Any, netdev: str | None, ways: tuple[Way, ...], selector: Selector | None
) -> str:
    """Say what a user does in place of an expire timer on *netdev*; ``None`` = not known yet."""
    way = ways[0] if len(ways) == 1 else None
    command = f"repair it with '{host_repair_line(host.id, netdev or 'NAME', way, selector)}'"
    if netdev is None:
        command += ", where NAME is the interface that the impair reports,"
    return command


def _applied(record: SiteRecord) -> HostImpairment:
    """Return what was read back on one site as an entry of the report."""
    return HostImpairment(
        netdev=record.netdev,
        way=record.way,
        params=record.params,
        selector=record.selector,
        exempt=record.exempt,
        timer_seen=bool(record.timer),
        expired=record.timer == 0,
    )


def _plan_impair(
    host: Any,
    impairer: LinkImpairer,
    named: str | None,
    ways: tuple[Way, ...],
    request: ImpairRequest,
) -> DryRunPlan:
    """Preview :func:`impair` of *named* without a command to *host*."""
    asked, selector = preview_request(request.params, request.expire), request.selector
    would: list[str] = []
    for site in _sites_before_asking(host, named, ways):
        if asked.expire is not None:
            tag = None if named is None else timer_tag(HostOwner(site), site, selector)
            instead = _instead_of_a_timer(host, named, ways, selector)
            ensure_can_launch(host, tag, instead=instead)
        would += preview_impair(site, site.describe(), impairer, asked, selector)
    unchecked = [*asked.unchecked]
    if named is None:
        unchecked.append(
            f"{host.id}: interface not checked: it is the one otto's session arrives on"
        )
    else:
        if named not in addressing_of_host(host).interfaces:
            unchecked.append(
                f"whether otto logs in through it: {host.id} does not declare {named!r}, and a "
                "real run refuses it otherwise"
            )
        unchecked.append(f"whether {host.id} has an interface {named!r}")
    unchecked += unchecked_of_impair(HOST_WORDS, selector, received=Way.IN in ways)
    return DryRunPlan(would, unchecked)
