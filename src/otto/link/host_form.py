"""What a host's own impairment verbs do, on that host alone: a unix host, or a container.

:mod:`otto.link.host_slot` hands this module to :class:`~otto.host.UnixHost`
when a verb first runs. No lab is needed: otto's own marks say what is otto's,
and the host's ``netem_capable`` field says whether otto may look.

For a container both are its docker host's, which runs the commands inside the container's
network (:mod:`otto.link.target`). What is different for one is decided before the first
change: whose network it is, which interface, and that nothing is kept unimpaired.
"""

import functools
import itertools
import logging
from collections.abc import AsyncGenerator, Collection
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple

from typing_extensions import final

from ..errors import InvalidOptionError, OttoError
from ..host.host import is_dry_run
from ..host.remote_host import resolved_lab
from .derive import SeveralInterfacesError, addressing_of_host, declared_interface
from .host_reads import (
    SiteReading,
    is_failed_read,
    is_for_a_sweep,
    is_ottos_tree,
    read_received,
    read_sent,
    unproven_effect,
)
from .host_slot import (
    HostImpairment,
    HostImpairments,
    HostImpairReport,
    HostRepairRecord,
    HostRepairReport,
    in_replica,
    with_replica,
)
from .hostio import (
    HostRepairError,
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    text_of,
)
from .manage import (
    CONTAINER_WORDS,
    HOST_WORDS,
    DryRunPlan,
    ensure_can_launch,
    ensure_capable,
    ensure_expiry_kept,
    first_failure,
    impairer_for,
    launch_timer,
    preview_impair,
    preview_repair,
    preview_request,
    unchecked_of_impair,
    unchecked_of_repair,
)
from .model import Link, LinkEndpoint
from .options import ImpairRequest
from .params import (
    ImpairmentParams,
    LinkImpairer,
    Selector,
    selector_order,
    was_printed,
)
from .placement import (
    LinkInfo,
    device_named,
    is_netem_capable,
    lab_host,
    not_netem_capable,
    taken_for,
)
from .protect import (
    HostObservation,
    ProtectedTraffic,
    observe_host,
    on_host,
    protected_now,
    protection_on,
)
from .receive import (
    NOT_CREATED,
    HookKind,
    OwnDevice,
    indexes_there,
    interface_index,
    is_check_veth,
    is_own_name,
    is_there,
    names_by,
    not_there,
    own_devices,
    qdisc_command,
    read_links,
    site_named,
    why_not_listed_alone,
    why_reserved,
)
from .rollback import gone_text
from .roots import Ownership, RootKind
from .route import LOOPBACK_NETDEV
from .sandbox import in_use_by_checks, why_spared
from .sentinel import ImpairTimer
from .site import (
    HostOwner,
    Site,
    SiteRecord,
    Way,
    host_impair_example,
    host_repair_line,
    site_on,
)
from .sitecore import (
    Discarded,
    Launch,
    SiteChange,
    SiteView,
    clear_site,
    discard_found,
    discard_unused,
    ensure_selector_capable,
    exempt_of,
    impair_sites,
    site_timers,
    timer_tag,
    why_unused_stays,
)
from .target import (
    NetworkTarget,
    by_hand,
    changed_from_parent,
    enters_network,
    has_timers,
    runner_of,
)
from .timers import pids_text, scan_timers
from .turns import turns_of_containers, turns_on

if TYPE_CHECKING:
    from ..host.docker_host import DockerContainerHost
    from .container import ContainerNetwork

logger = logging.getLogger(__name__)

_SERVES_NONE = "a device of otto's that serves no interface"
_GUARD_ALONE = "a guard with no impairment behind it"
_NO_MATCH = "an expire timer for which no impairment with otto's mark was found"
_MATCH_UNKNOWN = "an expire timer whose impairment could not be checked"

_USE_UNKNOWN = "whose use could not be determined"
_NOT_RECOGNIZED = "otto does not recognize as its own"
_UNPRINTED = "an impairment with otto's mark, whose parameters could not be read: tc shows none"

_UNLISTED: dict[Way | None, str] = {
    Way.OUT: "could not say which interfaces send through a tree of otto's",
    Way.IN: "could not list otto's devices for what its interfaces receive",
    None: "could not list its expire timers",
}
"""What a host could not do, by the way it was asked for, or ``None`` for the timers of both."""


async def impairments(host: Any, *, interface: str | None) -> HostImpairments:
    """Read all of otto's on *host*, for :meth:`~otto.host.impair_verbs.ImpairVerbs.impairments`.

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
    if changed_from_parent(host):
        return await _impairments_of_container(host, impairer, interface)
    return await _impairments_of(host, impairer, interface)


async def _impairments_of_container(
    host: "DockerContainerHost", impairer: LinkImpairer, interface: str | None
) -> HostImpairments:
    """Read all of otto's in each container of *host*: it has several when it has replicas.

    One that could not be read does not hide the others.
    """
    entries: list[HostImpairment] = []
    unread: list[str] = []
    failures: list[Exception] = []
    networks = await networks_of_host(host, "impairments")
    for network in networks:
        named = _replica(network, networks)
        target = _bound(host, network)
        try:
            async with _gone_is_said(target, among=None if interface else ()):
                one = await _impairments_of(target, impairer, interface, network=network)
        except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
            failures.append(failed_read(host, e))
            unread.append(
                f"{with_replica(host.id, named)} could not be read: "
                f"{_reason(host.id, failures[-1])}"
            )
            continue
        entries += [replace(entry, container=named) for entry in one.entries]
        unread += [in_replica(host.id, named, line) for line in one.unread] if named else one.unread
    if len(failures) == len(networks):
        raise first_failure(failures)
    return HostImpairments(
        host_id=host.id, entries=tuple(entries), interface=interface, unread=tuple(unread)
    )


def _replica(network: "ContainerNetwork", networks: "list[ContainerNetwork]") -> str:
    """Return what tells the container of *network* from the others; empty when it is alone."""
    return network.container_id[:12] if len(networks) > 1 else ""


async def _impairments_of(
    host: Any,
    impairer: LinkImpairer,
    interface: str | None,
    *,
    network: "ContainerNetwork | None" = None,
) -> HostImpairments:
    """Read all of otto's on *host*, or in the container that is the target *host*."""
    found = await _found_on(host, impairer)
    entries = found.sorted_entries()
    asked = interface
    if interface is not None and network is not None and interface in network.interfaces:
        from .container import interface_named  # which only a container needs

        asked = interface_named(host.id, interface, network, found.links or {})
    elif interface is not None:
        asked = device_named(interface, found.links or {})
    return HostImpairments(
        host_id=host.id,
        entries=tuple(entry for entry in entries if asked in (None, entry.netdev)),
        interface=interface,
        unread=tuple(found.unread),
    )


