"""Placement resolution (endpoint + in-path) and the two mandatory refusals."""

from dataclasses import replace
from ipaddress import IPv6Interface
from types import SimpleNamespace

import pytest

from otto.host.builtin_hosts import BUILTIN_LOCAL_HOST_ID
from otto.link.model import Link, LinkEndpoint, Way
from otto.link.placement import (
    ADDR_SHOW_COMMAND,
    LINK_SHOW_COMMAND,
    EndpointPlan,
    FlowDirection,
    LinkInfo,
    Placement,
    device_named,
    endpoint_placements,
    endpoint_plan,
    ensure_not_local_link,
    inpath_placements,
    link_ways,
    names_listed,
    parse_ip6_addr,
    parse_ip_addr,
    parse_ip_link,
    route_dev,
    seen_from_placed,
    sending_ways,
    stacked_below,
    taken_for,
)
from tests._fixtures.fleet import DoubleLab
from tests._fixtures.ip_link import LINK_LO, link_line

BOTH = {FlowDirection.A_TO_B, FlowDirection.B_TO_A}

LINK = Link(
    a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
    b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12"),
)

# real `ip -o addr show` shape (verified live on the bed)
TEST3_ADDRS = parse_ip_addr(
    "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever "
    "preferred_lft forever\n"
    "3: eth1    inet 10.10.200.13/24 brd 10.10.200.255 scope global eth1\\ "
    "      valid_lft forever\n"
    "4: eth1.100    inet 10.10.201.13/24 brd 10.10.201.255 scope global "
    "eth1.100\\  valid_lft forever\n"
    "5: eth1.200    inet 10.10.202.13/24 brd 10.10.202.255 scope global "
    "eth1.200\\  valid_lft forever\n"
)


class TestParseIpAddr:
    def test_netdevs_and_prefixes(self) -> None:
        assert set(TEST3_ADDRS) == {"lo", "eth1", "eth1.100", "eth1.200"}
        (eth1,) = TEST3_ADDRS["eth1"]
        assert str(eth1.ip) == "10.10.200.13"
        assert eth1.network.prefixlen == 24


class TestEndpointPlacements:
    def test_both_directions(self) -> None:
        assert endpoint_placements(LINK, BOTH) == [
            Placement("test1", "eth1.100", FlowDirection.A_TO_B),
            Placement("test2", "eth1.200", FlowDirection.B_TO_A),
        ]

    def test_single_direction(self) -> None:
        (p,) = endpoint_placements(LINK, {FlowDirection.B_TO_A})
        assert p == Placement("test2", "eth1.200", FlowDirection.B_TO_A)

    def test_unnamed_interface_not_impairable(self) -> None:
        bare = Link(a=LinkEndpoint(host="a-seed"), b=LINK.b)
        with pytest.raises(ValueError, match="no named interface"):
            endpoint_placements(bare, BOTH)

    def test_endpoint_plan_splits_named_and_unnamed(self) -> None:
        bare = Link(a=LinkEndpoint(host="a-seed"), b=LINK.b)
        plan = endpoint_plan(bare, BOTH, sending_ways())
        assert plan == EndpointPlan(
            placements=[Placement("test2", "eth1.200", FlowDirection.B_TO_A)],
            unnamed=[FlowDirection.A_TO_B],
            ways=sending_ways(),
        )
        assert endpoint_plan(LINK, BOTH, sending_ways()).unnamed == []

    def test_a_direction_that_is_received_is_placed_on_the_other_end(self) -> None:
        ways = {FlowDirection.A_TO_B: Way.OUT, FlowDirection.B_TO_A: Way.IN}
        assert endpoint_plan(LINK, BOTH, ways).placements == [
            Placement("test1", "eth1.100", FlowDirection.A_TO_B),
            Placement("test1", "eth1.100", FlowDirection.B_TO_A, way=Way.IN),
        ]


