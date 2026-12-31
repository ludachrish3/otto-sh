"""How the impairment verbs of a host reach the link code, and what they return.

The host classes are below :mod:`otto.link`, so their verbs call what
this slot holds. ``otto/link/__init__.py`` fills it. That runs before any
module of the package is imported, this one included, so a host built in Python
finds the slot filled. The slot holds a loader: the link code itself is
imported when a verb first runs.

This module imports nothing else of otto's when it is loaded, because every
command that builds a unix host loads it.
"""

import re
import shlex
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from typing_extensions import final, override

if TYPE_CHECKING:
    from .manage import DryRunPlan
    from .model import Way
    from .options import ImpairRequest
    from .params import ImpairmentParams, Selector


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HostImpairment:
    """One thing of otto's on an interface of a host: an impairment, or what is left of one."""

    netdev: str
    """The interface, or otto's own device when that serves none."""

    way: "Way | None"
    """Whether it is on what the interface sends or receives; ``None`` for a device of
    otto's that serves no interface."""

    params: "ImpairmentParams | None" = None
    """The impairment; ``None`` when there is none that otto recognizes as its own, or when
    the host does not say what it is. :attr:`leftover` then says which. Empty, in the
    report of an impair, when nothing is left of it."""

    selector: "Selector | None" = None
    """The traffic it is scoped to; ``None`` = all of it."""

    exempt: tuple[str, ...] = ()
    """The traffic that the guard there lets past the impairment, one text for each kind. When
    everything the interface receives is lost, that is lost too."""

    timer_seen: bool = False
    """The host listed a process with the tag of an expire timer for this. That none was
    listed does not prove that there is none."""

    expired: bool = False
    """The timer that an impair started had already cleared this when otto looked for it."""

    leftover: str = ""
    """What of otto's is there that does not count as an impairment, in words. It can name one
    of which nobody can say whether anything goes through it."""

    warning: str = ""
    """What is wrong with how the interface receives. Either all of it is lost, or it is why
    otto's device has to stay. Every entry of that interface and way has it."""

    container: str = ""
    """The short id of the container it is in, when a container host has several replicas."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HostImpairments:
    """Everything of otto's found on one host's interfaces, whoever placed it.

    ``str()`` of this is what ``otto host <id> impairments`` prints.
    """

    host_id: str
    """The host that was read."""

    entries: tuple[HostImpairment, ...] = ()
    """One for each interface, way and selector, sorted by them."""

    interface: str | None = None
    """The one interface that was asked for; ``None`` = all."""

    unread: tuple[str, ...] = ()
    """One sentence for each read that failed, whatever interface was asked for. When there is
    one, :attr:`entries` may be incomplete."""

    dry_run: bool = False
    """Nothing was read, because this was a dry run."""

    @override
    def __str__(self) -> str:
        if self.dry_run:
            return (
                f"dry run — no command was sent to {self.host_id}, so its impairments were not read"
            )
        by_netdev: dict[tuple[str, str], list[HostImpairment]] = {}
        for entry in self.entries:
            by_netdev.setdefault((entry.container, entry.netdev), []).append(entry)
        lines = [
            line
            for (container, netdev), entries in by_netdev.items()
            for line in interface_rows(f"{with_replica(self.host_id, container)}@{netdev}", entries)
        ]
        lines += self.unread
        if lines:
            return "\n".join(lines)
        where = "" if self.interface is None else f" on {self.interface}"
        return f"no impairments of otto's were found{where}"

    def __otto_cli_report__(self) -> str:
        """Return :func:`str` of this, the text the command line prints."""
        return str(self)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HostImpairReport:
    """What an impair of one host's interface left there, as read back.

    ``str()`` of this is what ``otto host <id> impair`` prints.
    """

    host_id: str
    """The host that was impaired."""

    applied: tuple[HostImpairment, ...] = ()
    """One for each way across the interface, what it sends first. One whose parameters are empty
    was cleared."""

    plan: "DryRunPlan | None" = None
    """What a dry run would have done; ``None`` for a real run."""

    @override
    def __str__(self) -> str:
        if self.plan is not None:
            return _plan_text(self.host_id, self.plan)
        # A change of one port knows only that port, so the row is about it, and not about all
        # that the interface sends or receives.
        place = next((_with_port(entry.netdev, entry.selector) for entry in self.applied), "")
        entries = [replace(entry, selector=None) for entry in self.applied]
        first, *rest = interface_rows(f"{self.host_id}/{place}", entries)
        return "\n".join([f"impaired {first}", *rest])

    def __otto_cli_report__(self) -> str:
        """Return :func:`str` of this, the text the command line prints."""
        return str(self)


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HostRepairRecord:
    """What a repair did on one way across an interface, or with one device of otto's."""

    netdev: str
    """The interface, or otto's own device when that serves none."""

    way: "Way | None"
    """Whether it is what the interface sends or receives; ``None`` for a device of otto's that
    serves no interface."""

    selector: "Selector | None" = None
    """The one port, or range, that was to be repaired; ``None`` = everything."""

    cleared: bool = False
    """Something of otto's was removed, and seen gone."""

    timers_cancelled: int = 0
    """How many expire timers were seen gone after otto ended them."""

    gone: bool = False
    """The host does not have the interface any more. Only its expire timers were there."""

    kept: str = ""
    """Why something of otto's stays there, though that is no failure; else empty."""

    failure: str = ""
    """What went wrong; else empty. It can stand beside :attr:`cleared`."""

    container: str = ""
    """The short id of the container, when a container host has several replicas."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class HostRepairReport:
    """What a repair of one host's interfaces cleared, and what it left.

    ``str()`` of this is what ``otto host <id> repair`` prints.
    """

    host_id: str
    """The host that was repaired."""

    about: str = ""
    """What of the host the repair was about, in words; empty = the whole host."""

    records: tuple[HostRepairRecord, ...] = ()
    """One for each way across each interface that was looked at, in that order, and after them
    one for each device of otto's that serves no interface."""

    unread: tuple[str, ...] = ()
    """One sentence for each listing that failed though the repair needed it. When there is one,
    something of otto's may be there that no record names."""

    plan: "DryRunPlan | None" = None
    """What a dry run would have done; ``None`` for a real run."""

    timed: bool = True
    """Whether an expire timer can be of the host (:func:`~otto.link.target.has_timers`). Without
    one, the text speaks of none."""

    @override
    def __str__(self) -> str:
        if self.plan is not None:
            return _plan_text(self.host_id, self.plan)
        cleared = [place_text(self.host_id, record) for record in self.records if record.cleared]
        failed = bool(self.unread) or any(record.failure for record in self.records)
        ended = sum(record.timers_cancelled for record in self.records)
        rows = [
            row
            for record in self.records
            for row in _record_rows(self.host_id, record, timed=self.timed)
        ]
        rows += [f"  {line}" for line in self.unread]
        if not (cleared or ended or rows):
            return f"nothing of otto's was found on {self.about or self.host_id}"
        head = "repaired"
        if failed:
            head = "partially repaired" if cleared or ended else "could not repair"
        what = ", ".join(cleared) or ("nothing" if failed else "(nothing to clear)")
        timers = f", timers cancelled {ended}" if self.timed else ""
        first = f"{head} {self.host_id}: cleared {what}{timers}"
        # Both ways across an interface that is gone say so with the same line.
        return "\n".join([first, *dict.fromkeys(rows)])

    def __otto_cli_report__(self) -> str:
        """Return :func:`str` of this, the text the command line prints."""
        return str(self)


