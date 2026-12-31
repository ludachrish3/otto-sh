"""Which network a container has, and which of its interfaces somebody means.

Docker is asked on the container's docker host, each time anew: a container that is
restarted has another network, and the id otto has for it can be of one that is gone.
Nothing here starts a container or enters one, except to see whether an interface
is still there (:func:`presence`).
"""

import enum
import json
import re
import shlex
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from typing_extensions import final

from ..host.docker_host import DockerContainerHost, service_containers_command
from .hostio import ImpairmentRefusedError, LinkCommandFailedError, exec_result, said_by
from .placement import LinkInfo, device_named
from .receive import is_index_there
from .target import INDEX_NAME_RE, NetworkTarget

__all__ = [
    "ComposeService",
    "ContainerNetwork",
    "NetworkOwner",
    "Presence",
    "Whose",
    "ensure_has_interface",
    "ensure_no_index_names",
    "ensure_one_container",
    "ensure_own_network",
    "interface_named",
    "networks_of",
    "presence",
    "read_networks",
    "service_of",
    "target_of",
]


class ComposeService(NamedTuple):
    """What compose labels a container with."""

    project: str
    """The compose project, which is not the name of otto's project."""

    name: str


_HOST_MODE = "host"
"""What docker calls the network mode of a container that uses its docker host's network."""

_NO_NETWORK_MODE = "none"
"""What docker calls it for one without a network, and lists like a docker network."""

_CONTAINER_MODE = "container"
"""What docker's network mode begins with for one in another container's network."""


class Whose(enum.Enum):
    """Whose network a container is in."""

    ITS_OWN = enum.auto()
    DOCKER_HOST = enum.auto()
    ANOTHER_CONTAINER = enum.auto()


@final
@dataclass(frozen=True, slots=True)
class NetworkOwner:
    """Whom the network of a container belongs to."""

    whose: Whose
    container_id: str = ""
    """The other container, when it is another container's."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class ContainerNetwork:
    """What docker reports about the network of one container that runs."""

    container_id: str
    network_file: str
    """The file of its network; empty when it has none of its own."""

    mode: str
    """``host``, ``none``, ``container:<id>``, or the first docker network."""

    interfaces: Mapping[str, str] = field(default_factory=dict)
    """The address of the container's interface in each docker network, by the network's name."""

    @property
    def owner(self) -> NetworkOwner:
        """Whose network it is, as its mode says."""
        word, _, other = self.mode.partition(":")
        if word == _HOST_MODE:
            return NetworkOwner(Whose.DOCKER_HOST)
        if word == _CONTAINER_MODE:
            return NetworkOwner(Whose.ANOTHER_CONTAINER, other)
        return NetworkOwner(Whose.ITS_OWN)


####################
#  Asking docker
####################

_LABEL = "com.docker.compose."
_FORMAT = (
    '{"id":{{json .Id}},"running":{{json .State.Running}}'
    f',"project":{{{{json (index .Config.Labels "{_LABEL}project")}}}}'
    f',"service":{{{{json (index .Config.Labels "{_LABEL}service")}}}}'
    ',"mode":{{json .HostConfig.NetworkMode}},"file":{{json .NetworkSettings.SandboxKey}}'
    ',"networks":{ '
    "{{range $name, $net := .NetworkSettings.Networks}}"
    "{{json $name}}:{{json $net.MacAddress}},{{end}}"
    '"":""}}'
)
"""One line of JSON for each container. The last network is no network: it ends the list."""

_INSPECT = f"docker inspect --type container --format {shlex.quote(_FORMAT)}"
_NO_SUCH_RE = re.compile(r"no such (container|object)", re.IGNORECASE)


class _Inspected(NamedTuple):
    """One container as docker described it."""

    service: ComposeService
    running: bool
    network: ContainerNetwork


def _text(value: object) -> str:
    """Return *value*, which docker says as a text or as nothing; a ``TypeError`` for another."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"{value!r} is no text")
    return value


def _yes_or_no(value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{value!r} is neither true nor false")
    return value


def _inspected(line: str) -> _Inspected:
    """Read one line of :data:`_FORMAT`; a ``ValueError`` when it is not one."""
    try:
        said = json.loads(line)
        networks = {name: _text(address) for name, address in said["networks"].items() if name}
        # A mode that has no network of its own is listed like a docker network.
        named = {
            name: mac
            for name, mac in networks.items()
            if name not in (_HOST_MODE, _NO_NETWORK_MODE)
        }
        return _Inspected(
            ComposeService(_text(said["project"]), _text(said["service"])),
            _yes_or_no(said["running"]),
            ContainerNetwork(
                container_id=_text(said["id"]),
                network_file=_text(said["file"]),
                mode=_text(said["mode"]),
                interfaces=named,
            ),
        )
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"cannot read the line {line!r}") from e


