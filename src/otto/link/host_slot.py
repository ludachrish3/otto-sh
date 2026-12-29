"""How a unix host's own impairment verbs reach the link code, and what they return.

:class:`~otto.host.UnixHost` is below :mod:`otto.link`, so its verbs call what
this slot holds. ``otto/link/__init__.py`` fills it. That runs before any
module of the package is imported, this one included, so a host built in Python
finds the slot filled. The slot holds a loader: the link code itself is
imported when a verb first runs.

This module imports nothing else of otto's when it is loaded, because every
command that builds a unix host loads it.
"""

from collections.abc import Callable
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
        by_netdev: dict[str, list[HostImpairment]] = {}
        for entry in self.entries:
            by_netdev.setdefault(entry.netdev, []).append(entry)
        lines = [
            line
            for netdev, entries in by_netdev.items()
            for line in _interface_rows(f"{self.host_id}@{netdev}", entries)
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
        first, *rest = _interface_rows(f"{self.host_id}/{place}", entries)
        return "\n".join([f"impaired {first}", *rest])

    def __otto_cli_report__(self) -> str:
        """Return :func:`str` of this, the text the command line prints."""
        return str(self)


def _plan_text(host_id: str, plan: "DryRunPlan") -> str:
    """Return a dry run's *plan* for *host_id* as text."""
    # Imported here: every command that builds a unix host loads this module.
    from ..result import dry_run_lines

    return "\n".join(dry_run_lines(host_id, plan.would, plan.unchecked))


def _with_port(place: str, selector: "Selector | None") -> str:
    """Return *place* with the port that something there is about, if it is about one."""
    return place if selector is None else f"{place} {selector.describe()}"


def _interface_rows(place: str, entries: list[HostImpairment]) -> list[str]:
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
        """Read what is on *host*, for :meth:`~otto.host.unix_host.UnixHost.impairments`."""
        ...

    async def impair(
        self,
        host: Any,
        *,
        request: "ImpairRequest",
        interface: str | None,
        direction: "Way | str | None",
    ) -> HostImpairReport:
        """Impair an interface of *host*, for :meth:`~otto.host.unix_host.UnixHost.impair`."""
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
