"""An impairment's expire timer while ``impair`` and ``repair`` change that impairment.

Both ends of the link are hosts whose tc reads come from the kernel model of
``_tc_render`` and whose timers are the processes of ``_timer_host``: a
timer's clear changes the same tree otto changes, one command at a time. A
test names the host command before or after which the timer comes due, or otto
is interrupted. No test waits.

In the port-scoped cases a second selector, with a timer of its own, shares
each interface. It has to come out of every test untouched and unsignalled.
"""

import asyncio
import itertools
from collections.abc import Callable
from dataclasses import dataclass

import pytest

from otto.host.daemon import group_listing
from otto.link import sitecore
from otto.link.hostio import LinkCommandFailedError, LinkHostUnreachableError
from otto.link.manage import impair_link, launch_timer, repair_all, repair_link
from otto.link.model import Link, LinkEndpoint, Way
from otto.link.netem import NetEmImpairer
from otto.link.params import Guard, ImpairmentParams, ScopedState, Selector
from otto.link.receive import ALL_QDISCS_COMMAND
from otto.link.roots import Ownership
from otto.link.sentinel import timer_sentinel
from otto.link.site import Site, SiteOwner, repair_line
from otto.link.sitecore import (
    ClearOutcome,
    SiteChange,
    TimerFate,
    UnfinishedCleanupError,
    clear_of,
    clear_site,
    footprints,
    impair_site,
    read_tree,
    timer_fate,
)
from otto.link.timers import HeldTimer, pause_timers
from otto.result import CommandResult
from otto.utils import Status

from ._link_shared import _warnings
from ._tc_render import ROOT_LINE, KernelHost, LabKernelHost, apply_tc, filter_show_text, tree_state
from ._timer_host import catch_force_exit_hooks, clear_steps, install_clock, stops, timer_line
from .test_manage_impair import INPATH, LINK, TEST1_ADDR, TEST2_ADDR, FakeLab

imp = NetEmImpairer()
DEVS = {"test1": "eth1.100", "test2": "eth1.200"}
D50 = ImpairmentParams(delay_ms=50.0)
L5 = ImpairmentParams(loss_pct=5.0)
BOTH = L5.merged_over(base=D50)
NOTHING = ImpairmentParams(delay_ms=0.0)
PORT = Selector(port=5201, proto="tcp")
SIBLING = Selector(port=53, proto="udp")
WIDE = Selector(port=5200, proto="tcp", end=5202, side="dst")
NARROW = Selector(port=5200, proto="tcp", end=5201, side="dst")
SIBLING_PARAMS = ImpairmentParams(delay_ms=7.0)
FOREIGN = "qdisc htb 1: root refcnt 2 r2q 10 default 0 direct_packets_stat 0\n"
MARKED = "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"
UNMARKED = MARKED.replace("6f74:", "8001:")
CHILD = "qdisc fq_codel 8002: parent 6f74:1 limit 10240p flows 1024 quantum 1514\n"
SCOPES = pytest.mark.parametrize("selector", [None, PORT], ids=["whole", "port"])


@pytest.fixture(autouse=True)
def _virtual_time(monkeypatch: pytest.MonkeyPatch) -> None:
    install_clock(monkeypatch)


def _host(host_id: str, ip: str, addr_text: str) -> LabKernelHost:
    return LabKernelHost(id=host_id, ip=ip, addr_text=addr_text, netdev=DEVS.get(host_id, ""))


def _state(host: LabKernelHost) -> ScopedState:
    return tree_state(host)


@dataclass
class Bed:
    """The link with both ends impaired, each with its timer, and what that looked like."""

    lab: FakeLab
    test1: LabKernelHost
    test2: LabKernelHost
    selector: Selector | None
    pids: dict[str, int]
    siblings: dict[str, int]

    @property
    def hosts(self) -> list[LabKernelHost]:
        return [self.test1, self.test2]

    def own(self, host: LabKernelHost) -> ImpairmentParams | None:
        """Return what the changed impairment is on *host* now; ``None`` when it is not there."""
        state = _state(host)
        assert state.kind != "foreign", host.qdisc
        if self.selector is None:
            return state.whole
        entry = state.selectors.get(self.selector)
        return None if entry is None else entry[1]

    def timers(self, host: LabKernelHost) -> list[int]:
        """Return the live timers of the changed impairment on *host*."""
        return [g for g in host.timers.alive() if g != self.siblings.get(host.id)]

    def assert_nothing_is_left_paused(self) -> None:
        for host in self.hosts:
            assert host.timers.running() == host.timers.alive(), host.id

    def assert_the_sibling_is_untouched(self) -> None:
        for host in self.hosts:
            pid = self.siblings.get(host.id)
            if pid is None:
                continue
            assert not host.timers.signalled(pid), host.timers.signals
            assert host.timers.running().count(pid) == 1
            assert _state(host).selectors[SIBLING][1] == SIBLING_PARAMS

    def assert_as_before(self, host: LabKernelHost) -> None:
        """Assert the old impairment is on *host*, with the same timer running."""
        assert self.own(host) == D50, host.sudo_commands
        assert self.timers(host) == [self.pids[host.id]]
        assert not host.timers.stopped(self.pids[host.id])

    async def impair(self, params: ImpairmentParams = L5, **kw) -> object:
        return await impair_link(
            self.lab, ident="edge", params=params, selector=self.selector, **kw
        )

    async def repair(self) -> object:
        return await repair_link(self.lab, ident="edge", selector=self.selector)

    def verb(self, name: str) -> Callable[[], object]:
        return self.impair if name == "impair" else self.repair


async def _bed(selector: Selector | None, *, expire: int | None = 600) -> Bed:
    test1 = _host("test1", "10.10.200.11", TEST1_ADDR)
    test2 = _host("test2", "10.10.200.12", TEST2_ADDR)
    lab = FakeLab(hosts={"test1": test1, "test2": test2}, links=[LINK])
    siblings: dict[str, int] = {}
    if selector is not None:
        await impair_link(lab, ident="edge", params=SIBLING_PARAMS, selector=SIBLING, expire=600)
        siblings = {h.id: h.timers.newest() for h in (test1, test2)}
    await impair_link(lab, ident="edge", params=D50, selector=selector, expire=expire)
    pids = {h.id: h.timers.newest() for h in (test1, test2)} if expire else {}
    for host in (test1, test2):
        host.sudo_commands.clear()
        host.timers.signals.clear()
        host.timers.count = 0
    return Bed(lab, test1, test2, selector, pids, siblings)


def _break_the_change_on(host: LabKernelHost) -> None:
    """Make *host* reject every command that installs a leaf: its verify fails."""
    host.broken = "netem"


@SCOPES
class TestAFailedChangeKeepsTheTimer:
    """The old impairment is back, and the process that will clear it is the same one."""

    @pytest.mark.asyncio
    async def test_the_second_end_does_not_verify(self, selector) -> None:
        bed = await _bed(selector)
        _break_the_change_on(bed.test2)
        with pytest.raises(LinkCommandFailedError, match="verify failed on test2"):
            await bed.impair()
        for host in bed.hosts:
            bed.assert_as_before(host)
        bed.assert_nothing_is_left_paused()
        bed.assert_the_sibling_is_untouched()

    @pytest.mark.asyncio
    async def test_the_second_end_is_a_foreign_tree(self, selector) -> None:
        bed = await _bed(selector)
        bed.test2.qdisc, bed.test2.filters = FOREIGN, []
        with pytest.raises(ValueError, match="foreign qdisc"):
            await bed.impair()
        bed.assert_as_before(bed.test1)
        assert bed.test2.qdisc == FOREIGN

    @pytest.mark.asyncio
    async def test_the_second_end_holds_the_other_kind_of_impairment(self, selector) -> None:
        bed = await _bed(selector)
        other = await _bed(PORT if selector is None else None)
        bed.test2.qdisc, bed.test2.filters = other.test2.qdisc, other.test2.filters
        with pytest.raises(ValueError, match="impairment"):
            await bed.impair()
        bed.assert_as_before(bed.test1)

    @pytest.mark.asyncio
    async def test_the_second_end_cannot_be_read(self, selector) -> None:
        bed = await _bed(selector)
        bed.test2.timers.when("tc qdisc show", lambda: setattr(bed.test2.timers, "down", True))
        with pytest.raises(LinkHostUnreachableError, match="test2"):
            await bed.impair()
        bed.assert_as_before(bed.test1)

    @pytest.mark.asyncio
    async def test_the_new_timer_is_rejected(self, selector) -> None:
        bed = await _bed(selector)
        bed.test2.fail_on = "exec -a"
        with pytest.raises(LinkCommandFailedError, match="did not start on test2: scripted"):
            await bed.impair(expire=30)
        for host in bed.hosts:
            bed.assert_as_before(host)
        bed.assert_nothing_is_left_paused()
        bed.assert_the_sibling_is_untouched()

    @pytest.mark.asyncio
    async def test_a_merge_that_is_not_valid(self, selector) -> None:
        bed = await _bed(selector)
        with pytest.raises(ValueError, match="--jitter requires"):
            await bed.impair(ImpairmentParams(delay_ms=0.0, jitter_ms=5.0))
        for host in bed.hosts:
            bed.assert_as_before(host)
        bed.assert_nothing_is_left_paused()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
    @pytest.mark.parametrize("which", [0, 1], ids=["first end", "second end"])
    async def test_an_interrupt_at_any_command_leaves_all_of_it_old_or_all_of_it_new(
        self, selector, which: int, after: bool
    ) -> None:
        """Old until every end is verified, new from there on; never a paused timer."""
        outcomes: list[str] = []
        for nth in itertools.count(1):
            bed = await _bed(selector)
            table = bed.hosts[which].timers
            task = asyncio.ensure_future(bed.impair(expire=30))
            hooks = table.after_nth if after else table.before_nth
            hooks[nth] = lambda task=task: task.cancel() and None
            interrupted = False
            try:
                await task
            except asyncio.CancelledError:
                interrupted = True
            if hooks:
                break  # the change sends fewer commands than that
            assert interrupted, f"the interrupt at command {nth} was swallowed"
            bed.assert_nothing_is_left_paused()
            bed.assert_the_sibling_is_untouched()
            if bed.own(bed.test1) == D50:
                for host in bed.hosts:
                    bed.assert_as_before(host)
                outcomes.append("old")
            else:
                for host in bed.hosts:
                    assert bed.own(host) == BOTH, nth
                    assert bed.timers(host) == [host.timers.newest()], nth
                outcomes.append("new")
        assert outcomes == sorted(outcomes, reverse=True), "old again after it was new"
        assert set(outcomes) == {"old", "new"}


