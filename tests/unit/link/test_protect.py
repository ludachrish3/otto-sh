"""Which traffic an interface must keep unimpaired: legs, the management address, the judge."""

import dataclasses
from ipaddress import IPv4Interface
from typing import Any

import pytest

from otto.host.connections import SessionEnds
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.options import ConsoleOptions, SshOptions, TelnetOptions
from otto.host.os_profile import copy_host
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.link import protect, route
from otto.link.hostio import LinkCommandFailedError
from otto.link.model import Way
from otto.link.params import Guard
from otto.link.placement import parse_ip6_addr, parse_ip_addr, parse_ip_link, route_dev
from otto.link.protect import (
    HostFacts,
    Leg,
    LegKind,
    ManagementAddress,
    enumerate_legs,
    gather_host_facts,
    judge,
    management_address,
    observe_host,
    protected_traffic,
    protection_on,
)
from otto.logger.mode import LogMode
from otto.result import CommandResult, Status
from tests._fixtures.ip_link import links_with

from ._timer_host import never_whole

ADDR = (
    "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
    "2: eth0    inet 10.0.0.2/24 brd 10.0.0.255 scope global eth0\\  x\n"
    "3: eth1    inet 10.1.0.2/24 brd 10.1.0.255 scope global eth1\\  x\n"
    "4: eth2.100    inet 10.2.0.2/24 brd 10.2.0.255 scope global eth2.100\\  x\n"
    "5: bond0    inet 10.3.0.2/24 brd 10.3.0.255 scope global bond0\\  x\n"
    "6: br0    inet 10.4.0.2/24 brd 10.4.0.255 scope global br0\\  x\n"
    "7: eth5    inet6 2001:db8::2/64 scope global \\       valid_lft forever\n"
)
LINKS = (
    "1: lo: <LOOPBACK,UP> mtu 65536 qdisc noqueue state UNKNOWN qlen 1000\\    link/loopback\n"
    "2: eth0: <UP> mtu 1500 qdisc fq_codel state UP qlen 1000\\    link/ether a\n"
    "3: eth1: <UP> mtu 1500 qdisc fq_codel state UP qlen 1000\\    link/ether b\n"
    "4: eth2: <UP> mtu 1500 qdisc fq_codel state UP qlen 1000\\    link/ether c\n"
    "5: eth2.100@eth2: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    link/ether c\n"
    "6: eth3: <SLAVE,UP> mtu 1500 qdisc fq_codel master bond0 state UP qlen 1000\\    x\n"
    "7: bond0: <MASTER,UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    link/ether d\n"
    "8: eth4: <UP> mtu 1500 qdisc fq_codel master br0 state UP qlen 1000\\    link/ether e\n"
    "9: br0: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    link/ether e\n"
    "10: eth5: <UP> mtu 1500 qdisc fq_codel state UP qlen 1000\\    link/ether f\n"
)
WHOLE_LINKS = "".join(
    line.partition("\\")[0] + "\\    link/ether 02:00:00:00:00:01 brd ff:ff:ff:ff:ff:ff\n"
    for line in LINKS.splitlines()
)
"""The same devices, each with the address that a complete listing has."""
CLIENT = "10.0.0.9"
SSH_SESSION = SessionEnds(server_address="10.0.0.2", server_port=22, client_address=CLIENT)
LOCKOUT_FIX = 'give the host\'s "ip" as an IPv4 address'


def _unix(name: str, ip: str, **extra: Any) -> UnixHost:
    return UnixHost(
        ip=ip,
        element=Element(name=name),
        creds=[Cred(login="user", password="pass")],
        log=LogMode.QUIET,
        **extra,
    )


def _telnet(name: str, ip: str, **extra: Any) -> UnixHost:
    return _unix(
        name,
        ip,
        valid_terms=["ssh", "telnet"],
        term="telnet",
        telnet_options=TelnetOptions(port=2323),
        **extra,
    )


def _console(name: str, ip: str, **opts: Any) -> UnixHost:
    return _unix(
        name, ip, valid_terms=["console"], term="console", console_options=ConsoleOptions(**opts)
    )


def _lab(*hosts: UnixHost) -> Lab:
    lab = Lab(name="protect")
    for host in hosts:
        lab.add_host(host)
    return lab


def _facts(
    routes: dict[str, str | None] | None = None, resolved: dict[str, str | None] | None = None
) -> HostFacts:
    return HostFacts(
        addresses4=parse_ip_addr(ADDR),
        addresses6=parse_ip6_addr(ADDR),
        links=parse_ip_link(LINKS),
        routes=routes or {},
        resolved=resolved or {},
    )


def _session(address: str = "10.0.0.2", port: int = 22, client: str | None = CLIENT):
    return ManagementAddress(address=address, port=port, client=client, source="session")


def _kinds(legs: list[Leg]) -> list[tuple[LegKind, int | None]]:
    return [(leg.kind, leg.port) for leg in legs]