async def _inspect(parent: Any, command: str, *, one: str = "") -> list[_Inspected]:
    """Return every container that *command* describes on the docker host *parent*.

    One that went away while docker was asked is not one that runs. With *one*, the
    command is about the container with that id, and docker has to say something of it.

    Raises:
        LinkCommandFailedError: docker could not say, or not in a way otto can read.
        LinkHostUnreachableError: *parent* did not answer.
    """
    result = await exec_result(parent, command)
    lines = [line for line in result.output.splitlines() if line.strip()]
    rows = [line for line in lines if line.startswith("{")]
    beside = [line for line in lines if not line.startswith("{")]
    none_such = bool(beside) and all(_NO_SUCH_RE.search(line) and one in line for line in beside)
    if not (result.is_ok or none_such) or (one and result.is_ok and not rows):
        said = " ".join(said_by(result).split())
        raise LinkCommandFailedError(
            f"docker on {parent.id} did not describe its containers: {said}"
        )
    try:
        return [_inspected(line) for line in rows]
    except ValueError as e:
        raise LinkCommandFailedError(
            f"docker on {parent.id} described its containers in a way otto cannot read: {e}"
        ) from e


async def read_networks(
    parent: Any, services: Collection[ComposeService]
) -> dict[ComposeService, list[ContainerNetwork]]:
    """Ask docker on *parent*, with one command, for the running containers of *services*.

    A service that does not run has none, and one with replicas has several, in the
    order of their ids.

    Raises:
        LinkCommandFailedError: docker could not say.
        LinkHostUnreachableError: *parent* did not answer.
    """
    found: dict[ComposeService, list[ContainerNetwork]] = {service: [] for service in services}
    if not found:
        return found
    listed = service_containers_command(list(found))
    command = f'ids=$({listed}) && {{ [ -z "$ids" ] || {_INSPECT} $ids; }}'
    for service, running, network in await _inspect(parent, command):
        # Docker says that a paused container runs: its network is there to be impaired.
        if running and service in found:
            found[service].append(network)
    for networks in found.values():
        networks.sort(key=lambda network: network.container_id)
    return found


####################
#  A container host
####################


def service_of(host: DockerContainerHost) -> ComposeService:
    """Return what compose labels the containers of *host* with."""
    return ComposeService(host.compose_project, host.service)


def target_of(host: DockerContainerHost) -> NetworkTarget:
    """Return the target of the link commands for *host*, before docker was asked for its network.

    It answers what the lab says of the docker host. Nothing can be sent to it yet.
    """
    timers = host._leaves_expiry_timers  # noqa: SLF001 - the class states it for this package
    return NetworkTarget(host.id, host.parent, _leaves_expiry_timers=timers)


async def networks_of(host: DockerContainerHost) -> list[ContainerNetwork]:
    """Return the network of each container of *host* that runs: one, none, or several replicas.

    The errors are :func:`read_networks`'s.
    """
    service = service_of(host)
    return (await read_networks(host.parent, [service]))[service]


def _not_running(host: DockerContainerHost) -> ImpairmentRefusedError:
    return ImpairmentRefusedError(
        f"container {host.id!r} is not running, so it has no network. Bring its stack up first, "
        f"for example with 'otto docker compose up {host.project}'"
    )


def ensure_own_network(
    host: DockerContainerHost, networks: Collection[ContainerNetwork], verb: str
) -> None:
    """Refuse *verb* on a *host* that does not run, or whose network is not its own.

    What is done there would be done to another host. The refusal says which. *verb* is the
    subcommand of ``otto host`` (``impair``, ``impairments``, ``repair``).
    """
    if not networks:
        raise _not_running(host)
    for network in (one for one in networks if not is_its_own(one)):
        owner = network.owner
        if owner.whose is Whose.DOCKER_HOST:
            parent = shlex.quote(host.parent.id)
            raise ImpairmentRefusedError(
                f"container {host.id!r} uses the network of its docker host {host.parent.id!r} "
                f"and has no interface of its own; use 'otto host {parent} {verb}' instead"
            )
        if owner.whose is Whose.ANOTHER_CONTAINER:
            raise ImpairmentRefusedError(
                f"container {host.id!r} is in the network of container {owner.container_id[:12]} "
                f"and has no interface of its own; run {verb!r} on that container instead"
            )
        raise _not_running(host)


