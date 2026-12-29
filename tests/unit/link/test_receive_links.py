"""The link verbs on a link with one end otto may impair: that end carries both directions.

The other end is a :class:`SilentHost`, which fails the test on any command, so
"never contacted" is proven by every test here.
"""

import asyncio
import functools
import re
import shlex
from dataclasses import replace
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

import pytest

from otto.check import SWEEP_MIN_AGE_S
from otto.cli.link import link_app
from otto.context import OttoContext
from otto.link.hostio import ImpairmentRefusedError, LinkCommandFailedError
from otto.link.impairer import register_impairer
from otto.link.manage import (
    ORPHAN,
    RECEIVED,
    UNREAD,
    impair_link,
    impairer_for,
    read_link_state,
    read_link_states,
    receive_inventory,
    remove_entry,
    repair_all,
    repair_link,
    unaccounted_sites,
)
from otto.link.model import Link, LinkEndpoint, Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, Selector
from otto.link.placement import FlowDirection
from otto.link.receive import ALL_QDISCS_COMMAND, own_devices, read_links
from otto.link.sandbox import NETNS_DIR, sweep_stale
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import repair_line
from otto.project.state import Cleanliness
from otto.result import CommandResult
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context

from ._receive_model import SECOND_FILTER, ReceiveHost, redirect_text
from ._tc_render import ROOT_LINE
from ._timer_host import install_clock, timer_line
from .test_manage_impair import TEST1_ADDR, TEST2_ADDR
from .test_netem_capable import LINK, SilentHost
from .test_roots import LEAF_4, _CannotSay
from .test_sitecore_guard import _Plain
from .test_sitecore_receive import SendsOnly, _answer

A_TO_B, B_TO_A = FlowDirection.A_TO_B, FlowDirection.B_TO_A
DEV = "eth1.100"
IFB = "ottoifb2"
D50 = ImpairmentParams(delay_ms=50.0)
NOTHING = ImpairmentParams(delay_ms=0.0)
PORT = Selector(port=5201, proto="tcp")
runner = DispatchRunner()
IP_LINKS = "ip -o link show"
MARKED = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
UNMARKED = MARKED.replace("6f74:", "8001:")
FOREIGN = "qdisc htb 1: root refcnt 2 r2q 10 default 0 direct_packets_stat 0\n"
imp = NetEmImpairer()


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _bed(*links: Link, **kw) -> tuple[DoubleLab, ReceiveHost]:
    """A lab whose *links* (``edge`` by default) have test1 marked and test2 not."""
    test1 = ReceiveHost(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR, **kw)
    test2 = SilentHost(id="test2", ip="10.10.200.2")
    return DoubleLab(hosts={"test1": test1, "test2": test2}, links=list(links or [LINK])), test1


def _sending() -> tuple[DoubleLab, ReceiveHost]:
    """The same link with both ends marked, so each end only sends."""
    lab, test1 = _bed()
    lab.hosts["test2"] = ReceiveHost(
        id="test2", ip="10.10.200.12", addr_text=TEST2_ADDR, netdevs=["eth1.200"]
    )
    return lab, test1


SHAPES = ["whole", "scoped", "guarded", "guard alone"]


def _leave(host: ReceiveHost, netdev: str, shape: str = "whole") -> None:
    """Put a tree of otto's on what *netdev* sends, as an ``impair`` nobody undid left it."""
    if netdev not in (*host.netdevs, *host.rx.ifbs):
        host.netdevs.append(netdev)
    guards = imp.guard_filter_commands(netdev=netdev, guard=Guard(source_ports=frozenset({22})))
    commands = {
        "whole": [imp.apply_command(netdev, params=D50)],
        "scoped": [
            imp.scoped_root_command(netdev=netdev),
            imp.scoped_band_command(netdev=netdev, band=4, params=D50),
            *imp.scoped_filter_commands(netdev=netdev, band=4, selector=PORT),
        ],
        "guarded": [
            imp.guarded_root_command(netdev=netdev, shape="whole"),
            *guards,
            imp.guarded_leaf_command(netdev=netdev, params=D50),
        ],
        "guard alone": [imp.guarded_root_command(netdev=netdev, shape="whole"), *guards],
    }[shape]
    host.tree(netdev)
    for command in commands:
        assert host._tc(command), command


def _put(host: ReceiveHost, netdev: str, qdisc: str) -> None:
    """Put somebody else's *qdisc* on what *netdev* sends."""
    host.netdevs.append(netdev)
    host.tree(netdev).qdisc = qdisc


def _reversed_bed() -> tuple[DoubleLab, ReceiveHost]:
    """The same link with test2 marked instead, so the direction it receives comes first."""
    test1 = SilentHost(id="test1", ip="10.10.200.1")
    test2 = ReceiveHost(id="test2", ip="10.10.200.12", addr_text=TEST2_ADDR, netdevs=["eth1.200"])
    return DoubleLab(hosts={"test1": test1, "test2": test2}, links=[LINK]), test2


class _WholeOnly(_Plain):
    """An impairer that handles what is received, and neither ports nor a guard."""

    supports_ingress: ClassVar[bool] = True
    own_roots: ClassVar[list[str]] = ["qdisc netem 6f74: root"]


CHILD = "qdisc fq_codel 8002: parent 6f74:1 limit 10240p\n"
"""What somebody hung under otto's root."""


def _sends_only(host: ReceiveHost) -> None:
    """Give *host* an impairer that cannot be used on what is received."""
    register_impairer("sends-only", SendsOnly, overwrite=True)
    host.impairer = "sends-only"
    read = host._read
    host._read = lambda cmd: host._ok(cmd) if cmd.startswith("show ") else read(cmd)  # type: ignore[method-assign]


