"""Runtime ``Link`` model — the unified edge object across all provenances.

One type regardless of where the link came from, so the CLI, topology
derivation, and monitor GUI all speak the same object (foundation spec §6).
"""

import enum
import hashlib
from dataclasses import dataclass

from typing_extensions import final


class Way(enum.Enum):
    """Which way across an interface an impairment shapes traffic."""

    OUT = "out"
    """What the host sends on it."""

    IN = "in"
    """What the host receives on it."""

    @property
    def mark(self) -> str:
        """What a message puts after an interface's name, which is nothing for ``OUT``."""
        return " (in)" if self is Way.IN else ""


@final
@dataclass(frozen=True, slots=True)
class TargetId:
    """Which interface of which container, by what no later one of either has again.

    A container that is restarted gets a new network with a new file, and in one network the
    kernel gives an index only once. So a command that comes late misses, and never
    reaches a successor of the same name.
    """

    container_id: str
    """Docker's id of the container."""

    network_file: str
    """The file of its network on the docker host."""

    index: int
    """The interface's index in that network."""

    @property
    def address(self) -> str:
        """How ``tc`` is told of the interface by its index."""
        return f"if{self.index}"


class Provenance(enum.Enum):
    """Where a link came from."""

    IMPLICIT = "implicit"
    """Derived from a host's ``hop`` chain (the ssh/telnet management path)."""

    DECLARED = "declared"
    """Declared in ``lab.json``'s ``links`` section (a data-plane route)."""

    DYNAMIC = "dynamic"
    """Realized by otto tunnels; reserved for topology overlays."""


@final
@dataclass(frozen=True, slots=True)
class LinkEndpoint:
    """One end of a link: a host, optionally pinned to a named interface."""

    host: str
    """Host id (see ``make_host_id``)."""

    interface: str | None = None
    """Netdev name (a key in the host's ``interfaces`` map); ``None`` = the
    management ``ip`` / the host's sole interface."""

    ip: str = ""
    """Resolved address of this end (empty when unresolvable, e.g. a sentinel
    parsed without lab context)."""

    port: int | None = None
    """Reserved/observed-port metadata for this end."""


def _endpoint_key(e: LinkEndpoint) -> tuple[str, str]:
    return (e.host, e.interface or "")


def make_link_id(*, a: LinkEndpoint, b: LinkEndpoint, protocol: str) -> str:
    """Deterministic id for the *route* ``a <-> b`` over *protocol*.

    STABILITY CONTRACT — changing this algorithm invalidates every recorded
    static route id across otto versions:

    - endpoints are sorted by ``(host, interface or "")`` so a<->b == b<->a;
    - a ``None`` interface falls back to ``''`` in the canonical string;
    - *protocol* is lowercased, so a route declared ``"udp"`` and one declared
      ``"UDP"`` reconcile to the same id;
    - **ports and ips are excluded** — the id names the route, not any one
      observation of it;
    - format: ``"lnk-"`` + first 12 hex chars of sha256 over
      ``"{lo.host}|{lo.interface or ''}|{hi.host}|{hi.interface or ''}|{protocol.lower()}"``.
    """
    lo, hi = sorted((a, b), key=_endpoint_key)
    canon = f"{lo.host}|{lo.interface or ''}|{hi.host}|{hi.interface or ''}|{protocol.lower()}"
    return "lnk-" + hashlib.sha256(canon.encode()).hexdigest()[:12]


def make_static_link_id(*, a: LinkEndpoint, b: LinkEndpoint, name: str | None) -> str:
    """Readable handle for a static link — the declared ``name`` or ``a--b``.

    No hash: static links (implicit hop edges, declared routes) are described
    connectivity, not otto tunnels, so they never wear the ``lnk-<hex>`` form.
    Endpoints are sorted so ``a<->b`` and ``b<->a`` yield the same handle.
    """
    if name:
        return name
    lo, hi = sorted((a, b), key=_endpoint_key)
    return f"{lo.host}--{hi.host}"


@final
@dataclass(frozen=True, slots=True)
class Link:
    """An edge between two endpoints, from any provenance."""

    a: LinkEndpoint
    b: LinkEndpoint
    protocol: str = "tcp"
    provenance: Provenance = Provenance.DECLARED
    id: str = ""
    """Static id, auto-computed when empty via ``make_static_link_id``
    (readable ``name``/``a--b`` handle)."""
    name: str | None = None
    """Optional friendly handle from the lab data."""
    impair: str | None = None
    """In-path middlebox host id servicing this link's impairment (spec §10);
    ``None`` = endpoint-anchored impairment."""

    def __post_init__(self) -> None:
        if not self.id:
            object.__setattr__(self, "id", make_static_link_id(a=self.a, b=self.b, name=self.name))