@SCOPES
class TestTheTimerComesDueDuringTheChange:
    @pytest.mark.asyncio
    async def test_a_change_that_succeeds_stands(self, selector) -> None:
        for nth in itertools.count(1):
            bed = await _bed(selector)
            table, pid = bed.test1.timers, bed.pids["test1"]
            table.before_nth[nth] = lambda table=table, pid=pid: table.fire(pid)
            await bed.impair(ImpairmentParams(delay_ms=80.0))
            if table.before_nth:
                break
            for host in bed.hosts:
                assert bed.own(host) == ImpairmentParams(delay_ms=80.0), nth
                assert bed.timers(host) == [], nth
            bed.assert_the_sibling_is_untouched()
        assert nth > 5, "the premise: it came due at several commands"

    @pytest.mark.asyncio
    async def test_a_change_that_fails_ends_clear(self, selector) -> None:
        for nth in itertools.count(1):
            bed = await _bed(selector)
            _break_the_change_on(bed.test2)
            table, pid = bed.test1.timers, bed.pids["test1"]
            table.before_nth[nth] = lambda table=table, pid=pid: table.fire(pid)
            with pytest.raises(LinkCommandFailedError):
                await bed.impair()
            if table.before_nth:
                break
            assert bed.own(bed.test1) is None, nth
            assert bed.timers(bed.test1) == [], nth
            bed.assert_the_sibling_is_untouched()
        assert nth > 5, "the premise: it came due at several commands"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("moment", ["before confirmation", "second end", "before the undo"])
    async def test_a_new_timer_that_fires_first_does_not_keep_the_old_state_away(
        self, selector, moment: str
    ) -> None:
        """The same impairment again, for a second: it is gone before a later end fails.

        Nothing about the impairment changes, so for a selector no command but
        the launch says that the tree may not be what it was.
        """
        bed = await _bed(selector)
        bed.test2.fail_on = "exec -a"
        table = bed.test1.timers

        def fire() -> None:
            table.fire(table.newest())

        if moment == "before confirmation":
            table.when("exec -a", fire, after=True)
        elif moment == "second end":
            bed.test2.timers.when("tc qdisc show", fire)
        else:
            bed.test2.timers.when("exec -a", fire)
        with pytest.raises(LinkCommandFailedError, match="did not start on test2"):
            await bed.impair(D50, expire=1)
        assert table.cleared, "the premise: the new timer cleared"
        bed.assert_as_before(bed.test1)
        bed.assert_nothing_is_left_paused()
        bed.assert_the_sibling_is_untouched()

    @pytest.mark.asyncio
    async def test_a_timer_done_before_it_is_looked_for_is_a_success(self, selector) -> None:
        bed = await _bed(selector)
        for host in bed.hosts:
            table = host.timers
            table.when("exec -a", lambda table=table: table.fire(table.newest()), after=True)
        await bed.impair(expire=1)
        for host in bed.hosts:
            assert bed.own(host) is None
            assert bed.timers(host) == []


@SCOPES
class TestTheTimerIsInTheMiddleOfItsClear:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_an_interrupted_pause_still_lets_it_finish(self, selector, verb: str) -> None:
        """How far it is was never read, and the first try to read it fails."""
        bed = await _bed(selector)
        table = bed.test1.timers
        table.fire(bed.pids["test1"], hold_at="tc qdisc del")
        task = asyncio.ensure_future(bed.verb(verb)())

        def interrupt() -> None:
            task.cancel()
            table.when(group_listing(), lambda: setattr(table, "ps_fails", True))
            table.when(group_listing(), lambda: setattr(table, "ps_fails", False), after=True)

        table.when("kill -STOP", interrupt, after=True)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert bed.own(bed.test1) is None
        assert bed.timers(bed.test1) == []
        assert not any("KILL" in line for line in table.signals), "it was not cut short"
        bed.assert_the_sibling_is_untouched()

    @pytest.mark.asyncio
    async def test_it_finishes_and_the_change_starts_from_there(self, selector) -> None:
        """What the clear removed is not merged into the new impairment."""
        band = 4 if selector is None else 5
        [line] = [timer_line(1, "x", DEVS["test1"], selector, band=band)]
        reached = 0
        for step in stops(line.split(" && ", 1)[1].rstrip()):
            bed = await _bed(selector)
            table, pid = bed.test1.timers, bed.pids["test1"]
            table.fire(pid, hold_at=step[0], nth=step[1])
            if pid not in table.alive():
                continue  # with a sibling on the tree, the root delete is never reached
            reached += 1
            await bed.impair()
            assert bed.own(bed.test1) == L5, step
            assert bed.own(bed.test2) == BOTH, step
            assert bed.timers(bed.test1) == [], step
            bed.assert_the_sibling_is_untouched()
        assert reached >= (1 if selector is None else 4)


class TestSomebodyElseReplacedTheTree:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    @pytest.mark.parametrize(
        "hold_at", [None, "tc qdisc del"], ids=["pending", "before its root delete"]
    )
    async def test_both_verbs_refuse_and_the_timer_no_longer_deletes_it(
        self, verb: str, hold_at: str | None
    ) -> None:
        bed = await _bed(None)
        if hold_at is not None:
            bed.test1.timers.fire(bed.pids["test1"], hold_at=hold_at)
        bed.test1.qdisc = FOREIGN
        with pytest.raises(ValueError, match="foreign qdisc"):
            await bed.verb(verb)()
        assert bed.test1.qdisc == FOREIGN
        assert bed.test1.timers.alive() == []
        assert bed.test1.timers.cleared == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_a_selector_timer_stopped_before_its_root_delete(self, verb: str) -> None:
        bed = await _alone()
        bed.test1.timers.fire(bed.pids["test1"], hold_at="tc qdisc del", nth=2)
        assert bed.test1.timers.alive() == [bed.pids["test1"]], "the premise"
        bed.test1.qdisc, bed.test1.filters = FOREIGN, []
        with pytest.raises(ValueError, match="foreign qdisc"):
            await bed.verb(verb)()
        assert bed.test1.qdisc == FOREIGN
        assert bed.test1.timers.alive() == []


async def _alone(selector: Selector = PORT) -> Bed:
    """Return a bed whose only impairment is *selector*'s, on band 4, with no sibling."""
    bed = await _bed(None, expire=None)
    for host in bed.hosts:
        host.qdisc, host.filters = "", []
    bed.selector = selector
    await impair_link(bed.lab, ident="edge", params=D50, selector=selector, expire=600)
    bed.pids = {h.id: h.timers.newest() for h in bed.hosts}
    return bed


EARLIER = {
    None: "tc qdisc del dev eth1.100 root",
    PORT: (
        "tc filter del dev eth1.100 parent 1: pref 240 protocol ip u32 && "
        "tc filter del dev eth1.100 parent 1: pref 1240 protocol ip u32 && "
        "tc qdisc del dev eth1.100 parent 1:4 handle 40: && "
        'if ! tc qdisc show dev eth1.100 | grep -q "parent 1:"; '
        "then tc qdisc del dev eth1.100 root; fi"
    ),
}
"""The scripts of otto 0.23's timers, by what they clear, on band 4 for the port."""


@SCOPES
@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["finished", "continued", "discarded"])
async def test_a_timer_of_an_earlier_release(selector: Selector | None, what: str, caplog) -> None:
    """It can be asleep across the upgrade, and is known by its script like one of today's."""
    bed = await (_bed(None) if selector is None else _alone())
    host, table = bed.test1, bed.test1.timers
    table.end(bed.pids["test1"])
    tag = timer_sentinel("edge", "eth1.100", selector)
    table.seed(f"4242 05:00 {tag} -c sleep 600 && {EARLIER[selector]}\n")
    bed.pids["test1"] = 4242
    if what == "finished":
        nth = 1 if selector is None else 2
        table.fire(4242, hold_at="tc qdisc del" if selector is None else "tc filter del", nth=nth)
        await bed.impair()
        assert bed.own(host) == L5, "what it was clearing is not merged into the new impairment"
        assert not any("KILL" in line for line in table.signals)
    elif what == "continued":
        host.broken = "netem"
        with pytest.raises(LinkCommandFailedError):
            await bed.impair()
        assert table.running() == [4242]
        table.fire(4242)
        assert host.qdisc == ""
    else:
        await bed.impair()
        assert bed.own(host) == BOTH
        assert "kill -KILL -- -4242" in table.signals
    assert table.alive() == []
    assert _warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_rejected_replacement_of_an_unmarked_root_starts_no_timer() -> None:
    """The parameters are as asked, and the timer would leave the root for somebody else's."""
    bed = await _bed(None, expire=None)
    host = bed.test1
    host.qdisc, host.fail_on = UNMARKED, "tc qdisc replace"
    assert _state(host).whole == D50, "the premise"
    with pytest.raises(LinkCommandFailedError, match="the expire timer would not clear it"):
        await impair_link(bed.lab, ident="edge", params=D50, from_host="test1", expire=60)
    assert not any("exec -a" in command for command in host.commands)
    assert host.timers.alive() == []
    assert _state(host).whole == D50