def _cli(lab: DoubleLab, *args: str, dry_run: bool = False) -> str:
    with active_context(lab, dry_run=dry_run), patch("otto.fleet.get_lab", return_value=lab):
        result = runner.invoke(link_app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _failed(lab: DoubleLab, *args: str) -> str:
    """What the command prints when it ends with exit status 1."""
    with active_context(lab), patch("otto.fleet.get_lab", return_value=lab):
        result = runner.invoke(link_app, list(args))
    assert result.exit_code == 1, result.output
    return result.output


class TestImpairAndRepair:
    def test_both_directions_as_the_command_line_says_them(self) -> None:
        lab, test1 = _bed()
        assert _cli(lab, "impair", "edge", "--delay", "50") == (
            "impaired edge a->b on test1/eth1.100: delay 50ms\n"
            "impaired edge b->a on test1/eth1.100 (in): delay 50ms\n"
        )
        listed = _cli(lab, "list")
        assert "edge  test1@eth1.100 <-> test2@eth1.200" in listed
        assert "a->b: delay 50ms  b->a: delay 50ms" in listed
        assert "  b->a placed on test1/eth1.100 (in)\n" in listed
        assert IFB not in listed, "a device of otto's is no interface of the host's own"
        assert _cli(lab, "repair", "edge") == (
            "repaired edge: cleared test1/eth1.100, test1/eth1.100 (in), timers cancelled 0\n"
        )
        assert test1.rx.clean
        assert test1.qdisc == ""

    @pytest.mark.asyncio
    async def test_one_port_with_a_timer_for_each_direction(self) -> None:
        lab, test1 = _bed()
        port = Selector(port=5201, proto="tcp")
        await impair_link(lab, ident="edge", params=D50, selector=port, expire=60)
        assert len(test1.timers.running()) == 2
        for group in test1.timers.running():
            test1.timers.fire(group)
        assert test1.rx.clean
        assert test1.qdisc == ""

    @pytest.mark.asyncio
    async def test_a_timer_on_a_quoted_name_leaves_the_sibling(self) -> None:
        dev, sibling = "data[1]", Selector(port=53, proto="udp")
        lab, test1 = _sending()
        test1.netdevs.append(dev)
        lab.links[:] = [replace(LINK, a=LinkEndpoint(host="test1", interface=dev, ip=LINK.a.ip))]
        await impair_link(lab, ident="edge", params=D50, selector=sibling)
        await impair_link(lab, ident="edge", params=D50, selector=PORT, expire=60)
        [group] = test1.timers.running()
        test1.timers.fire(group)
        state = (await read_link_state(lab, lab.links[0])).by_direction[A_TO_B]
        assert state is not None
        assert set(state.scoped) == {sibling}

    @pytest.mark.asyncio
    async def test_a_refusal_on_what_is_received_comes_before_any_change(self) -> None:
        for lab, host in (_bed(), _reversed_bed()):
            await impair_link(lab, ident="edge", params=D50, expire=600)
            host.rx.foreign[host.netdevs[0]] = SECOND_FILTER
            host.sudo_commands.clear()
            host.timers.signals.clear()
            with pytest.raises(ValueError, match="has an ingress hook otto did not create"):
                await impair_link(lab, ident="edge", params=ImpairmentParams(loss_pct=5.0))
            assert host.sudo_commands == []
            assert host.timers.signals == []

    @pytest.mark.asyncio
    async def test_a_later_end_that_fails_brings_the_received_side_back(self) -> None:
        """It was merged to nothing, so its device was about to go, and its timer with it."""
        lab, test2 = _reversed_bed()
        await impair_link(lab, ident="edge", params=D50, expire=600)
        timers, hooks = test2.timers.running(), dict(test2.rx.hooks)
        test2.broken = "tc qdisc del dev eth1.200 root"
        with pytest.raises(LinkCommandFailedError, match="verify failed on test2"):
            await impair_link(lab, ident="edge", params=NOTHING)
        assert test2.timers.running() == timers
        assert test2.rx.hooks == hooks
        state = await read_link_state(lab, LINK)
        for direction in (A_TO_B, B_TO_A):
            read = state.by_direction[direction]
            assert read is not None
            assert read.whole == D50

    @pytest.mark.asyncio
    async def test_an_end_without_an_interface_is_asked_for_its_route_once(self) -> None:
        bare = Link(a=LinkEndpoint(host="test1", ip="10.10.201.11"), b=LINK.b, name="bare")
        lab, test1 = _bed(bare, routes={"10.10.202.12": DEV})
        report = await impair_link(lab, ident="bare", params=D50)
        assert [p.placement.describe() for p in report.applied] == [
            "test1/eth1.100 (resolved)",
            "test1/eth1.100 (resolved) (in)",
        ]
        assert test1.commands.count("ip route get 10.10.202.12") == 1

    @pytest.mark.asyncio
    async def test_an_impairer_that_only_sends_keeps_what_it_can_do(self) -> None:
        lab, test1 = _bed()
        _sends_only(test1)
        with pytest.raises(ValueError, match="can only impair what it sends"):
            await impair_link(lab, ident="edge", params=D50)
        assert test1.sudo_commands == []
        assert (await repair_link(lab, ident="edge")).cleared == []
        assert (await receive_inventory(lab)).entries == []

    def test_the_listing_says_what_such_an_impairer_cannot_do(self) -> None:
        lab, test1 = _bed()
        _sends_only(test1)
        assert "a->b: -  b->a: not supported by the host's impairer" in _cli(lab, "list")

    def test_the_listing_says_what_an_impairer_that_only_sends_left_unproven(self) -> None:
        """The host's impairer was changed after the impair."""

        class Sends(NetEmImpairer):
            supports_ingress: ClassVar[bool] = False

        lab, test1 = _bed()
        _cli(
            lab,
            "impair",
            "edge",
            "--delay",
            "50",
            "--from",
            "test2",
            "--port",
            "5201",
            "--proto",
            "tcp",
        )
        test1.rx.hooks[DEV], test1.rx.foreign[DEV] = [], SECOND_FILTER
        register_impairer("netem-sends", Sends, overwrite=True)
        test1.impairer = "netem-sends"
        assert (
            f"b->a: otto's device {IFB} with delay 50ms on 5201/tcp, but whether anything received "
            "goes through it could not be determined; not supported by the host's impairer\n"
        ) in _cli(lab, "list")

    def test_the_listing_says_that_a_device_which_is_down_loses_everything(self) -> None:
        lab, test1 = _bed()
        _cli(lab, "impair", "edge", "--delay", "50")
        test1.rx.ifbs[IFB].up = False
        listed = _cli(lab, "list")
        assert "b->a: everything is lost\n" in listed
        assert f"(in); everything it receives is lost, because otto's device {IFB} is" in listed

    @pytest.mark.parametrize("port", [False, True], ids=["whole", "one port"])
    @pytest.mark.parametrize("hook", ["a filter", "a mirror", "clsact"])
    def test_the_listing_does_not_call_active_what_may_get_no_packet(
        self, hook: str, port: bool
    ) -> None:
        """Without otto's redirect in the first place nobody knows what the delay meets."""
        lab, test1 = _bed()
        scope = ("--port", "5201", "--proto", "tcp") if port else ()
        _cli(lab, "impair", "edge", "--delay", "50", "--from", "test2", *scope)
        test1.rx.hooks[DEV] = []
        if hook == "clsact":
            test1.hook_kind[DEV] = "clsact"
        else:
            mirror = redirect_text(IFB).replace("Redirect", "Mirror")
            test1.rx.foreign[DEV] = mirror if hook == "a mirror" else SECOND_FILTER
        listed = _cli(lab, "list")
        what = f"delay 50ms{' on 5201/tcp' if port else ''}"
        assert (
            f"b->a: otto's device {IFB} with {what}, but whether anything received goes through "
            "it could not be determined\n"
        ) in listed
        assert listed.count("delay 50ms") == 1
        repaired = _cli(lab, "repair", "edge")
        assert "cleared test1/eth1.100 (in)" in repaired
        assert "foreign ingress hook" in _cli(lab, "list")

    def test_the_listing_says_how_to_end_a_redirect_whose_device_is_gone(self) -> None:
        lab, test1 = _bed()
        test1.rx.hooks[DEV] = ["*"]
        listed = _cli(lab, "list")
        assert "b->a: everything is lost\n" in listed
        assert "'sudo tc qdisc del dev eth1.100 ingress' on test1 ends that" in listed

    def test_two_ends_without_an_interface_each_say_what_is_known(self) -> None:
        """Only the marked end is asked for its route, for both directions."""
        a = LinkEndpoint(host="test1", ip="10.10.201.11")
        b = LinkEndpoint(host="test2", ip="10.10.202.12")
        lab, _test1 = _bed(Link(a=a, b=b, name="bare"), routes={"10.10.202.12": DEV})
        listed = _cli(lab, "list")
        assert "bare  test1@eth1.100 (resolved) <-> test2@-" in listed
        assert "b->a placed on test1/eth1.100 (resolved) (in)" in listed
        other, test2 = _reversed_bed()
        other.links[:] = [Link(a=a, b=b, name="bare")]
        test2.routes = {"10.10.201.11": "eth1.200"}
        assert "bare  test1@- <-> test2@eth1.200 (resolved)" in _cli(other, "list")

    def test_a_printed_repair_line_is_never_folded(self, monkeypatch) -> None:
        """Folded after the name, its first line would be a repair of the whole link."""
        monkeypatch.setenv("COLUMNS", "80")
        lab, test1 = _bed()
        lab.links[:] = [replace(LINK, id="to my lab", name="to my lab")]
        impair = ("impair", "to my lab", "--delay", "50", "--proto", "tcp", "--port")
        _cli(lab, *impair, "5200:5201")
        [line] = _failed(lab, *impair, "5201:5202").splitlines()
        whole = "otto link repair 'to my lab' --port 5200:5201 --proto tcp"
        assert f"({whole})" in line
        test1.broken = f"tc qdisc del dev {DEV} ingress"
        said = _failed(lab, *shlex.split(whole)[2:])
        assert any("run 'otto link repair 'to my lab''" in line for line in said.splitlines()), said

    def test_the_line_printed_for_a_failed_sweep_is_never_folded(self, monkeypatch) -> None:
        monkeypatch.setenv("COLUMNS", "40")
        lab, test1 = _bed()
        lab.links[:] = [replace(LINK, id="to my lab", name="to my lab")]
        _cli(lab, "impair", "to my lab", "--delay", "50")
        test1.broken = f"tc qdisc del dev {DEV} ingress"
        said = _failed(lab, "repair", "--all")
        assert any("run 'otto link repair 'to my lab''" in line for line in said.splitlines()), said

    def test_both_directions_of_a_management_interface_keep_the_login(self) -> None:
        """A packet to the login port leaves with it as the source and arrives with it as target."""
        lab, test1 = _bed()
        test1.ip = "10.10.201.11"
        _cli(lab, "impair", "edge", "--delay", "50")
        listed = _cli(lab, "list")
        assert "a->b exempt on test1/eth1.100: TCP source port 22" in listed
        assert "b->a exempt on test1/eth1.100 (in): TCP destination port 22" in listed


class TestAHostThatCannotListItsDevices:
    """Otto never made one there, so only a link that needs one there has a problem."""

    @pytest.mark.asyncio
    async def test_a_link_that_only_sends_there_is_as_it_always_was(self) -> None:
        lab, test1 = _sending()
        await impair_link(lab, ident="edge", params=D50, expire=600)
        test1.failing = ["ip -o link show"]
        assert (await repair_link(lab, ident="edge")).timers_cancelled == 2
        assert test1.qdisc == ""
        report = await repair_all(lab=lab)
        assert report.failures == []
        assert [s.split(": otto")[0] for s in report.skipped] == ["test1"]
        (state,) = await read_link_states(lab)
        assert state.read_errors == {}
        assert await unaccounted_sites(lab, [state]) == []

    @pytest.mark.asyncio
    async def test_a_link_that_is_impaired_where_it_receives_is_not_repaired(self) -> None:
        """What it receives may be impaired, and otto could not look."""
        lab, test1 = _bed()
        await impair_link(lab, ident="edge", params=D50, expire=600)
        test1.failing = ["ip -o link show"]
        with pytest.raises(LinkCommandFailedError, match="ip -o link show"):
            await repair_link(lab, ident="edge")
        assert test1.qdisc == "", "what it sends is repaired all the same"
        assert test1.rx.hooks == {DEV: [IFB]}
        (state,) = await read_link_states(lab)
        assert list(state.read_errors) == [B_TO_A]

    @pytest.mark.asyncio
    async def test_a_listing_that_fails_after_the_links_were_read_is_not_excused(self) -> None:
        """Otto makes devices on this host, so there may be one that no link places."""
        lab, test1 = _bed()
        states = await read_link_states(lab)
        test1.failing = ["ip -o link show"]
        inventory = await receive_inventory(lab)
        assert (list(inventory.unread), inventory.excused) == (["test1"], {})
        (found,) = await unaccounted_sites(lab, states)
        assert (found.host_id, found.kind) == ("test1", UNREAD)

    @pytest.mark.asyncio
    async def test_a_middlebox_that_faces_neither_end_is_not_asked_again(self) -> None:
        """It has no device of otto's, so no listing depends on what a link places there."""
        lab, _test1 = _sending()
        mid = ReceiveHost(id="mid", ip="10.10.200.13")
        lab.hosts["mid"] = mid
        lab.links[:] = [replace(LINK, impair="mid")]
        states = await read_link_states(lab)
        assert await unaccounted_sites(lab, states) == []
        assert mid.commands == ["ip -o addr show", IP_LINKS, ALL_QDISCS_COMMAND]


class TestTheDryRun:
    def test_an_impair_shows_the_device_the_tree_and_the_redirect_in_order(self) -> None:
        lab, test1 = _bed()
        out = _cli(lab, "impair", "edge", "--delay", "50", dry_run=True)
        flat = " ".join(out.split())
        steps = [
            "a->b on test1/eth1.100: tc qdisc replace dev eth1.100 root handle 6f74: netem",
            "b->a on test1/eth1.100 (in): create an ifb device for eth1.100",
            (
                "b->a on test1/eth1.100 (in): tc qdisc replace dev '<ifb device>' root handle "
                "6f74: netem delay 50ms"
            ),
            "b->a on test1/eth1.100 (in): redirect what test1 receives on eth1.100 to it",
        ]
        at = [flat.find(step) for step in steps]
        assert -1 not in at, (at, out)
        assert at == sorted(at)
        assert "not checked: whether the host can impair what it receives" in flat
        assert test1.commands == []

    def test_a_merge_to_nothing_and_a_repair_show_the_removal(self) -> None:
        lab, test1 = _bed()
        removal = "remove the redirect from eth1.100 and the ifb device (only when nothing"
        for args in (["impair", "edge", "--delay", "0"], ["repair", "edge"]):
            flat = " ".join(_cli(lab, *args, dry_run=True).split())
            assert f"test1/eth1.100 (in): {removal}" in flat, args
            assert "create an ifb device" not in flat
        assert test1.commands == []


class TestWhatNoLinkPlaces:
    """Otto's devices name what they serve, so an edited lab loses none of them."""

    @staticmethod
    def _left() -> tuple[DoubleLab, ReceiveHost]:
        lab, test1 = _bed()
        lab.links.clear()
        test1.rx.install(IFB, DEV)
        test1.rx.add("ottoifb77")  # its interface no longer exists
        test1.rx.add("ottotry2")  # a trial that was killed
        return lab, test1

    @pytest.mark.asyncio
    async def test_the_listing_names_each_and_how_to_clear_it(self) -> None:
        lab, _test1 = self._left()
        found = await unaccounted_sites(lab, await read_link_states(lab))
        assert [(s.netdev, s.kind, s.way) for s in found] == [
            (DEV, RECEIVED, Way.IN),
            ("ottoifb77", ORPHAN, Way.OUT),
            ("ottotry2", ORPHAN, Way.OUT),
        ]
        assert all("clear it with 'otto link repair --all'" in s.describe() for s in found)

    @pytest.mark.asyncio
    async def test_the_sweep_clears_each(self) -> None:
        lab, test1 = self._left()
        report = await repair_all(lab=lab)
        assert (report.failures, report.skipped) == ([], [])
        assert report.interfaces == ["test1/eth1.100 (in)", "test1/ottoifb77", "test1/ottotry2"]
        assert test1.rx.clean

    @pytest.mark.asyncio
    async def test_a_link_s_own_verbs_leave_what_is_not_its_own(self) -> None:
        lab, test1 = self._left()
        lab.links.append(LINK)
        await impair_link(lab, ident="edge", params=D50)
        await repair_link(lab, ident="edge")
        assert list(test1.rx.ifbs) == ["ottoifb77", "ottotry2"], "its own device is gone"

    @pytest.mark.asyncio
    async def test_a_host_that_cannot_be_read_is_not_a_clean_one(self) -> None:
        lab, test1 = self._left()
        states = await read_link_states(lab)
        test1.timers.lost = "ip -o link show"
        (found,) = await unaccounted_sites(lab, states)
        assert (found.host_id, found.kind, found.way) == ("test1", UNREAD, Way.OUT)
        test1.timers.lost = "ip -o link show"
        report = await repair_all(lab=lab)
        assert [f.split(":")[0] for f in report.failures] == ["test1"]

    @pytest.mark.asyncio
    async def test_what_a_check_that_may_be_running_uses_is_left(self) -> None:
        """Whether it is, its sandbox's age says, as for the check's own sweep."""
        lab, test1 = _bed()
        lab.links.clear()
        test1.netdevs.append("ocka1b2c3")
        test1.rx.install("ottoifb3", "ocka1b2c3")
        test1.rx.add("ottotry3")
        for age, left in ((60, ["ottoifb3", "ottotry3"]), (SWEEP_MIN_AGE_S + 1, [])):
            name = "otto-check-a1b2c3"
            test1.namespaces = f"{name}\n@now 90000\n@mtime {90000 - age} {NETNS_DIR}/{name}\n"
            found = await unaccounted_sites(lab, [])
            assert [s.dirty for s in found] == [not left] * 2
            report = await repair_all(lab=lab)
            assert list(test1.rx.ifbs) == left
            assert len(report.skipped) == len(left)
            assert report.failures == []

    @pytest.mark.asyncio
    async def test_what_a_check_may_use_stays_when_its_age_cannot_be_read(self) -> None:
        """The device of another interface has no age to ask for, and goes."""
        lab, test1 = _bed()
        lab.links.clear()
        test1.netdevs.append("ocka1b2c3")
        test1.rx.install(IFB, DEV)
        test1.rx.install("ottoifb3", "ocka1b2c3")
        test1.rx.add("ottotry3")
        test1.namespaces = "@unlisted\n"
        report = await repair_all(lab=lab)
        assert list(test1.rx.ifbs) == ["ottoifb3", "ottotry3"]
        assert report.interfaces == ["test1/eth1.100 (in)"]
        assert [f.split(": ")[0] for f in report.failures] == [
            "test1/ocka1b2c3 (in)",
            "test1/ottotry3",
        ]
        assert [s.dirty for s in await unaccounted_sites(lab, [])] == [False, False]

    @pytest.mark.asyncio
    async def test_a_device_that_has_to_stay_is_listed_so_and_skipped(self) -> None:
        lab, test1 = self._left()
        test1.rx.foreign[DEV] = SECOND_FILTER
        found = {s.netdev: s.kept for s in await unaccounted_sites(lab, [])}
        why = "its ingress hook holds something otto did not create"
        assert found == {DEV: why, "ottoifb77": "", "ottotry2": ""}
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/ottoifb77", "test1/ottotry2"]
        assert report.skipped == [f"test1/eth1.100 (in): {why}"]
        assert list(test1.rx.ifbs) == [IFB]

    @pytest.mark.asyncio
    async def test_an_impairment_behind_a_shared_hook_is_cleared_and_the_device_stays(self) -> None:
        """The device has to stay, and what is impaired through it does not."""
        lab, test1 = _bed()
        await impair_link(lab, ident="edge", params=D50, from_host="test2")
        test1.rx.foreign[DEV] = SECOND_FILTER
        lab.links.clear()
        (found,) = await unaccounted_sites(lab, [])
        assert (found.dirty, bool(found.kept)) == (True, True)
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/eth1.100 (in)"]
        assert [found.kept in skip for skip in report.skipped] == [True]
        assert test1.tree(IFB).qdisc == ""
        (after,) = await unaccounted_sites(lab, [])
        assert (after.dirty, after.kept) == (False, found.kept)

    @pytest.mark.parametrize("foreign", ["", SECOND_FILTER], ids=["otto's hook", "their hook"])
    @pytest.mark.parametrize("placed", [True, False], ids=["a link places it", "no link does"])
    @pytest.mark.asyncio
    async def test_a_qdisc_somebody_hung_under_ottos_goes_only_where_a_link_places(
        self, placed: bool, foreign: str
    ) -> None:
        """A link says that the impairment is otto's. Without one the whole tree has to."""
        lab, test1 = _bed()
        await impair_link(lab, ident="edge", params=D50, from_host="test2")
        test1.tree(IFB).qdisc += CHILD
        if foreign:
            test1.rx.hooks[DEV], test1.rx.foreign[DEV] = [], foreign
        before = test1.tree(IFB).qdisc
        if placed:
            await repair_all(lab=lab)
            assert IFB not in test1.rx.ifbs or test1.tree(IFB).qdisc == ""
            return
        lab.links.clear()
        (found,) = await unaccounted_sites(lab, [])
        assert (found.dirty, bool(found.kept)) == (False, True)
        report = await repair_all(lab=lab)
        assert (report.interfaces, report.failures) == ([], [])
        assert report.skipped == [f"test1/eth1.100 (in): {found.kept}"]
        [own] = own_devices(await read_links(test1))
        with pytest.raises(ValueError, match="has a foreign qdisc"):
            await remove_entry(test1, NetEmImpairer(), own)
        assert test1.tree(IFB).qdisc == before

    @pytest.mark.asyncio
    async def test_a_listing_that_was_cut_off_costs_nobody_a_qdisc(self) -> None:
        """It ends inside the line that would have shown somebody's under otto's root."""
        lab, test1 = _bed()
        await impair_link(lab, ident="edge", params=D50, from_host="test2")
        test1.tree(IFB).qdisc += CHILD
        lab.links.clear()
        [own] = own_devices(await read_links(test1))
        test1.sudo_commands.clear()
        shown = test1._read(f"tc qdisc show dev {IFB}").output
        for cut in range(shown.index(CHILD) + 1, shown.index(CHILD) + len("qdisc fq_codel 8002:")):
            _answer(test1, f"tc qdisc show dev {IFB}", shown[:cut])
            (found,) = await unaccounted_sites(lab, [])
            assert (found.dirty, found.failed) == (False, True), shown[:cut]
            with pytest.raises(LinkCommandFailedError, match="cannot read the line"):
                await remove_entry(test1, NetEmImpairer(), own)
            assert test1.sudo_commands == [], shown[:cut]

    @pytest.mark.asyncio
    async def test_half_a_tree_that_the_impairer_cannot_judge_stays(self) -> None:
        register_impairer("cannot-say", _CannotSay, overwrite=True)
        lab, test1 = _bed()
        lab.links.clear()
        test1.rx.add(IFB)
        test1.tree(IFB).qdisc = ROOT_LINE + LEAF_4
        test1.impairer = "cannot-say"
        report = await repair_all(lab=lab)
        assert report.skipped == [f"test1/eth1.100 (in): {IFB} has a qdisc otto did not create"]
        assert test1.tree(IFB).qdisc == ROOT_LINE + LEAF_4
        test1.impairer = "netem"
        assert (await repair_all(lab=lab)).interfaces == ["test1/eth1.100 (in)"]
        assert test1.rx.clean

    @pytest.mark.parametrize("child", ["", CHILD], ids=["alone", "with somebody's child"])
    @pytest.mark.asyncio
    async def test_an_impairer_that_knows_whole_impairments_alone_is_judged_too(
        self, child: str
    ) -> None:
        """It never promised to read anything else, and its mark still says whose the tree is."""
        register_impairer("whole-only", _WholeOnly, overwrite=True)
        lab, test1 = _bed()
        test1.impairer = "whole-only"
        await impair_link(lab, ident="edge", params=D50, from_host="test2")
        test1.tree(IFB).qdisc += child
        lab.links.clear()
        (found,) = await unaccounted_sites(lab, [])
        assert (found.dirty, found.failed) == (not child, False)
        report = await repair_all(lab=lab)
        assert report.failures == []
        assert report.interfaces == ([] if child else ["test1/eth1.100 (in)"])
        assert test1.rx.clean == (not child)

    @pytest.mark.asyncio
    async def test_a_device_that_cannot_be_read_is_a_failure_of_the_sweep(self) -> None:
        lab, test1 = _bed()
        lab.links.clear()
        test1.rx.install(IFB, DEV)
        test1.failing = ["tc qdisc show dev"]
        (found,) = await unaccounted_sites(lab, [])
        assert not found.dirty
        assert found.kept.startswith("otto could not read it: ")
        report = await repair_all(lab=lab)
        assert [f.split(": ")[0] for f in report.failures] == ["test1/eth1.100 (in)"]

    @pytest.mark.asyncio
    async def test_what_a_link_does_place_is_its_own_leftover(self) -> None:
        lab, test1 = _bed()
        test1.rx.add(IFB)  # an install that was killed
        state = await read_link_state(lab, LINK)
        read = state.by_direction[B_TO_A]
        assert read is not None
        assert read.leftover
        assert await unaccounted_sites(lab, [state]) == []
        report = await repair_link(lab, ident="edge")
        assert [p.describe() for p in report.cleared] == ["test1/eth1.100 (in)"]
        assert test1.rx.clean

    def test_the_listing_says_that_nothing_is_impaired_through_it(self) -> None:
        lab, test1 = _bed()
        test1.rx.add(IFB)
        assert "b->a: not impaired, but an ifb device of otto's was left" in _cli(lab, "list")


TRIAL = "ottotry2"
GONE = "ottoifb77"
"""A device of otto's whose interface no longer exists."""
ELSEWHERE = ROOT_LINE.replace("bands 11", "bands 5")
HALF = ROOT_LINE + LEAF_4
"""A port's impairment without its filters, as a build that was killed leaves it."""
NOT_OTTOS = {
    "another root": FOREIGN,
    "prio 1: with other bands": ELSEWHERE,
    "a netem root without the mark": UNMARKED,
    "a qdisc under otto's root": MARKED + "qdisc fq 8003: parent 6f74:1 limit 10000p\n",
    "a qdisc under the kernel's root": (
        "qdisc mq 0: root \nqdisc fq 8003: parent :1 limit 10000p\n"
    ),
}


def _whole_lab(monkeypatch: pytest.MonkeyPatch, lab: DoubleLab) -> OttoContext:
    """A context whose run is not narrowed to a project's hosts."""
    whole = property(lambda _ctx: SimpleNamespace(lab=lab))
    monkeypatch.setattr(OttoContext, "unscoped", whole, raising=False)
    return OttoContext(lab=lab)


async def _swept_by_a_check(host: ReceiveHost) -> list[str]:
    """What ``otto link check`` says of the leftovers on *host*."""
    return (await sweep_stale(host, lambda: impairer_for(host))).said


class TestAnUnusedDevice:
    """One that serves no interface goes, unless somebody else put something on it."""

    @staticmethod
    def _bed(device: str = GONE) -> tuple[DoubleLab, ReceiveHost]:
        """No link, and one device of otto's that serves no interface."""
        lab, test1 = _bed()
        lab.links.clear()
        test1.rx.add(device)
        return lab, test1

    @staticmethod
    async def _stays(lab: DoubleLab, monkeypatch, device: str, why: str) -> None:
        """Everybody who sees *device* says *why* it stays, and nobody touches it."""
        from otto.project.orchestrator import _impairment_items, _reset_impairments
        from otto.result import Status

        test1 = lab.hosts["test1"]
        (found,) = await unaccounted_sites(lab, [])
        assert (found.dirty, found.failed, found.kept) == (False, False, why)
        unused = "is a device of otto's that serves no interface"
        assert found.describe() == f"test1/{device} {unused}: the device stays: {why}"
        report = await repair_all(lab=lab)
        assert (report.failures, report.interfaces) == ([], [])
        assert report.skipped == [f"test1/{device}: {why}"]
        ctx = _whole_lab(monkeypatch, lab)
        (item,) = await _impairment_items(ctx)
        assert item.state is Cleanliness.UNKNOWN
        assert (await _reset_impairments(ctx)).status is Status.Skipped
        own = {own.name: own for own in own_devices(await read_links(test1))}[device]
        outcome = await remove_entry(test1, impairer_for(test1), own)
        assert (outcome.cleared, outcome.kept) == (False, why)
        if own.netdev is None:
            said = await _swept_by_a_check(test1)
            assert said == [f"left ifb device {device} on test1: {why}"]
        assert device in test1.rx.ifbs
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("device", [GONE, TRIAL])
    @pytest.mark.parametrize("qdisc", NOT_OTTOS.values(), ids=NOT_OTTOS)
    async def test_it_stays_with_what_is_not_ottos(
        self, monkeypatch, device: str, qdisc: str
    ) -> None:
        lab, test1 = self._bed(device)
        test1.tree(device).qdisc = qdisc
        await self._stays(lab, monkeypatch, device, f"{device} has a qdisc otto did not create")
        assert test1.tree(device).qdisc == qdisc

    @pytest.mark.asyncio
    @pytest.mark.parametrize("redirects", [[], [GONE]], ids=["empty", "a redirect to itself"])
    async def test_it_stays_with_a_receive_hook(self, monkeypatch, redirects: list[str]) -> None:
        """Otto puts one on the device of a trial, and on no other of its own."""
        lab, test1 = self._bed()
        test1.rx.hooks[GONE] = redirects
        why = f"{GONE} has an ingress hook of its own, which otto did not create"
        await self._stays(lab, monkeypatch, GONE, why)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("case", ["clsact", "a second filter", "a redirect elsewhere"])
    async def test_a_trial_stays_with_any_other_hook(self, monkeypatch, case: str) -> None:
        lab, test1 = self._bed(TRIAL)
        test1.rx.hooks[TRIAL] = {"clsact": [], "a second filter": [TRIAL]}.get(case, [DEV])
        if case == "clsact":
            test1.hook_kind[TRIAL] = "clsact"
        elif case == "a second filter":
            test1.rx.foreign[TRIAL] = SECOND_FILTER
        why = f"{TRIAL} has an ingress hook of its own, which otto did not create"
        await self._stays(lab, monkeypatch, TRIAL, why)
        lab.links.append(LINK)
        with pytest.raises(ImpairmentRefusedError) as refused:
            await impair_link(lab, ident="edge", params=D50)
        assert str(refused.value) == (
            f"test1 has a device {TRIAL} of an earlier trial, which has to stay: {why}"
        )
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("device", "sweeper"),
        [(GONE, "repair --all"), (TRIAL, "repair --all"), (GONE, "link check")],
    )
    @pytest.mark.parametrize("left", ["nothing", *SHAPES, "half a tree", "an empty root"])
    async def test_what_otto_left_on_it_goes(self, device: str, sweeper: str, left: str) -> None:
        lab, test1 = self._bed(device)
        if left in SHAPES:
            _leave(test1, device, left)
        elif left != "nothing":
            test1.tree(device).qdisc = HALF if left == "half a tree" else ROOT_LINE
        (found,) = await unaccounted_sites(lab, [])
        assert (found.dirty, found.kept) == (True, "")
        if sweeper == "repair --all":
            report = await repair_all(lab=lab)
            assert (report.failures, report.skipped) == ([], [])
            assert report.interfaces == [f"test1/{device}"]
        else:
            said = await _swept_by_a_check(test1)
            assert said == [f"swept leftover ifb device {device} on test1"]
        assert test1.rx.clean
        assert test1.sudo_commands == [f"ip link del dev {device}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("hook", [None, [], [TRIAL]], ids=["no hook", "empty", "its redirect"])
    @pytest.mark.parametrize("by", ["repair --all", "impair"])
    async def test_a_killed_trial_goes_with_its_own_hook(
        self, hook: list[str] | None, by: str
    ) -> None:
        lab, test1 = self._bed(TRIAL)
        if hook is not None:
            test1.rx.hooks[TRIAL] = hook
        if by == "impair":
            lab.links.append(LINK)
            await impair_link(lab, ident="edge", params=D50)
            assert test1.sudo_commands[0] == f"ip link del dev {TRIAL}"
        else:
            assert (await repair_all(lab=lab)).interfaces == [f"test1/{TRIAL}"]
        assert TRIAL not in test1.rx.ifbs

    @pytest.mark.asyncio
    async def test_parts_the_impairer_cannot_judge_stay(self, monkeypatch) -> None:
        """What nobody can call otto's may be somebody else's. The stock impairer knows its own."""
        register_impairer("cannot-say", _CannotSay, overwrite=True)
        lab, test1 = self._bed()
        test1.tree(GONE).qdisc = HALF
        test1.impairer = "cannot-say"
        await self._stays(lab, monkeypatch, GONE, f"{GONE} has a qdisc otto did not create")
        test1.impairer = "netem"
        assert (await repair_all(lab=lab)).interfaces == [f"test1/{GONE}"]
        assert test1.rx.clean

    def test_nothing_recommends_a_sweep_that_would_leave_it(self) -> None:
        lab, test1 = self._bed()
        test1.tree(GONE).qdisc = FOREIGN
        listed = _cli(lab, "list")
        assert f"{GONE} has a qdisc otto did not create" in " ".join(listed.split())
        assert "repair" not in listed

    @pytest.mark.asyncio
    @pytest.mark.parametrize("nth", [1, 2], ids=["the listing", "the removal"])
    async def test_a_device_that_cannot_be_read_is_a_failure(self, nth: int) -> None:
        lab, test1 = self._bed()
        read, command, asked = test1._read, f"tc qdisc show dev {GONE}", []

        def cut(cmd: str) -> CommandResult:
            asked.append(cmd)
            broken = cmd == command and asked.count(command) == nth
            return test1._ok(cmd, "qdisc netem 6f74: ro") if broken else read(cmd)

        test1._read = cut  # type: ignore[method-assign]
        report = await repair_all(lab=lab)
        assert (report.interfaces, report.skipped) == ([], [])
        [failure] = report.failures
        assert failure.startswith(f"test1/{GONE}: ")
        assert "cannot read the line 'qdisc netem 6f74: ro'" in failure
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("hidden", [GONE, "ocka1b2c3"], ids=["the device", "a check's veth"])
    async def test_a_first_listing_that_cannot_be_read_removes_nothing(self, hidden: str) -> None:
        """A trial beside a check's interface that is not shown looks as if it served none."""
        lab, test1 = self._bed()
        test1.netdevs.append("ocka1b2c3")
        test1.rx.add("ottotry3")
        read = test1._read

        def cut(cmd: str) -> CommandResult:
            answer = read(cmd)
            if cmd != IP_LINKS:
                return answer
            lines = answer.output.splitlines(keepends=True)
            return test1._ok(cmd, "".join("3\n" if hidden in line else line for line in lines))

        test1._read = cut  # type: ignore[method-assign]
        (found,) = await unaccounted_sites(lab, [])
        assert found.kind == UNREAD
        report = await repair_all(lab=lab)
        assert [f.split(": ")[0] for f in report.failures] == ["test1"]
        [said] = await _swept_by_a_check(test1)
        assert said.startswith("could not remove leftover ifb devices on test1: ")
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    async def test_a_listing_that_hides_a_trial_ends_the_impair(self) -> None:
        """Otto would create a device that is there, and take it for its own afterwards."""
        lab, test1 = self._bed(TRIAL)
        lab.links.append(LINK)
        test1.tree(TRIAL).qdisc = FOREIGN
        test1.timers.lost = f"ip link add {TRIAL}"
        read = test1._read

        def cut(cmd: str) -> CommandResult:
            answer = read(cmd)
            if cmd != IP_LINKS or test1.sudo_commands:
                return answer
            lines = answer.output.splitlines(keepends=True)
            return test1._ok(cmd, "".join("50\n" if TRIAL in line else line for line in lines))

        test1._read = cut  # type: ignore[method-assign]
        with pytest.raises(LinkCommandFailedError, match="gave no usable answer"):
            await impair_link(lab, ident="edge", params=D50)
        assert TRIAL in test1.rx.ifbs
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    async def test_a_trial_that_got_an_interface_since_stays(self) -> None:
        """Whether a check may be using it was asked for the interface it had then."""
        lab, test1 = self._bed("ottotry3")
        look = "tc qdisc show dev ottotry3"
        test1.timers.when(look, lambda: test1.netdevs.append("ocka1b2c3"), after=True)
        report = await repair_all(lab=lab)
        assert (report.failures, report.interfaces) == ([], [])
        why = "ottotry3 is another device now, or for another interface"
        assert report.skipped == [f"test1/ottotry3: {why}"]
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    async def test_a_device_replaced_since_the_look_stays(self) -> None:
        lab, test1 = self._bed()

        def replace_it() -> None:
            del test1.rx.ifbs[GONE]
            test1.rx.add(GONE)

        test1.timers.when(f"tc qdisc show dev {GONE}", replace_it, after=True)
        report = await repair_all(lab=lab)
        assert (report.failures, report.interfaces) == ([], [])
        why = f"{GONE} is another device now, or for another interface"
        assert report.skipped == [f"test1/{GONE}: {why}"]
        assert test1.sudo_commands == []

    @pytest.mark.asyncio
    async def test_one_that_went_by_itself_is_no_failure(self) -> None:
        lab, test1 = self._bed()
        test1.timers.when(f"tc qdisc show dev {GONE}", test1.rx.ifbs.clear, after=True)
        report = await repair_all(lab=lab)
        assert (report.failures, report.skipped) == ([], [])
        assert test1.sudo_commands == []


class TestTheScanOfWhatIsSent:
    """A tree with otto's own mark is found on every marked host, whatever the links say."""

    @pytest.mark.asyncio
    async def test_a_marked_tree_on_a_host_whose_links_name_their_interfaces_is_found(self) -> None:
        lab, test1 = _sending()
        _leave(test1, "eth2")
        (found,) = await unaccounted_sites(lab, await read_link_states(lab))
        assert (found.where, found.kind, found.way) == ("test1/eth2", "whole", Way.OUT)
        assert (found.dirty, found.may_belong_to) == (True, [])
        assert found.describe() == (
            "test1/eth2 holds an impairment of otto's that no link places there: clear it with "
            "'otto link repair --all'"
        )

    @pytest.mark.asyncio
    async def test_the_links_own_impairment_is_not_found_on_a_neighbour(self) -> None:
        lab, test1 = _sending()
        test1.netdevs.append("eth2")
        await impair_link(lab, ident="edge", params=D50)
        test1.commands.clear()
        assert await unaccounted_sites(lab, await read_link_states(lab)) == []
        assert "tc qdisc show dev eth2" not in test1.commands

    @pytest.mark.asyncio
    async def test_a_clean_host_costs_one_more_command(self) -> None:
        lab, test1 = _sending()
        test1.netdevs += ["eth2", "eth3"]
        states = await read_link_states(lab)
        for host in lab.hosts.values():
            host.commands.clear()
        assert await unaccounted_sites(lab, states) == []
        for host in lab.hosts.values():
            assert host.commands == [IP_LINKS, ALL_QDISCS_COMMAND]

    @pytest.mark.asyncio
    async def test_an_unmarked_root_and_a_foreign_one_are_not_mentioned(self) -> None:
        lab, test1 = _sending()
        theirs = {
            "eth2": UNMARKED,
            "eth3": FOREIGN,
            "eth4": ROOT_LINE.replace("bands 11", "bands 5"),
            "eth5": ROOT_LINE,
            "eth6": MARKED + "qdisc fq_codel 8002: parent 6f74:1 limit 10240p flows 1024\n",
        }
        for netdev, qdisc in theirs.items():
            _put(test1, netdev, qdisc)
        assert await unaccounted_sites(lab, await read_link_states(lab)) == []
        report = await repair_all(lab=lab)
        assert (report.failures, report.skipped, report.interfaces) == ([], [], [])
        assert test1.sudo_commands == []
        assert {netdev: test1.tree(netdev).qdisc for netdev in theirs} == theirs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("receives", [False, True], ids=["sends only", "receives"])
    @pytest.mark.parametrize("ip", ["answered", "refused", "lost"])
    @pytest.mark.parametrize("tc", ["answered", "refused", "lost", "missing"])
    async def test_each_row_of_the_scan_table(self, receives: bool, ip: str, tc: str) -> None:
        """*tc* is the answer to ``tc qdisc show``, for the listing and for the sweep."""
        status = {"refused": 1, "lost": -1, "missing": 127}

        def bed() -> tuple[DoubleLab, ReceiveHost]:
            lab, test1 = _bed() if receives else _sending()
            _leave(test1, "eth2")
            return lab, test1

        def answer(test1: ReceiveHost) -> None:
            asked = {IP_LINKS: ip, ALL_QDISCS_COMMAND: tc}
            test1.refused = {cmd: status[how] for cmd, how in asked.items() if how in status}

        sent = ip != "lost"
        found = sent and tc == "answered"
        no_devices = ip == "lost" or (ip == "refused" and receives)
        no_trees = sent and tc in ("lost", "refused")

        lab, test1 = bed()
        states = await read_link_states(lab)
        test1.commands.clear()
        answer(test1)
        items = await unaccounted_sites(lab, states)
        assert [i.netdev for i in items if i.kind != UNREAD] == ["eth2"] * found
        said = [i.reason for i in items if i.kind == UNREAD]
        assert [IP_LINKS in why for why in said] == [True] * no_devices + [False] * no_trees
        assert test1.commands == [
            IP_LINKS,
            *([ALL_QDISCS_COMMAND] if sent else []),
            *(["tc qdisc show dev eth2"] if found else []),
        ]

        lab, test1 = bed()
        answer(test1)
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/eth2"] * found
        assert (test1.tree("eth2").qdisc == "") == found
        failed = [failure for failure in report.failures if not failure.startswith(LINK.id)]
        looked = ["otto could not look for its ifb devices there" in f for f in failed]
        assert looked == [True] * no_devices + [False] * no_trees
        assert len(report.skipped) == (ip == "refused" and not receives)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ip", ["answered", "refused"])
    async def test_a_kernel_that_lacks_something_is_no_account_without_tc(self, ip: str) -> None:
        """It is said. Only the exit status of a missing command ends the scan in silence."""
        for sweep in (False, True):
            lab, test1 = _sending()
            _leave(test1, "eth2")
            states = await read_link_states(lab)
            test1.refused = {ALL_QDISCS_COMMAND: 1} | ({IP_LINKS: 1} if ip == "refused" else {})
            test1.refusal = "RTNETLINK answers: Operation not supported\n"
            if sweep:
                report = await repair_all(lab=lab)
                found = [*report.interfaces, *report.failures]
            else:
                items = await unaccounted_sites(lab, states)
                found = [i.describe() if i.kind == UNREAD else i.where for i in items]
            [only] = found
            assert only.startswith(f"test1{':' * sweep} could not be fully read")
            assert only.count("test1") == 1
            assert "Operation not supported" in only

    @pytest.mark.asyncio
    async def test_an_account_without_tc_still_owes_the_devices_of_ottos_it_has(self) -> None:
        """The scan is silent there, and a device ``ip`` shows is a failure of its own."""
        lab, test1 = _bed()
        lab.links.clear()
        test1.rx.install(IFB, DEV)
        test1.refused = dict.fromkeys(
            [ALL_QDISCS_COMMAND, *(f"tc qdisc show dev {dev}" for dev in (IFB, DEV))], 127
        )
        report = await repair_all(lab=lab)
        assert [f.partition(": ")[0] for f in report.failures] == ["test1/eth1.100 (in)"]
        assert (report.skipped, report.interfaces) == ([], [])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("placed", [True, False])
    async def test_a_received_impairment_alone_is_listed_only_where_no_link_places_it(
        self, placed: bool
    ) -> None:
        lab, _test1 = _bed()
        await impair_link(lab, ident="edge", params=D50, from_host="test2")
        if not placed:
            lab.links.clear()
        found = await unaccounted_sites(lab, await read_link_states(lab))
        assert [site.where for site in found] == ([] if placed else ["test1/eth1.100 (in)"])

    @pytest.mark.asyncio
    async def test_a_failed_filter_read_is_said(self) -> None:
        """Without it nobody knows whose the root is, so it is not left out in silence."""
        lab, test1 = _sending()
        _leave(test1, "eth2", "scoped")
        _leave(test1, "eth3", "scoped")
        test1.refused = {"tc filter show dev eth2 parent 1:": 1}
        found = await unaccounted_sites(lab, await read_link_states(lab))
        assert [(s.netdev, s.kind) for s in found] == [("eth3", "scoped"), ("eth2", UNREAD)]
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/eth3"]
        assert [f.split(": ")[0] for f in report.failures] == ["test1"]
        assert "read for impairments no link places (eth2): " in report.failures[0]

    @pytest.mark.asyncio
    async def test_a_hook_beside_a_marked_root_is_no_part_of_it(self) -> None:
        lab, test1 = _sending()
        for netdev, kind in (("eth2", "ingress"), ("eth3", "clsact")):
            _leave(test1, netdev)
            test1.rx.hooks[netdev] = []
            test1.hook_kind[netdev] = kind
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/eth2", "test1/eth3"]

    @pytest.mark.asyncio
    async def test_a_candidate_that_cannot_be_judged_does_not_hide_the_others(
        self, monkeypatch
    ) -> None:
        """An impairer, or a terminal that cannot type the name, answers with ``ValueError``."""
        lab, test1 = _sending()
        for netdev in ("eth2", "eth3", "eth4"):
            _leave(test1, netdev)
        test1.tree("eth3").qdisc = MARKED.replace("50ms", "odd")
        parse = NetEmImpairer.parse_scoped

        def picky(self: NetEmImpairer, *, qdisc_output: str, filter_output: str) -> object:
            if "odd" in qdisc_output:
                raise ValueError("cannot read 'odd'")
            return parse(self, qdisc_output=qdisc_output, filter_output=filter_output)

        monkeypatch.setattr(NetEmImpairer, "parse_scoped", picky)
        found = await unaccounted_sites(lab, await read_link_states(lab))
        assert [(s.netdev, s.kind) for s in found] == [
            ("eth2", "whole"),
            ("eth4", "whole"),
            ("eth3", UNREAD),
        ]
        assert found[-1].reason == "test1/eth3 could not be read: cannot read 'odd'"
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/eth2", "test1/eth4"]
        assert [failure.partition(":")[0] for failure in report.failures] == ["test1"]
        assert report.failures[0] == (
            "test1: could not be fully read for impairments no link places (eth3): "
            "test1/eth3 could not be read: cannot read 'odd'"
        )

    @pytest.mark.asyncio
    async def test_devices_a_check_makes_during_the_scan_are_no_candidates(self) -> None:
        """They appear after the devices were listed, with the trees the check puts on them."""
        lab, test1 = _bed()
        lab.links.clear()
        names = ["ottoifb3", "ottotry3", "ocka1b2c3"]

        def check() -> None:
            for name in names:
                if name.startswith("otto"):
                    test1.rx.add(name)
                _leave(test1, name)
            test1.rx.ifbs["ottotry3"].address = "52:54:00:12:34:56"

        for scan in (lambda: unaccounted_sites(lab, []), lambda: repair_all(lab=lab)):
            test1.timers.when(ALL_QDISCS_COMMAND, check)
            await scan()
            assert test1.timers.before == [], "the premise: they were there for the answer"
            assert not [c for c in test1.commands if any(name in c for name in names)]
            test1.rx.ifbs.clear()
            test1.netdevs.remove("ocka1b2c3")
            test1.trees.clear()

    @pytest.mark.asyncio
    async def test_an_interface_whose_name_starts_with_a_dash_is_read(self) -> None:
        lab, test1 = _sending()
        _leave(test1, "-x")
        _leave(test1, "eth2")
        found = await unaccounted_sites(lab, await read_link_states(lab))
        assert [site.where for site in found] == ["test1/-x", "test1/eth2"]
        report = await repair_all(lab=lab)
        assert report.interfaces == ["test1/-x", "test1/eth2"]
        assert (report.failures, report.skipped) == ([], [])

    @pytest.mark.asyncio
    async def test_a_dry_run_scans_none(self) -> None:
        lab, test1 = _sending()
        _leave(test1, "eth2")
        with active_context(lab, dry_run=True):
            assert await unaccounted_sites(lab, await read_link_states(lab)) == []
            report = await repair_all(lab=lab)
        assert (report.failures, report.interfaces) == ([], [])
        assert test1.commands == []


class _Told(list[str]):
    """A host's commands, each also told to a log that several hosts share."""

    def __init__(self, host_id: str, log: list[str]) -> None:
        super().__init__()
        self.host_id = host_id
        self.log = log

    def append(self, command: str) -> None:
        super().append(command)
        self.log.append(f"{self.host_id}: {command}")


class TestTheOrderOverSeveralHosts:
    """Every host is asked for otto's devices first, and then every host for its trees."""

    @staticmethod
    def _bed() -> tuple[DoubleLab, list[str]]:
        """No link, and both hosts with a tree on ``eth2`` and a device for their first netdev."""
        lab, _test1 = _sending()
        lab.links.clear()
        log: list[str] = []
        for host in lab.hosts.values():
            _leave(host, "eth2")
            host.rx.install(IFB, host.netdevs[0])
            host.commands = _Told(host.id, log)
        return lab, log

    @staticmethod
    def _side(host_id: str, netdev: str, *, removed: bool = False) -> list[str]:
        """One read of what *netdev* receives; with *removed*, after its redirect was deleted."""
        return [
            f"{host_id}: {IP_LINKS}",
            *([] if removed else [f"{host_id}: tc qdisc show dev {IFB}"]),
            f"{host_id}: tc qdisc show dev {netdev}",
            f"{host_id}: tc filter show dev {netdev} parent ffff:",
        ]

    @pytest.mark.asyncio
    async def test_the_listing(self) -> None:
        lab, log = self._bed()
        found = await unaccounted_sites(lab, [])
        assert [site.where for site in found] == [
            "test1/eth1.100 (in)",
            "test2/eth1.200 (in)",
            "test1/eth2",
            "test2/eth2",
        ]
        assert log == [
            f"test1: {IP_LINKS}",
            *self._side("test1", "eth1.100"),
            f"test2: {IP_LINKS}",
            *self._side("test2", "eth1.200"),
            f"test1: {ALL_QDISCS_COMMAND}",
            "test1: tc qdisc show dev eth2",
            f"test2: {ALL_QDISCS_COMMAND}",
            "test2: tc qdisc show dev eth2",
        ]

    @pytest.mark.asyncio
    async def test_the_sweep_removes_the_devices_before_it_looks_for_trees(self) -> None:
        lab, log = self._bed()
        report = await repair_all(lab=lab)
        assert report.interfaces == [
            "test1/eth1.100 (in)",
            "test2/eth1.200 (in)",
            "test1/eth2",
            "test2/eth2",
        ]
        ends = (("test1", "eth1.100"), ("test2", "eth1.200"))
        listed = [
            line for host, dev in ends for line in (f"{host}: {IP_LINKS}", *self._side(host, dev))
        ]
        removed = [
            line
            for host, dev in ends
            for line in (
                f"{host}: {IMPAIR_PS_COMMAND}",
                *self._side(host, dev),
                *self._side(host, dev),
                f"{host}: tc qdisc del dev {dev} ingress",
                *self._side(host, dev, removed=True),
                f"{host}: ip link del dev {IFB}",
                f"{host}: {IP_LINKS}",
            )
        ]
        scanned = [
            line
            for host, _dev in ends
            for line in (f"{host}: {ALL_QDISCS_COMMAND}", f"{host}: tc qdisc show dev eth2")
        ]
        cleared = [
            line
            for host, _dev in ends
            for line in (
                f"{host}: {IMPAIR_PS_COMMAND}",
                f"{host}: tc qdisc show dev eth2",
                f"{host}: tc qdisc show dev eth2",
                f"{host}: tc qdisc del dev eth2 root",
                f"{host}: tc qdisc show dev eth2",
            )
        ]
        assert log == listed + removed + scanned + cleared


class TestTheSweepOfWhatIsSent:
    """``repair --all`` clears what the scan found, and says what it did itself."""

    @staticmethod
    def _alone(*netdevs: str) -> tuple[DoubleLab, ReceiveHost]:
        """No link is left in the lab, and each of *netdevs* still has a whole impairment."""
        lab, test1 = _bed()
        lab.links.clear()
        for netdev in netdevs:
            _leave(test1, netdev)
        return lab, test1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("shape", SHAPES)
    async def test_repair_all_clears_each_marked_shape(self, shape: str) -> None:
        lab, test1 = self._alone()
        _leave(test1, "eth2", shape)
        selector = PORT if shape == "scoped" else None
        test1.timers.seed(timer_line(4242, "gone", "eth2", selector))
        report = await repair_all(lab=lab)
        assert (report.failures, report.skipped) == ([], [])
        assert report.interfaces == ["test1/eth2"]
        assert test1.tree("eth2").qdisc == ""
        assert test1.timers.alive() == []
        assert test1.sudo_commands == [
            "kill -STOP -- -4242",
            *(["kill -KILL -- -4242"] if shape == "guard alone" else []),
            "tc qdisc del dev eth2 root",
            *([] if shape == "guard alone" else ["kill -KILL -- -4242"]),
        ]
        test1.sudo_commands.clear()
        assert (await repair_all(lab=lab)).interfaces == []
        assert test1.sudo_commands == []
        assert await unaccounted_sites(lab, []) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("moment", [IMPAIR_PS_COMMAND, "tc qdisc del dev eth2"])
    async def test_an_impairment_that_expired_after_the_scan_is_not_claimed(
        self, moment: str
    ) -> None:
        """Nor one that somebody else deleted right before otto's own delete."""
        lab, test1 = self._alone("eth2")
        test1.timers.when(moment, lambda: setattr(test1.tree("eth2"), "qdisc", ""))
        report = await repair_all(lab=lab)
        assert test1.timers.before == [], "the premise"
        assert (report.failures, report.skipped, report.interfaces) == ([], [], [])

    @pytest.mark.asyncio
    async def test_a_site_its_links_repair_failed_on_is_not_read_again(self) -> None:
        lab, test1 = _sending()
        await impair_link(lab, ident="edge", params=D50)
        test1.broken = "tc qdisc del dev eth1.100"
        _leave(test1, "eth3")
        test1.refused = {"tc qdisc show dev eth3": 1}
        report = await repair_all(lab=lab)
        ours, other = report.failures
        assert ours.startswith(f"{LINK.id}: repair failed on test1/eth1.100")
        assert other.startswith("test1: could not be fully read")
        assert "(eth3)" in other
        scanned = test1.commands[test1.commands.index(ALL_QDISCS_COMMAND) :]
        assert scanned == [ALL_QDISCS_COMMAND, "tc qdisc show dev eth3"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("nth", [2, 3, 4], ids=["settled", "before the delete", "verified"])
    async def test_a_read_that_cannot_be_judged_is_a_failure_and_no_refusal(
        self, nth: int, monkeypatch
    ) -> None:
        """Found first, and then what is there is not known, even after the delete."""
        lab, test1 = self._alone("eth2", "eth3", "eth4")
        parse, read = NetEmImpairer.parse_scoped, "tc qdisc show dev eth3"

        def picky(self: NetEmImpairer, *, qdisc_output: str, filter_output: str) -> object:
            if test1.commands[-1] == read and test1.commands.count(read) == nth:
                raise ValueError("cannot read 'odd'")
            return parse(self, qdisc_output=qdisc_output, filter_output=filter_output)

        monkeypatch.setattr(NetEmImpairer, "parse_scoped", picky)
        report = await repair_all(lab=lab)
        assert report.skipped == []
        assert report.failures == ["test1/eth3: test1/eth3 could not be read: cannot read 'odd'"]
        assert report.interfaces == ["test1/eth2", "test1/eth4"]
        assert ("tc qdisc del dev eth3 root" in test1.sudo_commands) == (nth == 4)

    def test_a_link_named_like_the_sweeps_flag_is_repaired_alone(self) -> None:
        """The line otto prints for it, given to the command as it stands."""
        lab, test1 = _sending()
        lab.links[:] = [replace(LINK, id="--all", name="--all")]
        _leave(test1, "eth2")
        low, high = (Selector(port=n, end=n + 1, proto="tcp") for n in (5200, 5201))
        asyncio.run(impair_link(lab, ident="--all", params=D50, selector=low))
        with pytest.raises(ValueError, match="collides with") as refused:
            asyncio.run(impair_link(lab, ident="--all", params=D50, selector=high))
        [line] = re.findall(r"Clear it first \((.*?)\), ", str(refused.value))
        assert line == "otto link repair --port 5200:5201 --proto tcp -- --all"
        assert "cleared test1/eth1.100" in _cli(lab, *shlex.split(line)[2:])
        assert test1.qdisc == ""
        assert test1.tree("eth2").qdisc == MARKED, "no sweep"

    def test_the_printed_line_reaches_the_link_whose_name_the_shell_would_change(self) -> None:
        lab, test1 = _sending()
        test1.netdevs.append("eth2")
        lab.hosts["test2"].netdevs.append("eth9")
        neighbour = replace(
            LINK,
            a=LinkEndpoint(host="test1", interface="eth2", ip="10.10.203.11"),
            b=LinkEndpoint(host="test2", interface="eth9", ip="10.10.203.12"),
        )
        names = ["--edge'2'", "--edge2"]
        lab.links[:] = [
            replace(link, id=name, name=name)
            for link, name in zip((LINK, neighbour), names, strict=True)
        ]
        for name in names:
            asyncio.run(impair_link(lab, ident=name, params=D50, selector=PORT))
        words = shlex.split(repair_line(names[0], PORT))
        _cli(lab, *words[2:])
        assert test1.qdisc == ""
        assert "netem" in test1.tree("eth2").qdisc, "the neighbour's is still there"

    @pytest.mark.asyncio
    async def test_a_half_done_clear_that_cannot_be_judged_is_a_failure(self, monkeypatch) -> None:
        """The tree was read. What its timers have done to it is another question."""
        lab, test1 = self._alone()
        _leave(test1, "eth2", "scoped")
        _leave(test1, "eth3")
        test1.timers.seed(timer_line(4242, "gone", "eth2", PORT))
        half = functools.partial(test1.timers.fire, 4242, hold_at="tc filter del", nth=2)
        test1.timers.when(IMPAIR_PS_COMMAND, half)

        def odd(_self: NetEmImpairer, **_outputs: object) -> object:
            raise ValueError("cannot read 'odd'")

        monkeypatch.setattr(NetEmImpairer, "scoped_clear_progress", odd)
        report = await repair_all(lab=lab)
        assert report.skipped == []
        assert report.failures == ["test1/eth2: test1/eth2 could not be read: cannot read 'odd'"]
        assert report.interfaces == ["test1/eth3"]
        assert "tc qdisc del dev eth2 root" not in test1.sudo_commands

    @pytest.mark.parametrize("since", [False, True], ids=["for the scan", "for the clear"])
    @pytest.mark.asyncio
    async def test_a_listing_that_was_cut_off_costs_nobody_a_qdisc(self, since: bool) -> None:
        """It ends inside the line that would have shown somebody's under otto's root."""
        whole = MARKED + CHILD
        for cut in range(len(MARKED) + 1, len(MARKED) + len("qdisc fq_codel 8002:")):
            lab, test1 = self._alone("eth2")

            def theirs(host: ReceiveHost = test1, cut: int = cut) -> None:
                host.tree("eth2").qdisc = whole
                _answer(host, "tc qdisc show dev eth2", whole[:cut])

            if since:
                test1.timers.when(IMPAIR_PS_COMMAND, theirs)
            else:
                theirs()
            report = await repair_all(lab=lab)
            assert test1.tree("eth2").qdisc == whole, whole[:cut]
            assert test1.sudo_commands == []
            assert report.interfaces == []
            [failure] = report.failures
            assert "cannot read the line" in failure

    @pytest.mark.parametrize("shape", SHAPES)
    @pytest.mark.asyncio
    async def test_no_cut_through_the_list_of_all_interfaces_hides_an_impairment(
        self, shape: str
    ) -> None:
        """A root of otto's of which only the start is there is still looked at by itself."""
        lab, test1 = self._alone("eth2")
        _leave(test1, "eth3", shape)
        whole = test1._read(ALL_QDISCS_COMMAND).output
        start = whole.index("\n", whole.index(" dev eth2 ")) + 1
        for at in range(start + 1, len(whole)):
            lab, test1 = self._alone("eth2")
            _leave(test1, "eth3", shape)
            _answer(test1, ALL_QDISCS_COMMAND, whole[:at])
            report = await repair_all(lab=lab)
            assert report.failures or report.interfaces == ["test1/eth2", "test1/eth3"], whole[:at]

    @pytest.mark.asyncio
    async def test_a_root_of_another_shape_is_left_whatever_its_filters_say(self) -> None:
        """Somebody's own ``prio 1:`` can have a filter that otto cannot read."""
        lab, test1 = self._alone("eth3")
        theirs = ROOT_LINE.replace("bands 11", "bands 5")
        _put(test1, "eth2", theirs)
        _answer(test1, "tc filter show dev eth2 parent 1:", "filter protocol ip pref 7 u32 \n")
        assert [site.where for site in await unaccounted_sites(lab, [])] == ["test1/eth3"]
        report = await repair_all(lab=lab)
        assert (report.failures, report.skipped) == ([], [])
        assert report.interfaces == ["test1/eth3"]
        assert test1.tree("eth2").qdisc == theirs

    @pytest.mark.asyncio
    async def test_the_report_tells_a_refused_link_from_a_refused_place(self) -> None:
        """Both lines start alike, because the link is named like the interface."""
        lab, test1 = _sending()
        lab.links[:] = [replace(LINK, id="test1/eth4", name="test1/eth4")]
        test1.qdisc = FOREIGN
        _leave(test1, "eth4")
        read = "tc qdisc show dev eth4"
        test1.timers.when(read, lambda: setattr(test1.tree("eth4"), "qdisc", UNMARKED), after=True)
        report = await repair_all(lab=lab)
        link, place = report.skipped
        assert link.startswith("test1/eth4: test1/eth1.100 has a foreign qdisc")
        assert place.startswith("test1/eth4: test1/eth4 has a foreign qdisc")
        assert report.skipped_sites == [place]

    @pytest.mark.asyncio
    async def test_one_site_that_fails_does_not_stop_the_others(self) -> None:
        lab, test1 = self._alone("eth2", "eth3", "eth4")
        test1.broken = "tc qdisc del dev eth2"
        test1.timers.when(
            "tc qdisc del dev eth3", lambda: setattr(test1.tree("eth4"), "qdisc", UNMARKED)
        )
        report = await repair_all(lab=lab)
        [failure], [skipped] = report.failures, report.skipped
        assert failure == "test1/eth2: repair failed on test1/eth2: impairment still present"
        assert skipped.startswith("test1/eth4: test1/eth4 has a foreign qdisc")
        assert report.interfaces == ["test1/eth3"]
        assert test1.tree("eth4").qdisc == UNMARKED


class TestCleanupAndStatus:
    @pytest.mark.asyncio
    async def test_a_leftover_is_unclean_until_cleanup_removed_it(self, monkeypatch) -> None:
        from otto.project.orchestrator import _impairment_items, _reset_impairments
        from otto.result import Status

        for placed in (True, False):
            lab, test1 = _bed()
            if not placed:
                lab.links.clear()
            test1.rx.add(IFB)
            ctx = _whole_lab(monkeypatch, lab)
            assert [i.state for i in await _impairment_items(ctx)] == [Cleanliness.DIRTY], placed
            assert (await _reset_impairments(ctx)).status is Status.Success
            assert test1.rx.clean
            assert all(i.state is Cleanliness.CLEAN for i in await _impairment_items(ctx))

    @pytest.mark.asyncio
    async def test_the_status_row_is_not_clean(self, monkeypatch) -> None:
        """For a tree on what is sent, also beside an interface that cannot be read."""
        from otto.project.orchestrator import _impairment_items, _verdict

        lab, test1 = _bed()
        lab.links.clear()
        _leave(test1, "eth2")
        ctx = _whole_lab(monkeypatch, lab)
        (item,) = await _impairment_items(ctx)
        assert (item.name, item.state) == ("test1/eth2", Cleanliness.DIRTY)
        assert "clear it with 'otto link repair --all'" in item.detail
        _leave(test1, "eth3")
        test1.refused = {"tc qdisc show dev eth3": 1}
        assert [s.dirty for s in await unaccounted_sites(lab, [])] == [True, False]
        items = await _impairment_items(ctx)
        assert [i.state for i in items] == [Cleanliness.DIRTY, Cleanliness.UNKNOWN]
        assert _verdict(items) is False
        assert _verdict(reversed(items)) is False

    @pytest.mark.asyncio
    async def test_cleanup_clears_it_and_the_status_is_clean(self, monkeypatch) -> None:
        from otto.project.orchestrator import _impairment_items, _reset_impairments
        from otto.result import Status

        lab, test1 = _bed()
        _leave(test1, "eth2")
        ctx = _whole_lab(monkeypatch, lab)
        assert (await _reset_impairments(ctx)).status is Status.Success
        assert test1.tree("eth2").qdisc == ""
        assert [i.state for i in await _impairment_items(ctx)] == [Cleanliness.CLEAN]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["test1/eth4", "test1"])
    async def test_a_link_named_like_a_place_does_not_hide_what_was_left_there(
        self, monkeypatch, name: str
    ) -> None:
        """Cleanup says nothing of a link otto never impairs, and a link's name is anybody's."""
        from otto.project.orchestrator import _reset_impairments
        from otto.result import Status

        lab, test1 = _bed()
        lab.hosts["test3"] = SilentHost(id="test3", ip="10.10.200.3")
        silent = [LinkEndpoint(host=host, interface="eth0", ip="") for host in ("test2", "test3")]
        lab.links[:] = [Link(a=silent[0], b=silent[1], id=name, name=name)]
        if name == "test1":
            test1.refused = {IP_LINKS: 1}
        else:
            _leave(test1, "eth4")
            test1.timers.when(
                IMPAIR_PS_COMMAND, lambda: setattr(test1.tree("eth4"), "qdisc", UNMARKED)
            )
        result = await _reset_impairments(_whole_lab(monkeypatch, lab))
        assert result.status is Status.Skipped
        assert f"{name}: " in result.msg

    @pytest.mark.asyncio
    async def test_an_unread_host_fails_the_sweep_and_the_cleanup(self, monkeypatch) -> None:
        from otto.project.orchestrator import _reset_impairments
        from otto.result import Status

        lab, test1 = _bed()
        test1.refused = {ALL_QDISCS_COMMAND: -1}
        report = await repair_all(lab=lab)
        assert len(report.repaired) == 1, "its link is repaired all the same"
        [failure] = report.failures
        assert failure.startswith("test1: could not be fully read for impairments no link places: ")
        result = await _reset_impairments(_whole_lab(monkeypatch, lab))
        assert result.status is Status.Failed
        assert "test1: could not be fully read" in result.msg

    @pytest.mark.asyncio
    async def test_one_that_has_to_stay_is_neither_clean_nor_for_cleanup(self, monkeypatch) -> None:
        """The same device says the same, whether or not a link still places it."""
        from otto.project.orchestrator import _impairment_items

        for placed in (True, False):
            lab, test1 = _bed()
            if not placed:
                lab.links.clear()
            test1.rx.install(IFB, DEV)
            test1.rx.foreign[DEV] = SECOND_FILTER
            ctx = _whole_lab(monkeypatch, lab)
            items = await _impairment_items(ctx)
            assert [i.state for i in items] == [Cleanliness.UNKNOWN], placed
            assert test1._tc(NetEmImpairer().apply_command(IFB, params=D50))
            items = await _impairment_items(ctx)
            assert [i.state for i in items] == [Cleanliness.DIRTY], "cleanup can clear that much"

    @pytest.mark.asyncio
    async def test_a_link_that_receives_nothing_is_not_clean(self, monkeypatch) -> None:
        """Its redirect points at a device that is gone, which cleanup reports and leaves."""
        from otto.project.orchestrator import _impairment_items, _reset_impairments
        from otto.result import Status

        lab, test1 = _bed()
        test1.rx.hooks[DEV] = ["*"]
        ctx = _whole_lab(monkeypatch, lab)
        (item,) = await _impairment_items(ctx)
        assert item.state is Cleanliness.UNKNOWN
        assert "everything it receives is lost" in item.detail
        assert (await _reset_impairments(ctx)).status is not Status.Success
        assert test1.rx.hooks == {DEV: ["*"]}
