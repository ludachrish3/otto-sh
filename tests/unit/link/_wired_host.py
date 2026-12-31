"""A real :class:`~otto.host.UnixHost` in front of the model of a kernel, and its command line."""

from typing import Any
from unittest.mock import patch

from otto.cli.host import host_app
from otto.host.connections import SessionEnds
from otto.host.element import Element
from otto.host.unix_host import UnixHost
from otto.result import CommandResult, Results
from tests._fixtures.dispatch import DispatchRunner
from tests.conftest import active_context

from ._receive_model import ReceiveHost

SERVER, CLIENT = "10.0.0.1", "10.0.0.9"
runner = DispatchRunner()


def addresses(**netdevs: str) -> str:
    """Return what ``ip -o addr show`` prints of *netdevs*, each with its address, and loopback."""
    lines = [
        ("lo", "127.0.0.1", 8, "host"),
        *((dev, ip, 24, "global") for dev, ip in netdevs.items()),
    ]
    return "".join(
        f"{index}: {dev}    inet {ip}/{bits} scope {scope} {dev}\\       valid_lft forever "
        "preferred_lft forever\n"
        for index, (dev, ip, bits, scope) in enumerate(lines, start=1)
    )


class Wired(UnixHost):
    """A real unix host whose commands a model answers."""

    model: ReceiveHost
    ends: SessionEnds | None = None
    closed = False

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:  # type: ignore[override]
        return await self.model.exec(cmd, timeout)

    async def run(self, cmd: str, sudo: bool = False, **_: object) -> Results:  # type: ignore[override]
        return await self.model.run(cmd, sudo)

    async def session_ends(self) -> SessionEnds | None:
        return self.ends

    async def close(self) -> None:
        self.closed = True


def wired(model: ReceiveHost, cls: type[Wired] = Wired, **kw: Any) -> Wired:
    """Return a marked host called ``test1``, unless *kw* says otherwise, in front of *model*."""
    host = cls(ip=SERVER, **{"element": Element(name="test1"), "netem_capable": True, **kw})
    model.id = host.id
    host.model = model
    return host


def logged_in(
    model: ReceiveHost, cls: type[Wired] = Wired, *, on: str = "eth1", **kw: Any
) -> Wired:
    """Return :func:`wired`'s host, with otto's session arriving at *model*'s interface *on*."""
    host = wired(model, cls, **kw)
    host.ends = SessionEnds(server_address=SERVER, server_port=22, client_address=CLIENT)
    model.addr_text = addresses(**{"eth0": "192.168.1.5", on: SERVER})
    model.routes = {CLIENT: on}
    return host


def cli(host: Wired, *args: str, exits: int = 0, dry_run: bool = False) -> str:
    """Return what ``otto host test1 <args>`` prints for *host*."""
    with (
        active_context(dry_run=dry_run),
        patch("otto.fleet.get_host", return_value=host),
        patch("otto.cli.expose.host_class_for_id", return_value=type(host)),
    ):
        result = runner.invoke(host_app, ["test1", *args])
    assert result.exit_code == exits, result.output
    return result.output