async def _found_on(host: Any, impairer: LinkImpairer) -> "Findings":
    """Read all of otto's on *host*, and its expire timers."""
    look = await _look(host, impairer)
    found = Findings(host, look.links)
    found.unlisted.update(look.unlisted)
    found.unread += [_not_listed(host, way, look.unlisted[way]) for way in look.unlisted]
    for reading in look.readings:
        found.add_reading(reading)
    if look.untimed is None:
        found.add_timers(look.timers)
    else:
        found.unread.append(_not_listed(host, None, look.untimed))
    return found


async def read_running(
    host: "DockerContainerHost", impairer: LinkImpairer, network: "ContainerNetwork"
) -> "Findings":
    """Read all of otto's in the container of *host* that has this *network*, for a listing.

    Raises:
        LinkCommandFailedError: nothing could be read, or the network is gone.
        LinkHostUnreachableError: the docker host did not answer.
    """
    target = _bound(host, network)
    try:
        async with _gone_is_said(target, among=()):
            found = await _found_on(target, impairer)
            await found.judge_unused(impairer)
            return found
    except Exception as e:
        raise failed_read(host, e) from e


def _scannable_impairer(host: Any) -> LinkImpairer:
    """Return *host*'s impairer when otto may look for its trees there, or refuse.

    For a container its docker host decides that.
    """
    container, host = host, runner_of(host)
    if not is_netem_capable(host):
        why = not_netem_capable(host, lab=None)
        if container is not host:
            why = f"container {container.id!r} is impaired from its docker host, and {why}"
        raise ImpairmentRefusedError(why)
    impairer = impairer_for(host)
    if not impairer.supports_host_scan:
        raise ImpairmentRefusedError(
            f"otto cannot find the impairments of impairer {host.impairer!r} on host "
            f"{host.id!r}: the impairer does not set supports_host_scan"
        )
    return impairer


####################
#  The network of a container
####################


async def networks_of_host(host: "DockerContainerHost", verb: str) -> "list[ContainerNetwork]":
    """Ask docker for the network of each container of *host*, and refuse *verb* without one."""
    from .container import ensure_own_network, networks_of

    networks = await networks_of(host)
    ensure_own_network(host, networks, verb)
    return networks


def _bound(host: "DockerContainerHost", network: "ContainerNetwork") -> NetworkTarget:
    """Return the target of every command for *host* while it has this *network*."""
    from .container import target_of

    return target_of(host).bound(network.network_file, network.container_id)


@asynccontextmanager
async def _gone_is_said(
    target: NetworkTarget, *, among: Collection[str] | None = None
) -> AsyncGenerator[None, None]:
    """Run a read of a container's network, and say so when it failed because that is gone.

    *among* is as :func:`_gone_of` takes it: ``()`` for a read of the whole network, which only
    the network going explains.
    """
    try:
        yield
    except ImpairmentRefusedError:
        raise
    except Exception as e:
        await _ensure_not_gone(target, e, among=among)
        raise


async def _ensure_not_gone(
    target: NetworkTarget, cause: Exception | None = None, *, among: Collection[str] | None = None
) -> None:
    """Raise when it is confirmed that the network of *target* is gone, for after a failure.

    Or, in a network that is still there, an interface among *among* (:func:`_gone_of`) that a
    listing of it showed: the container was disconnected from its docker network, and
    connected again under another index, which is what otto's commands name.
    """
    gone = await _gone_of(target, cause, among)
    if gone:
        raise LinkCommandFailedError(gone_text(target.id, gone[0])) from cause


async def _gone_of(
    target: NetworkTarget, cause: Exception | None = None, among: Collection[str] | None = None
) -> list[str]:
    """Return the interfaces of *target* that a listing showed and that are confirmed gone.

    *among* names the ones to judge, those whose change failed; ``None`` judges every one that
    is not otto's, and ``()`` none, for a read of the whole network that only the network
    going explains. What was not confirmed is not gone.

    Raises:
        LinkCommandFailedError: the whole network is gone, from *cause*.
    """
    from .container import Presence, presence

    there = await presence(target)
    if there is Presence.GONE:
        raise LinkCommandFailedError(gone_text(target.id)) from cause
    named = {
        index: name
        for index, name in target.names_listed().items()
        if not is_own_name(name) and (among is None or name in among)
    }
    if there is not Presence.THERE or not named:
        return []
    try:
        indexes = await indexes_there(target, ", ".join(named.values()))
    except Exception:  # noqa: BLE001 - whatever it is, nothing was confirmed
        return []
    return [name for index, name in named.items() if index not in indexes]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class _Look:
    """What one look at a whole host found."""

    readings: list[SiteReading]
    """What each interface sends and receives through, where otto may have something."""

    unlisted: dict[Way, Exception]
    """The ways whose listing failed, so nothing is known of any interface, and why."""

    timers: list[ImpairTimer]
    untimed: Exception | None
    """Why the timers could not be listed."""

    links: dict[str, LinkInfo] | None
    """The host's devices, or ``None`` when it could not list them."""


