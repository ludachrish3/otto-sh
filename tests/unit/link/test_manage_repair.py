"""repair_link / repair_all / read_link_states orchestration against scripted
fake hosts (no bed); fakes imported from ``test_manage_impair`` (same dir)."""

import asyncio
from types import MappingProxyType, SimpleNamespace

import pytest

from otto.context import OttoContext
from otto.host.daemon import group_listing
from otto.link.impairer import register_impairer
from otto.link.manage import (
    LinkCommandFailedError,
    LinkHostUnreachableError,
    LinkNotMeasuredError,
    UnaccountedSite,
    cancel_all_timers,
    read_link_states,
    repair_all,
    repair_link,
    unaccounted_sites,
)
from otto.link.model import Link, LinkEndpoint
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, LinkImpairer, Selector
from otto.link.placement import BOTH_DIRECTIONS, FlowDirection, Placement, impairment_refusal
from otto.link.receive import ALL_QDISCS_COMMAND
from otto.link.sentinel import IMPAIR_PS_COMMAND
from otto.link.site import Site
from otto.link.sitecore import site_timers
from otto.link.timers import HeldTimer, discard_timers, pause_timers
from otto.project.orchestrator import _impairment_items
from otto.project.state import Cleanliness
from otto.result import CommandResult, Results, Status
from tests._fixtures.ip_link import LINK_LO, link_line
from tests.conftest import active_context

from ._link_shared import not_listed
from ._tc_render import LabKernelHost, device_of, render_scoped_tree, with_device
from ._timer_host import install_clock, timer_line
from .test_manage_impair import (
    FILTER_SCOPED_ONE,
    FILTER_SCOPED_TWO,
    INPATH,
    LINK,
    QDISC_SCOPED_ONE,
    QDISC_SCOPED_TWO,
    TEST1_ADDR,
    TEST3_ADDR,
    _bed,
)

SITE = Site("test1", "eth1.100")

LOCAL_LINK = Link(
    a=LinkEndpoint(host="local", ip="10.10.200.1"),
    b=LinkEndpoint(host="test1", ip="10.10.200.11"),
    name="to-local",
)
"""A hop edge to otto's own machine: refused from lab data, whatever its ends name."""


def _raise_on(host: object, needle: str, exc: BaseException) -> None:
    """Make *host*'s ``exec`` raise *exc* for commands containing *needle* only.

    Scoped rather than blanket, and the scoping is what makes the test hit the
    arm it means to: a host contacted before the per-placement reads (an
    in-path middlebox, whose address table places the link) would, with a fake
    that fails EVERYTHING, abort placement resolution and land on the
    whole-link arm instead.
    """
    original = host.exec  # type: ignore[attr-defined]

    async def _exec(cmd: str, **kw: object) -> CommandResult:
        if needle in cmd:
            raise exc
        return await original(cmd, **kw)

    host.exec = _exec  # type: ignore[attr-defined]


