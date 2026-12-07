"""The one route lookup, and where a link end with no interface lands."""

from dataclasses import dataclass, field

import pytest

from otto.host.connections import SessionEnds
from otto.link.hostio import LinkHostUnreachableError
from otto.link.model import Link, LinkEndpoint
from otto.link.placement import FlowDirection, route_dev
from otto.link.route import (
    EndResolution,
    declare_interfaces_refusal,
    resolve_unnamed_end,
    route_device,
    route_get_command,
)
from otto.result import CommandResult, Status
from tests._fixtures.fleet import DoubleLab


@dataclass
class RouteHost:
    """A host that answers ``ip route get`` from *routes*; an unknown destination fails."""

    id: str
    ip: str = ""
    routes: dict[str, str] = field(default_factory=dict)
    answers: dict[str, str] = field(default_factory=dict)
    """Raw ``ip route get`` output by destination, for answers *routes* cannot spell."""
    session: SessionEnds | None = None
    netem_capable: bool = True
    interfaces: dict[str, object] = field(default_factory=dict)
    down: bool = False
    commands: list[str] = field(default_factory=list)

    async def session_ends(self) -> SessionEnds | None:
        self.commands.append("session_ends")
        return self.session

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        if self.down:
            raise ConnectionError("no route to host")
        destination = cmd.split()[3] if cmd.startswith("ip route get ") else ""
        if destination in self.answers:
            return CommandResult(
                status=Status.Success, output=self.answers[destination], command=cmd
            )
        dev = self.routes.get(destination)
        if dev is None:
            return CommandResult(status=Status.Failed, output="", command=cmd, msg="no route")
        out = f"{destination} dev {dev} src {self.ip} uid 0\n    cache\n"
        return CommandResult(status=Status.Success, output=out, command=cmd)


class _NoSessionHost:
    """A custom host class with no ``session_ends``: the lab's ``ip`` alone is used."""

    def __init__(self, host_id: str, ip: str) -> None:
        self.id = host_id
        self.ip = ip
        self.netem_capable = True
        self.commands: list[str] = []

    async def exec(self, cmd: str, timeout: float | None = None, **_: object) -> CommandResult:
        self.commands.append(cmd)
        return CommandResult(status=Status.Failed, output="", command=cmd, msg="no route")


def _lab(*hosts: object, link: Link) -> DoubleLab:
    return DoubleLab(hosts={h.id: h for h in hosts}, links=[link])  # type: ignore[attr-defined]


def _link(far_ip: str = "10.0.0.2") -> Link:
    return Link(
        a=LinkEndpoint(host="h1", ip="10.0.0.1"),
        b=LinkEndpoint(host="h2", ip=far_ip),
        name="bare",
    )


def test_route_get_command_spelling() -> None:
    assert route_get_command("10.0.0.2") == "ip route get 10.0.0.2"


@pytest.mark.asyncio
async def test_route_device_reads_dev() -> None:
    host = RouteHost("h1", ip="10.0.0.1", routes={"10.0.0.2": "eth1"})
    assert await route_device(host, "10.0.0.2") == "eth1"
    assert host.commands == ["ip route get 10.0.0.2"]


@pytest.mark.asyncio
async def test_route_device_failure_is_none() -> None:
    host = RouteHost("h1")
    assert await route_device(host, "10.0.0.2") is None


@pytest.mark.asyncio
async def test_route_device_unreachable_host_raises_not_none() -> None:
    """A host that does not answer is not a lookup that named no device."""
    host = RouteHost("h1", down=True)
    with pytest.raises(LinkHostUnreachableError):
        await route_device(host, "10.0.0.2")


def test_a_multipath_answer_names_no_single_device() -> None:
    out = "10.0.0.2 nexthop via 10.0.0.9 dev eth1 weight 1 nexthop via 10.0.1.9 dev eth2 weight 1"
    assert route_dev(out) is None
    assert route_dev("10.0.0.2 dev eth1 src 10.0.0.1 uid 0\n    cache\n") == "eth1"


def test_protect_uses_the_one_lookup() -> None:
    """``protect`` holds no lookup of its own: it calls :func:`route_device`."""
    from otto.link import protect

    assert protect.route_device is route_device
    assert not hasattr(protect, "_route")


def test_declare_sentence() -> None:
    assert declare_interfaces_refusal("h1", "the sky is green") == (
        "'h1' declares no interface and the sky is green; declare interfaces on 'h1'"
    )