async def _look(host: Any, impairer: LinkImpairer) -> _Look:
    """Read what otto has on *host*: its trees and devices, and then the expire timers.

    One failed listing leaves the other's answer. Two leave nothing to say, and
    are raised.
    """
    readings: list[SiteReading] = []
    failed: dict[Way, Exception] = {}
    links: dict[str, LinkInfo] | None = None
    if enters_network(host):  # its commands take the indexes that these have
        links = await read_links(host, strict=True)
    try:
        readings += await read_sent(host, impairer, host_scan=True, links=links)
    except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
        failed[Way.OUT] = failed_read(host, e)
    try:
        if links is None:
            links = await read_links(host, strict=True)
        owned = own_devices(links)
        readings += await read_received(host, impairer, owned, host_scan=True, links=links)
    except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
        failed[Way.IN] = failed_read(host, e)
    if len(failed) == len(Way):
        raise first_failure([failed[Way.OUT], failed[Way.IN]])
    # Last, so that a timer that has cleared its impairment since is not taken for one without.
    timers: list[ImpairTimer] = []
    untimed: Exception | None = None
    try:
        if has_timers(host):
            timers = await scan_timers(host, lambda _timer: True)
    except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
        untimed = failed_read(host, e)
    readings = [replace(read, site=replace(read.site, links=links)) for read in readings]
    return _Look(readings=readings, unlisted=failed, timers=timers, untimed=untimed, links=links)


def _not_listed(host: Any, way: Way | None, why: Exception) -> str:
    """Say what *host* could not list for *way*, or that it could not list its timers."""
    return f"{host.id} {_UNLISTED[way]}: {_reason(host.id, why)}"


def _reason(host_id: str, error: Exception, where: str = "") -> str:
    """Return *error*'s text in one line, without the names the sentence starts with."""
    text = text_of(error).removeprefix(f"{host_id}: ")
    return " ".join(text.removeprefix(f"{where} could not be read: ").split())


def failed_read(host: Any, error: Exception) -> Exception:
    """Return *error* as an error of otto's own, whatever the host stack raised for a failed read.

    Anything that is no failure of the host is raised again.
    """
    if not is_failed_read(error, host_scan=True):
        raise error
    if isinstance(error, OttoError):
        return error
    failed = LinkCommandFailedError if isinstance(error, RuntimeError) else LinkHostUnreachableError
    named = failed(f"{host.id}: {text_of(error)}")
    named.__cause__ = error
    return named


class FindingKey(NamedTuple):
    """What there is one entry for."""

    netdev: str
    way: Way | None
    selector: Selector | None


@final
@dataclass(slots=True)
class Findings:
    """What was found on one host so far."""

    host: Any
    links: dict[str, LinkInfo] | None
    """The host's devices, or ``None`` when it could not list them."""

    entries: dict[FindingKey, HostImpairment] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)

    unlisted: set[Way] = field(default_factory=set)
    """The ways whose listing failed, so nothing is known of any interface."""

    hidden: set[Site] = field(default_factory=set)
    """The sites whose own read did not say what is impaired there."""

    clearable: set[str] = field(default_factory=set)
    """The interfaces, and devices without one, on which a repair of the host removes something.

    A device of otto's that serves no interface is in it once :meth:`judge_unused` found that a
    repair removes it."""

    unused: list[OwnDevice] = field(default_factory=list)
    """The devices of otto's that serve no interface, which were read without a failure."""

    def add_reading(self, reading: SiteReading) -> None:
        """Add what one read gave."""
        site = reading.site
        if is_for_a_sweep(reading):
            self.clearable.add(site.netdev)
        if reading.serves_none and reading.failure is None and reading.own is not None:
            self.unused.append(reading.own)
        if reading.failure is not None:
            self.hidden.add(site)
            where = site.describe()
            read = where if reading.own is None else f"{self.host.id}/{reading.own.name}"
            self.unread.append(
                f"{where} could not be read: {_reason(self.host.id, reading.failure, read)}"
            )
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

    async def judge_unused(self, impairer: LinkImpairer) -> None:
        """Add to :attr:`clearable` each of :attr:`unused` that a repair removes.

        That is :func:`~otto.link.sitecore.why_unused_stays`'s question, which a repair asks.
        One that could not be looked at is not clearable, and is said.
        """
        for own in self.unused:
            try:
                kept = await why_unused_stays(self.host, impairer, own)
            except RuntimeError as e:
                where = f"{self.host.id}/{own.name}"
                why = _reason(self.host.id, failed_read(self.host, e), where)
                self.unread.append(f"{where} could not be read: {why}")
                continue
            if not kept:
                self.clearable.add(own.name)

    def add_timers(self, timers: list[ImpairTimer]) -> None:
        """Mark the impairments that have a timer, and add each timer that has no impairment."""
        timers = [replace(t, netdev=taken_for(t.netdev, self.links)) for t in timers]
        for key, entry in self.entries.items():
            if entry.way is None or (entry.params is None and entry.leftover != _UNPRINTED):
                continue
            owns = site_timers(self._site(entry.netdev, entry.way), entry.selector)
            if any(owns(timer) for timer in timers):
                self.entries[key] = replace(entry, timer_seen=True)
                timers = [timer for timer in timers if not owns(timer)]
        for key in dict.fromkeys(FindingKey(t.netdev, t.way, t.selector) for t in timers):
            site = self._site(key.netdev, key.way or Way.OUT)
            unknown = key.way in self.unlisted or site in self.hidden
            same = key._replace(selector=None)
            beside = [e for k, e in self.entries.items() if k._replace(selector=None) == same]
            warnings = [entry.warning for entry in beside]
            if not (beside or unknown):
                self.clearable.add(key.netdev)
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

    def sorted_entries(self) -> list[HostImpairment]:
        """Return the entries by interface, way and selector."""
        return sorted(self.entries.values(), key=_position)

    def _site(self, netdev: str, way: Way) -> Site:
        return site_on(self.host, netdev, way, links=self.links)

    def _add(self, entry: HostImpairment) -> None:
        """Add *entry*, or what a leftover says to the entry that is already there."""
        key = FindingKey(entry.netdev, entry.way, entry.selector)
        there = self.entries.get(key)
        if there is not None:
            entry = replace(
                there,
                timer_seen=there.timer_seen or entry.timer_seen,
                leftover="; ".join(filter(None, [there.leftover, entry.leftover])),
            )
        self.entries[key] = entry


_NOT_ALL_OTTOS = (RootKind.SHARED, RootKind.ALTERED, RootKind.UNSURE)
"""A root with otto's mark, and with something that otto did not put there."""