class TestWhereEachDirectionIsPlaced:
    """An end otto may impair carries its peer's direction too when the peer is not marked."""

    @staticmethod
    def _ways(*, a: bool, b: bool, link: Link = LINK) -> dict[FlowDirection, Way]:
        hosts = {
            "test1": SimpleNamespace(id="test1", netem_capable=a),
            "test2": SimpleNamespace(id="test2", netem_capable=b),
        }
        return link_ways(DoubleLab(hosts=hosts, links=[link]), link)

    @pytest.mark.parametrize(
        ("a", "b", "a_to_b", "b_to_a"),
        [
            (True, True, Way.OUT, Way.OUT),
            (True, False, Way.OUT, Way.IN),
            (False, True, Way.IN, Way.OUT),
            (False, False, Way.OUT, Way.OUT),
        ],
    )
    def test_by_which_ends_are_marked(self, a: bool, b: bool, a_to_b: Way, b_to_a: Way) -> None:
        assert self._ways(a=a, b=b) == {
            FlowDirection.A_TO_B: a_to_b,
            FlowDirection.B_TO_A: b_to_a,
        }

    def test_the_direction_seen_from_a_receiving_placement_is_turned_round(self) -> None:
        for direction in BOTH:
            assert seen_from_placed(direction, Way.OUT) is direction
            assert seen_from_placed(direction, Way.IN) is not direction

    def test_describe_marks_what_is_received(self) -> None:
        sent = Placement("test1", "eth1", FlowDirection.A_TO_B)
        received = Placement("test1", "eth1", FlowDirection.B_TO_A, way=Way.IN)
        assert (sent.describe(), received.describe()) == ("test1/eth1", "test1/eth1 (in)")


class TestPlacementDescribe:
    def test_placement_describe_marks_resolved(self) -> None:
        placement = Placement("test2", "eth1", FlowDirection.B_TO_A, resolved=True)
        assert placement.describe() == "test2/eth1 (resolved)"

    def test_named_placement_describe_unchanged(self) -> None:
        placement = Placement("test2", "eth1.200", FlowDirection.B_TO_A)
        assert placement.describe() == "test2/eth1.200"
        assert placement.resolved is False


class TestInpathPlacements:
    def test_facing_resolution_by_subnet(self) -> None:
        # A→B egresses toward B: test3's eth1.200 faces test2; B→A faces test1
        assert inpath_placements(LINK, "test3", TEST3_ADDRS, BOTH) == [
            Placement("test3", "eth1.200", FlowDirection.A_TO_B),
            Placement("test3", "eth1.100", FlowDirection.B_TO_A),
        ]

    def test_not_in_path_fails_loud(self) -> None:
        off_path = Link(
            a=LinkEndpoint(host="x-seed", interface="eth9", ip="192.168.99.1"), b=LINK.b
        )
        with pytest.raises(ValueError, match=r"no interface on 'x-seed'.*192.168.99.1"):
            inpath_placements(off_path, "test3", TEST3_ADDRS, BOTH)

    def test_unresolved_endpoint_ip_rejected(self) -> None:
        no_ip = Link(a=LinkEndpoint(host="a-seed", interface="eth1"), b=LINK.b)
        with pytest.raises(ValueError, match="unresolved ip"):
            inpath_placements(no_ip, "test3", TEST3_ADDRS, BOTH)


class TestRefusals:
    def test_local_endpoint_link_refused(self) -> None:
        local = Link(a=LinkEndpoint(host=BUILTIN_LOCAL_HOST_ID, interface="eth0"), b=LINK.b)
        with pytest.raises(ValueError, match="local host as an endpoint"):
            ensure_not_local_link(local)

    def test_normal_link_passes(self) -> None:
        ensure_not_local_link(LINK)

    def test_local_impair_middlebox_refused(self) -> None:
        # A library-constructed link naming the local host as its in-path
        # middlebox would resolve placements on otto's own machine.
        local_mid = Link(a=LINK.a, b=LINK.b, impair=BUILTIN_LOCAL_HOST_ID)
        with pytest.raises(ValueError, match="local host as its in-path middlebox"):
            ensure_not_local_link(local_mid)


# real `ip -o link show` shapes: a bond and its slave, a VLAN on the bond, a
# bridge port, a device with no lower (`@NONE`), and a container veth with no qlen
LINK_SHOW = (
    "1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN mode DEFAULT "
    "group default qlen 1000\\    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n"
    "2: eth0: <BROADCAST,MULTICAST,SLAVE,UP,LOWER_UP> mtu 1500 qdisc fq_codel master bond0 "
    "state UP mode DEFAULT group default qlen 1000\\    link/ether 52:54:00:12:34:56 brd ff\n"
    "3: bond0: <BROADCAST,MULTICAST,MASTER,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP "
    "mode DEFAULT group default qlen 1000\\    link/ether 52:54:00:12:34:56 brd ff\n"
    "4: bond0.100@bond0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP "
    "mode DEFAULT group default qlen 1000\\    link/ether 52:54:00:12:34:56 brd ff\n"
    "5: eth1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc fq_codel master br0 state UP "
    "mode DEFAULT group default qlen 1000\\    link/ether 52:54:00:12:34:57 brd ff\n"
    "6: br0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP mode DEFAULT "
    "group default qlen 1000\\    link/ether 52:54:00:12:34:57 brd ff\n"
    "7: tunl0@NONE: <NOARP> mtu 1480 qdisc noop state DOWN mode DEFAULT group default "
    "qlen 1000\\    link/ipip 0.0.0.0 brd 0.0.0.0\n"
    "8: eth2: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP mode DEFAULT "
    "group default \\    link/ether 02:42:ac:11:00:02 brd ff\n"
    "9: eth2.7@eth2: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 qdisc noqueue state UP "
    "mode DEFAULT group default qlen 1000\\    link/ether 02:42:ac:11:00:02 brd ff\n"
)


