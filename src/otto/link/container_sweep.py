"""What a listing and a sweep of a whole lab do about containers.

Every declared container that runs on a docker host marked ``netem_capable`` is read and
repaired as a host is, and none is started. Docker is asked once on each docker host.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..host.errors import PasswordRefusedError, UnsupportedOnUserlandError
from .container import ContainerNetwork, is_its_own, read_networks, service_of
from .host_form import failed_read, read_running, repair_running
from .host_slot import failure_text, in_replica, interface_rows, place_text, with_replica
from .hostio import NetworkNotEnteredError
from .manage import impairer_for
from .params import LinkImpairer
from .placement import is_netem_capable, lab_host
from .site import Way
from .target import changed_from_parent
from .turns import turns_of_containers

if TYPE_CHECKING:
    from ..host.docker_host import DockerContainerHost
    from .host_form import Findings, Repairing

__all__ = ["Found", "Swept", "read_containers", "repair_containers"]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class Found:
    """One thing that a listing says about the containers of a docker host."""

    host_id: str
    """The container host, or the docker host when no container of the lab can be named."""

    netdev: str = ""
    way: Way = Way.OUT
    """The way across it; :attr:`text` has both."""

    text: str
    """What there is, in words, without the place."""

    unread: bool = False
    """:attr:`text` is why something could not be read."""

    dirty: bool = False
    """A sweep has something to do about it."""

    foreign: bool = False
    """It is not this lab's, or only a remark. It says nothing about whether the lab is clean."""


@final
@dataclass(slots=True)
class Swept:
    """What a sweep did in containers. Every entry begins with its place."""

    cleared: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


@final
@dataclass(slots=True)
class _DockerHost:
    """A docker host of the lab, and the lab's containers on it."""

    parent: Any
    impairer: LinkImpairer
    containers: "list[DockerContainerHost]" = field(default_factory=list)
    networks: dict[str, list[ContainerNetwork]] = field(default_factory=dict)
    """Container host -> the networks of its containers that run, once docker was asked."""

    async def ask_docker(self) -> None:
        """Fill in :attr:`networks` with one command, or none when the lab has no container here.

        Raises:
            LinkCommandFailedError: docker could not say.
            LinkHostUnreachableError: the docker host did not answer.
        """
        found = await read_networks(self.parent, [service_of(host) for host in self.containers])
        self.networks = {host.id: found[service_of(host)] for host in self.containers}

    def own_networks(self, host: "DockerContainerHost") -> list[ContainerNetwork]:
        """Return the networks of *host* that no other host has; none when docker did not say."""
        return [network for network in self.networks.get(host.id, ()) if is_its_own(network)]


def _why(docker: _DockerHost, error: Exception) -> str:
    """Return why a question to *docker* failed; anything else that went wrong is raised again."""
    return str(failed_read(docker.parent, error))


_NOT_ENTERED = "its containers were not entered"


def _lets_nobody_in(error: Exception) -> bool:
    """Whether *error* says that the docker host itself keeps otto out of a container's network.

    Its login may not become root or run ``nsenter``, or it lacks a tool. Of the first network
    that is asked for, that says the same of every other one: otto can have impaired none, so
    it is no failure, and the docker host is not asked again.

    A password that was refused says no such thing: it can have been right before.
    """
    return isinstance(error, (NetworkNotEnteredError, UnsupportedOnUserlandError))


def _docker_hosts(lab: Any) -> list[_DockerHost]:
    """Return the docker hosts of *lab* on which otto may impair containers."""
    found: dict[str, _DockerHost] = {}
    for host_id in lab.hosts:
        try:
            host = lab_host(lab, host_id)
            if not changed_from_parent(host) or not is_netem_capable(host.parent):
                continue
            parent = host.parent
            impairer = impairer_for(parent)
        except ValueError:
            continue  # outside the run's scope, or a host no impairer serves
        if not impairer.supports_host_scan:
            continue  # its impairments cannot be found, so none is put into a container
        found.setdefault(parent.id, _DockerHost(parent, impairer)).containers.append(host)
    return list(found.values())


####################
#  A listing
####################


async def read_containers(lab: Any, *, enter: bool = True) -> list[Found]:
    """Return what otto has in the declared containers of *lab* that run.

    What could not be read is in the answer, and does not hide the rest. Unless they are to be
    entered, a remark for each docker host says that they were not.
    """
    found: list[Found] = []
    for docker in _docker_hosts(lab):
        if enter:
            found += await _read_docker_host(docker)
        else:
            found.append(_not_entered(docker))
    return found


