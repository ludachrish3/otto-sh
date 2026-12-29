"""The types that name one interface on one host, and what is known about it.

A :class:`Site` is the place an impairment lives (a host, a netdev and the
direction of traffic it shapes); a :class:`SiteRecord` is what was verified
there; a :class:`SiteOwner` is the link's own words for error text. None of
them reads or changes a host: the functions in :mod:`otto.link.sitecore` do.
"""

import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING

from typing_extensions import final

from .model import Way
from .params import ImpairmentParams, Selector

if TYPE_CHECKING:
    from .placement import Placement

__all__ = ["Site", "SiteOwner", "SiteRecord", "Way", "repair_line", "site_of"]


@final
@dataclass(frozen=True, slots=True)
class Site:
    """One interface on one host, and the way across it."""

    host_id: str
    netdev: str
    way: Way = Way.OUT

    def describe(self) -> str:
        """Return ``host/netdev``, with `` (in)`` for what it receives."""
        return f"{self.host_id}/{self.netdev}{self.way.mark}"


@final
@dataclass(frozen=True, slots=True)
class SiteRecord:
    """What was verified present on one :class:`Site` after a change."""

    host_id: str
    netdev: str
    way: Way
    params: ImpairmentParams
    selector: Selector | None = None
    exempt: tuple[str, ...] = ()


def site_of(placement: "Placement") -> Site:
    """Return the site a link placement lands on."""
    return Site(placement.host_id, placement.netdev, placement.way)


def repair_line(link: str | None, selector: Selector | None) -> str:
    """Build the exact ``otto link repair`` line that clears *selector* on *link*, or all of it.

    A *link* of ``None`` is the sweep, for where no link places. It takes no
    port. A link's name can be anything, so it is quoted as one word for the
    shell, and one that starts with a dash, which
    :func:`~otto.host.shell_quote.shell_operand` refuses, is written where the
    command takes it for no option.
    """
    if link is None:
        return "otto link repair --all"
    flags: list[str] = []
    if selector is not None:
        flags += ["--port", selector.port_text]
        flags += ["--proto", selector.proto] if selector.proto else []
        flags += ["--side", selector.side] if selector.side else []
    name = shlex.quote(link)
    words = [*flags, "--", name] if link.startswith("-") else [name, *flags]
    return " ".join(["otto link repair", *words])


@final
@dataclass(frozen=True, slots=True)
class SiteOwner:
    """The link a site belongs to, and every word of an error text that comes from it.

    The functions that change a site know nothing of links, so they ask here
    what a refusal is about and what the user can run.
    """

    link_id: str
    """The timer sentinel's id, and the id error texts print."""

    name: str | None
    """The link's name, or its id, as the collision text and its repair hint print it. ``None``
    where no link places and only a sweep clears the site."""

    direction: str
    """The placement's direction value, printed by the collision text."""

    finds_timers: bool = True
    """Its repair finds an expire timer whose impairment is gone. The sweep does not, for what an
    interface sends: it looks for impairments, and at the timers of those."""

    @property
    def whole(self) -> str:
        """What an impairment of all ports is called."""
        return "whole-link"

    @property
    def repairs(self) -> str:
        """What a repair is of, after the word *repair*."""
        return "the link"

    def subject(self, site: Site) -> str:  # noqa: ARG002 — a link is one, wherever it places
        """Return what already has an impairment that is in the way on *site*."""
        return f"link {self.link_id}"

    def sends_only_hint(self, host_id: str) -> str:
        """Return the option that impairs only what *host_id* sends."""
        return f"--from {host_id}"

    @property
    def look_line(self) -> str:
        """The command that shows what is impaired."""
        return "otto link list"

    def repair_line(self, selector: Selector | None) -> str:
        """Return the command that clears *selector* here, or all of it (:func:`repair_line`)."""
        return repair_line(self.name, selector)
