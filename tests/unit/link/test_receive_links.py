"""The link verbs on a link with one end otto may impair: that end carries both directions.

The other end is a :class:`SilentHost`, which fails the test on any command, so
"never contacted" is proven by every test here.
"""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from otto.check import SWEEP_MIN_AGE_S
from otto.cli.link import link_app
from otto.context import OttoContext
from otto.link.hostio import LinkCommandFailedError
from otto.link.impairer import register_impairer
from otto.link.manage import (
    ORPHAN,
    RECEIVED,
    UNREAD,
    impair_link,
    read_link_state,
    read_link_states,
    receive_inventory,
    repair_all,
    repair_link,
    unaccounted_sites,
)
from otto.link.model import Link, LinkEndpoint, Way
from otto.link.netem import NetEmImpairer
from otto.link.params import ImpairmentParams, Selector
from otto.link.placement import FlowDirection
from otto.link.sandbox import NETNS_DIR
from otto.project.state import Cleanliness
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.fleet import DoubleLab
from tests.conftest import active_context

from ._receive_model import SECOND_FILTER, ReceiveHost
from ._timer_host import install_clock
from .test_manage_impair import TEST1_ADDR, TEST2_ADDR
from .test_netem_capable import LINK, SilentHost
from .test_sitecore_receive import SendsOnly

A_TO_B, B_TO_A = FlowDirection.A_TO_B, FlowDirection.B_TO_A
DEV = "eth1.100"
IFB = "ottoifb2"
D50 = ImpairmentParams(delay_ms=50.0)
NOTHING = ImpairmentParams(delay_ms=0.0)
runner = DispatchRunner()


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _bed(*links: Link, **kw) -> tuple[DoubleLab, ReceiveHost]:
    """A lab whose *links* (``edge`` by default) have test1 marked and test2 not."""
    test1 = ReceiveHost(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR, **kw)
    test2 = SilentHost(id="test2", ip="10.10.200.2")
    return DoubleLab(hosts={"test1": test1, "test2": test2}, links=list(links or [LINK])), test1


def _reversed_bed() -> tuple[DoubleLab, ReceiveHost]:
    """The same link with test2 marked instead, so the direction it receives comes first."""
    test1 = SilentHost(id="test1", ip="10.10.200.1")
    test2 = ReceiveHost(id="test2", ip="10.10.200.12", addr_text=TEST2_ADDR, netdevs=["eth1.200"])
    return DoubleLab(hosts={"test1": test1, "test2": test2}, links=[LINK]), test2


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

    def test_the_listing_says_that_a_device_which_is_down_loses_everything(self) -> None:
        lab, test1 = _bed()
        _cli(lab, "impair", "edge", "--delay", "50")
        test1.rx.ifbs[IFB].up = False
        listed = _cli(lab, "list")
        assert "b->a: everything is lost\n" in listed
        assert f"(in); everything it receives is lost, because otto's device {IFB} is" in listed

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

    @staticmethod
    def _sending() -> tuple[DoubleLab, ReceiveHost]:
        """Both ends are marked, so each end only sends."""
        lab, test1 = _bed()
        lab.hosts["test2"] = ReceiveHost(
            id="test2", ip="10.10.200.12", addr_text=TEST2_ADDR, netdevs=["eth1.200"]
        )
        return lab, test1

    @pytest.mark.asyncio
    async def test_a_link_that_only_sends_there_is_as_it_always_was(self) -> None:
        lab, test1 = self._sending()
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
        lab, _test1 = self._sending()
        mid = ReceiveHost(id="mid", ip="10.10.200.13")
        lab.hosts["mid"] = mid
        lab.links[:] = [replace(LINK, impair="mid")]
        states = await read_link_states(lab)
        assert await unaccounted_sites(lab, states) == []
        assert mid.commands.count("ip -o addr show") == 1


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

    @pytest.mark.asyncio
    async def test_a_device_that_cannot_be_read_is_a_failure_of_the_sweep(self) -> None:
        lab, test1 = _bed()
        lab.links.clear()
        test1.rx.install(IFB, DEV)
        test1.failing = ["tc qdisc show"]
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


class TestCleanupAndStatus:
    @staticmethod
    def _ctx(monkeypatch: pytest.MonkeyPatch, lab: DoubleLab) -> OttoContext:
        whole = property(lambda _ctx: SimpleNamespace(lab=lab))
        monkeypatch.setattr(OttoContext, "unscoped", whole, raising=False)
        return OttoContext(lab=lab)

    @pytest.mark.asyncio
    async def test_a_leftover_is_unclean_until_cleanup_removed_it(self, monkeypatch) -> None:
        from otto.project.orchestrator import _impairment_items, _reset_impairments
        from otto.result import Status

        for placed in (True, False):
            lab, test1 = _bed()
            if not placed:
                lab.links.clear()
            test1.rx.add(IFB)
            ctx = self._ctx(monkeypatch, lab)
            assert [i.state for i in await _impairment_items(ctx)] == [Cleanliness.DIRTY], placed
            assert (await _reset_impairments(ctx)).status is Status.Success
            assert test1.rx.clean
            assert all(i.state is Cleanliness.CLEAN for i in await _impairment_items(ctx))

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
            ctx = self._ctx(monkeypatch, lab)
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
        ctx = self._ctx(monkeypatch, lab)
        (item,) = await _impairment_items(ctx)
        assert item.state is Cleanliness.UNKNOWN
        assert "everything it receives is lost" in item.detail
        assert (await _reset_impairments(ctx)).status is not Status.Success
        assert test1.rx.hooks == {DEV: ["*"]}