class _OwnReport(NetEmImpairer):
    """It reads its impairments in a form of its own, where no pattern of a root is found."""

    supports_selectors = False
    supports_guard = False

    def read_command(self, netdev: str) -> str:
        return f"my-report {netdev}"

    def parse_read(self, output: str) -> ImpairmentParams | None:
        return D50 if "50" in output else None


@pytest.mark.asyncio
@pytest.mark.parametrize("ours", [True, False], ids=["its own root", "another root"])
async def test_what_a_timer_will_read_is_what_is_checked(ours: bool) -> None:
    """The timer looks at ``tc qdisc show``, and the impairer at something else."""
    host, impairer = KernelHost(), _OwnReport()
    read = host._read

    def reads(command: str) -> CommandResult:
        if command.startswith("my-report"):
            return host._ok(command, "delay=50" if host.qdisc else "")
        return read(command)

    host._read = reads  # type: ignore[method-assign]
    if not ours:
        host.timers.when("tc qdisc replace", lambda: setattr(host, "qdisc", UNMARKED), after=True)
    change = SiteChange(
        host, impairer, Site("test1", "eth1.100"), SiteOwner("edge", "edge", "a->b")
    )
    impair = impair_site(change, D50, expire=60, launch=launch_timer)
    if ours:
        await impair
        assert len(host.timers.running()) == 1
        return
    with pytest.raises(LinkCommandFailedError, match="the expire timer would not clear it"):
        await impair
    assert host.timers.alive() == []


class _OwnShaper(_OwnReport):
    """It has no ``tc``, and says nothing of what its roots look like."""

    own_roots: list[str] = []  # noqa: RUF012 - as a class of a user has it

    def root_pattern(self, *, port: bool) -> str | None:
        return None

    def apply_command(self, netdev: str, *, params: ImpairmentParams) -> str:
        return f"my-shaper set {netdev}"

    def clear_command(self, netdev: str) -> str:
        return f"my-shaper clear {netdev}"


@pytest.mark.asyncio
async def test_a_timer_that_cannot_look_is_not_checked_either() -> None:
    """The host need not have ``tc`` for it."""
    host, shaped = KernelHost(), [False]

    def reads(command: str) -> CommandResult:
        assert not command.startswith("tc "), command
        if command.startswith("my-report"):
            return host._ok(command, "delay=50" if shaped[0] else "")
        found = host.timers.answer(command)
        assert found is not None, command
        return found

    host._read = reads  # type: ignore[method-assign]
    change_host = host._change

    def changes(command: str) -> CommandResult:
        assert not command.startswith("tc "), command
        shaped[0] = shaped[0] or command.startswith("my-shaper set")
        return change_host(command)

    host._change = changes  # type: ignore[method-assign]
    owner = SiteOwner("edge", "edge", "a->b")
    change = SiteChange(host, _OwnShaper(), Site("test1", "eth1.100"), owner)
    await impair_site(change, D50, expire=60, launch=launch_timer)
    assert len(host.timers.running()) == 1