class TestManagementAddress:
    def test_ssh_session_ends_win_over_lab_ip_behind_nat(self) -> None:
        host = _unix("h1", "192.0.2.5")
        assert management_address(host, _facts(), SSH_SESSION) == ManagementAddress(
            address="10.0.0.2", port=22, client=CLIENT, source="session"
        )

    def test_port_forward_session_port_is_the_observed_one(self) -> None:
        host = _unix("h1", "10.0.0.2", ssh_options=SshOptions(port=2222))
        found = management_address(host, _facts(), SSH_SESSION)
        assert found is not None
        assert found.port == 22

    def test_empty_ssh_connection_falls_back_to_lab_ip_on_host(self) -> None:
        host = _unix("h1", "10.0.0.2")
        assert management_address(host, _facts(), None) == ManagementAddress(
            address="10.0.0.2", port=22, client=None, source="lab"
        )

    def test_telnet_falls_back_to_lab_ip_and_telnet_port(self) -> None:
        host = _telnet("h1", "10.1.0.2")
        assert management_address(host, _facts(), None) == ManagementAddress(
            address="10.1.0.2", port=2323, client=None, source="lab"
        )

    def test_nat_lab_ip_not_on_host_is_unknown(self) -> None:
        assert management_address(_telnet("h1", "192.0.2.5"), _facts(), None) is None

    def test_hostname_lab_ip_is_unknown(self) -> None:
        assert management_address(_telnet("h1", "h1.lab.example"), _facts(), None) is None