def _not_entered(docker: _DockerHost, why: str = "") -> Found:
    """Return the remark that no container on *docker* was entered, and *why* if not by choice."""
    text = f"{_NOT_ENTERED}, so what is impaired in them is not shown"
    return Found(host_id=docker.parent.id, text=f"{text}: {why}" if why else text, foreign=True)


async def _read_docker_host(docker: _DockerHost) -> list[Found]:
    """Return what otto has in the containers on *docker*, which is asked for them first."""
    try:
        await docker.ask_docker()
    except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
        return [_unread(docker.parent.id, [_why(docker, e)])]
    return await _read_networks(docker)


async def _read_networks(docker: _DockerHost) -> list[Found]:
    """Return what otto has in the networks that docker named on *docker*."""
    found: list[Found] = []
    entered = False
    for host in docker.containers:
        alone = len(docker.networks[host.id]) == 1
        for network in docker.own_networks(host):
            named = with_replica(host.id, "" if alone else network.container_id[:12])
            try:
                there = await read_running(host, docker.impairer, network)
            except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
                why = _why(docker, e)
                if not entered and _lets_nobody_in(e):
                    return [*found, _not_entered(docker, why)]
                if not entered and isinstance(e, PasswordRefusedError):
                    return [*found, _unread(docker.parent.id, [why])]  # it is not tried again
                found.append(_unread(named, [why]))
                continue
            entered = True
            found += _found_in(named, there)
    return found


def _found_in(named: str, there: "Findings") -> list[Found]:
    """Return what was read in the container *named*, by interface."""
    by_netdev: dict[str, list[Any]] = {}
    for entry in there.sorted_entries():
        by_netdev.setdefault(entry.netdev, []).append(entry)
    found = [
        Found(
            host_id=named,
            netdev=netdev,
            text="; ".join(row.strip() for row in interface_rows("", entries)),
            dirty=netdev in there.clearable,
        )
        for netdev, entries in by_netdev.items()
    ]
    return [*found, _unread(named, there.unread)] if there.unread else found


def _unread(host_id: str, why: Iterable[str]) -> Found:
    return Found(host_id=host_id, text="; ".join(why), unread=True)


####################
#  A sweep
####################


async def repair_containers(lab: Any) -> Swept:
    """Clear what otto has in the declared containers of *lab* that run."""
    swept = Swept()
    for docker in _docker_hosts(lab):
        # Docker is asked in the turns: a container can restart while the sweep waits for one.
        async with turns_of_containers(*docker.containers):
            await _repair_docker_host(docker, swept)
    return swept


async def _repair_docker_host(docker: _DockerHost, swept: Swept) -> None:
    try:
        await docker.ask_docker()
    except Exception as e:  # noqa: BLE001 - failed_read raises a bug again
        swept.failures.append(f"{docker.parent.id}: {_why(docker, e)}")
        return
    entered = False
    for host in docker.containers:
        networks = docker.own_networks(host)
        for network in networks:
            done = await repair_running(host, docker.impairer, network, among=networks)
            refusal = next(filter(_lets_nobody_in, done.failures), None)
            if refusal is not None and not entered and not done.records:
                why = _why(docker, refusal)
                swept.skipped.append(f"{docker.parent.id}: {_NOT_ENTERED}: {why}")
                return
            wrong = [e for e in done.failures if isinstance(e, PasswordRefusedError)]
            if wrong and not entered and not done.records:
                swept.failures.append(f"{docker.parent.id}: {_why(docker, wrong[0])}")
                return
            entered = entered or bool(done.records) or not done.failures
            _add_repaired(host, done, swept)


def _add_repaired(host: "DockerContainerHost", done: "Repairing", swept: Swept) -> None:
    """Add to *swept* what the repair of one container of *host* did."""
    swept.failures += [in_replica(host.id, "", why) for why in done.unread]
    for record in done.records:
        where = place_text(host.id, record)
        if record.cleared:
            swept.cleared.append(where)
        if record.kept:
            swept.skipped.append(f"{where}: {record.kept}")
        if record.failure:
            into = swept.skipped if record in done.refused else swept.failures
            into.append(failure_text(host.id, record))
