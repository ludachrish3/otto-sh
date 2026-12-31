"""A model of a docker host: its own interfaces, and containers with networks of their own.

:class:`DockerHost` is a :class:`~._receive_model.ReceiveHost` that also answers docker and
``nsenter``. Each container has a :class:`Network`, with its own trees, its own names, and
indexes that only grow. A restart gives it a new one. What somebody sends into a network that
is gone fails, as it does on a real host, and one that was entered before that is empty.

The docker host has interfaces of the same names, with the same indexes. So a
command that runs outside, or in the wrong network, changes a tree that a test looks at.
"""

import asyncio
import itertools
import json
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from otto.host.docker_host import DockerContainerHost
from otto.host.host import _LineTurn
from otto.link.turns import turns_of_containers
from otto.result import CommandResult, Status
from tests._fixtures.ip_link import link_line

from ._receive_model import ReceiveHost
from ._wired_host import Wired, wired

_READS = ("tc qdisc show", "tc filter show", "ip -o ", "cat ", "if [ ")
_WHOLE_LISTING = "ip -o link show && echo listed all"
_FILES = itertools.count(1)
_ADDRESSES = itertools.count(1)


@dataclass
class Network(ReceiveHost):
    """The network of one container."""

    netdevs: list[str] = field(default_factory=list)
    file: str = field(default_factory=lambda: f"/var/run/docker/netns/{next(_FILES):012x}")
    addresses: dict[str, str] = field(default_factory=dict)
    """netdev -> its address, as docker reports it for the docker network it is in."""

    indexes: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__post_init__()
        self.rx.last_index = 1

    def plug(self, netdev: str) -> str:
        """Make the interface *netdev* and return its address."""
        self.netdevs.append(netdev)
        self.rx.last_index += 1
        self.indexes[netdev] = self.rx.last_index
        self.addresses[netdev] = f"02:42:ac:00:00:{next(_ADDRESSES) % 256:02x}"
        return self.addresses[netdev]

    def unplug(self, netdev: str) -> None:
        """Take *netdev* away, with its trees and its hook. Otto's device for it stays."""
        if self.netdevs[:1] == [netdev]:
            self.qdisc, self.filters = "", []
        self.trees.pop(netdev, None)
        self.rx.hooks.pop(netdev, None)
        self.rx.foreign.pop(netdev, None)
        self.netdevs.remove(netdev)
        del self.indexes[netdev], self.addresses[netdev]

    def numbers(self) -> dict[str, int]:
        return dict(self.indexes)

    def _link_line(self, number: int, dev: str) -> str:
        return link_line(number, dev, address=self.addresses[dev])

    def _read(self, cmd: str) -> CommandResult:
        name = cmd.removeprefix("ip -o link show dev ")
        if name == cmd:
            return super()._read(cmd)
        if not self._has(name):
            said = f'Device "{name}" does not exist.'
            return CommandResult(status=Status.Failed, output=said, command=cmd, retcode=1)
        listed = super()._read("ip -o link show").output.splitlines(keepends=True)
        return self._ok(cmd, "".join(line for line in listed if f" {name}: " in line))

    def ask(self, text: str) -> CommandResult:
        """Run the shell *text* that somebody sent into this network."""
        self.commands.append(text)
        if text == _WHOLE_LISTING:
            listed = self._read("ip -o link show")
            return self._ok(text, f"{listed.output}listed all\n") if listed.is_ok else listed
        if text.startswith(_READS):
            return self._read(text)
        self.sudo_commands.append(text)
        return self._change(text)

    @property
    def is_clean(self) -> bool:
        """Whether nothing of otto's is there: no tree, no hook and no device."""
        return not (self.qdisc or any(t.qdisc for t in self.trees.values())) and self.rx.clean


@dataclass
class Container:
    """One container of a compose service."""

    service: str
    id: str
    networks: dict[str, str] = field(default_factory=dict)
    """Docker network -> the interface in it."""

    net: Network = field(default_factory=Network)
    mode: str = ""
    running: bool = True
    project: str = "shop"

    def shown(self) -> str:
        """Return the line that otto's ``docker inspect`` prints of it."""
        own = self.running and not self.mode.startswith("container:")
        file = "/var/run/docker/netns/default" if self.mode == "host" else self.net.file
        macs = {n: self.net.addresses.get(dev, "") for n, dev in self.networks.items()}
        return json.dumps(
            {
                "id": self.id,
                "running": self.running,
                "project": self.project,
                "service": self.service,
                "mode": self.mode or next(iter(self.networks), "none"),
                "file": file if own else "",
                "networks": {**(macs if self.running else dict.fromkeys(macs, "")), "": ""},
            }
        )


