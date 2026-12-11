"""Pluggable tunnel carriers: the ``TunnelCarrier`` contract + ``CARRIERS`` registry.

Mirrors the impairer registry (``otto.link.impairer``): custom carriers
register from init modules under a name; ``otto tunnel add --carrier`` selects
one per tunnel (chain-wide). The first-party registrants are socat
(``otto.tunnel.socat``, the default) and ssh (``otto.tunnel.ssh``).

A carrier decides what each tagged process EXECUTES, and what its hops need
before those processes can run (:meth:`TunnelCarrier.prepare`). The 2n
process topology (ingress/relay/egress x fwd/rev), the sentinel v1 wire
format, free-port allocation, discovery, verify, and remove are all
carrier-agnostic (spec 2026-07-11). The carrier name is deliberately not on
the wire: a tunnel's identity is its path+protocol+port, and remove reaps by
pid, so it tears down any carrier's processes.
"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar

from typing_extensions import final

from ..registry import ClassEntry, Ref, Registry, registration_boundary, resolved

DEFAULT_CARRIER = "socat"
"""Name of the first-party carrier — the ``--carrier`` default at the CLI and
the ``add_tunnel`` default in the library; one source of truth for both."""


@final
@dataclass(frozen=True, slots=True)
class CarrierHop:
    """One chain position, as :meth:`TunnelCarrier.prepare` sees it."""

    name: str
    """The host id, for an error that names the hop."""

    ip: str
    """The hop's tunnel address, which its neighbours' processes connect to."""

    run: Callable[[str], Awaitable[str]]
    """Run one shell command on the hop and return its output.

    Raises ``otto.host.errors.HostUnreachableError`` when the hop does not
    answer in time and ``otto.host.errors.HostCommandError`` when the command
    exits non-zero, both naming the hop."""


class TunnelCarrier(ABC):
    """Builds the argv each tunnel process executes.

    Stateless: implementations build argv lists; the orchestration layer
    (``otto.tunnel.manage``) launches them on hosts via
    ``otto.host.daemon.launch_command``. ``idle_timeout`` of ``None`` means
    nothing the carrier launches may time out; an int is the seconds of
    silence after which a connection or flow may be dropped, but never a
    listener.

    A carrier whose processes need something set up on the hops first (a
    login between neighbours, say) overrides :meth:`prepare`; the processes
    themselves stay one argv per role.
    """

    supported_protocols: ClassVar[frozenset[str]] = frozenset[str]()
    """Service protocols this carrier can forward (e.g. ``frozenset({"tcp"})``)."""

    requirements_command: ClassVar[str] = ""
    """Complete shell probe run on every chain host; prints the bare word
    ``ok`` on a line of its own iff satisfied (the check is a whole-line
    match, so failure text may safely contain the substring ``ok``)."""

    tools_description: ClassVar[str] = ""
    """Human summary of the required tools, for the missing-tools error."""

    supports_idle_timeout: ClassVar[bool] = True
    """Whether the carrier can drop an idle connection or flow (``--idle-timeout``).

    ``False`` refuses an add that asks for one, before anything is contacted."""

    startup_seconds: ClassVar[float] = 0
    """How long a launched process may take to bind its listener.

    ``0`` (the default) is a process that binds as it starts, like socat. A
    carrier that first connects somewhere (ssh logs in) gives the longest that
    may take, and an add waits that long for every listener before it calls
    the tunnel up."""

    max_ports: ClassVar[int] = 1000
    """The most ports one add (``--port``, ``add_tunnels``) takes with this carrier.

    Each port is a tunnel to launch, two processes on every hop. A carrier
    whose processes cost more than a socat lowers it; an add that names more
    is refused before anything is contacted."""

    preparation: ClassVar[str] = ""
    """What :meth:`prepare` changes on the hops, as the rest of the sentence
    "a real run would first …"; a dry run prints it. Empty when it changes nothing."""

    async def prepare(  # noqa: B027 — an empty default is the POINT: most carriers need nothing set up
        self, *, hops: Sequence[CarrierHop]
    ) -> None:
        """Make the chain ready for this carrier's processes, or raise naming the hop.

        Runs once per add, after every hop passed :attr:`requirements_command`
        and before anything is launched; never under a dry run. *hops* is the
        ordered path, and each hop's :attr:`CarrierHop.run` is the only way to
        reach it. It must be safe to repeat: every add along a path runs it
        again. The default does nothing.
        """

    @abstractmethod
    def ingress_args(
        self,
        protocol: str,
        *,
        service_port: int,
        bind_ip: str,
        next_ip: str,
        carrier_port: int,
        idle_timeout: int | None = None,
    ) -> list[str]:
        """Argv accepting client traffic on the service port, shipping to the carrier."""
        raise NotImplementedError

    @abstractmethod
    def relay_args(
        self, protocol: str, *, carrier_port: int, next_ip: str, idle_timeout: int | None = None
    ) -> list[str]:
        """Argv for an intermediate-hop pass-through (same carrier port both sides)."""
        raise NotImplementedError

    @abstractmethod
    def egress_args(
        self,
        protocol: str,
        *,
        service_port: int,
        deliver_ip: str,
        carrier_port: int,
        idle_timeout: int | None = None,
    ) -> list[str]:
        """Argv accepting the carrier and delivering to the local service."""
        raise NotImplementedError


def _check_carrier_class(name: str, cls: object) -> None:
    """Refuse anything but a :class:`TunnelCarrier` subclass declaring a protocol.

    One with no protocol could never validate any tunnel. One check, two call
    sites: ``validate`` runs it on a class registered eagerly,
    ``check_resolved`` on the class a ``Ref`` names, once imported.
    """
    if not (isinstance(cls, type) and issubclass(cls, TunnelCarrier)):
        raise TypeError(f"register_carrier({name!r}): {cls!r} is not a TunnelCarrier subclass")
    if not cls.supported_protocols:
        raise ValueError(
            f"register_carrier({name!r}): cls.supported_protocols is empty; a carrier "
            f"must declare at least one protocol (e.g. frozenset({{'tcp'}}))."
        )
    if cls.max_ports < 1:
        raise ValueError(
            f"register_carrier({name!r}): cls.max_ports is {cls.max_ports!r}; a carrier "
            "must take at least one port per add."
        )


def _validate_carrier_entry(
    name: str, entry: "ClassEntry[TunnelCarrier]", _proposed: object
) -> None:
    if not isinstance(entry.cls, Ref):
        _check_carrier_class(name, entry.cls)


CARRIERS: "Registry[ClassEntry[TunnelCarrier]]" = Registry(
    "carrier",
    entry=ClassEntry,
    register_hint="otto.tunnel.register_carrier()",
    validate=_validate_carrier_entry,
    check_resolved=lambda name, entry: _check_carrier_class(name, resolved(entry.cls)),
)
"""The tunnel carrier classes ``--carrier`` can name, keyed by carrier name."""
CARRIERS.register(name="socat", entry=ClassEntry(cls=Ref(target="otto.tunnel.socat:SocatCarrier")))
CARRIERS.register(name="ssh", entry=ClassEntry(cls=Ref(target="otto.tunnel.ssh:SshCarrier")))


@registration_boundary
def register_carrier(
    name: str, cls: "type[TunnelCarrier] | Ref", *, overwrite: bool = False
) -> None:
    """Make a custom carrier selectable via ``--carrier <name>``.

    Call from an init module listed in ``.otto/settings.toml``. The carrier
    must declare a non-empty :attr:`TunnelCarrier.supported_protocols`;
    otherwise it could never validate any tunnel and is rejected here. *cls*
    may be a :class:`~otto.registry.Ref` (``"module:Class"``), imported and
    checked at its first use.

    Raises:
        TypeError: If *cls* is not a :class:`TunnelCarrier` subclass.
        ValueError: If ``cls.supported_protocols`` is empty, or ``cls.max_ports``
            is less than 1.
        otto.registry.DuplicateRegistration: If *name* is taken and *overwrite*
            is false.
    """
    CARRIERS.register(name=name, entry=ClassEntry(cls=cls), overwrite=overwrite)


def build_carrier(*, name: str) -> type[TunnelCarrier]:
    """Return the carrier class registered under *name* (rich unknown-name error)."""
    return resolved(CARRIERS.get(name).cls)
