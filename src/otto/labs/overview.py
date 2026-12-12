"""What ``otto lab show`` shows: a loaded lab's hosts and links, as plain values.

A pure read of a built :class:`~otto.labs.loader.Lab`: nothing is contacted,
probed or resolved. Each host is named by what a reader needs to recognise
and reach it -- its id, its class, its address, its transports and the
products ingest attached -- and each link by its id, its two endpoints and
its protocol. Cells are strings (and lists of strings). The per-host record and its
block drawer live in :mod:`otto.host.overview`; the CLI draws the
whole lab (:func:`otto.cli.show_lab.render_lab`).
"""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..host.errors import ReachFailure
from ..host.host import HostOverview
from ..host.overview import LOCAL_ADDRESS, host_overview, reach_path

if TYPE_CHECKING:
    from ..lab_view import LabView
    from ..link.model import LinkEndpoint

__all__ = [
    "LOCAL_ADDRESS",
    "HostOverview",
    "LabOverview",
    "LinkOverview",
    "host_overview",
    "lab_overview",
]


@dataclass
class LinkOverview:
    """One link, as ``otto lab show`` names it."""

    id: str
    a: str
    """The first endpoint: ``host`` or ``host:interface``."""

    b: str
    """The second endpoint, in the same form."""

    protocol: str


@dataclass
class LabOverview:
    """The lab: its name, its hosts in lab order, its links in declaration order."""

    name: str
    hosts: list[HostOverview] = field(default_factory=list)
    links: list[LinkOverview] = field(default_factory=list)


def _endpoint(end: "LinkEndpoint") -> str:
    return f"{end.host}:{end.interface}" if end.interface else end.host


def _fill_reach(record: HostOverview, path: "list[str] | ReachFailure", lab: "LabView") -> None:
    """Set *record*'s reach from *path*, naming no host outside *lab* (its scope applied).

    A hop outside the lab is dropped from the path and noted by
    ``via_outside``; a failure keeps only the ids the lab holds.
    """
    if isinstance(path, ReachFailure):
        ids = tuple(host_id for host_id in path.ids if host_id in lab.hosts)
        record.reach_failure = ReachFailure(path.kind, ids)
        return
    record.reach = [host_id for host_id in path if host_id in lab.hosts]
    record.via_outside = len(record.reach) != len(path)


def lab_overview(lab: "LabView") -> LabOverview:
    """Return *lab*'s hosts and links as :class:`LabOverview` values, contacting nothing.

    Each host's reach is filled with its scope applied: no id outside *lab*
    appears in ``reach`` or ``reach_failure``.
    """
    hosts = []
    for host in lab.hosts.values():
        record = host_overview(host)
        _fill_reach(record, reach_path(host), lab)
        hosts.append(record)
    links = [
        LinkOverview(id=link.id, a=_endpoint(link.a), b=_endpoint(link.b), protocol=link.protocol)
        for link in lab.links
    ]
    return LabOverview(name=lab.name, hosts=hosts, links=links)