@dataclass
class DockerHost(ReceiveHost):
    """A docker host with its containers."""

    netdevs: list[str] = field(default_factory=lambda: ["eth0", "eth1"])
    containers: list[Container] = field(default_factory=list)
    docker_says: str = ""
    """What docker fails with, while it is set."""

    raises: dict[str, Exception] = field(default_factory=dict)
    """A text -> what the host stack raises for docker and ``nsenter`` commands that have it."""

    asked_docker: list[str] = field(default_factory=list)
    entered: list[tuple[str, str]] = field(default_factory=list)
    """The network and the text of each command that was sent into one."""

    refuses_entry: str = ""
    """What ``sudo`` says to ``nsenter``, while it is set."""

    # -- the test's side ------------------------------------------------------

    def add(self, service: str, *networks: str, mode: str = "") -> Container:
        """Start a container of *service* in *networks*: its interfaces are eth0, eth1, ..."""
        number = len(self.containers) + 1
        one = Container(service, f"{number:x}" * 64, mode=mode)
        for nth, name in enumerate(networks):
            one.networks[name] = f"eth{nth}"
            one.net.plug(f"eth{nth}")
        self.containers.append(one)
        return one

    def stop(self, one: Container) -> None:
        """Stop *one*: its interfaces go, and the file of its network."""
        for netdev in list(one.net.netdevs):
            one.net.unplug(netdev)
        one.running = False

    def restart(self, one: Container) -> Network:
        """Restart *one*, and return the network that it has then."""
        if one.running:
            self.stop(one)
        one.net, one.running = Network(), True
        for netdev in one.networks.values():
            one.net.plug(netdev)
        return one.net

    def reconnect(self, one: Container, network: str) -> None:
        """Take *one* out of the docker *network* and put it back: same name, another index."""
        netdev = one.networks[network]
        one.net.unplug(netdev)
        one.net.plug(netdev)

    # -- the host's side ------------------------------------------------------

    def _network(self, file: str) -> Network | None:
        found = (one.net for one in self.containers if one.running and one.net.file == file)
        return next(found, None)

    def _failed(self, cmd: str, said: str) -> CommandResult:
        return CommandResult(status=Status.Failed, output=said, command=cmd, retcode=1)

    def _answered(self, cmd: str) -> CommandResult | None:
        """Answer docker and ``nsenter``; ``None`` for any other command."""
        for text, error in self.raises.items():
            if text in cmd:
                raise error
        if cmd.startswith(("ids=$(docker ps", "docker inspect")):
            self.asked_docker.append(cmd)
            if self.docker_says:
                return self._failed(cmd, self.docker_says)
            if cmd.startswith("ids="):
                return self._ok(
                    cmd, "".join(f"{c.shown()}\n" for c in self.containers if c.running)
                )
            asked = cmd.rsplit(maxsplit=1)[-1]
            found = [one.shown() for one in self.containers if one.id == asked]
            if not found:
                return self._failed(cmd, f"Error: No such container: {asked}")
            return self._ok(cmd, f"{found[0]}\n")
        if cmd.startswith("nsenter "):
            if self.refuses_entry:
                return self._failed(cmd, self.refuses_entry)
            _nsenter, net, shell, dash_c, text = shlex.split(cmd)
            assert (shell, dash_c) == ("sh", "-c"), cmd
            file = net.removeprefix("--net=")
            self.entered.append((file, text))
            network = self._network(file)
            if network is None:
                return self._failed(cmd, f"nsenter: cannot open {file}: No such file or directory")
            return network.ask(text)
        return None

    def _read(self, cmd: str) -> CommandResult:
        answer = self._answered(cmd)
        return super()._read(cmd) if answer is None else answer

    def _change(self, cmd: str) -> CommandResult:
        answer = self._answered(cmd)
        return super()._change(cmd) if answer is None else answer

    @property
    def untouched(self) -> bool:
        """Whether nobody has changed an interface of the docker host's own."""
        own = [cmd for cmd in self.sudo_commands if cmd.startswith(("tc ", "ip "))]
        trees = any(tree.qdisc for tree in self.trees.values())
        return not (own or self.qdisc or trees) and self.rx.clean


class ContactedError(AssertionError):
    """A docker host was sent something that it must not get."""


class Untouchable(Wired):
    """A docker host that no command may be sent to."""

    async def exec(self, cmd: str, *_a: Any, **_kw: Any) -> Any:  # type: ignore[override]
        raise ContactedError(cmd)

    async def run(self, cmd: str, *_a: Any, **_kw: Any) -> Any:  # type: ignore[override]
        raise ContactedError(cmd)


@dataclass
class Bed:
    """A docker host with one container host, ``test1.store.web``."""

    networks: tuple[str, ...] = ("front",)
    fields: dict[str, Any] = field(default_factory=dict)
    """What the docker host is built with."""

    cls: type[Wired] = Wired

    def __post_init__(self) -> None:
        self.docker = DockerHost(id="test1")
        self.parent = wired(self.docker, self.cls, **self.fields)
        self.one = self.docker.add("web", *self.networks)
        self.host = self.container("web")

    def container(self, service: str) -> DockerContainerHost:
        """Return the host of the container of *service*, with an id from an earlier start."""
        return DockerContainerHost(
            parent=self.parent,
            container_id="an-id-from-before",
            project="store",
            service=service,
            compose_project="shop",
        )

    @property
    def net(self) -> Network:
        """The network that the container has now."""
        return self.one.net

    def after(self, nth: int, action: Callable[[], object]) -> None:
        """Run *action* after the *nth* command from now that the docker host gets."""

        def act() -> None:
            action()

        self.docker.timers.after_nth[self.docker.timers.count + nth] = act


async def while_it_waits(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[], Awaitable[object]],
    action: Callable[[], object],
    *hosts: Any,
) -> None:
    """Hold the turns of the containers *hosts*, and run *action* once *change* waits for one."""
    held, waits = asyncio.Event(), asyncio.Event()
    lock_here = _LineTurn._lock_here

    def seen(turn: _LineTurn) -> asyncio.Lock:
        lock = lock_here(turn)
        if lock.locked():  # its caller waits for it next
            waits.set()
        return lock

    async def hold() -> None:
        async with turns_of_containers(*hosts):
            held.set()
            await asyncio.wait_for(waits.wait(), 10)
            action()

    async def then() -> None:
        await held.wait()
        await change()

    with monkeypatch.context() as patched:
        patched.setattr(_LineTurn, "_lock_here", seen)
        await asyncio.gather(hold(), then())


def run(work: Any) -> Any:
    """Run the coroutine *work* and return what it does."""
    return asyncio.run(work)