def is_its_own(network: ContainerNetwork) -> bool:
    """Whether *network* is the container's own: there now, and nobody else's.

    Not its docker host's or another container's. Only that can be changed, and only that is
    read as the container's.
    """
    return bool(network.network_file) and network.owner.whose is Whose.ITS_OWN


def ensure_one_container(
    host: DockerContainerHost, networks: list[ContainerNetwork]
) -> ContainerNetwork:
    """Return the only one of *networks*, or refuse *host*, whose service has several replicas."""
    if len(networks) == 1:
        return networks[0]
    ids = ", ".join(network.container_id[:12] for network in networks)
    raise ImpairmentRefusedError(
        f"container {host.id!r} has {len(networks)} replicas ({ids}), and otto cannot tell which "
        "one is meant; scale the service to one"
    )


def ensure_has_interface(host: DockerContainerHost, network: ContainerNetwork) -> None:
    """Refuse a container that is in no docker network."""
    if not network.interfaces:
        raise ImpairmentRefusedError(
            f"container {host.id!r} is in no docker network, so there is nothing to impair"
        )


####################
#  Which interface
####################


def interface_named(
    host_id: str,
    name: str | None,
    network: ContainerNetwork,
    links: Mapping[str, LinkInfo],
) -> str:
    """Return the interface that *name* means among the *links* of a container, by its own name.

    *name* is that of a docker network or of an interface. Without one it is the interface in
    the only docker network. A name that is neither comes back as it is, for the caller to miss.

    Raises:
        ImpairmentRefusedError: *name* means two interfaces, or none was given and the
            container is in several docker networks.
        LinkCommandFailedError: no interface, or more than one, has the address that docker
            reports.
    """
    if name is None:
        if len(network.interfaces) != 1:
            names = ", ".join(sorted(network.interfaces))
            raise ImpairmentRefusedError(
                f"container {host_id!r} is in several docker networks: {names}; name one with -i"
            )
        [name] = network.interfaces
    if name not in network.interfaces:
        return device_named(name, links)
    address = network.interfaces[name].lower()
    having = [own for own, info in links.items() if address and info.address == address]
    if len(having) != 1:
        found = (
            f"{len(having)} interfaces have it: {', '.join(having)}" if having else "none has it"
        )
        raise LinkCommandFailedError(
            f"otto cannot tell which interface of {host_id} is in the docker network {name!r}: "
            f"docker reports the address {address or '(none)'}, and {found}"
        )
    other = device_named(name, links)
    if other in links and other != having[0]:
        raise ImpairmentRefusedError(
            f"{name!r} is a docker network of {host_id}, on {having[0]}, and also the name of "
            f"another interface; name the interface with -i {having[0]}"
        )
    return having[0]


def ensure_no_index_names(host_id: str, links: Mapping[str, LinkInfo]) -> None:
    """Refuse a container that has a device with a name like ``if4``.

    Otto names an interface there to ``tc`` by its index, as ``if4``, and ``tc`` takes a device
    of that name first.
    """
    named = [name for own, info in links.items() for name in (own, *info.altnames)]
    taken = sorted(name for name in named if INDEX_NAME_RE.fullmatch(name))
    if taken:
        raise ImpairmentRefusedError(
            f"refusing to impair {host_id}: it has an interface called {taken[0]!r}, which tc "
            "takes for the interface with that index; give it another name"
        )


####################
#  Whether it is still there
####################


class Presence(enum.Enum):
    """Whether an interface that otto changed is still there."""

    THERE = "there"
    GONE = "gone"
    """That was confirmed."""

    UNKNOWN = "unknown"


async def presence(target: NetworkTarget, index: int | None = None) -> Presence:
    """Say whether the network of *target* is still there, for a caller whose command failed.

    Docker is asked for that very container. When it has the same network and an
    *index* is given, the listing of its interfaces says whether that one is there.
    An answer that otto does not wholly understand shows nothing.
    """
    try:
        command = f"{_INSPECT} {shlex.quote(target.container_id)}"
        found = await _inspect(target.parent, command, one=target.container_id)
        if not found:  # docker said that there is no such container
            return Presence.GONE
        [now] = found
        if now.network.container_id != target.container_id:
            return Presence.UNKNOWN
        if not now.running:
            return Presence.GONE
        if now.network.network_file != target.network_file:
            return Presence.GONE if now.network.network_file else Presence.UNKNOWN
        there = index is None or await is_index_there(target, index)
    except Exception:  # noqa: BLE001 - whatever it is, nothing was confirmed
        return Presence.UNKNOWN
    return Presence.THERE if there else Presence.GONE