class TestResolveUnnamedEnd:
    @pytest.mark.asyncio
    async def test_route_answer_is_the_netdev(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1", routes={"10.0.0.2": "eth1"})
        h2 = RouteHost("h2", ip="10.0.0.2")
        link = _link()
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found == EndResolution(netdev="eth1", refusal=None, destination="10.0.0.2")
        assert h1.commands == ["ip route get 10.0.0.2"]
        assert h2.commands == []

    @pytest.mark.asyncio
    async def test_hostname_far_end_refuses_without_asking(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1")
        h2 = RouteHost("h2", ip="h2.lab.example")
        link = _link("h2.lab.example")
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev is None
        assert found.refusal == (
            "'h1' declares no interface and otto cannot look up the route to 'h2' at "
            "h2.lab.example: it is a hostname; declare interfaces on 'h1'"
        )
        assert h1.commands == []
        assert h2.commands == []

    @pytest.mark.asyncio
    async def test_failed_lookup_refuses(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1")
        h2 = RouteHost("h2", ip="10.0.0.2")
        link = _link()
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev is None
        assert found.refusal == (
            "'h1' declares no interface and 'ip route get 10.0.0.2' gave no device there; "
            "declare interfaces on 'h1'"
        )

    @pytest.mark.asyncio
    async def test_multipath_answer_refuses(self) -> None:
        multipath = "10.0.0.2 nexthop via 10.0.0.9 dev eth1 weight 1 nexthop via 10.0.1.9 dev eth2"
        h1 = RouteHost("h1", ip="10.0.0.1", answers={"10.0.0.2": multipath})
        h2 = RouteHost("h2", ip="10.0.0.2")
        link = _link()
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev is None
        assert "'ip route get 10.0.0.2' gave no device there" in (found.refusal or "")

    @pytest.mark.asyncio
    async def test_loopback_answer_refuses(self) -> None:
        """The far end's address is the origin's own: the route is loopback."""
        h1 = RouteHost("h1", ip="10.0.0.1", routes={"10.0.0.2": "lo"})
        h2 = RouteHost("h2", ip="10.0.0.2")
        link = _link()
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev is None
        assert found.refusal == (
            "'h1' declares no interface and the route to 'h2' at 10.0.0.2 is loopback; "
            "declare interfaces on 'h1'"
        )

    @pytest.mark.asyncio
    async def test_ipv6_far_end_refuses_without_asking(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1")
        h2 = RouteHost("h2", ip="2001:db8::2")
        link = _link("2001:db8::2")
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev is None
        assert found.refusal == (
            "'h1' declares no interface and the address of 'h2', 2001:db8::2, is IPv6, "
            "which otto does not place by route; declare interfaces on 'h1'"
        )
        assert h1.commands == []

    @pytest.mark.asyncio
    async def test_port_forwarded_far_end_uses_session_address(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1", routes={"192.0.2.7": "eth2"})
        h2 = RouteHost(
            "h2",
            ip="127.0.0.1",
            session=SessionEnds(
                server_address="192.0.2.7", server_port=22, client_address="192.0.2.1"
            ),
        )
        link = _link("127.0.0.1")
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found == EndResolution(netdev="eth2", refusal=None, destination="192.0.2.7")
        assert h1.commands == ["ip route get 192.0.2.7"]

    @pytest.mark.asyncio
    async def test_port_forwarded_without_session_refuses(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1")
        h2 = RouteHost("h2", ip="127.0.0.1")
        link = _link("127.0.0.1")
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.refusal == (
            "'h1' declares no interface and 'h2' has no address otto can route to; "
            "declare interfaces on 'h1'"
        )
        assert h1.commands == []

    @pytest.mark.asyncio
    async def test_port_forwarded_far_end_not_netem_capable_is_never_asked(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1", routes={"192.0.2.7": "eth2"})
        h2 = RouteHost(
            "h2",
            ip="127.0.0.1",
            netem_capable=False,
            session=SessionEnds(
                server_address="192.0.2.7", server_port=22, client_address="192.0.2.1"
            ),
        )
        link = _link("127.0.0.1")
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev is None
        assert "'h2' has no address otto can route to" in (found.refusal or "")
        assert h2.commands == []
        assert h1.commands == []

    @pytest.mark.asyncio
    async def test_empty_far_address_refuses(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1")
        h2 = RouteHost("h2", ip="")
        link = _link("")
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert "'h2' has no address otto can route to" in (found.refusal or "")

    @pytest.mark.asyncio
    async def test_a_term_without_session_ends_uses_the_lab_ip(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1", routes={"10.0.0.2": "eth1"})
        h2 = _NoSessionHost("h2", "10.0.0.2")
        link = _link()
        found = await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
        assert found.netdev == "eth1"

    @pytest.mark.asyncio
    async def test_lookups_are_reused_within_one_operation(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1", routes={"10.0.0.2": "eth1"})
        h2 = RouteHost("h2", ip="10.0.0.2")
        link = _link()
        lab = _lab(h1, h2, link=link)
        lookups: dict[str, str | None] = {}
        for _ in range(2):
            await resolve_unnamed_end(lab, link, FlowDirection.A_TO_B, lookups=lookups)
        assert h1.commands == ["ip route get 10.0.0.2"]

    @pytest.mark.asyncio
    async def test_unreachable_origin_raises(self) -> None:
        h1 = RouteHost("h1", ip="10.0.0.1", down=True)
        h2 = RouteHost("h2", ip="10.0.0.2")
        link = _link()
        with pytest.raises(LinkHostUnreachableError):
            await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)


@pytest.mark.asyncio
async def test_a_far_host_that_does_not_answer_is_unreachable_not_refused() -> None:
    h1 = RouteHost("h1", ip="10.0.0.1")
    h2 = RouteHost("h2", ip="127.0.0.1")

    async def down() -> SessionEnds | None:
        raise ConnectionError("no route to host")

    h2.session_ends = down  # type: ignore[method-assign]
    link = _link("127.0.0.1")
    with pytest.raises(LinkHostUnreachableError, match="'h2' unreachable"):
        await resolve_unnamed_end(_lab(h1, h2, link=link), link, FlowDirection.A_TO_B)
    assert h1.commands == []