def place_text(host_id: str, record: HostRepairRecord) -> str:
    """Return the place *record* is about, as messages name it, and its port."""
    way = "" if record.way is None else record.way.mark
    where = f"{with_replica(host_id, record.container)}/{record.netdev}{way}"
    return _with_port(where, record.selector)


def failure_text(host_id: str, record: HostRepairRecord) -> str:
    """Return the failure of *record* with the place it is about."""
    if not record.failure.startswith(f"{host_id}/{record.netdev}"):
        return f"{place_text(host_id, record)}: {record.failure}"
    return in_replica(host_id, record.container, record.failure)


def _record_rows(host_id: str, record: HostRepairRecord, *, timed: bool) -> list[str]:
    """Return what there is to say of *record* beside that it was cleared.

    Where no expire timer can be of the host (not *timed*), an interface that is gone
    disappeared during the repair, and otto's device for what it received can be left.
    """
    where, rows = place_text(host_id, record), []
    gone = f"{with_replica(host_id, record.container)}/{record.netdev}"
    if record.gone and timed:
        rows.append(f"{gone} is gone; only its expire timers were left to end")
    elif record.gone:
        said = f"{gone} disappeared during the repair"
        if record.way is not None and not record.way.mark:
            rows.append(said)
        else:
            rows.append(f"{said}; {device_can_be_left(host_id)}")
    if record.kept:
        what = (
            "otto's tree stays"
            if record.way is not None and not record.way.mark
            else ("otto's device stays")
        )
        rows.append(f"{where}: {what}: {record.kept}")
    if record.failure:
        rows.append(failure_text(host_id, record))
    return [f"  {row}" for row in rows]


def _plan_text(host_id: str, plan: "DryRunPlan") -> str:
    """Return a dry run's *plan* for *host_id* as text."""
    # Imported here: every command that builds a unix host loads this module.
    from ..result import dry_run_lines

    return "\n".join(dry_run_lines(host_id, plan.would, plan.unchecked))