class TestRepair:
    @pytest.mark.asyncio
    async def test_repair_clears_impaired_placements_and_timers(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        # pre-clear read shows impairment; post-clear re-read shows it gone
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n", ""]
        test2.qdisc_texts = [""]  # b-side has nothing to clear
        report = await repair_link(lab, ident="edge")
        # The timer is paused for the clear, and discarded once it is verified.
        assert test1.sudo_commands == [
            "kill -STOP -- -4242",
            "tc qdisc del dev eth1.100 root",
            "kill -KILL -- -4242",
        ]
        assert not any("del" in c for c in test2.sudo_commands)
        assert [p.netdev for p in report.cleared] == ["eth1.100"]
        assert report.timers_cancelled == 1

    @pytest.mark.asyncio
    async def test_clear_that_does_not_take_raises_host_named(self) -> None:
        # `tc qdisc del` "succeeds" transport-wise but the impairment is still
        # present on re-read -> must fail loud, host/netdev named, not report cleared.
        lab, test1, test2, _ = _bed()
        # single-element queue -> the fake keeps returning netem state after del
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"]
        test2.qdisc_texts = [""]
        with pytest.raises(RuntimeError, match=r"repair failed on test1/eth1\.100"):
            await repair_link(lab, ident="edge")

    @pytest.mark.asyncio
    async def test_repair_all_collects_clear_that_does_not_take(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"]
        test2.qdisc_texts = [""]
        sweep = await repair_all(lab=lab)
        assert sweep.repaired == []
        assert len(sweep.failures) == 1
        assert "repair failed" in sweep.failures[0]
        assert sweep.skipped == []

    @pytest.mark.asyncio
    async def test_repair_all_skips_unimpairable_collects_failures(self) -> None:
        unnamed = Link(a=LinkEndpoint(host="test1"), b=LinkEndpoint(host="test2"), name="bare")
        lab, test1, _, _ = _bed()
        lab.links.extend([unnamed, LOCAL_LINK])
        test1.fail_on = "tc qdisc show"  # the impairable link's read fails, and the scan's
        sweep = await repair_all(lab=lab)
        assert sweep.repaired == []  # the impairable link failed, the local one skipped
        # The bare link's ends could not be placed: not repaired, so a failure.
        assert [f.split(":")[0] for f in sweep.failures] == [
            LINK.id,
            unnamed.id,
            "test1",
        ]
        assert "could not be fully read for impairments no link places" in sweep.failures[2]
        assert "declare interfaces on 'test1'" in sweep.failures[1]
        # The local link is NAMED, not silently dropped: a sweep that declines
        # a link has to say which one and why.
        assert len(sweep.skipped) == 1
        assert sweep.skipped[0].startswith(f"{LOCAL_LINK.id}: ")

    @pytest.mark.asyncio
    async def test_repair_all_skips_a_foreign_qdisc_rather_than_failing_it(self) -> None:
        """A qdisc otto did not create was never otto's impairment to clear.

        `repair --all` means "undo otto's work"; a foreign root is somebody
        else's, so a sweep has nothing to do about it. It was collected as a
        failure only because the refusal was a RuntimeError like a real
        breakage — the refusal is a ValueError now, which is the same
        convention every other structural refusal in the module uses. The
        single-link `repair <id>` still refuses loudly (TestScopedRepair).
        """
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc htb 8001: root refcnt 2 r2q 10\n"]
        test2.qdisc_texts = [""]
        sweep = await repair_all(lab=lab)
        assert sweep.repaired == []
        assert sweep.failures == []
        assert not test1.sudo_commands
        # ...but REPORTED. A silent skip made `repair --all` print
        # "repaired 0 link(s)" and exit 0, saying nothing about the link it
        # had declined to touch.
        assert len(sweep.skipped) == 1
        assert "foreign qdisc otto did not create" in sweep.skipped[0]
        assert LINK.id in sweep.skipped[0]


class TestCancelTimersHygiene:
    """The sweep is best-effort against an unreachable host, and ONLY that.

    A host that does not answer the scan has nothing for a reap to do; a scan
    that RAN and failed means otto cannot see the timers that may still fire,
    which is a real failure and not hygiene. A change of one interface never
    goes on without the scan: the last test holds that.
    """

    @pytest.mark.asyncio
    async def test_unreachable_host_cancels_nothing_and_does_not_raise(self) -> None:
        _lab, test1, *_ = _bed()

        async def _boom(cmd: str, **_: object) -> CommandResult:
            raise ConnectionError("down")

        test1.exec = _boom  # type: ignore[method-assign]
        assert await cancel_all_timers(test1) == 0
        held: list[HeldTimer] = []
        with pytest.raises(LinkHostUnreachableError):
            await pause_timers(test1, site_timers(SITE, None), held)

    @pytest.mark.asyncio
    async def test_failed_scan_on_a_reachable_host_propagates(self) -> None:
        _lab, test1, *_ = _bed()
        test1.fail_on = IMPAIR_PS_COMMAND
        with pytest.raises(LinkCommandFailedError, match="test1"):
            await pause_timers(test1, site_timers(SITE, None), [])
        with pytest.raises(LinkCommandFailedError, match="test1"):
            await cancel_all_timers(test1)

    @pytest.mark.asyncio
    async def test_cancel_all_is_the_scoped_cancel_with_every_timer_kept(self) -> None:
        """One discard: a site takes its netdev's timers, the sweep takes all."""
        _lab, test1, *_ = _bed()
        ours = timer_line(4242, LINK.id, "eth1.100")
        test1.timers.seed(ours + timer_line(4243, "other-link", "eth2"))
        held: list[HeldTimer] = []
        await pause_timers(test1, site_timers(SITE, None), held)
        assert await discard_timers(test1, held) == 1
        assert test1.timers.alive() == [4243]
        test1.timers.seed(ours)
        assert await cancel_all_timers(test1) == 2
        assert test1.sudo_commands == [
            "kill -STOP -- -4242",
            "kill -KILL -- -4242",
            "kill -KILL -- -4242 -4243",
        ], "nothing is kept, so the sweep has nothing to pause for"
        assert await cancel_all_timers(test1) == 0

    @pytest.mark.asyncio
    async def test_cancel_all_raises_once_timers_were_found(self) -> None:
        """Timers were seen, so a host that goes away or cannot list them is not "none"."""
        _lab, test1, *_ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.timers.when("kill -KILL", lambda: setattr(test1.timers, "down", True))
        with pytest.raises(LinkHostUnreachableError):
            await cancel_all_timers(test1)
        test1.timers.down, test1.timers.ps_fails = False, True
        with pytest.raises(LinkCommandFailedError, match="ps could not list"):
            await cancel_all_timers(test1)

    @pytest.mark.asyncio
    async def test_cancel_all_takes_a_session_that_died_in_the_scan_for_a_silent_host(self) -> None:
        """The shell session returns that as a result. Later than the scan it is an error."""
        _lab, test1, *_ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.timers.lost = IMPAIR_PS_COMMAND
        assert await cancel_all_timers(test1) == 0
        test1.timers.lost = group_listing()
        with pytest.raises(LinkCommandFailedError, match="connection lost"):
            await cancel_all_timers(test1)

    @pytest.mark.asyncio
    async def test_cancel_all_does_not_take_a_failed_ps_for_a_silent_host(self) -> None:
        _lab, test1, *_ = _bed()
        test1.fail_on = IMPAIR_PS_COMMAND
        with pytest.raises(LinkCommandFailedError):
            await cancel_all_timers(test1)

    @pytest.mark.asyncio
    async def test_an_interrupted_cancel_all_still_discards_what_it_found(self) -> None:
        _lab, test1, *_ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        task = asyncio.ensure_future(cancel_all_timers(test1))
        test1.timers.when(group_listing(), lambda: task.cancel() and None)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert test1.timers.alive() == []
        assert test1.timers.cleared == []

    @pytest.mark.asyncio
    async def test_cancel_all_signals_nothing_that_only_mentions_a_timers_tag(
        self, monkeypatch
    ) -> None:
        install_clock(monkeypatch)
        _lab, test1, *_ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        for proc in test1.timers.procs:
            proc.args = f"grep {proc.args}"
        with pytest.raises(LinkCommandFailedError, match="cannot tell that it is one"):
            await cancel_all_timers(test1)
        assert test1.timers.signals == []

    @pytest.mark.asyncio
    async def test_cancel_all_raises_for_a_timer_that_survives(self, monkeypatch) -> None:
        install_clock(monkeypatch)
        _lab, test1, *_ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.timers.deaf["KILL"] = {4242}
        with pytest.raises(LinkCommandFailedError, match="4242 on test1 survived"):
            await cancel_all_timers(test1)
        assert test1.timers.running() == [4242], "it was not left paused"

    @pytest.mark.asyncio
    async def test_cancel_all_on_an_unreachable_host_is_zero(self) -> None:
        _lab, test1, *_ = _bed()

        async def _boom(cmd: str, **_: object) -> CommandResult:
            raise ConnectionError("down")

        test1.exec = _boom  # type: ignore[method-assign]
        assert await cancel_all_timers(test1) == 0


class TestReadStates:
    @pytest.mark.asyncio
    async def test_states_report_per_direction_whole_params(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"]
        test2.qdisc_texts = [""]
        (state,) = await read_link_states(lab)
        assert state.impairable
        assert not state.unreachable
        a = state.by_direction[FlowDirection.A_TO_B]
        b = state.by_direction[FlowDirection.B_TO_A]
        assert a is not None
        assert a.whole == ImpairmentParams(delay_ms=50.0)
        assert a.scoped == {}
        assert not a.foreign
        assert b is not None
        assert b.whole is None
        assert b.scoped == {}
        assert not b.foreign

    @pytest.mark.asyncio
    async def test_states_report_scoped_selectors(self) -> None:
        from otto.link.manage import DirectionState
        from otto.link.params import Selector

        from .test_manage_impair import FILTER_SCOPED_ONE, QDISC_SCOPED_ONE

        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        test2.qdisc_texts = [""]
        (state,) = await read_link_states(lab)
        assert state.by_direction[FlowDirection.A_TO_B] == DirectionState(
            whole=None,
            scoped={Selector(port=5201, proto="tcp"): ImpairmentParams(delay_ms=200.0)},
            placement=Placement("test1", "eth1.100", FlowDirection.A_TO_B),
        )

    @pytest.mark.asyncio
    async def test_states_report_foreign_flag(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc htb 8001: root refcnt 2 r2q 10\n"]
        test2.qdisc_texts = [""]
        (state,) = await read_link_states(lab)
        a = state.by_direction[FlowDirection.A_TO_B]
        assert a is not None
        assert a.foreign
        assert a.whole is None
        assert a.scoped == {}

    @pytest.mark.asyncio
    async def test_unresolved_ends_are_unknown_with_a_reason_naming_each_end(self) -> None:
        """An end the route cannot place is unknown, not unimpairable and not clean.

        Each end carries its own sentence, so a user fixing `test1` is told
        about `test2` in the same listing."""
        bare = Link(a=LinkEndpoint(host="test1"), b=LinkEndpoint(host="test2"), name="bare")
        lab, *_ = _bed(link=bare)
        (state,) = await read_link_states(lab)
        assert state.impairable
        assert state.refusal is None
        assert state.by_direction == {}
        assert state.unresolved == {
            FlowDirection.A_TO_B: (
                "'test1' declares no interface and 'test2' has no address otto can route to; "
                "declare interfaces on 'test1'"
            ),
            FlowDirection.B_TO_A: (
                "'test2' declares no interface and 'test1' has no address otto can route to; "
                "declare interfaces on 'test2'"
            ),
        }

    @pytest.mark.asyncio
    async def test_live_refusal_is_reported_with_its_reason(self) -> None:
        """The other half of `refusal`, and the half a pure predicate CANNOT
        answer: an in-path link's placements come from the middlebox's live
        address table.

        Its own guard, because the structural short-circuit above now returns
        before the `try`, so without this the `except ValueError` branch is
        never entered by any test, and could return `refusal=None` (or raise)
        unnoticed.
        """
        lab, _, _, test3 = _bed(link=INPATH)
        # test3 no longer faces test2's subnet: no netdev to place b->a on.
        test3.addr_text = TEST3_ADDR.replace("10.10.202.13/24", "10.10.209.13/24")
        assert impairment_refusal(lab=lab, link=INPATH) is None, (
            "positive control: structurally fine"
        )

        (state,) = await read_link_states(lab)
        assert not state.impairable
        assert state.refusal is not None
        assert "test3" in state.refusal
        # ...and it really did take a live look to find that out.
        assert "ip -o addr show" in test3.commands

    @pytest.mark.asyncio
    async def test_list_reports_a_guarded_management_interface(self) -> None:
        """An impairment on the interface otto logs in through is listed with its guard.

        The read never asks what the interface must keep unimpaired: the exempt
        traffic comes from the guard read off the tree, so the row stays true
        whatever the lab says today.
        """
        mgmt = Link(
            a=LinkEndpoint(host="test1", interface="eth1", ip="10.10.200.11"),
            b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.202.12"),
            name="mgmt-edge",
        )
        lab, _, test2, _ = _bed(link=mgmt)
        guard = Guard(source_ports=frozenset({22}))
        imp = NetEmImpairer()
        test1 = LabKernelHost(id="test1", ip="10.10.200.11", addr_text=TEST1_ADDR)
        for command in [
            imp.guarded_root_command(netdev="eth1", shape="whole"),
            *imp.guard_filter_commands(netdev="eth1", guard=guard),
            imp.guarded_leaf_command(netdev="eth1", params=ImpairmentParams(delay_ms=50.0)),
        ]:
            await test1.run(command, sudo=True)
        lab.hosts["test1"] = test1
        test2.qdisc_texts = [""]

        (state,) = await read_link_states(lab)
        assert state.impairable
        assert state.refusal is None
        a_to_b = state.by_direction[FlowDirection.A_TO_B]
        assert a_to_b is not None
        assert a_to_b.whole == ImpairmentParams(delay_ms=50.0)
        assert a_to_b.exempt == guard.describe()
        b_to_a = state.by_direction[FlowDirection.B_TO_A]
        assert b_to_a is not None
        assert b_to_a.exempt == []
        assert [c for c in test1.commands if c.startswith("ip ")] == ["ip -o link show"]

    @pytest.mark.asyncio
    async def test_unreachable_host_direction_is_none(self) -> None:
        lab, test1, _, _ = _bed()

        async def _boom(cmd: str, **_: object) -> CommandResult:
            raise ConnectionError("down")

        test1.exec = _boom  # type: ignore[method-assign]
        (state,) = await read_link_states(lab)
        assert state.unreachable
        assert state.read_errors == {}

    @pytest.mark.asyncio
    async def test_reachable_host_with_a_failing_read_is_not_unreachable(self) -> None:
        """The headline read-path defect: one `except RuntimeError` covered both.

        A host that ANSWERS "tc: command not found" was reached. Reporting it
        under `unreachable` sends the operator to look at the network for a
        fault that is the host's own tooling, and the message tc gave was
        thrown away entirely. `read_error` carries it; `unreachable` stays
        False.
        """
        lab, test1, test2, _ = _bed()
        test1.fail_on = "tc qdisc show"
        test2.qdisc_texts = [""]
        (state,) = await read_link_states(lab)
        assert not state.unreachable
        assert state.read_failed
        message = state.read_errors[FlowDirection.A_TO_B]
        assert "test1" in message
        assert "tc qdisc show" in message
        assert state.by_direction[FlowDirection.A_TO_B] is None
        # ...and the healthy direction is still reported, not lost with it —
        # nor does it inherit a->b's failure message.
        assert state.by_direction[FlowDirection.B_TO_A] is not None
        assert FlowDirection.B_TO_A not in state.read_errors

    @pytest.mark.asyncio
    async def test_one_endpoint_down_and_the_other_broken_keeps_both_stories(self) -> None:
        """The shape a single link-wide read_error string could not express.

        test1's qdisc read never answers; test2's answers and fails. One
        field had to pick a story for both cells; per-direction keeps each
        cell its own.
        """
        lab, test1, test2, _ = _bed()
        _raise_on(test1, "tc qdisc show", ConnectionError("down"))
        test2.fail_on = "tc qdisc show"
        (state,) = await read_link_states(lab)
        assert state.unreachable  # test1, on a->b
        assert list(state.read_errors) == [FlowDirection.B_TO_A]  # test2
        assert "test2" in state.read_errors[FlowDirection.B_TO_A]

    @pytest.mark.asyncio
    async def test_a_bare_runtimeerror_from_the_host_stack_does_not_kill_the_scan(self) -> None:
        """`link list` NEVER dies (spec §9), and this module's two classes do
        not cover everything a read can raise.

        The host stack underneath raises RuntimeErrors that are not this
        module's two classes and that no ast-grep rule scopes — a dead session
        (`host/session.py`), a declared container that is not running
        (`ContainerNotRunningError`, `host/errors.py`), an unresolvable hop
        (`host/remote_host.py`). Narrowing the read arms to
        LinkHostUnreachableError/LinkCommandFailedError let those propagate
        straight out of read_link_states, and neither `otto link list` nor any
        other caller has a try. Filed as a read failure, since whether the
        host answered is exactly what such an error does not say.
        """
        lab, test1, test2, _ = _bed()
        _raise_on(test1, "tc qdisc show", RuntimeError("test1: session is not alive"))
        test2.qdisc_texts = [""]
        (state,) = await read_link_states(lab)  # must not raise
        assert state.read_failed
        assert "session is not alive" in state.read_errors[FlowDirection.A_TO_B]
        assert state.by_direction[FlowDirection.A_TO_B] is None
        assert not state.unreachable

    @pytest.mark.asyncio
    async def test_a_bare_runtimeerror_resolving_placements_does_not_kill_the_scan(self) -> None:
        """The same guarantee one level up, where the whole link has no shape.

        An in-path link's placements come from the middlebox's address table,
        read BEFORE any qdisc read, so the host stack's unnamed RuntimeErrors
        reach that call too. A host failing THERE takes the link's whole
        reading with it, which is why the outer arm needs the same width.
        """
        lab, _test1, _test2, test3 = _bed(link=INPATH)

        async def _dead_session(cmd: str, **_: object) -> CommandResult:
            raise RuntimeError("test3: session is not alive")

        test3.exec = _dead_session  # type: ignore[method-assign]
        (state,) = await read_link_states(lab)  # must not raise
        assert state.read_failed
        assert state.by_direction == {}
        # Neither direction has a shape, so both carry the same message: the
        # CLI dedupes by message rather than printing the sentence twice.
        assert set(state.read_errors) == set(BOTH_DIRECTIONS)


class TestScopedRepair:
    @pytest.mark.asyncio
    async def test_bare_repair_clears_scoped_tree_and_all_timers(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.timers.seed(timer_line(4243, LINK.id, "eth1.100", Selector(port=5201, proto="tcp")))
        test1.qdisc_texts = [QDISC_SCOPED_ONE, ""]
        test1.filter_texts = [FILTER_SCOPED_ONE, ""]
        test2.qdisc_texts = [""]
        report = await repair_link(lab, ident="edge")
        # A whole-link timer has nothing to clear on a scoped tree, so it goes first.
        assert test1.sudo_commands == [
            "kill -STOP -- -4242 -4243",
            "kill -KILL -- -4242",
            "tc qdisc del dev eth1.100 root",
            "kill -KILL -- -4243",
        ]
        assert report.timers_cancelled == 2

    @pytest.mark.asyncio
    async def test_selector_repair_clears_one_of_two(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_TWO, QDISC_SCOPED_ONE]
        test1.filter_texts = [FILTER_SCOPED_TWO, FILTER_SCOPED_ONE]
        test2.qdisc_texts = [""]
        report = await repair_link(lab, ident="edge", selector=Selector(port=53, proto="udp"))
        assert test1.sudo_commands == [
            "tc filter del dev eth1.100 parent 1: pref 251 protocol ip u32",
            "tc filter del dev eth1.100 parent 1: pref 1251 protocol ip u32",
            "tc qdisc del dev eth1.100 parent 1:5 handle 50:",
        ]
        assert [p.netdev for p in report.cleared] == ["eth1.100"]

    @pytest.mark.asyncio
    async def test_selector_repair_of_last_selector_deletes_root(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE, ""]
        test1.filter_texts = [FILTER_SCOPED_ONE, ""]
        test2.qdisc_texts = [""]
        await repair_link(lab, ident="edge", selector=Selector(port=5201, proto="tcp"))
        assert test1.sudo_commands == ["tc qdisc del dev eth1.100 root"]

    @pytest.mark.asyncio
    async def test_selector_repair_cancels_only_matching_v2_timer(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100", Selector(port=5201, proto="tcp")))
        test1.timers.seed(
            timer_line(4243, LINK.id, "eth1.100", Selector(port=53, proto="udp"), band=5)
        )
        # post-clear re-read: only 53/udp (band 5) remains
        qdisc_53_only = (
            "qdisc prio 1: root refcnt 2 bands 11 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
            "qdisc netem 50: parent 1:5 limit 1000 loss 5%\n"
        )
        filter_53_only = (
            "filter parent 1: protocol ip pref 251 u32 fh 802::800 flowid 1:5\n"
            "  match 00110000/00ff0000 at 8\n"
            "  match 00000035/0000ffff at 20\n"
            "filter parent 1: protocol ip pref 1251 u32 fh 803::800 flowid 1:5\n"
            "  match 00110000/00ff0000 at 8\n"
            "  match 00350000/ffff0000 at 20\n"
        )
        test1.qdisc_texts = [QDISC_SCOPED_TWO, qdisc_53_only]
        test1.filter_texts = [FILTER_SCOPED_TWO, filter_53_only]
        test2.qdisc_texts = [""]
        await repair_link(lab, ident="edge", selector=Selector(port=5201, proto="tcp"))
        assert test1.sudo_commands[0] == "kill -STOP -- -4242"
        assert test1.sudo_commands[-1] == "kill -KILL -- -4242"
        assert not any("4243" in c for c in test1.sudo_commands)

    @pytest.mark.asyncio
    async def test_selector_repair_against_whole_link_is_loud(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"]
        test2.qdisc_texts = [""]
        with pytest.raises(ValueError, match="repair it without --port"):
            await repair_link(lab, ident="edge", selector=Selector(port=5201, proto="tcp"))
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_selector_repair_absent_selector_clears_nothing(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [QDISC_SCOPED_ONE]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        test2.qdisc_texts = [""]
        report = await repair_link(lab, ident="edge", selector=Selector(port=9999, proto="tcp"))
        assert report.cleared == []
        assert not test1.sudo_commands

    @pytest.mark.asyncio
    async def test_selector_clear_that_does_not_take_raises(self) -> None:
        lab, test1, test2, _ = _bed()
        # single-element queues: state unchanged after the clear commands
        test1.qdisc_texts = [QDISC_SCOPED_ONE]
        test1.filter_texts = [FILTER_SCOPED_ONE]
        test2.qdisc_texts = [""]
        with pytest.raises(RuntimeError, match=r"repair failed on test1/eth1\.100"):
            await repair_link(lab, ident="edge", selector=Selector(port=5201, proto="tcp"))

    @pytest.mark.asyncio
    async def test_bare_repair_against_foreign_root_refuses(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc htb 8001: root refcnt 2 r2q 10\n"]
        test2.qdisc_texts = [""]
        # ValueError: the structural-refusal convention. `repair --all` skips
        # it (see TestRepairAll) — a foreign qdisc was never otto's to clear.
        with pytest.raises(ValueError, match="foreign qdisc otto did not create"):
            await repair_link(lab, ident="edge")
        assert not test1.sudo_commands


# ===========================================================================
# --dry-run: repair previews, and `list` gets a third state
# ===========================================================================


class TestDryRunRepairPlansWithoutContact:
    """`repair --dry-run` previews conditionally and reports nothing cleared.

    Before the short-circuit, the synthetic reply parsed as a CLEAN netdev, so
    every placement took `repair_link`'s `state.kind == "clean"` skip and the
    command reported `cleared (nothing to clear), timers cancelled 0` and
    exited 0 — three claims about a device it never contacted.
    """

    @pytest.mark.asyncio
    async def test_the_clears_are_conditional_and_nothing_is_reported_cleared(self) -> None:
        lab, test1, test2, _ = _bed()
        with active_context(dry_run=True):
            report = await repair_link(lab, ident="edge")

        assert report.plan is not None
        assert report.cleared == []
        assert report.timers_cancelled == 0
        assert test1.commands + test2.commands == [], "a dry run contacted a host"
        assert report.plan.would == [
            (
                "test1/eth1.100: tc qdisc del dev eth1.100 root "
                "(only if the netdev carries otto impairment)"
            ),
            "test1/eth1.100: cancel every live expire timer of this interface",
            (
                "test2/eth1.200: tc qdisc del dev eth1.200 root "
                "(only if the netdev carries otto impairment)"
            ),
            "test2/eth1.200: cancel every live expire timer of this interface",
        ]
        unchecked = " ".join(report.plan.unchecked)
        assert "timers cancelled 0" in unchecked, (
            "the count the CLI would otherwise print is exactly the claim that has to be "
            "disowned, so the plan names it"
        )

    @pytest.mark.asyncio
    async def test_a_real_repair_on_the_same_bed_still_clears_and_counts(self) -> None:
        """The control: the bed HAS something to clear and a timer to kill, so
        the assertions above are about suppression and not about an empty lab."""
        lab, test1, test2, _ = _bed()
        test1.timers.seed(timer_line(4242, LINK.id, "eth1.100"))
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n", ""]
        test2.qdisc_texts = [""]
        report = await repair_link(lab, ident="edge")
        assert [p.netdev for p in report.cleared] == ["eth1.100"]
        assert report.timers_cancelled == 1
        assert report.plan is None

    @pytest.mark.asyncio
    async def test_repair_all_files_previews_apart_from_repairs(self) -> None:
        """`repaired` counts links CLEARED AND VERIFIED GONE; a preview is neither.

        The sweep's summary line counts that list, so a preview filed there is
        the `repaired N link(s)` fabrication in a second shape.
        """
        lab, *_ = _bed()
        with active_context(dry_run=True):
            sweep = await repair_all(lab=lab)

        assert sweep.repaired == []
        assert sweep.failures == []
        assert [r.link_id for r in sweep.planned] == [LINK.id]
        assert sweep.planned[0].plan is not None

    @pytest.mark.asyncio
    async def test_a_structural_refusal_is_still_a_skip_under_a_dry_run(self) -> None:
        """Skips come from lab data, so a dry run is as entitled to them as a real run."""
        lab, *_ = _bed(link=LOCAL_LINK)
        with active_context(dry_run=True):
            sweep = await repair_all(lab=lab)

        assert sweep.planned == []
        assert len(sweep.skipped) == 1
        assert "local host as an endpoint" in sweep.skipped[0]
        # …and the sweep still knows it was a dry run. `planned` is empty here,
        # so anything derived from it cannot say so — see the CLI half in
        # `test_cli.py::…::test_a_sweep_that_previews_nothing_still_says_it_was_dry`.
        assert sweep.dry_run is True

    @pytest.mark.asyncio
    async def test_a_real_sweep_of_the_same_lab_is_not_marked_dry(self) -> None:
        """The control for the flag: `dry_run` is read from the run, not defaulted on."""
        lab, *_ = _bed(link=LOCAL_LINK)
        sweep = await repair_all(lab=lab)

        assert sweep.dry_run is False
        assert len(sweep.skipped) == 1


class TestDryRunListReportsNotMeasured:
    """`list --dry-run` says "nothing was asked", not "clean", "?" or "!".

    Reporting a dry run as CLEAN was the dangerous one: it is the only wrong
    answer indistinguishable from a real one. Reporting it as `unreachable`
    sends the operator to the network and as `read_errors` to the host's `tc`,
    both by the same argument that split those two in the first place.
    """

    @pytest.mark.asyncio
    async def test_nothing_is_reported_clean_unreachable_or_read_failed(self) -> None:
        lab, test1, test2, _ = _bed()
        with active_context(dry_run=True):
            (state,) = await read_link_states(lab)

        assert state.not_measured is True
        assert state.by_direction == {}, (
            "a per-direction shape here is a parsed answer, and the only thing there was "
            "to parse is a banner"
        )
        assert state.unreachable is False
        assert state.read_errors == {}
        assert state.read_failed is False
        assert state.impairable is True, (
            "the STRUCTURAL predicate is pure and did answer; what it does not cover is "
            "the live refusals, which is what not_measured warns about"
        )
        assert test1.commands + test2.commands == []

    @pytest.mark.asyncio
    async def test_the_same_bed_read_for_real_reports_the_impairment(self) -> None:
        """The control. Without it, `not_measured` could be reported by a
        `read_link_state` that had simply stopped reading anything."""
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = ["qdisc netem 8001: root refcnt 2 limit 1000 delay 20ms\n"]
        test2.qdisc_texts = [""]
        (state,) = await read_link_states(lab)

        assert state.not_measured is False
        assert state.by_direction[FlowDirection.A_TO_B].whole == ImpairmentParams(delay_ms=20.0)

    @pytest.mark.asyncio
    async def test_an_unnamed_end_under_a_dry_run_is_not_measured(self) -> None:
        """An end placed by route needs a lookup, which a dry run does not run."""
        bare = Link(
            a=LinkEndpoint(host="test1", ip="10.10.201.11"),
            b=LinkEndpoint(host="test2", ip="10.10.202.12"),
            name="bare-edge",
        )
        lab, test1, test2, _ = _bed(link=bare)
        with active_context(dry_run=True):
            (state,) = await read_link_states(lab)

        assert state.impairable is True
        assert state.refusal is None
        assert state.not_measured is True
        assert test1.commands + test2.commands == []

    @pytest.mark.asyncio
    async def test_the_never_raise_promise_survives_the_new_error(self) -> None:
        """`LinkNotMeasuredError` subclasses `RuntimeError` so the existing arms
        would have caught it anyway; the point of its own arm is the BUCKET.

        A class outside that hierarchy would escape all three arms and break
        `read_link_states`'s per-link never-raise promise, which is asserted
        here by the call above returning at all rather than by inspection.
        """
        assert issubclass(LinkNotMeasuredError, RuntimeError)
        lab, *_ = _bed(link=INPATH)
        with active_context(dry_run=True):
            (state,) = await read_link_states(lab)
        assert state.not_measured is True

    @pytest.mark.asyncio
    async def test_a_backstop_raise_inside_the_read_loop_is_not_filed_as_a_read_failure(
        self,
    ) -> None:
        """The INNER arm, reached by an endpoint link under a dry run.

        An endpoint link's placements resolve from lab data alone, so the
        first host contact of a dry run is the qdisc read inside the loop, and
        the real backstop raises there under the real `read_site`. Nothing is
        faked.

        The arm can be shown red (delete the `except LinkNotMeasuredError:
        raise` and this goes to `read_errors`, rendering `!` cells and "host
        reachable, read command failed", both false), so it is a guard that
        CAN fail.
        """
        lab, test1, test2, _ = _bed()
        with active_context(dry_run=True):
            (state,) = await read_link_states(lab)

        assert state.not_measured is True
        assert state.read_errors == {}
        assert state.read_failed is False
        assert state.unreachable is False
        assert test1.commands + test2.commands == []


class TestRangeRepair:
    @pytest.mark.asyncio
    async def test_repair_link_clears_an_exact_range_selector(self) -> None:
        sel = Selector(port=5000, proto="tcp", end=5010, side="dst")
        tree = render_scoped_tree({sel: (4, ImpairmentParams(delay_ms=50.0))})
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = [tree.qdisc, ""], [tree.filters, ""]
        report = await repair_link(lab, ident="edge", selector=sel)
        assert test1.sudo_commands == ["tc qdisc del dev eth1.100 root"]
        assert [p.host_id for p in report.cleared] == ["test1"]

    @pytest.mark.asyncio
    async def test_repair_inside_a_wider_range_carves_nothing(self) -> None:
        tree = render_scoped_tree(
            {Selector(port=5200, end=5220): (4, ImpairmentParams(delay_ms=50.0))}
        )
        lab, test1, _, _ = _bed()
        test1.qdisc_texts, test1.filter_texts = [tree.qdisc], [tree.filters]
        report = await repair_link(lab, ident="edge", selector=Selector(port=5205))
        assert test1.sudo_commands == []
        assert report.cleared == []


def test_a_clean_direction_equals_the_default_wherever_it_was_read() -> None:
    """The read location takes no part in equality, so a clean check stays one comparison."""
    from otto.link import FlowDirection
    from otto.link.manage import DirectionState
    from otto.link.placement import Placement

    where = Placement(host_id="h1", netdev="eth0", direction=FlowDirection.A_TO_B)
    assert DirectionState(placement=where) == DirectionState()


# ===========================================================================
# A link end with no interface: repaired where the route points now
# ===========================================================================

WHOLE_MARKED = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
WHOLE_LEGACY = "qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms\n"
FOREIGN = "qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 32Kb lat 50ms\n"

BARE = Link(
    a=LinkEndpoint(host="test1", ip="10.10.210.11"),
    b=LinkEndpoint(host="test2", ip="10.10.210.12"),
    name="bare",
)
HALF = Link(
    a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
    b=LinkEndpoint(host="test2", ip="10.10.210.12"),
    name="half",
)


class _Netdevs(LabKernelHost):
    """A kernel-model host with several netdevs, each with its own ``tc qdisc show`` text.

    Like a real one it fails a read of a netdev it does not have, and the
    delete of a root that is not there.
    """

    def __init__(self, host_id: str, ip: str, routes: dict[str, str], qdiscs: dict[str, str]):
        super().__init__(id=host_id, ip=ip, routes=routes)
        self.qdiscs = dict(qdiscs)
        self.filters: dict[str, str] = {}
        self.broken: set[str] = set()
        """Netdevs whose ``tc qdisc show`` fails."""
        self.link_text = LINK_LO + "".join(
            link_line(i, dev) for i, dev in enumerate(qdiscs, start=2)
        )

    async def exec(self, cmd: str, timeout: float | None = None, **kw: object) -> CommandResult:
        if cmd == ALL_QDISCS_COMMAND:
            self.commands.append(cmd)
            clean = "qdisc noqueue 0: root refcnt 2 \n"
            return self._ok(
                cmd, "".join(with_device(text or clean, dev) for dev, text in self.qdiscs.items())
            )
        if cmd.startswith("tc qdisc show dev "):
            self.commands.append(cmd)
            dev = device_of(cmd)
            if dev in self.broken:
                return CommandResult(status=Status.Failed, output="", command=cmd, msg="tc broke")
            return self._ok(cmd, self.qdiscs[dev]) if dev in self.qdiscs else self._gone(cmd)
        if cmd.startswith("tc filter show"):
            self.commands.append(cmd)
            dev = device_of(cmd)
            found = dev in self.qdiscs
            return self._ok(cmd, self.filters.get(dev, "")) if found else self._gone(cmd)
        return await super().exec(cmd, timeout, **kw)

    async def run(self, cmd: str, sudo: bool = False, **kw: object) -> Results:
        self.commands.append(cmd)
        if sudo:
            self.sudo_commands.append(cmd)
        if cmd.startswith("tc qdisc del dev "):
            dev = device_of(cmd)
            if not self.qdiscs.get(dev):
                return Results.collect(items=[self._gone(cmd)])
            self.qdiscs[dev] = ""
        return Results.collect(items=[self._ok(cmd)])

    @staticmethod
    def _gone(cmd: str) -> CommandResult:
        return CommandResult(
            status=Status.Failed, output="Cannot find device", command=cmd, retcode=1
        )


def _two(link: Link, *, routes1=None, routes2=None, q1=None, q2=None):
    lab, *_ = _bed(link=link)
    test1 = _Netdevs("test1", "10.10.200.11", routes1 or {}, q1 or {"eth2": ""})
    test2 = _Netdevs("test2", "10.10.200.12", routes2 or {}, q2 or {"eth2": ""})
    lab.hosts["test1"] = test1
    lab.hosts["test2"] = test2
    return lab, test1, test2


_STOCK = NetEmImpairer()


def _own_impairer(*hosts: LabKernelHost, **said: object) -> None:
    """Give *hosts* a project's own impairer: the stock one's trees, and only *said* of itself."""

    def delegate(name: str) -> object:
        return lambda _self, *args, **kw: getattr(_STOCK, name)(*args, **kw)

    names = [n for n, member in vars(NetEmImpairer).items() if callable(member) and n[0] != "_"]
    body = {
        "host_families": NetEmImpairer.host_families,
        "own_roots": NetEmImpairer.own_roots,
        "own_leaf": NetEmImpairer.own_leaf,
        **{name: delegate(name) for name in names},
        **said,
    }
    register_impairer("project", type("Project", (LinkImpairer,), body), overwrite=True)
    for host in hosts:
        host.impairer = "project"


class TestAProjectsOwnImpairer:
    """Its trees are looked for by their mark only when it says that they can be."""

    OWN = MappingProxyType(
        {
            "supports_selectors": True,
            "supports_ingress": True,
            "scoped_read_commands": lambda _self, *, netdev: [
                f"tc qdisc show dev {netdev}",
                f"tc filter show dev {netdev} parent 2:",
            ],
        }
    )

    @staticmethod
    def _moved(eth2: str = WHOLE_MARKED):
        """*eth2* was impaired, then the route moved to eth3."""
        return _two(
            BARE,
            routes1={"10.10.210.12": "eth3"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": eth2, "eth3": ""},
        )

    @pytest.mark.asyncio
    async def test_a_backend_that_did_not_opt_in_is_read_with_its_own_commands_and_not_swept(
        self, monkeypatch
    ) -> None:
        lab, test1, test2 = self._moved()
        _own_impairer(test1, test2, **self.OWN)
        states = await read_link_states(lab)
        test1.commands.clear()
        (found,) = await unaccounted_sites(lab, states)
        assert test1.commands == [
            "tc qdisc show dev eth2",
            "tc filter show dev eth2 parent 2:",
        ], "its own commands, and no look at the whole host"
        assert (found.netdev, found.kind, found.dirty) == ("eth2", "whole", False)
        assert found.describe() == (
            "test1/eth2 holds an impairment of otto's that no link places there: clear it with "
            "'sudo tc qdisc del dev eth2 root' on test1, or declare interfaces on the link's hosts"
        )
        whole = property(lambda _ctx: SimpleNamespace(lab=lab))
        monkeypatch.setattr(OttoContext, "unscoped", whole, raising=False)
        rows = {item.name: item.state for item in await _impairment_items(OttoContext(lab=lab))}
        assert rows["test1/eth2"] is Cleanliness.UNKNOWN, "cleanup does not clear it"
        report = await repair_all(lab=lab)
        assert (report.failures, report.skipped, report.interfaces) == ([], [], [])
        assert test1.qdiscs["eth2"] == WHOLE_MARKED

    @pytest.mark.asyncio
    async def test_its_clean_routed_host_and_one_that_refuses_its_devices(self) -> None:
        lab, test1, test2 = self._moved(eth2="")
        _own_impairer(test1, test2, **self.OWN)
        states = not_listed(await read_link_states(lab))
        assert await unaccounted_sites(lab, states) == []
        exec_ = test1.exec

        async def refuses(cmd: str, **kw: object) -> CommandResult:
            if cmd == "ip -o link show":
                return CommandResult(status=Status.Failed, output="no", command=cmd, retcode=1)
            return await exec_(cmd, **kw)

        test1.exec = refuses  # type: ignore[method-assign]
        (unread,) = await unaccounted_sites(lab, states)
        assert (unread.host_id, unread.netdev, unread.kind) == ("test1", "", "unread")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("supports", [True, False])
    async def test_a_custom_backend_that_opted_in_is_scanned_and_swept(
        self, supports: bool
    ) -> None:
        """What it can build beside a whole impairment makes no difference."""
        lab, test1, test2 = self._moved()
        test1.qdiscs["eth3"] = WHOLE_LEGACY
        judged: list[str] = []

        def strict(_self: object, *, qdisc_output: str, filter_output: str) -> object:
            judged.append(qdisc_output)
            return _STOCK.parse_scoped(qdisc_output=qdisc_output, filter_output=filter_output)

        def lenient(_self: object, _output: str) -> None:
            raise AssertionError("it takes a root without otto's mark for otto's")

        _own_impairer(
            test1,
            test2,
            supports_host_scan=True,
            supports_selectors=supports,
            supports_guard=supports,
            parse_scoped=strict,
            parse_read=lenient,
        )
        (found,) = await unaccounted_sites(lab, [])
        assert (found.netdev, found.dirty) == ("eth2", True)
        lab.links.clear()
        judged.clear()
        report = await repair_all(lab=lab)
        # Found, settled, read once more right before the clear, and verified.
        assert judged == [WHOLE_MARKED] * 3 + [""]
        assert (report.failures, report.skipped) == ([], [])
        assert report.interfaces == ["test1/eth2"]
        assert test1.qdiscs == {"eth2": "", "eth3": WHOLE_LEGACY}


class TestUnnamedEndRepair:
    @pytest.mark.asyncio
    async def test_resolved_end_clears_on_route_netdev(self) -> None:
        lab, test1, test2 = _two(
            BARE,
            routes1={"10.10.210.12": "eth2"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_MARKED},
            q2={"eth2": ""},
        )
        report = await repair_link(lab, ident="bare")
        assert [p.describe() for p in report.cleared] == ["test1/eth2 (resolved)"]
        assert "tc qdisc del dev eth2 root" in test1.sudo_commands
        assert report.unresolved == []
        assert report.unreachable == []
        assert test2.sudo_commands == []

    @pytest.mark.asyncio
    async def test_lookup_failure_reports_unresolved_and_other_end_clears(self) -> None:
        lab, _test1, test2 = _two(HALF, q1={"eth1.100": WHOLE_MARKED})
        report = await repair_link(lab, ident="half")
        assert [p.describe() for p in report.cleared] == ["test1/eth1.100"]
        assert report.unresolved == [
            (
                "'test2' declares no interface and 'ip route get 10.10.201.11' gave no device "
                "there; declare interfaces on 'test2'"
            )
        ]
        assert test2.sudo_commands == []

    @pytest.mark.asyncio
    async def test_one_end_unreachable_other_still_cleared(self) -> None:
        lab, _test1, test2 = _two(HALF, q1={"eth1.100": WHOLE_MARKED})
        _raise_on(test2, "ip route get", ConnectionError("down"))
        report = await repair_link(lab, ident="half")
        assert [p.describe() for p in report.cleared] == ["test1/eth1.100"]
        assert len(report.unreachable) == 1
        assert report.unreachable[0].startswith("test2: host 'test2' unreachable")
        assert report.unresolved == []

    @pytest.mark.asyncio
    async def test_repair_all_counts_an_unresolved_end_as_not_repaired(self) -> None:
        lab, *_ = _two(HALF, q1={"eth1.100": WHOLE_MARKED})
        sweep = await repair_all(lab=lab)
        assert sweep.repaired == []
        (failure,) = sweep.failures
        assert failure.startswith("half: 'test2' declares no interface")

    @pytest.mark.asyncio
    async def test_repair_all_counts_an_unreachable_lookup_as_not_repaired(self) -> None:
        lab, _, test2 = _two(HALF, q1={"eth1.100": WHOLE_MARKED})
        _raise_on(test2, "ip route get", ConnectionError("down"))
        sweep = await repair_all(lab=lab)
        assert sweep.repaired == []
        (failure,) = sweep.failures
        assert failure.startswith("half: test2: host 'test2' unreachable")

    @pytest.mark.asyncio
    async def test_a_refusal_at_one_end_does_not_hide_that_the_other_did_not_answer(self) -> None:
        lab, _, test2 = _two(HALF, q1={"eth1.100": "qdisc htb 1: root refcnt 2 r2q 10\n"})
        _raise_on(test2, "ip route get", ConnectionError("down"))
        with pytest.raises(LinkHostUnreachableError, match=r"test2: host .* foreign qdisc"):
            await repair_link(lab, ident="half")
        sweep = await repair_all(lab=lab)
        assert sweep.skipped == []
        (failure,) = sweep.failures
        assert "test2: host 'test2' unreachable" in failure
        assert "foreign qdisc" in failure

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lost", [False, True], ids=["no route", "session died"])
    async def test_a_refusal_does_not_hide_a_lookup_that_named_no_netdev(self, lost: bool) -> None:
        lab, _, test2 = _two(HALF, q1={"eth1.100": "qdisc htb 1: root refcnt 2 r2q 10\n"})
        if lost:
            original = test2.exec

            async def dies(cmd: str, **kw: object) -> CommandResult:
                if "ip route get" in cmd:
                    said = "Session died unexpectedly (EOF)"
                    return CommandResult(status=Status.Error, output=said, command=cmd, retcode=-1)
                return await original(cmd, **kw)

            test2.exec = dies  # type: ignore[method-assign]
        sweep = await repair_all(lab=lab)
        assert sweep.failures == [], "neither end failed: otto declined both"
        (skipped,) = sweep.skipped
        assert "'test2' declares no interface" in skipped
        assert "foreign qdisc" in skipped

    @pytest.mark.asyncio
    async def test_a_repair_sends_one_lookup_per_end(self) -> None:
        lab, test1, test2 = _two(
            BARE, routes1={"10.10.210.12": "eth2"}, routes2={"10.10.210.11": "eth2"}
        )
        await repair_link(lab, ident="bare")
        assert test1.commands.count("ip route get 10.10.210.12") == 1
        assert test2.commands.count("ip route get 10.10.210.11") == 1
        for host in (test1, test2):
            assert [c for c in host.commands if c.startswith("ip -o")] == ["ip -o link show"]

    @pytest.mark.asyncio
    async def test_dry_run_repair_lists_unnamed_end_as_not_checked(self) -> None:
        lab, test1, test2 = _two(HALF)
        with active_context(dry_run=True):
            report = await repair_link(lab, ident="half")
        assert report.plan is not None
        assert report.plan.would[2:] == [
            (
                "test2/<route netdev>: tc qdisc del dev '<route netdev>' root "
                "(only if the netdev carries otto impairment)"
            ),
            "test2/<route netdev>: cancel every live expire timer of this interface",
        ]
        assert report.plan.unchecked[0] == (
            "b->a on test2: interface not checked: it is resolved from "
            "'ip route get 10.10.201.11' on the host, which a dry run does not run"
        )
        assert test1.commands + test2.commands == []

    @pytest.mark.asyncio
    async def test_moved_route_leaves_old_site_and_listing_reports_it(self) -> None:
        """Impaired on eth2, then the route moved to eth3. Repair clears eth3; list names eth2."""
        lab, test1, _ = _two(
            BARE,
            routes1={"10.10.210.12": "eth3"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_MARKED, "eth3": ""},
        )
        report = await repair_link(lab, ident="bare")
        assert report.cleared == []
        assert test1.qdiscs["eth2"] == WHOLE_MARKED

        states = await read_link_states(lab)
        (orphan,) = await unaccounted_sites(lab, states)
        assert orphan == UnaccountedSite(host_id="test1", netdev="eth2", kind="whole")
        assert orphan.describe() == (
            "test1/eth2 holds an impairment of otto's that no link places there: clear it "
            "with 'otto link repair --all'"
        )

    @pytest.mark.asyncio
    async def test_an_unresolved_claim_says_the_tree_may_belong_to_it(self) -> None:
        lab, *_ = _two(
            BARE,
            routes1={},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_MARKED},
        )
        states = await read_link_states(lab)
        (site,) = await unaccounted_sites(lab, states)
        assert site.may_belong_to == ["bare"]
        assert site.describe() == (
            "test1/eth2 holds an impairment of otto's that may belong to 'bare', whose route "
            "otto could not resolve: clear it with 'otto link repair --all'"
        )

    @pytest.mark.asyncio
    async def test_legacy_and_foreign_roots_are_never_reported(self) -> None:
        lab, *_ = _two(
            BARE,
            routes1={"10.10.210.12": "eth3"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_LEGACY, "eth3": "", "eth4": FOREIGN},
        )
        states = await read_link_states(lab)
        assert await unaccounted_sites(lab, states) == []

    @pytest.mark.asyncio
    async def test_a_lab_of_named_ends_asks_each_host_for_its_devices_and_qdiscs(self) -> None:
        """What otto made shows whose it is, so one listing of each finds it all."""
        lab, *hosts = _bed()
        states = await read_link_states(lab)
        for host in hosts:
            host.commands.clear()
        assert await unaccounted_sites(lab, states) == []
        assert [host.commands for host in hosts] == [
            ["tc qdisc show"],
            ["tc qdisc show"],
            ["ip -o link show", "tc qdisc show"],  # no link places on it
        ]

    @pytest.mark.asyncio
    async def test_a_listing_reads_each_host_once(self) -> None:
        """One link list, one ``ip -o link show`` per host: no second one for an unnamed end."""
        lab, test1, test2 = _two(
            BARE,
            routes1={"10.10.210.12": "eth2"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": "", "eth3": ""},
        )
        states = await read_link_states(lab)
        await unaccounted_sites(lab, states)
        assert test1.commands.count("ip -o link show") == 1
        assert test1.commands.count("ip route get 10.10.210.12") == 1
        # eth2 was read once by the listing, and one look at all shows that eth3 is clean.
        assert test1.commands.count("tc qdisc show dev eth2") == 1
        assert test1.commands.count("tc qdisc show") == 1
        assert test1.commands.count("tc qdisc show dev eth3") == 0
        assert test2.commands.count("ip -o link show") == 1

    @pytest.mark.asyncio
    async def test_a_dry_run_reads_no_orphans(self) -> None:
        lab, test1, test2 = _two(BARE)
        with active_context(dry_run=True):
            states = await read_link_states(lab)
            assert await unaccounted_sites(lab, states) == []
        assert test1.commands + test2.commands == []

    @pytest.mark.asyncio
    async def test_resolved_direction_state_carries_the_mark(self) -> None:
        lab, *_ = _two(
            BARE,
            routes1={"10.10.210.12": "eth2"},
            routes2={"10.10.210.11": "eth2"},
            q1={"eth2": WHOLE_MARKED},
        )
        (state,) = await read_link_states(lab)
        a = state.by_direction[FlowDirection.A_TO_B]
        assert a is not None
        assert a.placement is not None
        assert a.placement.describe() == "test1/eth2 (resolved)"
        assert a.whole == ImpairmentParams(delay_ms=50.0)


IMPAIRED_TEXT = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"


class TestEveryEndIsAttempted:
    """A clear that fails on one end never stops the other end's clear."""

    @staticmethod
    def _second_end_impaired():
        lab, test1, test2, _ = _bed()
        test2.qdisc_texts = [IMPAIRED_TEXT, ""]
        return lab, test1, test2

    @pytest.mark.asyncio
    async def test_a_timer_scan_error_on_the_first_end_still_clears_the_second(self) -> None:
        lab, test1, test2 = self._second_end_impaired()
        test1.fail_on = "ps -ww"
        with pytest.raises(LinkCommandFailedError):
            await repair_link(lab, ident="edge")
        assert "tc qdisc del dev eth1.200 root" in test2.sudo_commands

    @pytest.mark.asyncio
    async def test_a_foreign_root_on_the_first_end_still_clears_the_second(self) -> None:
        lab, test1, test2 = self._second_end_impaired()
        test1.qdisc_texts = ["qdisc tbf 8002: root refcnt 2 rate 1Mbit burst 32Kb lat 50ms\n"]
        with pytest.raises(ValueError, match="foreign"):
            await repair_link(lab, ident="edge")
        assert "tc qdisc del dev eth1.200 root" in test2.sudo_commands

    @pytest.mark.asyncio
    async def test_a_failed_verification_on_the_first_end_still_clears_the_second(self) -> None:
        lab, test1, test2 = self._second_end_impaired()
        test1.qdisc_texts = [IMPAIRED_TEXT]
        with pytest.raises(LinkCommandFailedError, match="impairment still present"):
            await repair_link(lab, ident="edge")
        assert "tc qdisc del dev eth1.200 root" in test2.sudo_commands

    @pytest.mark.asyncio
    async def test_two_failures_raise_the_first_naming_the_second(self) -> None:
        lab, test1, test2, _ = _bed()
        test1.qdisc_texts = [IMPAIRED_TEXT]
        test2.qdisc_texts = [IMPAIRED_TEXT]
        with pytest.raises(LinkCommandFailedError) as failed:
            await repair_link(lab, ident="edge")
        assert str(failed.value) == (
            "repair failed on test1/eth1.100: impairment still present; also: "
            "repair failed on test2/eth1.200: impairment still present"
        )


def _guarded_tree() -> tuple[str, str]:
    """A guarded whole tree, as ``tc qdisc show`` and ``tc filter show`` read it back."""
    from ._tc_render import apply_tc, filter_show_text

    imp = NetEmImpairer()
    guard = Guard(source_ports=frozenset({22}))
    filters: list[str] = []
    qdisc = ""
    for cmd in [
        imp.guarded_root_command(netdev="eth6", shape="whole"),
        *imp.guard_filter_commands(netdev="eth6", guard=guard),
        imp.guarded_leaf_command(netdev="eth6", params=ImpairmentParams(delay_ms=50.0)),
    ]:
        qdisc = apply_tc(qdisc, filters, cmd)
    return qdisc, filter_show_text(filters)


EXTRA_DEV = link_line(9, "eth7")


class TestUnaccountedClaims:
    """The claims come from every placement the lab's links resolve to."""

    @staticmethod
    def _bed():
        from .test_manage_impair import FakeHost

        unnamed = Link(
            a=LinkEndpoint(host="test3", ip="10.10.210.13"),
            b=LinkEndpoint(host="test2", ip="10.10.210.12"),
            name="unnamed",
        )
        inpath = Link(
            a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.203.11"),
            b=LinkEndpoint(host="test2", interface="eth1.200", ip="10.10.204.12"),
            name="inpath",
            impair="test3",
        )
        half_flagged = Link(
            a=LinkEndpoint(host="test3", interface="eth5", ip="10.10.205.13"),
            b=LinkEndpoint(host="test4", interface="eth0", ip="10.10.205.14"),
            name="half-flagged",
        )
        lab, *_ = _two(unnamed, routes2={"10.10.210.13": "eth2"})
        test3 = _Netdevs(
            "test3",
            "10.10.200.13",
            {"10.10.210.12": "eth2"},
            {"eth2": "", "eth3": WHOLE_MARKED, "eth4": "", "eth5": WHOLE_MARKED, "eth6": ""},
        )
        test3.addr_text = (
            "4: eth3    inet 10.10.203.13/24 scope global eth3\\  x\n"
            "5: eth4    inet 10.10.204.13/24 scope global eth4\\  x\n"
        )
        lab.hosts["test3"] = test3
        lab.hosts["test4"] = FakeHost(id="test4", ip="10.10.200.14", netem_capable=False)
        lab.links = [unnamed, inpath, half_flagged]
        return lab, test3

    @pytest.mark.asyncio
    async def test_in_path_and_half_flagged_named_ends_are_claimed(self) -> None:
        lab, _ = self._bed()
        states = await read_link_states(lab)
        assert await unaccounted_sites(lab, states) == []

    @pytest.mark.asyncio
    async def test_the_loaded_end_of_a_refused_link_is_claimed_after_it_was_found(self) -> None:
        """No row shows where such a link is placed, and its repair clears that end."""
        lab, test3 = self._bed()
        refused = Link(
            a=LinkEndpoint(host="test3", interface="eth6", ip="10.10.206.13"),
            b=LinkEndpoint(host="elsewhere", interface="eth0", ip="10.10.206.15"),
            name="refused",
        )
        lab.links.append(refused)
        test3.qdiscs["eth6"] = WHOLE_MARKED
        states = await read_link_states(lab)
        assert [s.resolved for s in states if not s.impairable] == [None], "the premise"
        test3.commands.clear()
        assert await unaccounted_sites(lab, states) == []
        assert "tc qdisc show dev eth6" in test3.commands, "the premise: it was a candidate"
        lab.links.remove(refused)
        (found,) = await unaccounted_sites(lab, await read_link_states(lab))
        assert found.where == "test3/eth6"

    @pytest.mark.asyncio
    async def test_a_name_the_shell_would_expand_is_read_and_cleared(self) -> None:
        lab, test3 = self._bed()
        test3.qdiscs["data[1]"] = WHOLE_MARKED
        report = await repair_all(lab=lab)
        assert (report.failures, report.interfaces) == ([], ["test3/data[1]"])
        assert test3.qdiscs["data[1]"] == ""

    @pytest.mark.asyncio
    async def test_the_sweep_lets_each_link_clear_its_own_and_reads_none_twice(self) -> None:
        lab, test3 = self._bed()
        report = await repair_all(lab=lab)
        assert (report.failures, report.interfaces) == ([], [])
        assert (test3.qdiscs["eth3"], test3.qdiscs["eth5"]) == ("", "")
        scanned = test3.commands[test3.commands.index(ALL_QDISCS_COMMAND) :]
        assert scanned == [ALL_QDISCS_COMMAND]

    @pytest.mark.asyncio
    async def test_guarded_and_scoped_orphans_are_reported(self) -> None:
        from ._tc_render import render_scoped_tree

        lab, test3 = self._bed()
        test3.qdiscs["eth6"], test3.filters["eth6"] = _guarded_tree()
        scoped = render_scoped_tree({Selector(port=5201): (4, ImpairmentParams(delay_ms=9.0))})
        test3.qdiscs["eth7"], test3.filters["eth7"] = scoped.qdisc, scoped.filters
        test3.link_text += EXTRA_DEV
        states = await read_link_states(lab)
        found = await unaccounted_sites(lab, states)
        assert [(s.host_id, s.netdev, s.kind) for s in found] == [
            ("test3", "eth6", "whole"),
            ("test3", "eth7", "scoped"),
        ]

    @pytest.mark.asyncio
    async def test_a_legacy_root_is_never_reported(self) -> None:
        lab, test3 = self._bed()
        test3.qdiscs["eth6"] = WHOLE_LEGACY
        states = await read_link_states(lab)
        assert await unaccounted_sites(lab, states) == []

    @pytest.mark.asyncio
    async def test_a_failed_read_keeps_the_others_and_says_the_host_is_incomplete(self) -> None:
        lab, test3 = self._bed()
        test3.broken = {"eth6"}
        test3.qdiscs["eth6"] = test3.qdiscs["eth7"] = WHOLE_MARKED
        test3.link_text += EXTRA_DEV
        states = await read_link_states(lab)
        found = await unaccounted_sites(lab, states)
        assert [(s.netdev, s.kind) for s in found] == [("eth7", "whole"), ("eth6", "unread")]
        assert (
            found[1]
            .describe()
            .startswith("test3 could not be fully read for impairments no link places (eth6): ")
        )

    @pytest.mark.asyncio
    async def test_a_failed_netdev_listing_is_one_unread_item(self) -> None:
        lab, test3 = self._bed()
        _raise_on(test3, "ip -o link show", ConnectionError("down"))
        states = await read_link_states(lab)
        found = await unaccounted_sites(lab, states)
        assert [(s.host_id, s.netdev, s.kind) for s in found] == [("test3", "", "unread")]
        assert (
            found[0]
            .describe()
            .startswith(
                "test3 could not be fully read for impairments no link places: host 'test3'"
            )
        )