class TestABareRepairHoldsEveryTimer:
    """The bed's two selectors and their timers, both the repair's to pause."""

    @pytest.mark.asyncio
    async def test_a_repair_that_fails_lets_both_run_on(self) -> None:
        bed = await _bed(PORT)
        bed.test1.broken = "root"
        with pytest.raises(LinkCommandFailedError, match="repair failed on test1"):
            await repair_link(bed.lab, ident="edge")
        assert bed.test1.timers.running() == [bed.siblings["test1"], bed.pids["test1"]]
        assert set(_state(bed.test1).selectors) == {PORT, SIBLING}
        assert bed.test2.qdisc == "", "the other end is still repaired"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("clearing", ["first", "second"])
    async def test_one_that_was_clearing_finishes_and_only_the_other_runs_on(
        self, clearing: str
    ) -> None:
        bed = await _bed(PORT)
        order = [bed.siblings["test1"], bed.pids["test1"]]
        busy, idle = order if clearing == "first" else reversed(order)
        left = PORT if clearing == "first" else SIBLING
        bed.test1.timers.fire(busy, hold_at="tc filter del", nth=2)
        bed.test1.broken = "root"
        with pytest.raises(LinkCommandFailedError, match="repair failed on test1"):
            await repair_link(bed.lab, ident="edge")
        assert bed.test1.timers.running() == bed.test1.timers.alive() == [idle]
        assert set(_state(bed.test1).selectors) == {left}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("steps", [(0, 1), (1, 0), (1, 1), (1, 2), (2, 1), (2, 2)])
    async def test_two_that_were_both_clearing_both_finish(self, steps: tuple[int, int]) -> None:
        """Each one's half-cleared band makes the tree foreign, for the other one too."""
        bed = await _bed(PORT)
        table = bed.test1.timers
        for pid, step in zip([bed.siblings["test1"], bed.pids["test1"]], steps, strict=True):
            text, nth = [("tc filter del", 1), ("tc filter del", 2), ("tc qdisc del", 1)][step]
            table.fire(pid, hold_at=text, nth=nth)
        if max(steps) > 0:
            assert _state(bed.test1).kind == "foreign", "the premise: otto cannot read this tree"
        report = await repair_link(bed.lab, ident="edge")
        assert bed.test1.qdisc == ""
        assert table.alive() == []
        assert table.cleared[-1] == f"tc qdisc del dev {DEVS['test1']} root"
        assert not any("KILL" in line for line in table.signals), "neither was cut short"
        assert report.timers_cancelled == 2, "the two of test2; those of test1 ended by themselves"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stopped", ["first", "second"])
    async def test_a_half_clear_found_stopped_does_not_cost_the_other_its_timer(
        self, stopped: str
    ) -> None:
        """The tree reads as foreign, and the other selector is still whole on it."""
        bed = await _bed(PORT)
        table = bed.test1.timers
        order = [bed.siblings["test1"], bed.pids["test1"]]
        busy, idle = order if stopped == "first" else reversed(order)
        table.fire(busy, hold_at="tc filter del", nth=2)
        table.answer(f"kill -STOP -- -{busy}")
        assert _state(bed.test1).kind == "foreign", "the premise"
        with pytest.raises(ValueError, match="foreign qdisc"):
            await repair_link(bed.lab, ident="edge")
        assert table.running() == [idle]
        assert table.stopped(busy), "one that was found stopped is left so"
        assert table.cleared == [
            next(s for s in clear_steps(self._script(bed, busy)) if s.startswith("tc "))
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stuck", ["first", "second"])
    async def test_one_that_cannot_finish_does_not_keep_the_other_paused(
        self, stuck: str, caplog
    ) -> None:
        bed = await _bed(PORT)
        table = bed.test1.timers
        order = [bed.siblings["test1"], bed.pids["test1"]]
        busy, idle = order if stuck == "first" else reversed(order)
        table.fire(busy, hold_at="tc filter del", nth=2)
        table.deaf["CONT"] = {busy}
        with pytest.raises(LinkCommandFailedError, match="could not be seen to finish its clear"):
            await repair_link(bed.lab, ident="edge")
        assert table.running() == [idle]
        assert table.stopped(busy), "it is kept, and still explains the tree"
        assert sum(f"-CONT -- -{busy}" in line for line in table.signals) == 2, (
            "the change tried once and its undo once"
        )
        [warning] = _warnings(caplog)
        assert f"expire timer(s) {busy} on test1 may be left behind" in warning

    @staticmethod
    def _script(bed: Bed, group: int) -> str:
        [leader] = [p for p in bed.test1.timers.procs if p.pid == group]
        return leader.args.split(" && ", 1)[1]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("half", ["first", "second"])
    async def test_a_waiting_timer_over_a_half_clear_does_not_cost_the_other_its_timer(
        self, half: str, caplog
    ) -> None:
        """It is discarded before the refusal, and the other one is judged once more after it."""
        bed = await _bed(PORT)
        table = bed.test1.timers
        order = [bed.siblings["test1"], bed.pids["test1"]]
        useless, idle = order if half == "first" else reversed(order)
        first = next(s for s in clear_steps(self._script(bed, useless)) if s.startswith("tc "))
        assert bed.test1._tc(first)
        assert _state(bed.test1).kind == "foreign", "the premise"
        with pytest.raises(ValueError, match="foreign qdisc"):
            await repair_link(bed.lab, ident="edge")
        assert table.alive() == table.running() == [idle]
        assert table.cleared == []
        [warning] = _warnings(caplog)
        assert "did not finish, and otto cannot read what is left" in warning

    @pytest.mark.asyncio
    async def test_a_waiting_timer_over_an_empty_root_is_said_too(self, caplog) -> None:
        bed = await _alone()
        for command in clear_steps(self._script(bed, bed.pids["test1"])):
            if command.startswith("tc ") and not command.endswith(" root"):
                assert bed.test1._tc(command)
        assert "prio" in bed.test1.qdisc, "the premise: an empty root is left"
        await repair_link(bed.lab, ident="edge")
        assert bed.test1.timers.alive() == []
        [warning] = _warnings(caplog)
        assert "the clear of port 5201/tcp on test1/eth1.100 did not finish" in warning
        assert "only an empty root was left" in warning

    @pytest.mark.asyncio
    async def test_a_half_cleared_band_nobody_is_clearing_stays_foreign(self) -> None:
        bed = await _bed(PORT)
        table = bed.test1.timers
        table.fire(bed.siblings["test1"], hold_at="tc filter del", nth=2)
        table.end(bed.siblings["test1"])
        table.fire(bed.pids["test1"], hold_at="tc filter del", nth=2)
        before = (bed.test1.qdisc, list(bed.test1.filters))
        with pytest.raises(ValueError, match="foreign qdisc"):
            await repair_link(bed.lab, ident="edge")
        assert (bed.test1.qdisc, bed.test1.filters) == before


class TestOneSelector:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("expire", [None, 60])
    async def test_a_selector_read_back_on_another_band_does_not_verify(
        self, expire: int | None, caplog
    ) -> None:
        """A timer's clear names the band it was to be on, and would delete another one."""
        bed = await _alone()
        await bed.repair()
        host = bed.test1

        def move() -> None:
            host.qdisc, host.filters = "", []
            for command in [
                imp.scoped_root_command(netdev=DEVS["test1"]),
                imp.scoped_band_command(netdev=DEVS["test1"], band=5, params=D50),
                *imp.scoped_filter_commands(netdev=DEVS["test1"], band=5, selector=PORT),
            ]:
                assert host._tc(command)

        host.timers.when("parent 1:4 handle", lambda: host.timers.when("tc qdisc show", move))
        host.commands.clear()
        with pytest.raises(LinkCommandFailedError, match="verify failed on test1"):
            await bed.impair(D50, expire=expire, from_host="test1")
        assert not any("exec -a" in command for command in host.commands)
        assert "netem 50:" in host.qdisc, "this change did not put it there"
        assert "somebody else has changed the impairment since" in "\n".join(_warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_repair_that_failed_half_way_says_what_is_left(self, caplog) -> None:
        """Its waiting timer would stop at the first filter that is gone, so it goes."""
        bed = await _bed(PORT)
        bed.test1.timers.when(
            "tc filter del", lambda: setattr(bed.test1, "broken", "tc "), after=True
        )
        with pytest.raises(LinkCommandFailedError, match="repair failed on test1"):
            await bed.repair()
        assert bed.timers(bed.test1) == []
        assert not bed.test1.timers.signalled(bed.siblings["test1"])
        [warning] = [said for said in _warnings(caplog) if "test1" in said]
        assert "the clear of port 5201/tcp on test1/eth1.100 did not finish" in warning
        assert "sudo tc qdisc del dev eth1.100 root" in warning
        assert "every other impairment on eth1.100 with it" in warning
        assert "(53/udp). Then run 'otto link repair edge --port 53 --proto udp'" in warning
        assert "impair those again" in warning

    @pytest.mark.asyncio
    async def test_the_error_of_a_repair_rejected_half_way_says_only_what_is_known(self) -> None:
        """The command that was rejected, that the port may be partly gone, and where to look."""
        bed = await _bed(PORT)
        rejected = next(
            c
            for c in imp.scoped_clear_selector_commands(
                netdev=DEVS["test1"], band=_state(bed.test1).selectors[PORT][0], selector=PORT
            )
            if " pref " in c
        )
        bed.test1.fail_on = rejected
        with pytest.raises(LinkCommandFailedError) as failed:
            await repair_link(bed.lab, ident="edge", selector=PORT)
        said = str(failed.value)
        assert f"'{rejected}' did not succeed" in said
        assert f"port {PORT.describe()} may be partly removed" in said
        assert "'otto link list' shows what is left" in said
        assert " root" not in said

    @pytest.mark.asyncio
    async def test_a_range_that_holds_part_of_a_wider_one_is_not_its_half_clear(self) -> None:
        """5200:5201 has one of the filters 5200:5202 has, at the same preference."""
        bed = await _alone(WIDE)
        table, stale = bed.test1.timers, bed.pids["test1"]
        bed.test1.qdisc, bed.test1.filters = "", []
        await impair_link(
            bed.lab, ident="edge", params=SIBLING_PARAMS, from_host="test1", selector=NARROW
        )
        assert _state(bed.test1).selectors[NARROW][0] == 4, "the premise: the same band"
        table.fire(stale, hold_at="tc filter del")
        await bed.repair()
        assert table.cleared == []
        assert stale not in table.alive()
        assert _state(bed.test1).selectors[NARROW][1] == SIBLING_PARAMS

    @pytest.mark.asyncio
    async def test_a_timer_whose_band_now_holds_another_selector_is_discarded(self) -> None:
        """Its script would clear the other selector's band."""
        bed = await _alone()
        table, stale = bed.test1.timers, bed.pids["test1"]
        bed.test1.qdisc, bed.test1.filters = "", []
        await impair_link(
            bed.lab, ident="edge", params=SIBLING_PARAMS, from_host="test1", selector=SIBLING
        )
        assert _state(bed.test1).selectors[SIBLING][0] == 4, "the premise: the same band"
        await impair_link(bed.lab, ident="edge", params=L5, from_host="test1", selector=PORT)
        assert stale not in table.alive()
        assert table.cleared == []
        selectors = _state(bed.test1).selectors
        assert {sel: params for sel, (_band, params) in selectors.items()} == {
            SIBLING: SIBLING_PARAMS,
            PORT: L5,
        }


@SCOPES
class TestTheNewTimerIsNotAccountedFor:
    @pytest.mark.asyncio
    async def test_one_that_shows_up_after_the_bound_is_found_by_the_undo(
        self, selector, monkeypatch, caplog
    ) -> None:
        bed = await _bed(selector)
        table = bed.test1.timers
        table.launch_hidden = -1
        real = sitecore.find_launch

        async def late(host, *args, **kw) -> dict[int, bool]:
            table.show_launched()
            return await real(host, *args, **kw)

        monkeypatch.setattr(sitecore, "find_launch", late)
        with pytest.raises(LinkCommandFailedError, match="did not start on test1"):
            await bed.impair(expire=30)
        bed.assert_as_before(bed.test1)
        assert _warnings(caplog) == [], "nothing is left to warn about"

    @pytest.mark.asyncio
    async def test_one_that_is_never_seen_is_a_warning(self, selector, caplog) -> None:
        bed = await _bed(selector)
        bed.test1.timers.launch_hidden = -1
        with pytest.raises(LinkCommandFailedError, match="did not start on test1"):
            await bed.impair(expire=30)
        bed.assert_as_before(bed.test1)
        [warning] = _warnings(caplog)
        assert "test1" in warning
        assert "a new expire timer may still clear" in warning
        assert "'otto link repair edge" in warning

    @pytest.mark.asyncio
    async def test_a_lost_launch_that_shows_up_after_the_undo_was_warned_about(
        self, selector, caplog
    ) -> None:
        """The session died after the host took the launch: nothing says it was rejected."""
        bed = await _bed(selector)
        table = bed.test1.timers
        table.launch_hidden, table.lost = -1, "exec -a"
        with pytest.raises(LinkHostUnreachableError, match="did not say whether"):
            await bed.impair(expire=30)
        bed.assert_as_before(bed.test1)
        [warning] = _warnings(caplog)
        assert "a new expire timer may still clear test1/eth1.100" in warning
        assert "'otto link repair edge" in warning
        table.show_launched()
        await bed.repair()
        assert bed.timers(bed.test1) == [], "what the warning says to run removes it"
        assert bed.own(bed.test1) is None
        bed.assert_the_sibling_is_untouched()

    @pytest.mark.asyncio
    async def test_a_lost_launch_beside_its_double_is_reported_and_not_killed(
        self, selector, caplog
    ) -> None:
        """Another otto started the same timer just now, so nothing says which one is whose."""
        bed = await _bed(selector)
        table = bed.test1.timers
        table.lost, before = "exec -a", table.alive()

        def double() -> None:
            [args] = [p.args for p in table.procs if p.pid == table.newest()]
            table.seed(f"7777 00:00 {args}\n")

        table.when("exec -a", double, after=True)
        with pytest.raises(LinkHostUnreachableError, match="did not say whether"):
            await bed.impair(expire=30)
        assert len(set(table.alive()) - {7777, *before}) == 1, "its own is left alone too"
        assert 7777 in table.alive()
        [warning] = _warnings(caplog)
        assert "may be it, or another otto's, and were left alone" in warning
        assert "7777" in warning

    @pytest.mark.asyncio
    async def test_a_lost_launch_that_is_listed_is_discarded(self, selector, caplog) -> None:
        bed = await _bed(selector)
        bed.test1.timers.lost = "exec -a"
        with pytest.raises(LinkHostUnreachableError, match="did not say whether"):
            await bed.impair(expire=30)
        bed.assert_as_before(bed.test1)
        assert _warnings(caplog) == [], "nothing is left to warn about"

    @pytest.mark.asyncio
    async def test_one_that_stands_still_in_its_clear_is_killed_by_its_number(
        self, selector
    ) -> None:
        bed = await _bed(selector)
        table = bed.test1.timers
        table.when(
            "exec -a", lambda: table.fire(table.newest(), hold_at="tc qdisc del"), after=True
        )
        with pytest.raises(LinkCommandFailedError, match="did not start on test1"):
            await bed.impair(expire=30)
        assert table.newest() not in table.alive()
        bed.assert_as_before(bed.test1)
        bed.assert_the_sibling_is_untouched()


def _discard_fails(host: LabKernelHost, pid: int, how: str) -> None:
    """Make the discard of timer *pid* on *host* fail in the way *how* names."""

    def resumed() -> None:
        for proc in host.timers.procs:
            if proc.group == pid:
                proc.stat = "S"

    host.timers.deaf["KILL"] = {pid}
    if how == "running":
        host.timers.when("kill -KILL", resumed)
    if how == "host gone":
        host.timers.when("kill -KILL", lambda: setattr(host.timers, "down", True))


class TestATimerThatCannotBePaused:
    """Neither the change nor its undo can stop it, so what it would do is judged as it runs."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_over_a_foreign_root_it_is_discarded(self, verb: str) -> None:
        bed = await _bed(None)
        pid = bed.pids["test1"]
        bed.test1.qdisc = FOREIGN
        bed.test1.timers.deaf["STOP"] = {pid}
        with pytest.raises(LinkCommandFailedError, match="could not be paused"):
            await bed.verb(verb)()
        assert bed.test1.timers.alive() == []
        assert bed.test1.qdisc == FOREIGN

    @pytest.mark.asyncio
    async def test_over_a_foreign_root_and_not_killed_it_is_said(self, caplog) -> None:
        bed = await _bed(None)
        pid = bed.pids["test1"]
        bed.test1.qdisc = FOREIGN
        bed.test1.timers.deaf = {"STOP": {pid}, "KILL": {pid}}
        with pytest.raises(LinkCommandFailedError, match="could not be paused"):
            await bed.impair()
        [warning] = _warnings(caplog)
        assert f"{pid} on test1 survived their kill" in warning
        assert "a running one may still clear the interface" in warning

    @pytest.mark.asyncio
    async def test_over_its_own_impairment_it_runs_on(self, caplog) -> None:
        bed = await _bed(None)
        bed.test1.timers.deaf["STOP"] = {bed.pids["test1"]}
        with pytest.raises(LinkCommandFailedError, match="could not be paused"):
            await bed.impair()
        bed.assert_as_before(bed.test1)
        assert _warnings(caplog) == []


@SCOPES
class TestTheOldTimerCannotBeDiscarded:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_a_paused_one_is_a_warning_and_the_change_stands(
        self, selector, verb: str, caplog
    ) -> None:
        bed = await _bed(selector)
        pid = bed.pids["test1"]
        _discard_fails(bed.test1, pid, "stopped")
        await bed.verb(verb)()
        wanted = BOTH if verb == "impair" else None
        assert [bed.own(host) for host in bed.hosts] == [wanted, wanted]
        assert bed.timers(bed.test2) == [], "the other host is settled"
        [warning] = _warnings(caplog)
        assert "test1" in warning
        assert str(pid) in warning
        assert "they are paused, so they cannot clear anything" in warning

    @pytest.mark.asyncio
    async def test_one_seen_gone_by_a_later_listing_is_counted(self, selector, caplog) -> None:
        bed = await _bed(selector)
        table = bed.test1.timers
        table.when("kill -KILL", lambda: setattr(table, "lost", group_listing()), after=True)
        report = await bed.repair()
        assert table.lost is None, "the premise: the first listing after the kill was lost"
        assert report.timers_cancelled == 2, "one on each end"
        assert _warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_one_that_survives_is_not_counted(self, selector) -> None:
        bed = await _bed(selector)
        _discard_fails(bed.test1, bed.pids["test1"], "stopped")
        report = await bed.repair()
        assert report.timers_cancelled == 1, "the one of the other end"

    @pytest.mark.asyncio
    async def test_a_forced_exit_before_the_warning_says_it(
        self, selector, monkeypatch, capfd
    ) -> None:
        """The first host is settled, and the second one hangs in its own clean-up."""
        hooks = catch_force_exit_hooks(monkeypatch)
        bed = await _bed(selector)
        pid = bed.pids["test1"]
        _discard_fails(bed.test1, pid, "stopped")

        def forced() -> None:
            for hook in hooks:
                hook()

        bed.test2.timers.when("kill -KILL", forced)
        await bed.impair()
        said = capfd.readouterr().err
        assert f"earlier expire timer(s) {pid} on test1 could not be removed" in said
        assert f"expire timer(s) {bed.pids['test2']} on test2 may be left behind" in said
        assert "run 'otto link repair edge" in said
        assert hooks == [], "once the warning is out, a forced exit has nothing to add"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    @pytest.mark.parametrize("how", ["running", "host gone"])
    async def test_one_that_may_run_is_an_error_and_the_change_stands(
        self, selector, verb: str, how: str
    ) -> None:
        bed = await _bed(selector)
        _discard_fails(bed.test1, bed.pids["test1"], how)
        with pytest.raises(UnfinishedCleanupError) as failed:
            await bed.verb(verb)()
        said = str(failed.value)
        assert f"an earlier expire timer on test1 (pid {bed.pids['test1']})" in said
        assert "may still clear eth1.100" in said
        wanted = BOTH if verb == "impair" else None
        assert [bed.own(host) for host in bed.hosts] == [wanted, wanted]
        assert bed.timers(bed.test2) == [], "the other host is settled"

    @pytest.mark.asyncio
    async def test_a_forced_exit_while_the_next_end_is_repaired_comes_after_the_warning(
        self, selector, monkeypatch, caplog
    ) -> None:
        """The error for the first end is only raised once every end was tried."""
        hooks = catch_force_exit_hooks(monkeypatch)
        bed = await _bed(selector)
        _discard_fails(bed.test1, bed.pids["test1"], "running")
        said_by_then: list[str] = []
        bed.test2.timers.when("tc qdisc show", lambda: said_by_then.extend(_warnings(caplog)))
        with pytest.raises(UnfinishedCleanupError):
            await bed.repair()
        [warning] = said_by_then
        assert f"(pid {bed.pids['test1']}) could not be removed" in warning
        assert "run 'otto link repair edge" in warning
        assert hooks == []


class TestASweepFilesWhatFailedAsFailed:
    """A refusal at one end must not hide that the other end failed."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("foreign", ["test1", "test2"])
    @pytest.mark.parametrize("how", ["running", "host gone", "host down", "stopped"])
    async def test_with_a_foreign_root_on_the_other_end(
        self, foreign: str, how: str, caplog
    ) -> None:
        bed = await _bed(None)
        refused, other = bed.hosts if foreign == "test1" else reversed(bed.hosts)
        refused.qdisc = FOREIGN
        if how == "host down":
            other.timers.down = True
        else:
            _discard_fails(other, bed.pids[other.id], how)
        sweep = await repair_all(lab=bed.lab)
        assert sweep.repaired == []
        if how == "stopped":
            assert sweep.failures == []
            [skipped] = sweep.skipped
            assert "foreign qdisc" in skipped
            assert any(other.id in said for said in _warnings(caplog))
            return
        assert sweep.skipped == []
        [failure] = [failed for failed in sweep.failures if failed.startswith(LINK.id)]
        unread = [failed for failed in sweep.failures if failed != failure]
        down = [f"{other.id}: otto could not look for its ifb devices there"]
        gone = how in ("host gone", "host down")
        assert [failed.split(": host")[0] for failed in unread] == (down if gone else [])
        assert (ALL_QDISCS_COMMAND in other.commands) is not gone
        assert other.id in failure
        assert "foreign qdisc" in failure, "every message is kept"


@SCOPES
class TestATimerWhoseClearOttoCannotRead:
    """Another otto's spelling of it, so it is discarded: what it does cannot be judged."""

    @staticmethod
    def _respell(bed: Bed) -> int:
        pid = bed.pids["test1"]
        for proc in bed.test1.timers.procs:
            if proc.pid == pid:
                proc.args += " # otherwise"
        return pid

    @pytest.mark.asyncio
    async def test_a_change_that_fails_says_that_the_impairment_has_no_timer(
        self, selector, caplog
    ) -> None:
        bed = await _bed(selector)
        pid = self._respell(bed)
        _break_the_change_on(bed.test2)
        with pytest.raises(LinkCommandFailedError):
            await bed.impair()
        assert bed.own(bed.test1) == D50
        assert bed.timers(bed.test1) == []
        [warning] = _warnings(caplog)
        assert f"expire timer(s) {pid} on test1 were removed" in warning
        assert "stays until you run 'otto link repair edge" in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_a_change_that_succeeds_has_nothing_to_say(
        self, selector, verb: str, caplog
    ) -> None:
        bed = await _bed(selector)
        self._respell(bed)
        await bed.verb(verb)()
        assert bed.timers(bed.test1) == []
        assert _warnings(caplog) == []


@SCOPES
class TestATimerFoundStopped:
    """Another otto holds it, or was killed holding it: this one never continues it."""

    @pytest.mark.asyncio
    async def test_a_change_that_fails_leaves_it_stopped(self, selector, caplog) -> None:
        bed = await _bed(selector)
        pid = bed.pids["test1"]
        bed.test1.timers.answer(f"kill -STOP -- -{pid}")
        _break_the_change_on(bed.test2)
        with pytest.raises(LinkCommandFailedError):
            await bed.impair()
        assert bed.own(bed.test1) == D50
        assert bed.test1.timers.stopped(pid)
        assert f"kill -CONT -- -{pid}" not in bed.test1.timers.signals
        [warning] = _warnings(caplog)
        assert f"expire timer(s) {pid} on test1 were already paused" in warning
        assert "will not clear the impairment on eth1.100: run 'otto link repair edge" in warning

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    @pytest.mark.parametrize("fails", [False, True], ids=["succeeds", "fails"])
    async def test_one_whose_shell_alone_was_stopped_is_paused_whole(
        self, selector, verb: str, fails: bool
    ) -> None:
        """Stopped by hand, its shell only: its ``sleep`` runs on until otto stops it too."""
        bed = await _bed(selector)
        table, pid = bed.test1.timers, bed.pids["test1"]
        [leader] = [p for p in table.procs if p.pid == pid]
        leader.stat = "T"
        if fails:
            table.when("kill -STOP", lambda: setattr(bed.test1, "broken", "tc "))
            with pytest.raises(LinkCommandFailedError):
                await bed.verb(verb)()
            assert [p.stat for p in table.procs if p.group == pid] == ["T", "T"]
        else:
            await bed.verb(verb)()
            assert bed.timers(bed.test1) == []
        assert table.signals[0] == f"kill -STOP -- -{pid}"
        assert not any("CONT" in line for line in table.signals)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_a_change_that_succeeds_discards_it(self, selector, verb: str) -> None:
        bed = await _bed(selector)
        bed.test1.timers.answer(f"kill -STOP -- -{bed.pids['test1']}")
        await bed.verb(verb)()
        assert bed.timers(bed.test1) == []
        assert bed.test1.timers.cleared == []

    @pytest.mark.asyncio
    async def test_it_is_discarded_over_a_newer_impairment_too(self, selector) -> None:
        """Its impairment was cleared by hand, and a new one took the same place."""
        bed = await _bed(selector)
        pid = bed.pids["test1"]
        bed.test1.timers.answer(f"kill -STOP -- -{pid}")
        bed.test1.qdisc, bed.test1.filters = "", []
        bed.siblings.pop("test1", None)
        await bed.impair(from_host="test1")
        assert pid not in bed.test1.timers.alive()
        assert bed.own(bed.test1) == L5


async def _sweep(host: LabKernelHost, *, placed: bool = False) -> ClearOutcome:
    """Clear *host*'s interface as the sweep does where no link places it."""
    site = Site(host.id, DEVS[host.id])
    owner = SiteOwner(site.describe(), None, "", finds_timers=placed)
    ownership = Ownership.LINK if placed else Ownership.MARK
    return await clear_site(SiteChange(host, imp, site, owner, ownership=ownership))


def _empty_root(host: LabKernelHost, group: int, timer: str | None) -> None:
    """Put somebody's own empty 11-band root in the place of the tree that *group* clears."""
    if timer is None:
        host.timers.end(group)
    elif timer != "waiting":
        host.timers.fire(group, hold_at="tc qdisc del", nth=2)
        assert host.timers.alive() == [group], "the premise"
    host.sudo_commands.clear()
    host.timers.signals.clear()
    host.qdisc, host.filters = ROOT_LINE, []


def _tc_changes(host: LabKernelHost) -> list[str]:
    return [command for command in host.sudo_commands if command.startswith("tc ")]


class TestASiteNoLinkPlaces:
    """Only a tree with otto's own mark is cleared there, whatever happens on the way."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timer", [None, "waiting", "clearing"])
    async def test_an_unmarked_netem_that_replaced_ottos_is_left(self, timer: str | None) -> None:
        bed = await _bed(None, expire=600 if timer else None)
        host, table = bed.test1, bed.test1.timers
        if timer == "clearing":
            table.fire(bed.pids["test1"], hold_at="tc qdisc del")
        host.qdisc = UNMARKED
        with pytest.raises(ValueError, match="foreign qdisc"):
            await _sweep(host)
        assert host.qdisc == UNMARKED
        assert _tc_changes(host) == []
        assert (table.alive(), table.cleared) == ([], [])
        group = bed.pids.get("test1")
        signals = [f"kill -STOP -- -{group}", f"kill -KILL -- -{group}"] if timer else []
        assert table.signals == signals, "discarded, and never continued"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timer", ["waiting", "clearing"])
    async def test_a_marked_root_with_somebody_elses_child_is_left(self, timer: str) -> None:
        """The kernel deletes the child with the root, and the timer would delete it too."""
        bed = await _bed(None)
        host, table, group = bed.test1, bed.test1.timers, bed.pids["test1"]
        if timer == "clearing":
            table.fire(group, hold_at="tc qdisc del")
        host.qdisc = MARKED + CHILD
        with pytest.raises(ValueError, match="foreign qdisc"):
            await _sweep(host)
        assert host.qdisc == MARKED + CHILD
        assert _tc_changes(host) == []
        assert (table.alive(), table.cleared) == ([], [])
        assert table.signals == [f"kill -STOP -- -{group}", f"kill -KILL -- -{group}"]

    @pytest.mark.asyncio
    async def test_a_links_own_site_with_such_a_child_still_reads_as_whole(self) -> None:
        bed = await _bed(None, expire=None)
        bed.test1.qdisc = MARKED + CHILD
        assert (await read_tree(bed.test1, imp, DEVS["test1"])).state.kind == "whole"
        received = await read_tree(bed.test1, imp, DEVS["test1"], Way.IN)
        assert received.state.kind == "whole"

    @pytest.mark.asyncio
    async def test_one_that_appears_while_a_timer_is_discarded_is_left(self) -> None:
        """The tree that was found is otto's, and the timer beside it clears another one."""
        bed = await _alone()
        host, group = bed.test1, bed.pids["test1"]
        host.sudo_commands.clear()
        host.qdisc, host.filters = MARKED, []
        host.timers.when("kill -KILL", lambda: setattr(host, "qdisc", UNMARKED))
        with pytest.raises(ValueError, match="foreign qdisc"):
            await _sweep(host)
        assert host.qdisc == UNMARKED
        assert host.sudo_commands == [f"kill -STOP -- -{group}", f"kill -KILL -- -{group}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timer", [None, "waiting", "before its root delete"])
    async def test_an_empty_prio_root_of_somebody_elses_is_left(
        self, timer: str | None, caplog
    ) -> None:
        bed = await _alone()
        host, group = bed.test1, bed.pids["test1"]
        _empty_root(host, group, timer)
        ran = list(host.timers.cleared)
        assert await _sweep(host) == ClearOutcome(cleared=False, timers_cancelled=bool(timer))
        assert host.qdisc == ROOT_LINE
        assert _tc_changes(host) == []
        signals = [f"kill -STOP -- -{group}", f"kill -KILL -- -{group}"] if timer else []
        assert host.timers.signals == signals, "discarded, and never continued"
        assert host.timers.cleared == ran
        assert _warnings(caplog) == [], "nothing of otto's is known to be left"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timer", ["waiting", "before its root delete"])
    async def test_nor_on_the_way_back(self, timer: str) -> None:
        bed = await _alone()
        host, group = bed.test1, bed.pids["test1"]
        _empty_root(host, group, timer)
        ran = list(host.timers.cleared)
        task = asyncio.ensure_future(_sweep(host))
        host.timers.when("tc qdisc show", lambda: task.cancel() and None)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host.qdisc == ROOT_LINE
        assert host.timers.signals == [f"kill -STOP -- -{group}", f"kill -KILL -- -{group}"]
        assert (host.timers.alive(), host.timers.cleared) == ([], ran)

    @pytest.mark.asyncio
    async def test_a_guard_alone_is_removed(self) -> None:
        bed = await _bed(None, expire=None)
        host, dev = bed.test1, DEVS["test1"]
        host.qdisc = ""
        for command in [
            imp.guarded_root_command(netdev=dev, shape="whole"),
            *imp.guard_filter_commands(netdev=dev, guard=Guard(source_ports=frozenset({22}))),
        ]:
            assert host._tc(command)
        outcome = await _sweep(host)
        assert outcome == ClearOutcome(cleared=False, timers_cancelled=0, root_removed=True)
        assert host.sudo_commands == [f"tc qdisc del dev {dev} root"]
        assert host.qdisc == ""

    @pytest.mark.asyncio
    async def test_the_way_back_does_not_take_it_either(self) -> None:
        """The clear is cancelled, and its timer is not continued over somebody else's tree."""
        bed = await _bed(None)
        host, table, group = bed.test1, bed.test1.timers, bed.pids["test1"]
        task = asyncio.ensure_future(_sweep(host))

        def replaced() -> None:
            host.qdisc = UNMARKED
            task.cancel()

        table.when("tc qdisc show", replaced)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host.qdisc == UNMARKED
        assert host.sudo_commands == [f"kill -STOP -- -{group}", f"kill -KILL -- -{group}"]
        assert (table.alive(), table.cleared) == ([], [])

    @pytest.mark.asyncio
    async def test_a_selector_half_cleared_after_the_scan_is_finished(self) -> None:
        bed = await _alone()
        host, group = bed.test1, bed.pids["test1"]
        host.sudo_commands.clear()
        host.timers.signals.clear()
        host.timers.fire(group, hold_at="tc filter del", nth=2)
        assert _state(host).kind == "foreign", "the premise"
        assert await _sweep(host) == ClearOutcome(cleared=False, timers_cancelled=0)
        assert host.qdisc == ""
        assert host.sudo_commands == [f"kill -STOP -- -{group}", f"kill -CONT -- -{group}"]
        assert host.timers.alive() == []

    @pytest.mark.asyncio
    async def test_a_links_own_site_still_loses_an_unmarked_root(self) -> None:
        bed = await _bed(None, expire=None)
        bed.test1.qdisc = UNMARKED
        outcome = await _sweep(bed.test1, placed=True)
        assert outcome == ClearOutcome(cleared=True, timers_cancelled=0, root_removed=True)
        assert bed.test1.sudo_commands == ["tc qdisc del dev eth1.100 root"]
        assert bed.test1.qdisc == ""

    @pytest.mark.asyncio
    async def test_the_root_goes_only_with_the_last_selector(self) -> None:
        bed = await _bed(PORT)
        site, owner = Site("test1", DEVS["test1"]), SiteOwner("edge", "edge", "")
        for selector, last in ((PORT, False), (SIBLING, True)):
            outcome = await clear_site(SiteChange(bed.test1, imp, site, owner, selector))
            assert outcome == ClearOutcome(cleared=True, timers_cancelled=1, root_removed=last)

    @pytest.mark.asyncio
    async def test_a_root_somebody_else_deleted_first_is_not_counted_as_removed(self) -> None:
        bed = await _bed(None)
        bed.test1.timers.when("tc qdisc del", lambda: setattr(bed.test1, "qdisc", ""))
        outcome = await _sweep(bed.test1)
        assert outcome == ClearOutcome(cleared=True, timers_cancelled=1)
        assert bed.test1.qdisc == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["running", "held", "found stopped"])
    async def test_what_a_failed_unplaced_clear_advises(self, how: str, caplog) -> None:
        """No sweep looks for a timer whose impairment is gone, so none is promised."""
        bed = await _bed(None)
        host, group = bed.test1, bed.pids["test1"]
        if how == "running":
            _discard_fails(host, group, "running")
        elif how == "held":
            host.timers.fire(group, hold_at="tc qdisc del")
            host.timers.deaf["CONT"] = {group}
        else:
            host.timers.answer(f"kill -STOP -- -{group}")
            host.broken = "root"
        with pytest.raises(LinkCommandFailedError) as failed:
            await _sweep(host)
        said = " ".join([str(failed.value), *_warnings(caplog)])
        assert f"'sudo kill -KILL -- -{group}' on test1" in said
        assert "otto link repair" not in said

    def test_the_sweeps_own_line_never_names_a_port(self) -> None:
        assert repair_line(None, PORT) == "otto link repair --all"
        assert repair_line("edge", PORT) == "otto link repair edge --port 5201 --proto tcp"

    def test_a_link_named_like_a_flag_is_no_flag(self) -> None:
        assert repair_line("--all", None) == "otto link repair -- --all"
        assert repair_line("--all", PORT) == "otto link repair --port 5201 --proto tcp -- --all"

    def test_a_links_name_is_one_word_for_the_shell(self) -> None:
        assert repair_line("to the lab", PORT) == (
            "otto link repair 'to the lab' --port 5201 --proto tcp"
        )
        for plain in ("edge", "bb1350-wire", "test1--test2", "test1/eth4"):
            assert repair_line(plain, None) == f"otto link repair {plain}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("timed", [True, False], ids=["with a timer", "without one"])
    async def test_what_is_left_beside_a_half_clear_is_said_without_a_sweep(
        self, timed: bool, caplog
    ) -> None:
        """Once that tree is deleted by hand, no sweep finds the other selector's timer.

        It could clear what somebody impairs there next, so it is not called harmless.
        """
        bed = await _bed(PORT)
        host, sibling = bed.test1, bed.siblings["test1"]
        if not timed:
            host.timers.end(sibling)
        [first, *_rest] = imp.scoped_clear_selector_commands(
            netdev=DEVS["test1"], band=5, selector=PORT
        )
        assert host._tc(first)
        with pytest.raises(ValueError, match="foreign qdisc"):
            await _sweep(host)
        [warning] = _warnings(caplog)
        assert f"({SIBLING.describe()})" in warning
        assert "otto link repair" not in warning
        advice = f"'sudo kill -KILL -- -{sibling}' on test1 ends that"
        assert (advice in warning) == timed
        assert ("expire timer" in warning) == timed
        assert host.timers.running() == [sibling] * timed


class TestTwoPlacementsOnOneInterface:
    @pytest.mark.asyncio
    async def test_they_are_one_change_one_timer_and_two_rows(self) -> None:
        link = Link(
            a=LinkEndpoint(host="test1", interface="eth1.100", ip="10.10.201.11"),
            b=LinkEndpoint(host="test2", interface="eth1.100", ip="10.10.201.12"),
            name=INPATH.name,
            impair="test3",
        )
        middle = _host(
            "test3",
            "10.10.200.13",
            "3: eth1    inet 10.10.200.13/24 scope global eth1\\  x\n"
            "4: eth1.100    inet 10.10.201.13/24 scope global eth1.100\\  x\n",
        )
        ends = [_host("test1", "10.10.200.11", ""), _host("test2", "10.10.200.12", "")]
        lab = FakeLab(hosts={h.id: h for h in (*ends, middle)}, links=[link])
        report = await impair_link(lab, ident="dataplane", params=D50, expire=600)
        assert [a.placement.netdev for a in report.applied] == ["eth1.100", "eth1.100"]
        assert len({a.placement.direction for a in report.applied}) == 2
        assert len([c for c in middle.sudo_commands if c.startswith("tc ")]) == 1
        assert middle.timers.alive() == [middle.timers.newest()]
        repaired = await repair_link(lab, ident="dataplane")
        assert len(repaired.cleared) == 2
        assert repaired.timers_cancelled == 1


class TestARestoreThatFails:
    """Each held timer is judged by the tree that is really there."""

    async def _fail_the_restore(self, bed: Bed, params: ImpairmentParams, action) -> None:
        bed.test2.timers.when("tc qdisc show", action)
        bed.test2.broken = "tc "
        with pytest.raises(LinkCommandFailedError):
            await bed.impair(params)

    @pytest.mark.asyncio
    async def test_other_values_on_the_same_footprint_keep_the_timer(self, caplog) -> None:
        bed = await _bed(None)
        await self._fail_the_restore(bed, L5, lambda: setattr(bed.test1, "broken", "tc "))
        assert bed.own(bed.test1) == BOTH, "the premise: the restore did not take"
        assert bed.test1.timers.running() == [bed.pids["test1"]]
        [warning] = _warnings(caplog)
        assert "test1/eth1.100 was not put back as it was" in warning
        assert "all traffic there is impaired now" in warning
        assert "run 'otto link repair edge' (both directions)" in warning

    @pytest.mark.asyncio
    async def test_a_tree_without_the_footprint_discards_it(self, caplog) -> None:
        bed = await _bed(None)
        await self._fail_the_restore(bed, NOTHING, lambda: setattr(bed.test1, "broken", "tc "))
        assert bed.test1.qdisc == "", "the premise: it was cleared, and not restored"
        assert bed.test1.timers.alive() == []
        assert any("test1/eth1.100 was not put back" in said for said in _warnings(caplog))

    @pytest.mark.asyncio
    async def test_a_tree_that_cannot_be_read_leaves_it_paused_and_says_so(self, caplog) -> None:
        bed = await _bed(None)
        table = bed.test1.timers
        await self._fail_the_restore(bed, L5, lambda: setattr(table, "down", True))
        assert table.stopped(bed.pids["test1"])
        [warning] = [said for said in _warnings(caplog) if "test1:" in said]
        assert f"expire timer(s) {bed.pids['test1']} on test1 may be left behind" in warning
        assert "run 'otto link repair edge'" in warning

    @SCOPES
    @pytest.mark.asyncio
    async def test_a_clear_that_began_leaves_it_paused_too(self, selector, caplog) -> None:
        """What is there then may not be what the timer was started for."""
        bed = await _bed(selector)
        host = bed.test1
        first = "tc qdisc del" if selector is None else "tc filter del"
        read = host._read

        def unread(command: str) -> CommandResult:
            if not command.startswith("tc "):
                return read(command)
            return CommandResult(status=Status.Failed, output="", command=command, retcode=1)

        host.timers.when(first, lambda: setattr(host, "_read", unread), after=True)
        with pytest.raises(LinkCommandFailedError):
            await repair_link(bed.lab, ident="edge", selector=selector)
        assert host.timers.stopped(bed.pids["test1"])
        [warning] = [said for said in _warnings(caplog) if "test1:" in said]
        assert "may be left behind" in warning
        assert "run 'otto link repair edge" in warning


def _lose_reads(host: LabKernelHost, listing: str = "tc ", *, said: str | None = None) -> None:
    """Make every read of *host* that begins with *listing* fail, as its shell would tell it.

    With *said* it does not fail, but prints just that.
    """
    read = host._read

    def fails(command: str) -> CommandResult:
        if not command.startswith(listing):
            return read(command)
        if command.endswith("2>/dev/null || true"):
            return host._ok(command)
        if said is not None:
            return host._ok(command, said)
        return CommandResult(status=Status.Failed, output="", command=command, retcode=1)

    host._read = fails  # type: ignore[method-assign]


FINISH, RUN_ON, DISCARD, STAY = TimerFate
FATES = {
    # is the tree read, what of the timer's impairment is there, has the timer begun to clear it:
    # what may it do when nothing changed and it was fit; it changed; it was unfit; both
    (True, True, False): (RUN_ON,) * 4,
    (True, True, True): (FINISH,) * 4,
    (True, False, False): (DISCARD,) * 4,
    (True, False, True): (FINISH,) * 4,
    (True, None, False): (DISCARD,) * 4,
    (True, None, True): (DISCARD,) * 4,
    (False, None, False): (RUN_ON, STAY, DISCARD, DISCARD),
    (False, None, True): (RUN_ON, STAY, DISCARD, DISCARD),
}


@pytest.mark.parametrize("untouchable", [False, True])
@pytest.mark.parametrize(("read", "footprint", "clearing"), FATES)
@pytest.mark.parametrize("case", range(4), ids=["as before", "changed", "unfit", "both"])
def test_what_decides_about_a_timer(
    case: int, read: bool, footprint: bool | None, clearing: bool, untouchable: bool
) -> None:
    """Every combination. One that nobody may touch stays, whatever else is known."""
    fate = timer_fate(
        untouchable=untouchable,
        unfit=case in (2, 3),
        changed=case in (1, 3),
        clearing=clearing,
        footprint=footprint,
        read=read,
    )
    assert fate is (STAY if untouchable else FATES[read, footprint, clearing][case])


class TestATreeThatCannotBeRead:
    """What becomes of the timer then, by what the change knows and has done."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("said", "why"),
        [
            (None, "failed"),
            ("Dump was interrupted and may be inconsistent.\n", "gave no usable answer"),
            ("filter protocol ip pref 240 u32 chain 0\n", "gave no usable answer"),
        ],
        ids=["failed", "interrupted", "cut off"],
    )
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_filters_that_cannot_be_read_are_not_taken_for_none(
        self, verb: str, said: str | None, why: str, caplog
    ) -> None:
        """Without them the timer's impairment would look half cleared, and the timer be ended."""
        bed = await _bed(PORT)
        bed.test1.timers.when(
            "kill -STOP", lambda: _lose_reads(bed.test1, "tc filter show", said=said)
        )
        with pytest.raises(
            LinkCommandFailedError, match=rf"tc filter show \S+ \S+ parent 1:' {why}"
        ):
            await bed.verb(verb)()
        bed.assert_as_before(bed.test1)
        assert not [line for line in bed.test1.timers.signals if "KILL" in line]
        assert _warnings(caplog) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["impair", "repair"])
    async def test_a_part_of_a_range_is_not_taken_for_another_one(self, verb: str, caplog) -> None:
        """A range has several filters. The first alone reads as a whole tree of a smaller range.

        ``tc`` says on its standard error that there is more, and succeeds.
        """
        bed = await _bed(Selector(port=5200, end=5210, proto="tcp", side="dst"))
        host, read = bed.test1, bed.test1._read
        own = [line for line in host.filters if "flowid 1:5" in line]
        assert len(own) == 3, own
        shown = [line for line in host.filters if line not in own[1:]]

        def interrupted(command: str) -> CommandResult:
            if not command.startswith("tc filter show"):
                return read(command)
            hidden = command.endswith("2>/dev/null || true")
            error = "" if hidden else "Dump was interrupted and may be inconsistent.\n"
            return host._ok(command, filter_show_text(shown) + error)

        host.timers.when("kill -STOP", lambda: setattr(host, "_read", interrupted))
        with pytest.raises(LinkCommandFailedError, match="the listing was interrupted"):
            await bed.verb(verb)()
        bed.assert_as_before(host)
        assert not [line for line in host.timers.signals if "KILL" in line]
        assert _warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_one_judged_before_another_ends_is_judged_for_good(self, caplog) -> None:
        """The second one's script is not known. The first one clears, and then no read works."""
        bed = await _bed(PORT)
        host, table = bed.test1, bed.test1.timers
        first, second = bed.siblings["test1"], bed.pids["test1"]
        [shell] = [proc for proc in table.procs if proc.pid == second]
        shell.args += "x"
        table.fire(first, hold_at="tc filter del")
        table.when("kill -CONT", lambda: _lose_reads(host), after=True)
        with pytest.raises(LinkCommandFailedError):
            await repair_link(bed.lab, ident="edge")
        assert f"kill -CONT -- -{first}" in table.signals
        assert f"kill -CONT -- -{second}" not in table.signals
        assert table.alive() == []
        [warning] = [said for said in _warnings(caplog) if "test1:" in said]
        assert f"expire timer(s) {second} on test1 were removed" in warning

    @pytest.mark.asyncio
    async def test_no_root_of_that_handle_and_no_filters_is_no_failure(self) -> None:
        """An old ``tc`` fails when it is asked for the filters of a root that is not there."""
        bed = await _bed(None)
        for host in bed.hosts:
            _lose_reads(host, "tc filter show")
        await bed.impair()
        await bed.repair()
        assert [host.qdisc for host in bed.hosts] == ["", ""]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", ["refused", "lost"])
    async def test_a_new_timer_that_did_not_start_changed_nothing(self, answer: str) -> None:
        """The port has what is asked already. A launch without an answer may have worked."""
        bed = await _bed(PORT)
        table = bed.test1.timers
        if answer == "refused":
            bed.test1.fail_on = "exec -a"
        else:
            table.lost = "exec -a"
        table.when("exec -a", lambda: _lose_reads(bed.test1), after=True)
        with pytest.raises((LinkCommandFailedError, LinkHostUnreachableError)):
            await bed.impair(D50, expire=60)
        assert bed.timers(bed.test1) == [bed.pids["test1"]]
        assert table.stopped(bed.pids["test1"]) == (answer == "lost")

    @SCOPES
    @pytest.mark.asyncio
    @pytest.mark.parametrize("deaf", [False, True], ids=["killed later", "never killed"])
    async def test_one_that_was_to_go_never_runs_again(self, selector, deaf: bool, caplog) -> None:
        """Nobody can say what its script clears, and its first kill was rejected."""
        bed = await _bed(selector)
        group, table = bed.pids["test1"], bed.test1.timers
        [shell] = [proc for proc in table.procs if proc.pid == group]
        shell.args += "x"
        table.refused = {"KILL"}

        def second() -> None:
            _lose_reads(bed.test1)
            table.refused = {"KILL"} if deaf else set()

        table.when("kill -KILL", second, after=True)
        with pytest.raises(LinkCommandFailedError):
            await bed.repair()
        assert not [line for line in table.signals if "CONT" in line and f"-{group}" in line]
        said = " ".join(_warnings(caplog))
        assert (group in table.alive()) == deaf
        assert (f"expire timer(s) {group} on test1 may be left behind" in said) == deaf
        assert (f"expire timer(s) {group} on test1 were removed" in said) != deaf