def _left_alone(site: Site, view: SiteView) -> str:
    """Say why a tree with otto's mark in a container is left alone, or return ``""``.

    There nobody but otto uses the mark. On any other host the tree may be somebody else's.
    """
    if site.target is None or site.way is Way.IN or view.tree.kind != "foreign":
        return ""
    if view.root is RootKind.PARTS:
        return "part of a tree of otto's, left alone because the rest may be somebody else's"
    if view.root in _NOT_ALL_OTTOS:
        return "a tree of otto's, left alone because something in it is not otto's"
    return ""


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
        left = left or _left_alone(site, view)
        entries = [replace(of_site, leftover=left)] if left else []
    return entries


def _with_params(entry: HostImpairment, params: ImpairmentParams) -> HostImpairment:
    """Return *entry* as the impairment *params*, or as a leftover when ``tc`` printed none."""
    if was_printed(params):
        return replace(entry, params=params)
    return replace(entry, leftover=_UNPRINTED)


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
    return [entry.way is None, *_site_position(entry.netdev, entry.way), port]


def _site_position(netdev: str, way: Way | None) -> list[Any]:
    """Return where a site is in every answer: by interface, and what it sends first."""
    return [netdev, way is Way.IN]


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
        protect=(
            None
            if protection is None
            else functools.partial(protected_now, resolved_lab(host), host, site)
        ),
    )


####################
#  Impair
####################

MANAGEMENT_NETDEV = "<management netdev>"
"""What stands for the interface otto logs in through before the host has named it."""

CONTAINER_NETDEV = "<container netdev>"
"""What stands for the only interface of a container before docker was asked for it."""