def with_replica(host_id: str, container: str) -> str:
    """Return *host_id* with the *container* that is meant of several replicas, if one is."""
    return f"{host_id}[{container}]" if container else host_id


def device_can_be_left(host_id: str) -> str:
    """Say what an interface that disappeared can leave behind, and what removes it."""
    return (
        "otto's device for what it received can be left, and "
        f"'otto host {shlex.quote(host_id)} repair' removes it"
    )


def in_replica(host_id: str, container: str, said: str) -> str:
    """Return *said* beginning with the host it is about, and its replica *container* if any.

    Most errors begin with the host's id themselves, without the replica.
    """
    named = with_replica(host_id, container)
    if re.match(rf"{re.escape(host_id)}(?![\w.-])", said):
        return f"{named}{said.removeprefix(host_id)}"
    return f"{named}: {said}"


def _with_port(place: str, selector: "Selector | None") -> str:
    """Return *place* with the port that something there is about, if it is about one."""
    return place if selector is None else f"{place} {selector.describe()}"


def interface_rows(place: str, entries: list[HostImpairment]) -> list[str]:
    """Return the row of *place*, and beneath it its selectors, exemptions and warnings."""
    cells: list[str] = []
    beneath: list[str] = []
    for way in dict.fromkeys(entry.way for entry in entries):
        found = [entry for entry in entries if entry.way is way]
        if way is None:
            cells += [_found_text(entry) for entry in found]
            continue
        said = [_found_text(entry) for entry in found if entry.selector is None]
        of_ports = [entry.params for entry in found if entry.selector and entry.params is not None]
        if of_ports:
            said.append(f"port-scoped ({len(of_ports)})")
        cells.append(f"{way.value}: {'; '.join(said) or 'leftover'}")
        beneath += [
            f"  {way.value}  {entry.selector.describe()}  {_found_text(entry)}"
            for entry in found
            if entry.selector is not None
        ]
        exempt = next((entry.exempt for entry in found if entry.exempt), ())
        if exempt:
            beneath.append(f"  {way.value} exempt: {', '.join(exempt)}")
        warning = next((entry.warning for entry in found if entry.warning), "")
        if warning:
            beneath.append(f"  {way.value} warning: {warning}")
    return [f"{place}  {'  '.join(cells)}", *beneath]


def _found_text(entry: HostImpairment) -> str:
    """Say what *entry* is, without where it is."""
    parts = [] if entry.params is None else [entry.params.describe() or "cleared"]
    if entry.leftover:
        parts.append(f"leftover: {entry.leftover}")
    timer = " (timer seen)" if entry.timer_seen else " (expired already)" if entry.expired else ""
    return "; ".join(parts) + timer


class HostForm(Protocol):
    """What the link code does for a unix host's verbs. :mod:`otto.link.host_form` is it."""

    async def impairments(self, host: Any, *, interface: str | None) -> HostImpairments:
        """Read what is on *host*, for :meth:`~otto.host.impair_verbs.ImpairVerbs.impairments`."""
        ...

    async def impair(
        self,
        host: Any,
        *,
        request: "ImpairRequest",
        interface: str | None,
        direction: "Way | str | None",
    ) -> HostImpairReport:
        """Impair an interface of *host*, for :meth:`~otto.host.impair_verbs.ImpairVerbs.impair`."""
        ...

    def impaired(
        self,
        host: Any,
        *,
        request: "ImpairRequest",
        interface: str | None,
        direction: "Way | str | None",
    ) -> AbstractAsyncContextManager[HostImpairReport]:
        """Impair one for a block, for :meth:`~otto.host.impair_verbs.ImpairVerbs.impaired`."""
        ...

    async def repair(
        self,
        host: Any,
        *,
        interface: str | None,
        direction: "Way | str | None",
        selector: "Selector | None",
    ) -> HostRepairReport:
        """Clear what otto has on *host*, for :meth:`~otto.host.impair_verbs.ImpairVerbs.repair`."""
        ...


@dataclass(slots=True)
class _HostFormSlot:
    """Where the loader of the host form is kept."""

    loader: Callable[[], HostForm] | None = None


_slot: _HostFormSlot = _HostFormSlot()
"""The one slot, written only by :func:`install_host_form`."""


def install_host_form(loader: Callable[[], HostForm]) -> None:
    """Keep *loader*, which imports the host form when a verb first needs it.

    Privileged: only ``otto/link/__init__.py`` calls it.
    """
    _slot.loader = loader


def host_form() -> HostForm:
    """Return the link code that a unix host's verbs call, importing it on the first call."""
    if _slot.loader is None:
        raise LookupError("nothing installed the host form; 'import otto.link' does")
    return _slot.loader()