class TestParseIpLink:
    def test_a_vlan_names_its_lower_device(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert links["bond0.100"] == LinkInfo(
            name="bond0.100",
            lower="bond0",
            master=None,
            qlen=1000,
            index=4,
            up=True,
            address="52:54:00:12:34:56",
        )
        assert links["eth2.7"].lower == "eth2"

    def test_none_is_no_lower_device(self) -> None:
        assert parse_ip_link(LINK_SHOW)["tunl0"].lower is None

    def test_master_is_read(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert links["eth0"].master == "bond0"
        assert links["eth1"].master == "br0"
        assert links["br0"].master is None

    def test_qlen_is_read_and_absent_is_zero(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert links["eth0"].qlen == 1000
        assert links["eth2"].qlen == 0

    def test_a_name_with_a_backslash_is_read_whole(self) -> None:
        """The kernel refuses a name only for a blank, a slash or a colon in it."""
        names = ["eth1", "eth1\\blue", "eth1\\"]
        said = "".join(link_line(n, name) for n, name in enumerate(names, start=3))
        links = parse_ip_link(said, strict=True)
        assert {name: info.index for name, info in links.items()} == {
            name: n for n, name in enumerate(names, start=3)
        }
        assert all(info.up and info.address for info in links.values())

    def test_a_strict_read_refuses_two_names_that_read_alike(self) -> None:
        said = link_line(3, "ottoifb3") + link_line(4, "ottoifb3@blue", address="52:54:00:00:00:01")
        assert set(parse_ip_link(said)) == {"ottoifb3"}
        with pytest.raises(ValueError, match="two devices that read as 'ottoifb3'"):
            parse_ip_link(said, strict=True)

    @pytest.mark.parametrize("name", ["br0\u2003", "br0\u2028", "br0\u00a0x", "br0\\"])
    def test_every_parser_reads_a_name_whole(self, name: str) -> None:
        """Whether an interface carries otto's own session is decided by comparing them."""
        links = parse_ip_link(link_line(9, f"{name}@eth2"))
        assert links[name].lower == "eth2"
        assert set(parse_ip_addr(f"9: {name}    inet 10.4.0.2/24 scope global {name}\n")) == {name}
        assert set(parse_ip6_addr(f"9: {name}    inet6 2001:db8::2/64 scope global \\  x\n")) == {
            name
        }
        assert route_dev(f"10.0.0.9 dev {name} src 10.4.0.2\n") == name

    @pytest.mark.parametrize(
        "tail",
        [
            "",
            "link/",
            "link/eth",
            "link/ether",
            "link/ether 02:6f:74:74:6f:",
            "link/ether 02:6f:74:74:6f:0",
        ],
    )
    def test_a_strict_read_refuses_a_line_without_a_whole_address(self, tail: str) -> None:
        line = f"9: ottoifb3: <UP> mtu 1500 qlen 32\\    {tail}"
        assert "ottoifb3" in parse_ip_link(line)
        with pytest.raises(ValueError, match="cannot read the line"):
            parse_ip_link(line, strict=True)

    @pytest.mark.parametrize(
        "tail", ["link/none", "link/ipip 0.0.0.0 brd 0.0.0.0", "link/ether 02:6f:74:74:6f:01"]
    )
    def test_a_strict_read_takes_every_kind_of_device(self, tail: str) -> None:
        line = f"9: dev9: <UP> mtu 1500 qlen 32\\    {tail}"
        assert set(parse_ip_link(line, strict=True)) == {"dev9"}

    def test_every_device_is_listed_once(self) -> None:
        assert list(parse_ip_link(LINK_SHOW)) == [
            "lo", "eth0", "bond0", "bond0.100", "eth1", "br0", "tunl0", "eth2", "eth2.7",
        ]  # fmt: skip


class TestStackedBelow:
    def test_the_parent_of_a_vlan_is_below_it(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert stacked_below("eth2", "eth2.7", links)
        assert not stacked_below("eth2.7", "eth2", links)

    def test_a_bond_slave_and_a_bridge_port_are_below_their_master(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert stacked_below("eth0", "bond0", links)
        assert stacked_below("eth1", "br0", links)

    def test_a_slave_is_below_a_vlan_on_its_bond(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert stacked_below("eth0", "bond0.100", links)
        assert stacked_below("bond0", "bond0.100", links)

    def test_unrelated_devices_and_itself_are_not_stacked(self) -> None:
        links = parse_ip_link(LINK_SHOW)
        assert not stacked_below("eth1", "bond0", links)
        assert not stacked_below("eth0", "eth0", links)
        assert not stacked_below("eth9", "eth0", links)


class TestParseIp6Addr:
    def test_reads_only_the_inet6_lines(self) -> None:
        output = (
            "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
            "1: lo    inet6 ::1/128 scope host \\       valid_lft forever\n"
            "2: eth0    inet 10.0.0.2/24 brd 10.0.0.255 scope global eth0\\  x\n"
            "2: eth0    inet6 2001:db8::2/64 scope global \\       valid_lft forever\n"
            "2: eth0    inet6 fe80::1/64 scope link \\       valid_lft forever\n"
        )
        assert parse_ip6_addr(output) == {
            "lo": [IPv6Interface("::1/128")],
            "eth0": [IPv6Interface("2001:db8::2/64"), IPv6Interface("fe80::1/64")],
        }
        assert set(parse_ip_addr(output)) == {"lo", "eth0"}


def test_route_dev_moved_unchanged() -> None:
    assert route_dev("10.0.0.9 dev eth1 src 10.0.0.2 uid 1000\n    cache\n") == "eth1"
    assert route_dev("10.0.0.9 from 10.0.0.2 via 10.0.0.1 dev eth0 uid 0\n") == "eth0"
    assert route_dev("RTNETLINK answers: Network is unreachable\n") is None
    assert route_dev("trailing dev") is None


def test_the_read_commands_are_plain_reads() -> None:
    assert LINK_SHOW_COMMAND == "ip -o link show"
    assert ADDR_SHOW_COMMAND == "ip -o addr show"


def test_a_device_by_another_name_of_it() -> None:
    """``ip -o`` puts each of them behind a backslash. An alias can hold the word too."""
    text = (
        LINK_LO
        + link_line(2, "eth0").rstrip()
        + "\\    altname enp0s8\\    altname ens8\n"
        + link_line(3, "eth1").rstrip()
        + "\\    alias altname wan\\    altname eth0\n"
    )
    links = parse_ip_link(text, strict=True)
    assert links["eth0"].altnames == ("enp0s8", "ens8")
    asked = ("eth0", "enp0s8", "ens8", "eth1", "wan", "gone")
    assert [device_named(name, links) for name in asked] == [
        "eth0",
        "eth0",
        "eth0",
        "eth1",
        "wan",
        "gone",
    ]
    twice = parse_ip_link(text.replace("altname eth0", "altname ens8"))
    assert device_named("ens8", twice) == "ens8", "otto takes neither of the two"


@pytest.mark.parametrize(
    ("name", "device"),
    [
        ("eth0", "eth0"),
        ("wan", "eth0"),
        ("if2", "eth0"),
        ("management-port", "management-port"),
        ("management-port-data", "management-port"),
        ("cut-name-is-alt", "eth0"),
        ("cut-name-is-alt-more", "eth0"),
        ("long-altname-of-eth0", "long-altname-of"),
        ("if3", "management-port"),
        ("if3x", "management-port"),
        ("if+3", "management-port"),
        ("if03", "management-port"),
        ("if4294967299", "management-port"),
        ("if-3", "if-3"),
        ("if3-and-a-long-tail", "management-port"),
        ("if99", "if99"),
        ("IF3", "IF3"),
    ],
)
def test_what_tc_takes_a_name_for(name: str, device: str) -> None:
    """Measured with iproute2 6.1.0 on Linux 6.8."""
    links = parse_ip_link(link_line(2, "eth0") + link_line(3, "management-port"))
    others = ("wan", "if2", "cut-name-is-alt", "long-altname-of-eth0")
    links["eth0"] = replace(links["eth0"], altnames=others)
    assert taken_for(name, links) == device
    number = name.startswith("if")
    assert taken_for(name, None) == (name if number else name[:15])


def test_the_names_of_a_listing_are_known_up_to_where_it_was_cut_off() -> None:
    listing = (
        "1: lo: <LOOPBACK> mtu 65536 \\    link/loopback 00:00:00:00:00:00\n"
        "4: if7@if9: <UP> mtu 1500 \\    link/ether 02:00:00:00:00:01 \\    altname if8\n"
    )
    assert names_listed(listing + "Dump was interrupted\n") == ["lo", "if7", "if8"]
    assert names_listed(listing + "5: if1") == ["lo", "if7", "if8"]
    assert names_listed(listing[: listing.index("@if9") + 1]) == ["lo", "if7"]
    assert names_listed("") == []