class TestFootprints:
    """A selector's timer, stopped before each command of its clear, against each kind of tree."""

    async def _held(self, *, sibling: bool) -> tuple[LabKernelHost, list[HeldTimer], int]:
        bed = await _bed(PORT) if sibling else await _alone()
        held: list[HeldTimer] = []
        await pause_timers(bed.test1, lambda timer: timer.selector == PORT, held)
        return bed.test1, held, bed.pids["test1"]

    async def _judge(self, host: LabKernelHost, held: list[HeldTimer]) -> bool | None:
        site = Site("test1", DEVS["test1"])
        tree = await read_tree(host, imp, site.netdev)
        [timer] = held
        clear = clear_of(imp, site, timer, site.netdev)
        return footprints(imp, tree, [clear]).get(clear)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sibling", [False, True])
    async def test_its_own_tree(self, sibling: bool) -> None:
        host, held, _pid = await self._held(sibling=sibling)
        steps = [
            s
            for s in clear_steps(held[0].args.split(" && ", 1)[1])
            if s.startswith("tc ") and not s.endswith(" root")
        ]
        seen = [await self._judge(host, held)]
        for command in steps:
            assert host._tc(command)
            seen.append(await self._judge(host, held))
        partly = [False] * (len(steps) - 1)
        # Once its band is empty, only an otherwise empty root is still its to delete.
        last = None if sibling else False
        assert seen == [True, *partly, last]
        if not sibling:
            assert host._tc(f"tc qdisc del dev {DEVS['test1']} root")
            assert await self._judge(host, held) is None

    @pytest.mark.asyncio
    async def test_another_selector_on_its_band(self) -> None:
        host, held, _pid = await self._held(sibling=False)
        host.qdisc, host.filters = "", []
        lab = FakeLab(hosts={"test1": host, "test2": host}, links=[LINK])
        await impair_link(
            lab, ident="edge", params=D50, from_host="test1", selector=Selector(port=80)
        )
        assert await self._judge(host, held) is None

    def test_one_read_names_the_whole_selectors_and_the_half_cleared_ones(self) -> None:
        """*WIDE*'s timer has nothing on the tree, although *NARROW* has some of its filters."""
        qdisc, filters = "", []
        for command in [
            imp.scoped_root_command(netdev="eth1"),
            *(
                command
                for band, selector in ((4, NARROW), (5, SIBLING))
                for command in (
                    imp.scoped_band_command(netdev="eth1", band=band, params=D50),
                    *imp.scoped_filter_commands(netdev="eth1", band=band, selector=selector),
                )
            ),
            imp.scoped_clear_selector_commands(netdev="eth1", band=5, selector=SIBLING)[0],
        ]:
            qdisc = apply_tc(qdisc, filters, command)
        assert imp.scoped_clear_progress(
            qdisc_output=qdisc,
            filter_output=filter_show_text(filters),
            clears={(4, WIDE), (5, SIBLING)},
        ) == {(4, NARROW): True, (5, SIBLING): False}

    @pytest.mark.asyncio
    async def test_a_replaced_root_and_no_root(self) -> None:
        host, held, _pid = await self._held(sibling=False)
        for qdisc in (FOREIGN, "", "qdisc netem 6f74: root refcnt 2 limit 1000 delay 50ms\n"):
            host.qdisc, host.filters = qdisc, []
            assert await self._judge(host, held) is None, qdisc

    @pytest.mark.asyncio
    async def test_a_script_otto_does_not_write_has_no_footprint(self) -> None:
        host, held, _pid = await self._held(sibling=False)
        held[0].args = held[0].args[:-4]
        assert await self._judge(host, held) is None