class TestLegs:
    def test_session_leg_only_for_a_host_outside_a_lab(self) -> None:
        host = _unix("h1", "10.0.0.2")
        assert enumerate_legs(None, host, _session(), lab_ip_on_host=True) == [
            Leg(
                kind=LegKind.SESSION,
                seen_at="h1",
                peer=None,
                address="10.0.0.2",
                family=4,
                port=22,
                field="source",
            )
        ]

    def test_term_override_adds_the_default_term_leg(self) -> None:
        h1 = _unix("h1", "10.0.0.2", valid_terms=["ssh", "telnet"])
        lab = _lab(h1)
        under_telnet = copy_host(h1, term="telnet")
        assert lab.hosts["h1"].term == "ssh"
        management = ManagementAddress(address="10.0.0.2", port=23, client=None, source="lab")
        legs = enumerate_legs(lab, under_telnet, management, lab_ip_on_host=True)
        assert _kinds(legs) == [(LegKind.SESSION, 23), (LegKind.DEFAULT_TERM, 22)]
        assert legs[1].field == "source"

    def test_default_term_session_is_one_leg(self) -> None:
        h1 = _unix("h1", "10.0.0.2")
        assert _kinds(enumerate_legs(_lab(h1), h1, _session(), lab_ip_on_host=True)) == [
            (LegKind.SESSION, 22)
        ]

    def test_telnet_hop_gets_an_ssh_listener_leg(self) -> None:
        hop = _telnet("hop", "10.0.0.2")
        guest = _unix("guest", "10.1.0.5", hop="hop", ssh_options=SshOptions(port=2200))
        lab = _lab(hop, guest)
        management = ManagementAddress(address="10.0.0.2", port=2323, client=None, source="lab")
        legs = enumerate_legs(lab, hop, management, lab_ip_on_host=True)
        assert _kinds(legs) == [
            (LegKind.SESSION, 2323),
            (LegKind.HOP_LISTENER, 22),
            (LegKind.DIALS_HOST, 2200),
        ]
        listener, dial = legs[1], legs[2]
        assert (listener.peer, listener.address, listener.field) == ("guest", "10.0.0.2", "source")
        assert (dial.peer, dial.address, dial.field) == ("guest", "10.1.0.5", "destination")

    def test_ssh_hop_listener_collapses_into_session(self) -> None:
        # Behind NAT: the lab's ip is not on the hop, and its session is the
        # very listener the guest's chain dials. One leg, the observed port.
        hop = _unix("hop", "192.0.2.5", ssh_options=SshOptions(port=2222))
        guest = _unix("guest", "10.1.0.5", hop="hop")
        legs = enumerate_legs(_lab(hop, guest), hop, _session(), lab_ip_on_host=False)
        assert _kinds(legs) == [(LegKind.SESSION, 22), (LegKind.DIALS_HOST, 22)]

    def test_console_server_direct_gets_a_console_listener_leg(self) -> None:
        server = _unix("server", "10.0.0.2")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        legs = enumerate_legs(_lab(server, dev), server, _session(), lab_ip_on_host=True)
        assert _kinds(legs) == [(LegKind.SESSION, 22), (LegKind.CONSOLE_LISTENER, 7001)]
        assert legs[1].peer == "dev"

    def test_console_over_ssh_on_a_telnet_server_is_an_ssh_listener(self) -> None:
        server = _telnet("server", "10.0.0.2", ssh_options=SshOptions(port=2200))
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="ssh")
        management = ManagementAddress(address="10.0.0.2", port=2323, client=None, source="lab")
        legs = enumerate_legs(_lab(server, dev), server, management, lab_ip_on_host=True)
        assert _kinds(legs) == [(LegKind.SESSION, 2323), (LegKind.HOP_LISTENER, 2200)]

    def test_a_hop_before_a_console_server_dials_its_console_port(self) -> None:
        hop = _unix("hop", "10.0.0.2")
        server = _unix("server", "10.1.0.7", hop="hop")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        legs = enumerate_legs(_lab(hop, server, dev), hop, _session(), lab_ip_on_host=True)
        assert _kinds(legs) == [
            (LegKind.SESSION, 22),
            (LegKind.DIALS_HOST, 22),
            (LegKind.DIALS_CONSOLE, 7001),
        ]
        assert (legs[2].peer, legs[2].address) == ("server", "10.1.0.7")

    def test_a_console_host_has_no_session_leg(self) -> None:
        server = _unix("server", "10.0.0.2")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        assert enumerate_legs(_lab(server, dev), dev, None, lab_ip_on_host=True) == []

    def test_hop_dials_literal_hostname_and_ipv6_dependents(self) -> None:
        hop = _unix("hop", "10.0.0.2")
        g1 = _unix("g1", "10.1.0.5", hop="hop")
        g2 = _unix("g2", "g2.lab.example", hop="hop", ssh_options=SshOptions(port=2202))
        g3 = _unix("g3", "2001:db8::5", hop="hop", ssh_options=SshOptions(port=2203))
        legs = enumerate_legs(_lab(hop, g1, g2, g3), hop, _session(), lab_ip_on_host=True)
        dials = [leg for leg in legs if leg.kind is LegKind.DIALS_HOST]
        assert [(d.peer, d.address, d.family, d.port) for d in dials] == [
            ("g1", "10.1.0.5", 4, 22),
            ("g2", "g2.lab.example", None, 2202),
            ("g3", "2001:db8::5", 6, 2203),
        ]

    def test_listener_port_untrusted_when_lab_ip_not_on_host(self) -> None:
        # The session reports 10.0.0.2; the lab's 192.0.2.5 is translated, so
        # the console port the lab names cannot be trusted on the server.
        server = _unix("server", "192.0.2.5")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        legs = enumerate_legs(_lab(server, dev), server, _session(), lab_ip_on_host=False)
        assert _kinds(legs) == [(LegKind.SESSION, 22), (LegKind.CONSOLE_LISTENER, None)]

    @pytest.mark.asyncio
    async def test_listener_port_untrusted_when_lab_ip_not_on_host_end_to_end(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _unix("server", "192.0.2.5")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        lab = _lab(server, dev)

        async def ends() -> SessionEnds:
            return SSH_SESSION

        monkeypatch.setattr(server, "session_ends", ends)
        reads = _Reads({"ip -o link show": LINKS, "ip route get": f"{CLIENT} dev eth0\n"})
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        found = await protected_traffic(lab, server, "eth0", addr_output=ADDR)
        assert found.refusal is not None
        assert "otto cannot tell the port of the console of 'dev'" in found.refusal

    @pytest.mark.asyncio
    async def test_listener_port_trusted_when_session_arrives_on_another_address_of_the_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _unix("server", "10.0.0.2")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        lab = _lab(server, dev)
        other = SessionEnds(server_address="192.168.1.12", server_port=22, client_address=CLIENT)

        async def ends() -> SessionEnds:
            return other

        monkeypatch.setattr(server, "session_ends", ends)
        addr = ADDR + "8: eth6    inet 192.168.1.12/24 scope global eth6\\  x\n"
        links = links_with(LINKS, addresses=addr)
        reads = _Reads({"ip -o link show": links, "ip route get": f"{CLIENT} dev eth0\n"})
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        found = await protected_traffic(lab, server, "eth0", addr_output=addr)
        assert found.refusal is None
        assert (LegKind.CONSOLE_LISTENER, 7001) in _kinds(found.legs)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("client", ["x;y", "fe80::1%a;b"])
    async def test_a_client_that_is_not_an_address_is_never_put_in_a_command(
        self, monkeypatch: pytest.MonkeyPatch, client: str
    ) -> None:
        h1 = _unix("h1", "10.0.0.2")
        odd = SessionEnds(server_address="10.0.0.2", server_port=22, client_address=client)

        async def ends() -> SessionEnds:
            return odd

        monkeypatch.setattr(h1, "session_ends", ends)
        reads = _Reads({"ip -o link show": LINKS})
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        found = await protected_traffic(None, h1, "eth1", addr_output=ADDR)
        assert reads.sent == ["ip -o link show"]
        assert found.guard == Guard(source_ports=frozenset({22}))

    def test_a_host_whose_hops_form_a_cycle_adds_no_leg(self) -> None:
        h1 = _unix("h1", "10.0.0.2")
        a = _unix("a", "10.1.0.5", hop="b")
        b = _unix("b", "10.1.0.6", hop="a")
        assert _kinds(enumerate_legs(_lab(h1, a, b), h1, _session(), lab_ip_on_host=True)) == [
            (LegKind.SESSION, 22)
        ]


def _session_leg(**kw: Any) -> Leg:
    values: dict[str, Any] = {
        "kind": LegKind.SESSION,
        "seen_at": "h1",
        "peer": None,
        "address": "10.0.0.2",
        "family": 4,
        "port": 22,
        "field": "source",
    }
    values.update(kw)
    return Leg(**values)


def _dial_leg(address: str = "10.1.0.5", port: int | None = 2222, **kw: Any) -> Leg:
    values: dict[str, Any] = {
        "kind": LegKind.DIALS_HOST,
        "seen_at": "h1",
        "peer": "guest",
        "address": address,
        "family": 4,
        "port": port,
        "field": "destination",
    }
    values.update(kw)
    return Leg(**values)


_REPLY = f"{CLIENT} from 10.0.0.2"


class TestJudge:
    def test_session_on_another_netdev_is_not_protected_here(self) -> None:
        found = judge("h1", "eth1", [_session_leg()], _facts({_REPLY: "eth0"}), _session())
        assert (found.guard, found.refusal, found.legs) == (None, None, [])

    def test_reply_route_through_this_netdev_protects_it(self) -> None:
        found = judge("h1", "eth1", [_session_leg()], _facts({_REPLY: "eth1"}), _session())
        assert found.refusal is None
        assert found.guard == Guard(source_ports=frozenset({22}))
        assert found.legs == [_session_leg()]

    def test_the_netdev_the_session_address_sits_on_is_protected(self) -> None:
        found = judge("h1", "eth0", [_session_leg()], _facts({_REPLY: "eth0"}), _session())
        assert found.guard == Guard(source_ports=frozenset({22}))

    def test_vlan_upper_carries_session_lower_is_refused(self) -> None:
        leg = _session_leg(address="10.2.0.2")
        management = _session(address="10.2.0.2")
        facts = _facts({f"{CLIENT} from 10.2.0.2": "eth2.100"})
        found = judge("h1", "eth2", [leg], facts, management)
        assert found.guard is None
        assert found.refusal == (
            "refusing to impair 'eth2' on 'h1': it is a lower device of 'eth2.100', which "
            "carries otto's session (TCP port 22); a guard cannot be trusted beneath it"
        )

    def test_a_vlan_above_the_sessions_device_is_not_protected(self) -> None:
        """Untagged session traffic on eth0 never crosses a VLAN device above it."""
        extra = "9: eth0.5@eth0: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    link/ether a\n"
        links = parse_ip_link(LINKS + extra)
        facts = dataclasses.replace(_facts({_REPLY: "eth0"}), links=links)
        found = judge("h1", "eth0.5", [_session_leg()], facts, _session())
        assert (found.guard, found.refusal, found.legs) == (None, None, [])

    @pytest.mark.parametrize(
        ("session", "netdev", "hidden", "gap"),
        [
            ("eth2.100", "eth2", ("eth2.100",), "eth2.100"),
            ("eth2.100", "eth1", ("eth2.100",), "eth2.100"),
            ("eth2.100.5", "eth2", ("eth2.100",), "eth2.100"),
            ("bond0", "eth3", ("eth3",), "eth3"),
        ],
        ids=["the vlan above", "a device beside it", "the middle of a stack", "itself"],
    )
    def test_a_link_list_that_lacks_a_carrier_refuses(
        self, session: str, netdev: str, hidden: tuple[str, ...], gap: str
    ) -> None:
        """What is not in the list cannot be shown to have nothing to do with the interface."""
        extra = "11: eth2.100.5@eth2.100: <UP> mtu 1500 qdisc noqueue qlen 1000\\    link/ether c\n"
        links = {n: i for n, i in parse_ip_link(LINKS + extra).items() if n not in hidden}
        address = {"eth2.100": "10.2.0.2", "eth2.100.5": "10.5.0.2", "bond0": "10.3.0.2"}[session]
        facts = _facts({f"{CLIENT} from {address}": session})
        four = facts.addresses4 | {"eth2.100.5": [IPv4Interface("10.5.0.2/24")]}
        facts = dataclasses.replace(facts, links=links, addresses4=four)
        leg = _session_leg(address=address)
        found = judge("h1", netdev, [leg], facts, _session(address=address))
        assert found.guard is None
        assert found.refusal is not None
        assert f"the list of its devices lacks {gap!r}" in found.refusal

    def test_the_other_end_of_a_pair_is_not_missing(self) -> None:
        """``eth0@if9`` in a container: the kernel names a device that is not on this host."""
        links = parse_ip_link(LINKS.replace("2: eth0:", "2: eth0@if9:"))
        facts = dataclasses.replace(_facts({_REPLY: "eth0"}), links=links)
        found = judge("h1", "eth1", [_session_leg()], facts, _session())
        assert (found.guard, found.refusal, found.legs) == (None, None, [])

    def test_a_failed_reply_lookup_still_refuses_the_lower_device(self) -> None:
        """The address table alone says the session is on the VLAN above this device."""
        leg = _session_leg(address="10.2.0.2")
        management = _session(address="10.2.0.2")
        facts = _facts({f"{CLIENT} from 10.2.0.2": None})
        found = judge("h1", "eth2", [leg], facts, management)
        assert found.guard is None
        assert found.refusal is not None
        assert "it is a lower device of 'eth2.100'" in found.refusal

    def test_a_failed_reply_lookup_guards_every_other_device(self) -> None:
        leg = _session_leg()
        found = judge("h1", "eth1", [leg], _facts({_REPLY: None}), _session())
        assert found.refusal is None
        assert found.guard == Guard(source_ports=frozenset({22}))

    @pytest.mark.parametrize(
        ("netdev", "address", "upper"), [("eth3", "10.3.0.2", "bond0"), ("eth4", "10.4.0.2", "br0")]
    )
    def test_bond_slave_and_bridge_port_are_refused(
        self, netdev: str, address: str, upper: str
    ) -> None:
        facts = _facts({f"{CLIENT} from {address}": upper})
        found = judge("h1", netdev, [_session_leg(address=address)], facts, _session(address))
        assert found.refusal is not None
        assert f"it is a lower device of {upper!r}" in found.refusal

    @pytest.mark.parametrize("end", ["\u2003", "\u2028", "\u00a0", "\\", "\u00a0\\"])
    @pytest.mark.parametrize(
        ("netdev", "address", "upper"),
        [("eth2", "10.2.0.2", "eth2.100"), ("eth4", "10.4.0.2", "br0")],
    )
    def test_a_lower_device_is_refused_whatever_the_name_of_the_upper(
        self, netdev: str, address: str, upper: str, end: str
    ) -> None:
        """All that the host prints of the upper device has the name with *end*."""
        name = upper + end
        facts = HostFacts(
            addresses4=parse_ip_addr(ADDR.replace(upper, name)),
            addresses6={},
            links=parse_ip_link(LINKS.replace(upper, name)),
            routes={f"{CLIENT} from {address}": route_dev(f"{CLIENT} from {address} dev {name} x")},
            resolved={},
        )
        found = judge("h1", netdev, [_session_leg(address=address)], facts, _session(address))
        assert found.refusal is not None
        assert f"it is a lower device of {name!r}" in found.refusal

    def test_the_upper_of_the_session_device_is_guarded_not_refused(self) -> None:
        facts = _facts({f"{CLIENT} from 10.3.0.2": "bond0"})
        leg = _session_leg(address="10.3.0.2")
        found = judge("h1", "bond0", [leg], facts, _session("10.3.0.2"))
        assert found.refusal is None
        assert found.guard == Guard(source_ports=frozenset({22}))

    def test_ipv6_session_is_refused(self) -> None:
        leg = _session_leg(address="2001:db8::2", family=6)
        management = _session(address="2001:db8::2", client="2001:db8::9")
        found = judge("h1", "eth5", [leg], _facts(), management)
        assert found.refusal == (
            "refusing to impair 'eth5' on 'h1': otto's session (TCP port 22) arrives over "
            "IPv6, which the guard cannot exempt"
        )

    def test_unknown_port_is_refused(self) -> None:
        leg = Leg(
            kind=LegKind.CONSOLE_LISTENER,
            seen_at="h1",
            peer="dev",
            address="10.0.0.2",
            family=4,
            port=None,
            field="source",
        )
        found = judge("h1", "eth0", [_session_leg(), leg], _facts({_REPLY: "eth0"}), _session())
        assert found.refusal == (
            "refusing to impair 'eth0' on 'h1': otto cannot tell the port of the console "
            "of 'dev', so it cannot guard it"
        )

    def test_unknown_family_is_refused(self) -> None:
        leg = _dial_leg(address="g2.lab.example", family=None, port=22)
        found = judge("h1", "eth1", [leg], _facts(), _session())
        assert found.refusal == (
            "refusing to impair 'eth1' on 'h1': otto cannot tell the address family of "
            "otto's path to 'guest' (TCP port 22), so it cannot guard it"
        )

    def test_a_resolved_hostname_is_judged_by_its_route(self) -> None:
        leg = _dial_leg(address="g2.lab.example", family=None, port=22)
        facts = _facts({"10.1.0.5": "eth1"}, {"g2.lab.example": "10.1.0.5"})
        assert judge("h1", "eth0", [leg], facts, _session()).legs == []
        found = judge("h1", "eth1", [leg], facts, _session())
        assert found.guard == Guard(destination_ports=frozenset({22}))

    def test_unknown_management_address_refuses_every_interface(self) -> None:
        leg = _session_leg(address=None, family=None, port=None)
        for netdev in ("eth0", "eth1", "lo"):
            found = judge("h1", netdev, [leg], _facts(), None)
            assert found.refusal == (
                f"refusing to impair {netdev!r} on 'h1': otto cannot tell which address its "
                f"own session arrives on, so it cannot guard it; {LOCKOUT_FIX}"
            )

    def test_failed_route_lookup_counts_as_using_the_netdev(self) -> None:
        found = judge("h1", "eth1", [_dial_leg()], _facts({"10.1.0.5": None}), _session())
        assert found.guard == Guard(destination_ports=frozenset({2222}))

    def test_a_dial_routed_elsewhere_is_not_protected(self) -> None:
        found = judge("h1", "eth0", [_dial_leg()], _facts({"10.1.0.5": "eth1"}), _session())
        assert found.legs == []

    def test_guard_ports_by_field(self) -> None:
        facts = _facts({_REPLY: "eth0", "10.1.0.5": "eth0"})
        found = judge("h1", "eth0", [_session_leg(), _dial_leg()], facts, _session())
        assert found.guard == Guard(
            source_ports=frozenset({22}), destination_ports=frozenset({2222})
        )
        assert found.exempt() == [
            "TCP source port 22",
            "TCP destination port 2222",
            "ARP",
            "DHCP (UDP 67, 68)",
            "ICMP destination-unreachable",
            "IPv4 packets with options",
        ]

    def test_unrelated_netdev_gets_no_guard(self) -> None:
        facts = _facts({_REPLY: "eth0", "10.1.0.5": "eth0"})
        found = judge("h1", "eth1", [_session_leg(), _dial_leg()], facts, _session())
        assert found.guard is None
        assert found.refusal is None
        assert found.exempt() == []

    def test_the_first_refusal_in_leg_order_wins(self) -> None:
        v6 = _dial_leg(address="2001:db8::5", family=6, port=22, peer="g3")
        unknown = _session_leg(port=None)
        found = judge("h1", "eth0", [unknown, v6], _facts({_REPLY: "eth0"}), _session())
        assert found.refusal is not None
        assert "the port of otto's session" in found.refusal


def test_leg_describe() -> None:
    assert _session_leg().describe() == "otto's session (TCP port 22)"
    assert _dial_leg(port=22, peer="guest1").describe() == "otto's path to 'guest1' (TCP port 22)"
    assert _session_leg(port=None).describe() == "otto's session"


class _Reads:
    """Answers each read protect sends, by command prefix; records them in order."""

    def __init__(self, answers: dict[str, str | None]) -> None:
        self.answers = answers
        self.sent: list[str] = []

    async def __call__(self, host: Any, cmd: str) -> CommandResult:
        self.sent.append(cmd)
        for prefix, output in self.answers.items():
            if cmd.startswith(prefix):
                if output is None:
                    raise LinkCommandFailedError(f"{cmd} failed")
                return CommandResult(status=Status.Success, output=output, command=cmd)
        raise AssertionError(f"unexpected read {cmd!r}")


def _in_session(monkeypatch: pytest.MonkeyPatch, address: str) -> UnixHost:
    """A host whose session arrives at *address*, without a connection."""
    host = _unix("h1", address)

    async def ends() -> SessionEnds:
        return SessionEnds(server_address=address, server_port=22, client_address=None)

    monkeypatch.setattr(host, "session_ends", ends)
    return host


class TestProtectedTraffic:
    @pytest.mark.asyncio
    async def test_reads_the_tables_routes_and_names_once_and_judges(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hop = _unix("hop", "10.0.0.2")
        g1 = _unix("g1", "10.1.0.5", hop="hop", ssh_options=SshOptions(port=2222))
        g2 = _unix("g2", "g2.lab.example", hop="hop")
        lab = _lab(hop, g1, g2)

        async def ends() -> SessionEnds:
            return SSH_SESSION

        monkeypatch.setattr(hop, "session_ends", ends)
        reads = _Reads(
            {
                "ip -o addr show": ADDR,
                "ip -o link show": LINKS,
                f"ip route get {CLIENT} from 10.0.0.2": f"{CLIENT} from 10.0.0.2 dev eth0\n",
                "ip route get 10.1.0.5": "10.1.0.5 dev eth1 src 10.1.0.2\n",
                "getent ahosts g2.lab.example": "10.1.0.6 STREAM g2.lab.example\n",
                "ip route get 10.1.0.6": None,
            }
        )
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)

        found = await protected_traffic(lab, hop, "eth1")

        assert reads.sent == [
            "ip -o addr show",
            "ip -o link show",
            f"ip route get {CLIENT} from 10.0.0.2",
            "getent ahosts g2.lab.example",
            "ip route get 10.1.0.6",
            "ip route get 10.1.0.5",
        ]
        assert found.management == _session()
        assert found.refusal is None
        # g2's route could not be read, so it counts as using eth1; g1's leaves by eth1.
        assert [leg.peer for leg in found.legs] == ["g2", "g1"]
        assert found.guard == Guard(destination_ports=frozenset({22, 2222}))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("held", [None, ADDR], ids=["addresses read", "addresses held"])
    @pytest.mark.parametrize("complete", [False, True])
    async def test_the_observation_and_the_protection_send_what_one_call_sent(
        self, held: str | None, complete: bool, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The session is asked first, then the tables are read, then the routes."""
        hop = _unix("hop", "10.0.0.2")
        lab = _lab(hop, _unix("g1", "10.1.0.5", hop="hop"))
        reads = _Reads(
            {
                "ip -o addr show": ADDR,
                "ip -o link show": WHOLE_LINKS,
                f"ip route get {CLIENT} from 10.0.0.2": f"{CLIENT} from 10.0.0.2 dev eth0\n",
                "ip route get 10.1.0.5": "10.1.0.5 dev eth1 src 10.1.0.2\n",
            }
        )

        async def ends() -> SessionEnds:
            reads.sent.append("<session>")
            return SSH_SESSION

        monkeypatch.setattr(hop, "session_ends", ends)
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)

        tables = ["<session>", *([] if held else ["ip -o addr show"]), "ip -o link show"]
        routes = [f"ip route get {CLIENT} from 10.0.0.2", "ip route get 10.1.0.5"]
        at_once = await protected_traffic(lab, hop, "eth1", addr_output=held)
        assert reads.sent == [*tables, *routes]
        reads.sent.clear()
        seen = await observe_host(hop, addr_output=held, complete=complete)
        assert reads.sent == tables
        assert (seen.management, seen.facts.routes) == (_session(), {})
        reads.sent.clear()
        assert await protection_on(lab, hop, "eth1", seen) == at_once
        assert reads.sent == routes

    @pytest.mark.asyncio
    async def test_a_cut_off_link_list_refuses_the_lower_interface(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The session's VLAN is what shows that the interface under it carries the session."""
        h1 = _in_session(monkeypatch, "10.2.0.2")
        cut = "".join(WHOLE_LINKS.splitlines(keepends=True)[:4]) + "5: eth2.100@eth2: <UP> mtu 15"
        reads = _Reads({"ip -o addr show": ADDR, "ip -o link show": WHOLE_LINKS})
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        whole = await protection_on(None, h1, "eth2", await observe_host(h1, complete=True))
        assert whole.refusal is not None
        never_whole(monkeypatch)
        reads.answers["ip -o link show"] = cut.rpartition("\n")[0] + "\n"
        unseen = await protected_traffic(None, h1, "eth2")
        assert "the list of its devices lacks 'eth2.100'" in (unseen.refusal or "")
        reads.answers["ip -o link show"] += "Dump was interrupted\n"
        with pytest.raises(LinkCommandFailedError, match="the listing was interrupted"):
            await protected_traffic(None, h1, "eth2")
        without = "".join(line for line in WHOLE_LINKS.splitlines(True) if "eth2.100" not in line)
        behind_a_whole_line = without.rstrip("\n") + "Dump was interrupted\n"
        for listing in (cut, reads.answers["ip -o link show"], "", behind_a_whole_line):
            reads.answers["ip -o link show"] = listing
            with pytest.raises(LinkCommandFailedError, match="gave no usable answer"):
                await observe_host(h1, complete=True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "listing",
        [
            "",
            "Dump was interrupted and may be inconsistent.\n",
            ADDR + "Dump was interrupted and may be inconsistent.\n",
            ADDR.rstrip("\n") + "Dump was interrupted and may be inconsistent.\n",
            ADDR + "8: eth6",
            ADDR + "8: eth6    inet 10.6.0.",
            ADDR + "8: eth6    inet 10.6.0.2/2",
            ADDR + "8: eth6    inet 10.6.0.2/24 brd 10.6.0.255 sco",
            WHOLE_LINKS,
            ADDR + "8: eth6: <UP",
            ADDR + "8: eth6: <UP> mtu 1500 qdisc noqueue state UP qlen 1000\\    link/ether 02:0",
        ],
        ids=[
            "nothing",
            "interrupted at once",
            "interrupted later",
            "interrupted behind a whole line",
            "no address",
            "part of an address",
            "part of a prefix",
            "part of a line",
            "only devices",
            "part of a device",
            "part of a device's address",
        ],
    )
    async def test_a_cut_off_address_list_is_a_failed_read(
        self, listing: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An address that is not listed could be the one otto's session arrives at."""
        h1 = _in_session(monkeypatch, "10.0.0.2")
        monkeypatch.setattr(protect, "exec_read", _Reads({"ip -o link show": WHOLE_LINKS}))
        with pytest.raises(LinkCommandFailedError, match="'ip -o addr show' gave no usable answer"):
            await observe_host(h1, addr_output=listing, complete=True)

    @pytest.mark.asyncio
    async def test_a_complete_address_list_in_each_form(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An older ``ip`` prints a line for a device too, and a tunnel names its far end."""
        h1 = _in_session(monkeypatch, "10.0.0.2")
        monkeypatch.setattr(protect, "exec_read", _Reads({"ip -o link show": WHOLE_LINKS}))
        listing = (
            "1: lo: <LOOPBACK,UP> mtu 65536 qdisc noqueue \\    link/loopback 00:00:00:00:00:00\n"
            "1: lo    inet 127.0.0.1/8 scope host lo\n"
            "9: tun0    inet 10.9.0.1 peer 10.9.0.2/32 scope global tun0\\  x\n\n"
        )
        seen = await observe_host(h1, addr_output=listing, complete=True)
        assert list(seen.facts.addresses4) == ["lo", "tun0"]

    @pytest.mark.asyncio
    async def test_a_name_with_an_ipv6_answer_has_an_unknown_family(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads = _Reads(
            {
                "getent ahosts g2.lab.example": (
                    "10.1.0.6 STREAM g2.lab.example\n2001:db8::6 STREAM g2.lab.example\n"
                ),
            }
        )
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        leg = _dial_leg(address="g2.lab.example", family=None, port=22)

        facts = await gather_host_facts(object(), [leg], _session(), known=_facts())

        assert facts.resolved == {"g2.lab.example": None}
        assert reads.sent == ["getent ahosts g2.lab.example"]
        found = judge("h1", "eth1", [leg], facts, _session())
        assert found.refusal == (
            "refusing to impair 'eth1' on 'h1': otto cannot tell the address family of "
            "otto's path to 'guest' (TCP port 22), so it cannot guard it"
        )

    @pytest.mark.asyncio
    async def test_a_given_address_table_is_not_read_again(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h1 = _telnet("h1", "10.0.0.2")
        reads = _Reads({"ip -o link show": LINKS})
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        found = await protected_traffic(None, h1, "eth0", addr_output=ADDR)
        assert reads.sent == ["ip -o link show"]
        assert found.guard == Guard(source_ports=frozenset({2323}))

    @pytest.mark.asyncio
    async def test_a_telnet_host_with_a_hostname_ip_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h1 = _telnet("h1", "h1.lab.example")
        monkeypatch.setattr(protect, "exec_read", _Reads({"ip -o": ""}))
        found = await protected_traffic(_lab(h1), h1, "eth0", addr_output=ADDR)
        assert found.refusal == (
            "refusing to impair 'eth0' on 'h1': otto cannot tell which address its own "
            f"session arrives on, so it cannot guard it; {LOCKOUT_FIX}"
        )

    @pytest.mark.asyncio
    async def test_a_python_built_ssh_host_is_guarded_from_its_session(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        h1 = _unix("h1", "192.0.2.5")

        async def ends() -> SessionEnds:
            return SSH_SESSION

        monkeypatch.setattr(h1, "session_ends", ends)
        reads = _Reads({"ip -o link show": LINKS, "ip route get": f"{CLIENT} dev eth0\n"})
        monkeypatch.setattr(protect, "exec_read", reads)
        monkeypatch.setattr(route, "exec_read", reads)
        found = await protected_traffic(None, h1, "eth0", addr_output=ADDR)
        assert found.guard == Guard(source_ports=frozenset({22}))

    @pytest.mark.asyncio
    async def test_a_console_host_is_not_refused_for_its_session(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _unix("server", "10.0.0.7")
        dev = _console("dev", "10.1.0.9", server="server", port=7001, dial="direct")
        lab = _lab(server, dev)
        monkeypatch.setattr(protect, "exec_read", _Reads({"ip -o link show": LINKS}))
        found = await protected_traffic(lab, dev, "eth0", addr_output=ADDR)
        assert (found.legs, found.guard, found.refusal, found.management) == ([], None, None, None)


def test_guard_describe_lists_ports_then_the_fixed_exemptions() -> None:
    guard = Guard(source_ports=frozenset({2323, 22}), destination_ports=frozenset({7001}))
    assert guard.describe() == [
        "TCP source port 22",
        "TCP source port 2323",
        "TCP destination port 7001",
        "ARP",
        "DHCP (UDP 67, 68)",
        "ICMP destination-unreachable",
        "IPv4 packets with options",
    ]


def test_the_guard_for_received_traffic_has_the_ports_in_each_others_place() -> None:
    """A login to port 22 arrives with 22 as its destination, and leaves with it as its source."""
    guard = Guard(source_ports=frozenset({22}), destination_ports=frozenset({23}))
    sent = protect.ProtectedTraffic(
        host_id="h", netdev="eth0", legs=[], guard=guard, refusal=None, management=None
    )
    received = sent.for_way(Way.IN)
    assert received.guard == Guard(source_ports=frozenset({23}), destination_ports=frozenset({22}))
    assert received.for_way(Way.IN) is received
    assert received.for_way(Way.OUT).guard == guard
    assert sent.for_way(Way.OUT) is sent


class TestRawRouteAnswers:
    """Raw ``ip route get`` answers, read by the one lookup and judged by protect."""

    @staticmethod
    async def _judged(monkeypatch: pytest.MonkeyPatch, answer: str, leg: Leg, netdev: str) -> Any:
        reads = _Reads({"ip route get": answer})
        monkeypatch.setattr(route, "exec_read", reads)
        facts = await gather_host_facts(object(), [leg], _session(), known=_facts())
        return facts, judge("h1", netdev, [leg], facts, _session())

    @pytest.mark.asyncio
    async def test_a_gateway_route_names_its_device(self, monkeypatch: pytest.MonkeyPatch) -> None:
        answer = "10.1.0.5 via 10.0.0.1 dev eth0 src 10.0.0.9 uid 0\n    cache\n"
        facts, on_eth0 = await self._judged(monkeypatch, answer, _dial_leg(), "eth0")
        assert facts.routes == {"10.1.0.5": "eth0"}
        assert on_eth0.guard == Guard(destination_ports=frozenset({2222}))
        _, on_eth1 = await self._judged(monkeypatch, answer, _dial_leg(), "eth1")
        assert on_eth1.guard is None

    @pytest.mark.asyncio
    async def test_a_local_route_leaves_by_loopback(self, monkeypatch: pytest.MonkeyPatch) -> None:
        answer = "local 10.1.0.5 dev lo table local src 10.0.0.9 uid 0\n    cache\n"
        facts, on_eth1 = await self._judged(monkeypatch, answer, _dial_leg(), "eth1")
        assert facts.routes == {"10.1.0.5": "lo"}
        assert on_eth1.guard is None
        assert on_eth1.refusal is None

    @pytest.mark.asyncio
    async def test_an_ipv6_answer_refuses_its_device(self, monkeypatch: pytest.MonkeyPatch) -> None:
        answer = "2001:db8::5 from :: via fe80::1 dev eth0 proto ra src 2001:db8::9 metric 1024\n"
        leg = _dial_leg(address="2001:db8::5", family=6)
        facts, on_eth0 = await self._judged(monkeypatch, answer, leg, "eth0")
        assert facts.routes == {"2001:db8::5": "eth0"}
        assert on_eth0.refusal is not None
        assert "arrives over IPv6" in on_eth0.refusal
