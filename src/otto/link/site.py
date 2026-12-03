"""The types that name one interface on one host, and what is known about it.

A :class:`Site` is the place an impairment lives (a host, a netdev and the
direction of traffic it shapes); a :class:`SiteRecord` is what was verified
there; a :class:`SiteOwner` is the link's own words for error text. None of
them reads or changes a host: the functions in :mod:`otto.link.sitecore` do.
"""

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING

from typing_extensions import final

from .params import ImpairmentParams, Selector

if TYPE_CHECKING:
    from .placement import Placement

__all__ = ["Site", "SiteOwner", "SiteRecord", "Way", "site_of"]


class Way(enum.Enum):
    """Which way across the interface the impairment shapes traffic."""

    OUT = "out"
    IN = "in"


@final
@dataclass(frozen=True, slots=True)
class Site:
    """One interface on one host, and the way across it."""

    host_id: str
    netdev: str
    way: Way = Way.OUT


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
    """Return the site a link placement lands on: its host and netdev, outbound."""
    return Site(placement.host_id, placement.netdev, Way.OUT)


@final
@dataclass(frozen=True, slots=True)
class SiteOwner:
    """The link a site belongs to, as its error texts name it."""

    link_id: str
    """The timer sentinel's id, and the id error texts print."""

    name: str
    """The link's name, or its id, as the collision text and its repair hint print it."""

    direction: str
    """The placement's direction value, printed by the collision text."""
