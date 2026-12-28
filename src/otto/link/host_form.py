"""What a unix host's own impairment verbs do, on that host alone.

:mod:`otto.link.host_slot` hands this module to :class:`~otto.host.UnixHost`
when a verb first runs. No lab is needed: otto's own marks say what is otto's,
and the host's ``netem_capable`` field says whether otto may look.
"""

from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from typing_extensions import final

from ..errors import OttoError
from ..host.host import is_dry_run
from .host_reads import (
    SiteReading,
    is_failed_read,
    is_ottos_tree,
    read_received,
    read_sent,
)
from .host_slot import HostImpairment, HostImpairments
from .hostio import (
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
)
from .manage import first_failure, impairer_for
from .params import ImpairmentParams, LinkImpairer, ScopedState, Selector, selector_order
from .placement import is_netem_capable, not_netem_capable
from .receive import NOT_CREATED, HookKind, own_devices, read_links
from .sentinel import ImpairTimer
from .site import Site, Way
from .sitecore import SiteView, exempt_of, site_timers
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
            self.unread.append(f"{where} could not be read: {self.reason(reading.failure, where)}")
            if reading.own is not None:
                left = f"otto's device {reading.own.name}, {_USE_UNKNOWN}"
                self._add(HostImpairment(netdev=site.netdev, way=site.way, leftover=left))
        elif reading.serves_none:
            self._add(HostImpairment(netdev=site.netdev, way=None, leftover=_SERVES_NONE))
        elif reading.view is not None:
            if _may_be_fed(reading.view):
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


def _may_be_fed(view: SiteView) -> bool:
    """Whether otto's device in *view* has an impairment, and it does not show what gets there.

    Only otto's own redirect in the first place sends it all that is received.
    A mirror sends copies, a filter before the redirect takes packets away, and
    what else is in the hook may be of a kind this does not read.
    """
    side, outputs = view.side, view.outputs
    if side is None or outputs is None or side.takes_all or side.hook is not HookKind.FOREIGN:
        return False
    return outputs.state.kind in ("whole", "scoped")


def _entries_of(site: Site, view: SiteView) -> list[HostImpairment]:
    """Return the entries for what one read found on *site*."""
    tree = view.tree
    of_site = HostImpairment(
        netdev=site.netdev,
        way=site.way,
        exempt=tuple(exempt_of(tree)),
        warning=_warning(view),
    )
    if view.outputs is not None and _may_be_fed(view):
        left = (
            f"otto's device {view.device} with {_impaired_text(view.outputs.state)}, "
            "but whether anything received goes through it could not be determined"
        )
        entries = [replace(of_site, leftover=left, exempt=())]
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


def _impaired_text(tree: ScopedState) -> str:
    """Return the impairments of *tree* in words."""

    def said(params: ImpairmentParams) -> str:
        return params.describe() or "parameters that tc does not show"

    if tree.whole is not None:
        return said(tree.whole)
    return ", ".join(
        f"{said(tree.selectors[selector][1])} on {selector.describe()}"
        for selector in sorted(tree.selectors, key=selector_order)
    )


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
    # What is on the device itself: behind a strange hook `view.tree` is clean whatever that is.
    on_device = view.tree if view.outputs is None else view.outputs.state
    if view.side is not None and view.side.hook in (HookKind.NONE, HookKind.EMPTY):
        state = "to which nothing is redirected"
    elif on_device.kind == "foreign":
        state = f"whose qdisc {_NOT_RECOGNIZED}"
    else:
        state = "which impairs nothing"
    return f"otto's device {view.device}, {state}"


def _position(entry: HostImpairment) -> list[Any]:
    """Return where *entry* is sorted: by interface, what it sends first, and by selector."""
    port = [] if entry.selector is None else selector_order(entry.selector)
    return [entry.way is None, entry.netdev, entry.way is Way.IN, port]