async def impair(
    host: Any, *, request: ImpairRequest, interface: str | None, direction: Way | str | None
) -> HostImpairReport:
    """Impair one interface of *host*, for :meth:`~otto.host.impair_verbs.ImpairVerbs.impair`.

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
    async with _planning(host, request, interface, direction) as planned:
        if isinstance(planned, HostImpairReport):
            return planned
        records = await impair_sites(
            planned.changes,
            request.params,
            expire=request.expire,
            launch=planned.launch,
            made=planned.made,
        )
        return planned.report(records)


@asynccontextmanager
async def _planning(
    host: Any, request: ImpairRequest, interface: str | None, direction: Way | str | None
) -> "AsyncGenerator[_Planned | HostImpairReport, None]":
    """Plan the change of :func:`impair` and :func:`impaired`, in the turn of a container."""
    async with turns_of_containers(host):
        yield await _planned(host, request, interface, direction)


@asynccontextmanager
async def impaired(
    host: Any, *, request: ImpairRequest, interface: str | None, direction: Way | str | None
) -> AsyncGenerator[HostImpairReport, None]:
    """Impair one interface of *host* while the body runs, for ``ImpairVerbs.impaired``.

    It chooses what to change as :func:`impair` does, and raises what that
    raises. ``impaired_sites`` in ``otto.link.block`` does the rest.
    """
    from .block import impaired_sites  # which only a block needs

    async with AsyncExitStack() as entered:
        async with _planning(host, request, interface, direction) as planned:
            if isinstance(planned, HostImpairReport):
                report = planned
            else:
                block = impaired_sites(
                    planned.changes,
                    request.params,
                    expire=request.expire,
                    launch=planned.launch,
                    made=planned.made,
                )
                report = planned.report(await entered.enter_async_context(block))
        yield report


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class _Planned:
    """What an impair of one interface is about to do, with nothing changed yet."""

    host_id: str
    changes: list[SiteChange]
    launch: Launch

    made: str
    """What an error says when the change was made and something old is left."""

    def report(self, records: list[SiteRecord]) -> HostImpairReport:
        """Return the report of *records*, one for each of :attr:`changes`."""
        return HostImpairReport(host_id=self.host_id, applied=tuple(map(_applied, records)))


async def _planned(
    host: Any,
    request: ImpairRequest,
    interface: str | None,
    direction: Way | str | None,
) -> HostImpairReport | _Planned:
    """Choose what an impair of *host* changes, and refuse what can be refused by then.

    In a dry run it is the report, and *host* was sent no command.
    """
    ways = _ways(direction)
    instead = (
        "Impair it inside an `async with` block of impaired() instead, which puts back what was "
        "there before when the block ends, or impair it without an expiry and "
        f"{_instead_of_a_timer(host, interface, ways, request.selector)}"
    )
    ensure_expiry_kept(host, request.expire, instead=instead)
    if changed_from_parent(host):
        return await _planned_in_container(host, request, interface, ways)
    asked = _before_asking(host, interface, ways, request.selector)
    impairer, named = asked.impairer, asked.named
    if is_dry_run():
        plan = _plan_impair(host, impairer, named, ways, request)
        return HostImpairReport(host_id=host.id, plan=plan)
    seen = await observe_host(host, complete=True)
    links = seen.facts.links
    asked_for = _interface_on(host, named, seen)
    _ensure_impairable(asked_for)
    sites = [site_named(host, asked_for, way, links) for way in ways]
    netdev = sites[0].netdev
    _ensure_impairable(netdev)
    interface_index(host, netdev, links)
    protection = await protection_on(resolved_lab(host), host, netdev, seen)
    return _Planned(
        host_id=host.id,
        changes=[_change(host, impairer, site, request.selector, protection) for site in sites],
        launch=functools.partial(
            launch_timer, instead=_instead_of_a_timer(host, netdev, ways, request.selector)
        ),
        made=f"{host.id}/{netdev} was impaired as asked",
    )


async def _planned_in_container(
    host: "DockerContainerHost",
    request: ImpairRequest,
    interface: str | None,
    ways: tuple[Way, ...],
) -> HostImpairReport | _Planned:
    """Do :func:`_planned` for a container.

    Its docker host says what is possible, before it is sent anything. Nothing is kept
    unimpaired in a container, because otto clears it through its docker host.
    """
    impairer = _before_asking_a_container(host, request, interface, ways)
    if is_dry_run():
        plan = _plan_impair(host, impairer, interface, ways, request)
        return HostImpairReport(host_id=host.id, plan=plan)
    from .container import (
        ensure_has_interface,
        ensure_no_index_names,
        ensure_one_container,
        interface_named,
    )

    network = ensure_one_container(host, await networks_of_host(host, "impair"))
    ensure_has_interface(host, network)
    target = _bound(host, network)
    async with _gone_is_said(target):
        links = await read_links(target, strict=True)
        netdev = interface_named(host.id, interface, network, links)
        interface_index(target, netdev, links)
    _ensure_impairable(netdev)
    ensure_no_index_names(host.id, links)
    sites = [site_on(target, netdev, way, links=links) for way in ways]
    return _Planned(
        host_id=host.id,
        changes=[_change(target, impairer, site, request.selector) for site in sites],
        launch=functools.partial(
            launch_timer, instead=_instead_of_a_timer(host, netdev, ways, request.selector)
        ),
        made=f"{host.id}/{netdev} was impaired as asked",
    )


def _before_asking_a_container(
    host: "DockerContainerHost",
    request: ImpairRequest,
    interface: str | None,
    ways: tuple[Way, ...],
) -> LinkImpairer:
    """Run every refusal of an impair of a container that needs no command to its docker host."""
    _ensure_can_be_a_name(interface)
    impairer, selector = _scannable_impairer(host), request.selector
    from .container import target_of

    target = target_of(host)
    sites = _sites_before_asking(host, interface, ways)
    ensure_capable(target, impairer, selector, {site: HostOwner(site) for site in sites})
    return impairer


@final
@dataclass(frozen=True, slots=True)
class _Asked:
    """What an impair is about, as far as the lab says."""

    impairer: LinkImpairer
    named: str | None
    """The interface; ``None`` when only the host can say which one it is."""


def _before_asking(
    host: Any, interface: str | None, ways: tuple[Way, ...], selector: Selector | None
) -> _Asked:
    """Run every refusal of an impair that needs no command to *host*."""
    _ensure_can_be_a_name(interface)
    impairer = _scannable_impairer(host)
    named = _named_interface(host, interface)
    if named is not None:
        _ensure_impairable(named)
    sites = _sites_before_asking(host, named, ways)
    ensure_capable(host, impairer, selector, {site: HostOwner(site) for site in sites})
    return _Asked(impairer, named)


def _sites_before_asking(host: Any, named: str | None, ways: tuple[Way, ...]) -> list[Site]:
    """Return what an impair of *named* is about, before *host* was asked which one it is."""
    unnamed = CONTAINER_NETDEV if changed_from_parent(host) else MANAGEMENT_NETDEV
    return [Site(host.id, named or unnamed, way) for way in ways]


def impair_advice(lab: Any, link: Link) -> str:
    """Return what impairs an end of *link*, which touches the local host, by itself.

    Otto does not impair such a link, but it can impair one interface of another
    end, and keeps its own traffic there unimpaired. ``""`` when nothing is known
    to work on any end.
    """
    lines: dict[str, str] = {}
    for end in (link.a, link.b):
        line = _impair_example(lab, end)
        if line:
            lines[end.host] = line
    if not lines:
        return ""
    names = " or ".join(map(repr, lines))
    examples = " or ".join(f"'{line}'" for line in lines.values())
    return f"to impair one interface of {names} alone, use for example {examples}"


def _impair_example(lab: Any, end: LinkEndpoint) -> str:
    """Return a command that impairs the host of *end*, or ``""`` when otto would refuse it.

    It names the interface of *end* where the host declares that one.
    """
    from ..host.unix_host import UnixHost

    try:
        host = lab_host(lab, end.host)
        if not isinstance(host, UnixHost):
            return ""
        declared = addressing_of_host(host).interfaces
        netdev = end.interface if end.interface in declared else None
        _before_asking(host, netdev, tuple(Way), None)
    except ValueError:  # not in the lab, or refused
        return ""
    return host_impair_example(host.id, netdev)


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
    declared, links = sorted(addressing_of_host(host).interfaces), seen.facts.links
    devices = [device_named(name, links) for name in declared]
    if named is not None and device_named(named, links) in devices:
        return named
    session = seen.management
    arrives = [] if session is None else sorted(on_host(session.address, seen.facts))
    if named is not None and device_named(named, links) in arrives:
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


def _not_looked_up(host: "DockerContainerHost", nor: str = "") -> str:
    """Say in a preview what docker was not asked about *host*, *nor* what else it was not."""
    return (
        f"{host.id}: interface not looked up: docker was not asked whether the container "
        f"runs{nor}. A real run sends the commands to {host.parent.id}, which runs them inside the "
        "container's network, and they name an interface by its index"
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
    inside = changed_from_parent(host)
    for site in _sites_before_asking(host, named, ways):
        if asked.expire is not None:
            tag = None if named is None else timer_tag(HostOwner(site), site, selector)
            instead = _instead_of_a_timer(host, named, ways, selector)
            ensure_can_launch(host, tag, instead=instead)
        would += preview_impair(site, site.describe(), impairer, asked, selector)
    unchecked = [*asked.unchecked]
    if inside:
        which = "the only one it has" if named is None else repr(named)
        unchecked.append(_not_looked_up(host, f", or which interface {which} is"))
    elif named is None:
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
    words = CONTAINER_WORDS if inside else HOST_WORDS
    unchecked += unchecked_of_impair(
        words, selector, received=Way.IN in ways, timers=has_timers(host)
    )
    return DryRunPlan(would, unchecked)


####################
#  Repair
####################


async def repair(
    host: Any, *, interface: str | None, direction: Way | str | None, selector: Selector | None
) -> HostRepairReport:
    """Clear what otto has on *host*, for :meth:`~otto.host.impair_verbs.ImpairVerbs.repair`.

    Every site is cleared by :func:`~otto.link.sitecore.clear_site`, judged by
    otto's mark alone. One that fails does not stop the others.

    Raises:
        InvalidOptionError: *interface* or *direction* cannot be meant.
        ImpairmentRefusedError: otto declines, and there was nothing else to do.
        LinkCommandFailedError: a command or a read failed, and there was nothing else to do.
        HostRepairError: something failed, and there is more to say than that.
    """
    ways = _ways(direction)
    _ensure_can_be_a_name(interface)
    impairer = _scannable_impairer(host)
    if selector is not None:
        ensure_selector_capable(host, impairer)
    if interface is not None and not changed_from_parent(
        host
    ):  # there it can name a docker network
        why = _why_not_repaired(interface, ways)
        if why:
            raise ImpairmentRefusedError(why)
    if is_dry_run():
        plan = _plan_repair(host, impairer, interface, ways, selector)
        return HostRepairReport(host_id=host.id, plan=plan)
    about = _about(host, interface, None if direction is None else ways[0], selector)
    narrowed = direction is not None or selector is not None
    repairing = Repairing(host, impairer, selector, about)
    if changed_from_parent(host):
        async with turns_of_containers(host):
            await _repair_container(host, repairing, interface, ways, narrowed=narrowed)
    elif interface is not None:
        await repairing.interface(interface, ways)
    else:
        await repairing.whole_host(ways, narrowed=narrowed)
    return repairing.report()


async def _repair_container(
    host: "DockerContainerHost",
    into: "Repairing",
    interface: str | None,
    ways: tuple[Way, ...],
    *,
    narrowed: bool,
) -> None:
    """Repair each container of *host*; one that does not run is refused."""
    from .container import ensure_own_network, networks_of

    networks = await networks_of(host)
    if not networks:
        ensure_own_network(host, networks, "repair")
    alone = len(networks) == 1
    for network in networks:
        one = replace(into, container=_replica(network, networks))
        await _repair_network(host, one, network, interface, ways, narrowed=narrowed, alone=alone)


async def repair_running(
    host: "DockerContainerHost",
    impairer: LinkImpairer,
    network: "ContainerNetwork",
    *,
    among: "list[ContainerNetwork]",
) -> "Repairing":
    """Repair the container of *host* that has this *network*, for a sweep.

    What failed is in the answer. *among* is the networks of all its replicas. The sweep has
    held the turn of *host* since before it asked docker for them.
    """
    done = Repairing(host, impairer, None, "", container=_replica(network, among))
    await _repair_network(host, done, network, None, tuple(Way), narrowed=False, alone=False)
    return done


async def _repair_network(
    host: "DockerContainerHost",
    into: "Repairing",
    network: "ContainerNetwork",
    interface: str | None,
    ways: tuple[Way, ...],
    *,
    narrowed: bool,
    alone: bool,
) -> None:
    """Repair the container of *host* that has this *network*, and add what that did to *into*.

    With *alone*, its error is raised as it is, because there is nothing beside it to tell.
    """
    from .container import ensure_own_network

    one = replace(into, host=_bound(host, network), unlisted=None)
    before = len(into.failures), len(into.unread)
    records = len(into.records)
    try:
        ensure_own_network(host, [network], "repair")
        whole = () if interface is None else None
        async with _gone_is_said(one.host, among=whole):
            if interface is None:
                await one.whole_host(ways, narrowed=narrowed)
            else:
                await one.interface_in(network, interface, ways)
        failed = {r.netdev for r in into.records[records:] if r.failure}
        if failed:
            await _say_what_went(one, failed, unread=len(into.unread) != before[1])
        elif len(into.unread) != before[1]:  # a listing of the whole network failed
            await _ensure_not_gone(one.host, among=())
    except Exception as e:
        if alone:
            raise
        del into.failures[before[0] :], into.unread[before[1] :]  # it says them all
        failure = e if isinstance(e, ImpairmentRefusedError) else failed_read(host, e)
        into.failures.append(failure)
        into.unread.append(in_replica(host.id, into.container, _reason(host.id, failure)))


async def _say_what_went(into: "Repairing", failed: set[str], *, unread: bool) -> None:
    """Say which of the interfaces whose repair *failed* went away, in the network of *into*.

    Only those: another interface that went away explains none of their failures. When every
    one of them went, and nothing else could not be read (*unread*), that is raised in their
    stead. Else each one that went is said beside the failures, which stay: they are what
    happened to the interfaces that are still there.

    Raises:
        LinkCommandFailedError: the network, or every interface in *failed*, is gone.
    """
    gone = await _gone_of(into.host, among=failed)
    if gone and set(gone) == failed and not unread:
        raise LinkCommandFailedError(gone_text(into.host.id, gone[0]))
    into.unread += [
        in_replica(into.host.id, into.container, gone_text(into.host.id, name)) for name in gone
    ]


def _about(host: Any, interface: str | None, way: Way | None, selector: Selector | None) -> str:
    """Say what of *host* a repair is about, by the options it was given."""
    where = host.id if interface is None else f"{host.id}/{interface}"
    port = "" if selector is None else f" for {selector.describe()}"
    only = {None: "", Way.OUT: ", in what it sends", Way.IN: ", in what it receives"}[way]
    return f"{where}{port}{only}"


def _why_not_repaired(netdev: str, ways: tuple[Way, ...]) -> str:
    """Return why *netdev* is not repaired by its name, or ``""``.

    What it sends is asked for by the name alone. For what it receives, otto has
    to find it in a listing.
    """
    unlisted = why_not_listed_alone(netdev) if Way.IN in ways else ""
    if unlisted:
        unlisted += "; '--direction out' repairs what it sends"
    return why_reserved(netdev) or unlisted


@final
@dataclass(slots=True)
class Repairing:
    """One repair, and what it has done so far."""

    host: Any
    impairer: LinkImpairer
    selector: Selector | None
    about: str
    """What of the host this is about, in words."""

    records: list[HostRepairRecord] = field(default_factory=list)
    refused: list[HostRepairRecord] = field(default_factory=list)
    """Those of :attr:`records` whose failure is that otto declined."""

    failures: list[Exception] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)

    unlisted: Exception | None = None
    """Why the host could not list its devices, once it was asked and could not."""

    container: str = ""
    """Which one of several replicas this is about."""

    def report(self) -> HostRepairReport:
        """Return what was done, or raise when something of it failed.

        A single error is raised as it came when there is nothing beside it to
        tell, and so is one that every site had, as on a host without ``tc``.
        """
        report = HostRepairReport(
            host_id=self.host.id,
            about=self.about,
            records=tuple(self.records),
            unread=tuple(self.unread),
            timed=has_timers(self.host),
        )
        if not (self.failures or self.unread):
            return report
        beside = any(r.cleared or r.kept or r.gone or r.timers_cancelled for r in self.records)
        if len({str(failure) for failure in self.failures}) == 1 and not (self.unread or beside):
            raise self.failures[0]
        raise HostRepairError(report)

    async def interface(self, netdev: str, ways: tuple[Way, ...]) -> None:
        """Repair *netdev*, which somebody named.

        Whether it is there is asked first, because a clear pauses the timers before
        it looks. When it is gone, only its timers are left to end.
        """
        listed: dict[str, dict[str, LinkInfo] | Exception] = {}
        await names_by(self.host, listed)
        links = listed[self.host.id]
        known, self.unlisted = (None, links) if isinstance(links, Exception) else (links, None)
        sites = [site_named(self.host, netdev, way, known, why=self.unlisted) for way in ways]
        refused = _why_not_repaired(sites[0].netdev, ways)
        if refused:
            raise ImpairmentRefusedError(refused)
        if await is_there(self.host, sites[0].netdev, unlisted=self.unlisted):
            await self._clear_all(sites)
        else:
            timers = await scan_timers(self.host, sites[0].is_of) if has_timers(self.host) else []
            await self._end_those_of(sites, timers, netdev)

    async def interface_in(
        self, network: "ContainerNetwork", named: str, ways: tuple[Way, ...]
    ) -> None:
        """Repair the interface *named* of a container that has this *network*."""
        from .container import interface_named

        links = await read_links(self.host, strict=True)
        netdev = interface_named(self.host.id, named, network, links)
        refused = _why_not_repaired(netdev, ways)
        if refused:
            raise ImpairmentRefusedError(refused)
        if netdev not in links:
            raise not_there(self.host, named)
        await self._clear_all([site_on(self.host, netdev, way, links=links) for way in ways])

    async def _clear_all(self, sites: list[Site]) -> None:
        async with turns_on(*sites):
            for site in sites:
                await self._clear(site)

    async def _end_those_of(
        self, sites: list[Site], timers: list[ImpairTimer], netdev: str
    ) -> None:
        """End those of *timers* that are for *sites*, whose interface *netdev* is gone."""
        gone = {site: covered for site in sites if (covered := self._timers_of(site, timers))}
        if not gone:
            raise not_there(self.host, netdev)
        for site, covered in gone.items():
            await self._end_timers(site, covered)

    async def whole_host(self, ways: tuple[Way, ...], *, narrowed: bool) -> None:
        """Repair every interface that otto has something on, or an expire timer for.

        Which ones is settled before the first change. The devices that serve no
        interface go last, and only when nothing was *narrowed*.
        """
        look = await _look(self.host, self.impairer)
        unread = [
            _not_listed(self.host, way, why) for way, why in look.unlisted.items() if way in ways
        ]
        if look.untimed is not None:
            unread.append(_not_listed(self.host, None, look.untimed))
        self.unread += [in_replica(self.host.id, self.container, line) for line in unread]
        self.unlisted = None if look.links is not None else look.unlisted.get(Way.IN)
        read = {reading.site: reading for reading in look.readings if not reading.serves_none}
        timed = [
            Site(self.host.id, taken_for(t.netdev, look.links), t.way, links=look.links)
            for t in look.timers
            if self.selector in (None, t.selector)
        ]
        sites = [site for site in dict.fromkeys([*read, *timed]) if site.way in ways]
        sites.sort(key=lambda site: _site_position(site.netdev, site.way))
        unused = [reading.own for reading in look.readings if reading.serves_none and reading.own]
        unused = [] if narrowed else unused
        named = [*(site.netdev for site in sites), *(own.netdev for own in unused)]
        in_use = await in_use_by_checks(self.host, named)
        for _netdev, both in itertools.groupby(sites, lambda site: site.netdev):
            of_one = list(both)
            async with turns_on(*of_one):
                for site in of_one:
                    timers = self._timers_of(site, look.timers)
                    await self._one_of_all(site, read.get(site), timers, look.unlisted, in_use)
        for own in unused:
            await self._discard_unused(own, in_use)

    def _timers_of(self, site: Site, timers: list[ImpairTimer]) -> list[ImpairTimer]:
        """Return those of *timers* that this repair ends on *site*."""
        covers = site_timers(site, self.selector, everything=self.selector is None)
        return [timer for timer in timers if covers(timer)]

    async def _one_of_all(
        self,
        site: Site,
        reading: SiteReading | None,
        timers: list[ImpairTimer],
        unlisted: dict[Way, Exception],
        in_use: set[str] | RuntimeError,
    ) -> None:
        """Repair *site*, which the look at the whole host has named, by what that found.

        Where otto cannot tell what the interface has, its *timers* are left as
        they are: one that is ended leaves its impairment there for good.
        """
        spared = why_spared(site.netdev, in_use)
        refused = "" if is_check_veth(site.netdev) else _why_not_repaired(site.netdev, (site.way,))
        why = unlisted.get(site.way) if reading is None else reading.failure
        if spared is not None:
            self._left(site, spared.why, busy=spared.busy)
        elif refused:
            self._fail(site, ImpairmentRefusedError(refused))
        elif why is not None:
            self._fail(site, self._unread_error(site, reading, why))
        elif reading is None:
            await self._only_timed(site, timers)
        elif (
            reading.view is not None
            and reading.view.root in _NOT_ALL_OTTOS
            and (kept := _left_alone(site, reading.view))
        ):
            look = by_hand(self.host, qdisc_command(site.netdev))
            self._left(site, f"{kept}; {look} shows it", busy=True)
        elif timers or (reading.view is not None and self._has_something(site, reading.view)):
            await self._clear(site)

    def _unread_error(self, site: Site, reading: SiteReading | None, why: Exception) -> Exception:
        """Return the error of a *site* that was not read, or whose way was not listed."""
        if reading is None:
            # Why is said once for the host, among what could not be listed.
            return LinkCommandFailedError(
                f"{site.describe()}: its expire timers were left as they are"
            )
        if isinstance(why, ValueError):  # a tree the impairer cannot make sense of
            return LinkCommandFailedError(f"{site.describe()} could not be read: {why}")
        return failed_read(self.host, why)

    def _has_something(self, site: Site, view: SiteView) -> bool:
        """Whether *view* has something for this repair on *site*, beside a timer.

        On what an interface sends that is a tree with otto's mark, or half of
        one, which the clear refuses. Anything else there is not otto's. On what
        it receives it is every device of otto's, impaired or not: one that an
        interrupted removal left can lose everything the interface receives.
        """
        tree = view.tree
        if self.selector is not None and (
            tree.kind == "whole" or (tree.kind == "scoped" and self.selector not in tree.selectors)
        ):
            return False
        return site.way is Way.IN or is_ottos_tree(tree) or view.root is RootKind.PARTS

    async def _only_timed(self, site: Site, timers: list[ImpairTimer]) -> None:
        """Repair *site*, which nothing but its *timers* names."""
        try:
            there = await is_there(self.host, site.netdev, unlisted=self.unlisted)
        except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
            self._fail(site, failed_read(self.host, e))
            return
        if there:
            await self._clear(site)
        else:
            await self._end_timers(site, timers)

    async def _clear(self, site: Site) -> None:
        """Clear *site*, and record what that did, also when it failed."""
        change = _change(self.host, self.impairer, site, self.selector)
        failure: Exception | None = None
        try:
            await clear_site(change)
        except ImpairmentRefusedError as e:
            failure = e
        except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
            # Nothing of otto's is there any more, which is what a repair is for.
            failure = None if change.gone else failed_read(self.host, e)
        done = change.outcome
        self._record(
            HostRepairRecord(
                netdev=site.netdev,
                way=site.way,
                selector=self.selector,
                cleared=done.cleared or done.root_removed,
                timers_cancelled=done.timers_cancelled,
                gone=change.gone,
                kept=done.kept,
            ),
            failure,
        )

    async def _end_timers(self, site: Site, timers: list[ImpairTimer]) -> None:
        """End the *timers* of *site*, whose interface is gone, or repair it when it is back."""
        done, failure, gone = Discarded(), None, True

        async def still_gone() -> bool:
            return not await is_there(self.host, site.netdev)

        try:
            gone = await discard_found(self.host, timers, done, still=still_gone)
        except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
            failure = failed_read(self.host, e)
        if not gone:
            await self._clear(site)
            return
        if done.unconfirmed:
            left = LinkCommandFailedError(
                f"expire timer(s) {pids_text(done.unconfirmed)} may still run"
            )
            left.__cause__ = failure
            failure = left
        self._record(
            HostRepairRecord(
                netdev=site.netdev,
                way=site.way,
                selector=self.selector,
                timers_cancelled=len(done.gone),
                gone=True,
            ),
            failure,
        )

    async def _discard_unused(self, own: OwnDevice, in_use: set[str] | RuntimeError) -> None:
        """Remove *own*, which serves no interface, unless something keeps it."""
        spared = why_spared(own.netdev, in_use)
        record = HostRepairRecord(netdev=own.name, way=None)
        if spared is not None:
            self._left(own, spared.why, busy=spared.busy)
            return
        failure: Exception | None = None
        try:
            kept = await discard_unused(self.host, self.impairer, own)
            record = replace(record, kept=kept, cleared=not kept)
        except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
            failure = failed_read(self.host, e)
        self._record(record, failure)

    def _left(self, what: Site | OwnDevice, why: str, *, busy: bool) -> None:
        """Record that *what* was left alone, which is a failure unless a link check is *busy*."""
        record = (
            HostRepairRecord(netdev=what.netdev, way=what.way, selector=self.selector)
            if isinstance(what, Site)
            else HostRepairRecord(netdev=what.name, way=None)
        )
        if busy:
            self._record(replace(record, kept=why), None)
        else:
            self._record(record, LinkCommandFailedError(why))

    def _fail(self, site: Site, error: Exception) -> None:
        """Record that nothing was done on *site*, because of *error*."""
        record = HostRepairRecord(netdev=site.netdev, way=site.way, selector=self.selector)
        self._record(record, error)

    def _record(self, record: HostRepairRecord, failure: Exception | None) -> None:
        """Add *record*, with its *failure* if there is one."""
        if failure is not None:
            self.failures.append(failure)
            record = replace(record, failure=_reason(self.host.id, failure))
        if self.container:
            record = replace(record, container=self.container)
        self.records.append(record)
        if isinstance(failure, ImpairmentRefusedError):
            self.refused.append(record)


_REFUSALS_OF_ALL = (
    "the refusals. An interface with nothing of otto's on it is passed over. One that has "
    "something of otto's and also a qdisc without otto's mark can be REFUSED. The others are still "
    "repaired then, and the repair ends with an error"
)
_CARRIED = {Way.OUT: "what the interface sends", Way.IN: "what the interface receives"}


def _plan_repair(
    host: Any,
    impairer: LinkImpairer,
    interface: str | None,
    ways: tuple[Way, ...],
    selector: Selector | None,
) -> DryRunPlan:
    """Preview :func:`repair` without a command to *host*."""
    refusals = _REFUSALS_OF_ALL if interface is None else None
    words, timers = CONTAINER_WORDS if changed_from_parent(host) else HOST_WORDS, has_timers(host)
    unchecked = unchecked_of_repair(words, selector, refusals=refusals, timers=timers)
    if changed_from_parent(host):
        unchecked.insert(0, _not_looked_up(host))
    if interface is not None:
        sites = [Site(host.id, interface, way) for way in ways]
        would = [
            line
            for site in sites
            for line in preview_repair(
                site,
                site.describe(),
                impairer,
                selector,
                timers_of=f"of {_CARRIED[site.way]}" if timers else None,
            )
        ]
        return DryRunPlan(would, [f"whether {host.id} has an interface {interface!r}", *unchecked])
    which = "" if len(ways) > 1 else f", only of {_CARRIED[ways[0]]}"
    port = "" if selector is None else f", only for {selector.describe()}"
    ended = ", and end every expire timer" if timers else ""
    would = [f"{host.id}: clear every interface with otto's mark{ended}{which}{port}"]
    if not (which or port):
        would.append(f"{host.id}: remove every device of otto's that serves no interface")
    timed = " or a timer" if timers else ""
    return DryRunPlan(would, [f"which interfaces of {host.id} have otto's mark{timed}", *unchecked])
