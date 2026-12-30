"""An expire timer on a host: paused, continued, finished, discarded, confirmed.

Against :class:`~tests.unit.link._timer_host.TimerHost`, whose processes have a
group, a state and a command line, and act on signals. Every wait runs on a
virtual clock, and every event is placed before or after a named command.
"""

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from otto.host.daemon import group_listing, parse_group_listing
from otto.link.commands import (
    clear_script_in,
    earlier_selector_clear_script,
    selector_clear_script,
    timer_argv,
    timer_script_in,
)
from otto.link.hostio import LinkCommandFailedError, LinkHostUnreachableError
from otto.link.netem import NetEmImpairer
from otto.link.params import Selector
from otto.link.sentinel import IMPAIR_PS_COMMAND, ImpairTimer, timer_sentinel
from otto.link.timers import (
    TIMER_WAIT_S,
    ForcedExitNotice,
    HeldTimer,
    confirm_timer,
    continue_timers,
    discard_groups,
    discard_timers,
    find_launch,
    finish_timers,
    hold_timers,
    pause_timers,
    review_timers,
)

from ._timer_host import (
    Proc,
    TimerHost,
    VirtualClock,
    catch_force_exit_hooks,
    clear_steps,
    install_clock,
    stops,
)

DEV = "eth1.100"
PORT = Selector(port=5201, proto="tcp")
WHOLE = timer_sentinel("edge", DEV, None)
WHOLE_LINE = f"4242 05:00 {WHOLE} -c sleep 600 && tc qdisc del dev {DEV} root\n"
SCRIPT = selector_clear_script(NetEmImpairer(), DEV, band=4, selector=PORT)
PORT_TAG = timer_sentinel("edge", DEV, PORT)
PORT_LINE = f"5252 05:00 {PORT_TAG} -c sleep 600 && {SCRIPT}\n"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> VirtualClock:
    return install_clock(monkeypatch)


def _any(_timer: ImpairTimer) -> bool:
    return True


def _host(*lines: str) -> TimerHost:
    host = TimerHost()
    host.timers.seed("".join(lines))
    return host


async def _pause(host: TimerHost) -> list[HeldTimer]:
    held: list[HeldTimer] = []
    await pause_timers(host, _any, held)
    return held


class TestPause:
    @pytest.mark.asyncio
    async def test_no_timer_costs_one_scan(self) -> None:
        host = _host()
        assert await _pause(host) == []
        assert host.commands == [IMPAIR_PS_COMMAND]

    @pytest.mark.asyncio
    async def test_a_waiting_timer_is_stopped_as_a_group_and_seen_stopped(self) -> None:
        host = _host(WHOLE_LINE)
        [held] = await _pause(host)
        assert host.commands == [
            IMPAIR_PS_COMMAND,
            group_listing(),
            "kill -STOP -- -4242",
            group_listing(),
        ]
        assert host.timers.stopped(4242)
        assert (held.group, held.found_stopped, held.clearing) == (4242, False, False)
        assert held.timer == ImpairTimer(4242, "edge", DEV, None)
        assert clear_script_in(held.args) == f"tc qdisc del dev {DEV} root"

    @pytest.mark.asyncio
    async def test_a_paused_timer_that_comes_due_does_nothing_until_it_is_continued(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.timers.fire(4242)
        assert host.timers.cleared == []
        await continue_timers(host, held)
        assert host.timers.cleared == [f"tc qdisc del dev {DEV} root"]
        assert held == []
        assert host.timers.alive() == []

    @pytest.mark.asyncio
    async def test_a_timer_that_is_not_wanted_gets_no_signal(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        held: list[HeldTimer] = []
        await pause_timers(host, lambda timer: timer.selector is None, held)
        assert [t.group for t in held] == [4242]
        assert not host.timers.signalled(5252)
        assert host.timers.running() == [5252]

    @pytest.mark.asyncio
    async def test_a_timer_found_stopped_is_listed_as_found_and_not_signalled(self) -> None:
        host = _host(WHOLE_LINE)
        await _pause(host)
        host.timers.signals.clear()
        [held] = await _pause(host)
        assert held.found_stopped
        assert host.timers.signals == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", stops(SCRIPT))
    async def test_a_timer_in_the_middle_of_its_clear_is_clearing_and_stays_paused(
        self, step: tuple[str, int]
    ) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        host.timers.fire(5252, hold_at=step[0], nth=step[1])
        ran = list(host.timers.cleared)
        waiting, clearing = await _pause(host)
        assert (waiting.group, waiting.clearing) == (4242, False)
        assert (clearing.group, clearing.clearing) == (5252, True)
        assert host.timers.cleared == ran, "a paused clear got on"
        assert clear_script_in(clearing.args) == SCRIPT, "its shell still shows the whole clear"

    @pytest.mark.asyncio
    async def test_a_timer_that_fires_between_the_scan_and_the_listing_is_passed_over(self) -> None:
        host = _host(WHOLE_LINE)
        host.timers.when(group_listing(), lambda: host.timers.fire(4242))
        assert await _pause(host) == []
        assert host.timers.signals == []

    @pytest.mark.asyncio
    async def test_a_timer_that_fires_before_the_signal_leaves_the_list(self) -> None:
        host = _host(WHOLE_LINE)
        host.timers.when("kill -STOP", lambda: host.timers.fire(4242))
        assert await _pause(host) == [], "kill exits 1 for it, and that is not a failure"
        assert host.timers.cleared == [f"tc qdisc del dev {DEV} root"]

    @pytest.mark.asyncio
    async def test_a_shell_that_ended_before_its_child_is_waited_for(self) -> None:
        host = _host(WHOLE_LINE)

        def leader_ends() -> None:
            host.timers.procs = [p for p in host.timers.procs if p.pid != 4242]
            # The child goes on for one more listing.
            host.timers.when(group_listing(), host.timers.procs.clear, after=True)

        host.timers.when(group_listing(), leader_ends)
        assert await _pause(host) == []
        assert host.timers.signals == []

    @pytest.mark.asyncio
    async def test_a_command_the_shell_is_about_to_start_is_the_same_timer(self) -> None:
        """Before its exec, a child still shows the shell's own command line in the scan."""
        host = _host(WHOLE_LINE)
        [leader, child] = host.timers.procs
        child.args = leader.args
        [held] = await _pause(host)
        assert held.group == 4242

    @pytest.mark.asyncio
    async def test_a_held_timer_says_when_it_ends(self, clock: VirtualClock) -> None:
        clock.now = 100.0
        host = _host(f"4242 00:20 {WHOLE} -c sleep 60 && true\n")
        [held] = await _pause(host)
        assert held.ends_at == 140.0

    @pytest.mark.asyncio
    async def test_when_it_ends_is_counted_from_the_scan(self, clock: VirtualClock) -> None:
        """The age is as old as the scan, however long otto takes to identify the timer."""
        clock.now = 100.0
        host = _host(f"4242 00:20 {WHOLE} -c sleep 60 && true\n")
        host.timers.when(group_listing(), lambda: setattr(clock, "now", 109.0))
        [held] = await _pause(host)
        assert held.ends_at == 140.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("child_first", [False, True], ids=["shell first", "child first"])
    async def test_when_it_ends_is_by_the_age_of_its_shell(
        self, clock: VirtualClock, child_first: bool
    ) -> None:
        """A child that has not begun its own command yet is in the scan as well."""
        clock.now = 100.0
        host = _host(f"4242 00:20 {WHOLE} -c sleep 60 && true\n")
        [leader, child] = host.timers.procs
        child.args, child.started = leader.args, clock.now
        if child_first:
            host.timers.procs.reverse()
        [held] = await _pause(host)
        assert (held.group, held.timer.pid, held.ends_at) == (4242, 4242, 140.0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "line",
        [
            f"4242 ? {WHOLE} -c sleep 60 && true\n",
            f"4242 00:20 {WHOLE} -c sleep 1m && true\n",
            f"4242 {'9' * 310} {WHOLE} -c sleep 60 && true\n",
            f"4242 {'9' * 5000} {WHOLE} -c sleep 60 && true\n",
            f"4242 {'9' * 310} {WHOLE} -c sleep {'9' * 310} && true\n",
            f"4242 00:20 {WHOLE} -c sleep {'9' * 310} && true\n",
            f"4242 00:20 {WHOLE} -c sleep {'9' * 5000} && true\n",
        ],
        ids=[
            "age",
            "sleep",
            "an age over all floats",
            "an age over all digits",
            "both over all floats",
            "a sleep over all floats",
            "a sleep over all digits",
        ],
    )
    async def test_an_end_that_cannot_be_read_is_none(self, line: str) -> None:
        [held] = await _pause(_host(line))
        assert held.ends_at is None

    @pytest.mark.asyncio
    async def test_a_refusal_before_the_first_signal(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        shown: list[int] = []
        held: list[HeldTimer] = []

        def refuse(found: list[HeldTimer]) -> None:
            shown.extend(timer.group for timer in found)
            assert held == [], "the caller holds none of them yet"
            raise ValueError("not these")

        with pytest.raises(ValueError, match="not these"):
            await pause_timers(host, _any, held, ready=refuse)
        assert shown == [4242, 5252]
        assert held == []
        assert host.timers.signals == []

    @pytest.mark.asyncio
    async def test_a_process_that_only_mentions_the_tag_is_an_error_and_gets_no_signal(
        self,
    ) -> None:
        host = _host(WHOLE_LINE)
        host.timers.procs.append(Proc(77, 77, f"tail -f {WHOLE} /tmp/x"))
        held: list[HeldTimer] = []
        with pytest.raises(LinkCommandFailedError, match=r"process 77 on test1 carries"):
            await pause_timers(host, _any, held)
        assert held == []
        assert host.timers.signals == [], "nothing may be signalled, the real timer included"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("command", [IMPAIR_PS_COMMAND, group_listing()], ids=["scan", "list"])
    async def test_a_ps_that_fails_is_not_no_timer(self, command: str) -> None:
        host = _host(WHOLE_LINE)
        host.timers.when(command, lambda: setattr(host.timers, "ps_fails", True))
        with pytest.raises(LinkCommandFailedError, match="ps could not list"):
            await _pause(host)
        assert host.timers.signals == []

    @pytest.mark.asyncio
    async def test_a_silent_host_raises_as_a_read_of_it_does(self) -> None:
        host = _host(WHOLE_LINE)
        host.timers.down = True
        with pytest.raises(LinkHostUnreachableError, match="test1"):
            await _pause(host)

    @pytest.mark.asyncio
    async def test_a_signal_that_reaches_only_some_is_judged_group_by_group(
        self, clock: VirtualClock
    ) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        host.timers.deaf["STOP"] = {5252}
        held: list[HeldTimer] = []
        with pytest.raises(LinkCommandFailedError) as failed:
            await pause_timers(host, _any, held)
        assert str(failed.value).startswith("the expire timer(s) 5252 on test1 could not be paused")
        assert [t.group for t in held] == [4242, 5252], "both are the caller's to undo"
        assert clock.now >= TIMER_WAIT_S

    @pytest.mark.asyncio
    async def test_a_timer_whose_child_still_runs_is_not_paused_yet(
        self, clock: VirtualClock
    ) -> None:
        host = _host(WHOLE_LINE)
        host.timers.uneven[4242] = 3
        [held] = await _pause(host)
        assert {p.stat for p in host.timers.procs} == {"T"}
        assert not held.clearing
        assert len(clock.sleeps) == 2, "the shell was stopped in the listings before"

    @pytest.mark.asyncio
    async def test_the_list_is_complete_before_the_first_signal_leaves(self) -> None:
        host = _host(WHOLE_LINE)
        held: list[HeldTimer] = []
        noted: list[list[int]] = []
        host.timers.when("kill -STOP", lambda: noted.append([t.group for t in held]))
        await pause_timers(host, _any, held, on_held=lambda: noted.append([-1]))
        assert noted == [[-1], [4242]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
    async def test_a_cancelled_or_lost_pause_is_on_the_list_and_can_be_undone(
        self, after: bool
    ) -> None:
        """Whether or not the signal took effect, the caller can settle what is on the list."""
        host = _host(WHOLE_LINE)
        held: list[HeldTimer] = []
        task = asyncio.ensure_future(pause_timers(host, _any, held))
        host.timers.when("kill -STOP", lambda: task.cancel() and None, after=after)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host.timers.stopped(4242) is after
        assert [t.group for t in held] == [4242]
        await hold_timers(host, held)
        assert host.timers.stopped(4242)
        await continue_timers(host, held)
        assert host.timers.running() == [4242]

    @pytest.mark.asyncio
    async def test_a_stop_whose_reply_is_lost_leaves_the_timer_on_the_list(self) -> None:
        host = _host(WHOLE_LINE)
        held: list[HeldTimer] = []
        host.timers.when("kill -STOP", lambda: setattr(host.timers, "down", True), after=True)
        with pytest.raises(LinkHostUnreachableError):
            await pause_timers(host, _any, held)
        assert [t.group for t in held] == [4242]
        assert host.timers.stopped(4242)


class TestHold:
    @pytest.mark.asyncio
    async def test_a_timer_that_started_its_clear_since_is_seen_clearing(self) -> None:
        host = _host(PORT_LINE)
        held: list[HeldTimer] = []
        host.timers.when("kill -STOP", lambda: setattr(host.timers, "down", True))
        with pytest.raises(LinkHostUnreachableError):
            await pause_timers(host, _any, held)
        host.timers.down = False
        host.timers.fire(5252, hold_at="tc filter del", nth=2)
        await hold_timers(host, held)
        [timer] = held
        assert timer.clearing
        assert host.timers.stopped(5252)

    @pytest.mark.asyncio
    async def test_timers_that_are_all_paused_are_listed_once_and_not_signalled(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.commands.clear()
        await hold_timers(host, held)
        assert host.commands == [group_listing()]

    @pytest.mark.asyncio
    async def test_one_that_cannot_be_paused_stays_listed_with_how_far_it_is(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        host.timers.fire(5252, hold_at="tc filter del", nth=2)
        host.timers.deaf["STOP"] = {5252}
        held: list[HeldTimer] = []
        with pytest.raises(LinkCommandFailedError, match="could not be paused"):
            await pause_timers(host, _any, held)
        assert await review_timers(host, held) == [5252]
        assert [(t.group, t.clearing) for t in held] == [(4242, False), (5252, True)]


class TestContinueAndFinish:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("act", [continue_timers, finish_timers, discard_timers])
    async def test_nothing_listed_sends_nothing(self, act) -> None:
        host = _host(WHOLE_LINE)
        await act(host, [])
        assert host.commands == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("act", [continue_timers, finish_timers])
    async def test_a_timer_found_stopped_is_never_continued(self, act) -> None:
        host = _host(WHOLE_LINE)
        await _pause(host)
        held = await _pause(host)
        await act(host, held)
        assert host.timers.stopped(4242)
        assert [t.group for t in held] == [4242]
        assert "kill -CONT -- -4242" not in host.commands

    @pytest.mark.asyncio
    async def test_the_continued_timer_is_the_same_process(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        await continue_timers(host, held)
        assert held == []
        assert host.timers.running() == [4242]
        assert host.commands[-2:] == ["kill -CONT -- -4242", group_listing()]

    @pytest.mark.asyncio
    async def test_one_that_is_not_seen_running_stays_listed_and_is_named(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        held = await _pause(host)
        host.timers.deaf["CONT"] = {5252}
        with pytest.raises(LinkCommandFailedError, match=r"timer\(s\) 5252 .* continued"):
            await continue_timers(host, held)
        assert [t.group for t in held] == [5252]
        assert host.timers.running() == [4242]

    @pytest.mark.asyncio
    async def test_kill_exiting_1_for_a_group_that_is_gone_is_not_a_failure(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        held = await _pause(host)
        host.timers.procs = [p for p in host.timers.procs if p.group != 5252]
        await continue_timers(host, held)
        assert held == []
        assert host.timers.running() == [4242]

    @pytest.mark.asyncio
    async def test_finishing_waits_until_the_clear_is_over(self, clock: VirtualClock) -> None:
        host = _host(PORT_LINE)
        host.timers.fire(5252, hold_at="tc filter del", nth=2)
        held = await _pause(host)
        host.timers.lag[5252] = 3
        await finish_timers(host, held)
        assert held == []
        assert host.timers.alive() == []
        assert [s for s in clear_steps(SCRIPT) if s.startswith("tc ")] == host.timers.cleared
        assert len(clock.sleeps) == 3, "it was still clearing in the listings before"

    @pytest.mark.asyncio
    async def test_a_listing_that_fails_after_the_signal_is_an_error(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.timers.when("kill -CONT", lambda: setattr(host.timers, "ps_fails", True))
        with pytest.raises(LinkCommandFailedError, match="ps could not list"):
            await continue_timers(host, held)
        assert [t.group for t in held] == [4242]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
    async def test_a_cancelled_continue_leaves_a_list_that_can_be_tried_again(
        self, after: bool
    ) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        task = asyncio.ensure_future(continue_timers(host, held))
        host.timers.when("kill -CONT", lambda: task.cancel() and None, after=after)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [t.group for t in held] == [4242]
        await continue_timers(host, held)
        assert host.timers.running() == [4242]


class TestDiscard:
    @pytest.mark.asyncio
    async def test_a_discarded_timer_never_fires(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        held = await _pause(host)
        host.timers.fire(4242)
        assert await discard_timers(host, held) == 2
        assert held == []
        assert host.timers.cleared == []
        assert host.commands[-2:] == ["kill -KILL -- -4242 -5252", group_listing()]

    @pytest.mark.asyncio
    async def test_a_timer_found_stopped_is_discarded_too(self) -> None:
        host = _host(WHOLE_LINE)
        await _pause(host)
        held = await _pause(host)
        assert await discard_timers(host, held) == 1
        assert host.timers.alive() == []

    @pytest.mark.asyncio
    async def test_one_that_survives_stays_listed_and_is_named(self) -> None:
        host = _host(WHOLE_LINE, PORT_LINE)
        held = await _pause(host)
        host.timers.deaf["KILL"] = {5252}
        with pytest.raises(LinkCommandFailedError, match=r"timer\(s\) 5252 on test1 survived"):
            await discard_timers(host, held)
        assert [t.group for t in held] == [5252]
        assert await review_timers(host, held) == [], "it is still paused"

    @pytest.mark.asyncio
    async def test_a_survivor_with_one_running_process_is_not_paused(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.timers.procs[0].stat = "S"
        assert await review_timers(host, held) == [4242]

    @pytest.mark.asyncio
    async def test_an_unreadable_listing_is_not_success(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.timers.when("kill -KILL", lambda: setattr(host.timers, "ps_fails", True))
        with pytest.raises(LinkCommandFailedError, match="ps could not list"):
            await discard_timers(host, held)
        assert [t.group for t in held] == [4242]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("listing", "said"),
        [("ps: something else\n\n", "it begins 'ps: something else'"), ("\n", "it is empty")],
        ids=["no process", "empty"],
    )
    async def test_a_listing_with_no_process_does_not_say_that_it_is_gone(
        self, listing: str, said: str
    ) -> None:
        """A listing that worked always holds its own ``ps``."""
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.timers._groups = lambda: listing  # type: ignore[method-assign]
        with pytest.raises(LinkCommandFailedError, match=f"cannot read the .* test1: {said}"):
            await discard_timers(host, held)
        assert [t.group for t in held] == [4242]

    @pytest.mark.asyncio
    async def test_a_listing_of_exited_processes_only_says_that_it_is_gone(self) -> None:
        host = _host(WHOLE_LINE)
        held = await _pause(host)
        host.timers._groups = lambda: "4242 4242 Z\n"  # type: ignore[method-assign]
        assert await discard_timers(host, held) == 1
        assert held == []


async def _launch(host: TimerHost, tag: str = WHOLE) -> None:
    from otto.host.daemon import launch_command

    line = launch_command(tag, timer_argv(f"tc qdisc del dev {DEV} root", 30))
    await host.run(line, sudo=True)


def _cleared(answer: bool) -> Callable[[], Awaitable[bool]]:
    async def cleared() -> bool:
        return answer

    return cleared


class TestConfirm:
    @pytest.mark.asyncio
    async def test_a_running_timer_is_confirmed_by_its_pid(self) -> None:
        host = _host(WHOLE_LINE)
        await _launch(host)
        seen: list[int] = []
        pid = await confirm_timer(
            host, WHOLE, known={4242}, seen=seen, cleared=_cleared(answer=False)
        )
        assert pid == host.timers.newest()
        assert seen == [pid], "the timer that was there before is not the new one"

    @pytest.mark.asyncio
    async def test_the_tag_need_not_be_an_expire_timers(self) -> None:
        """The bed tests' safety timers are launched and confirmed the same way."""
        host = _host(WHOLE_LINE)
        await _launch(host, "otto-test-timer")
        waiting = _cleared(answer=False)
        pid = await confirm_timer(host, "otto-test-timer", known=(), seen=[], cleared=waiting)
        assert pid == host.timers.newest()
        host.timers.fire(pid, hold_at="tc qdisc del")
        with pytest.raises(LinkCommandFailedError, match="did not start"):
            await confirm_timer(host, "otto-test-timer", known=(), seen=[], cleared=waiting)

    @pytest.mark.asyncio
    async def test_a_timer_that_is_done_before_it_is_looked_for_is_a_success(self) -> None:
        host = _host()
        await _launch(host)
        host.timers.fire(host.timers.newest())
        pid = await confirm_timer(host, WHOLE, known=(), seen=[], cleared=_cleared(answer=True))
        assert pid == 0

    @pytest.mark.asyncio
    async def test_a_timer_in_the_middle_of_its_clear_is_followed_to_its_end(self) -> None:
        host = _host()
        await _launch(host)
        new = host.timers.newest()
        host.timers.fire(new, hold_at="tc qdisc del")
        asked: list[bool] = []

        async def cleared() -> bool:
            asked.append(bool(host.timers.alive()))
            return True

        host.timers.when(group_listing(), lambda: host.timers.end(new), after=True)
        seen: list[int] = []
        assert await confirm_timer(host, WHOLE, known=(), seen=seen, cleared=cleared) == 0
        assert seen == [new]
        assert asked == [False], "the tree is only asked about once the timer is gone"

    @pytest.mark.asyncio
    async def test_a_launch_that_shows_up_late_is_waited_for(self, clock: VirtualClock) -> None:
        host = _host()
        host.timers.launch_hidden = 4
        await _launch(host)
        pid = await confirm_timer(host, WHOLE, known=(), seen=[], cleared=_cleared(answer=False))
        assert pid == host.timers.newest()
        assert 0 < clock.now < TIMER_WAIT_S

    @pytest.mark.asyncio
    async def test_a_timer_that_is_never_seen_over_an_impaired_tree_is_an_error(
        self, clock: VirtualClock
    ) -> None:
        host = _host()
        host.timers.launch_hidden = -1
        await _launch(host)
        with pytest.raises(LinkCommandFailedError, match="the expire timer did not start on test1"):
            await confirm_timer(host, WHOLE, known=(), seen=[], cleared=_cleared(answer=False))
        assert clock.now >= TIMER_WAIT_S

    @pytest.mark.asyncio
    async def test_a_new_timer_that_is_stopped_is_not_confirmed_but_is_seen(self) -> None:
        host = _host()
        await _launch(host)
        new = host.timers.newest()
        for proc in host.timers.procs:
            proc.stat = "T"
        seen: list[int] = []
        with pytest.raises(LinkCommandFailedError, match="did not start"):
            await confirm_timer(host, WHOLE, known=(), seen=seen, cleared=_cleared(answer=True))
        assert seen == [new]

    @pytest.mark.asyncio
    async def test_a_launched_timer_is_discarded_even_without_its_shell(self) -> None:
        host = _host(WHOLE_LINE)
        await _launch(host)
        new = host.timers.newest()
        host.timers.procs = [p for p in host.timers.procs if p.pid != new]
        await discard_groups(host, [new, 78787])
        assert host.timers.alive() == [4242]
        assert host.timers.signals == [f"kill -KILL -- -{new}"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("others", "sure"),
        [
            ([], True),
            ([(2, WHOLE_LINE)], True),
            ([(2, "the same")], False),
        ],
        ids=["alone", "beside an older one", "beside its double"],
    )
    async def test_a_launch_that_was_never_confirmed_is_told_by_its_script_and_its_start(
        self, others: list[tuple[int, str]], sure: bool, clock: VirtualClock
    ) -> None:
        host = _host(*[line for _, line in others if line != "the same"])
        since = clock.now
        await _launch(host)
        new = host.timers.newest()
        if not sure:
            await _launch(host)
        [args] = [p.args for p in host.timers.procs if p.pid == new]
        script = timer_script_in(args)
        assert script is not None
        clock.now += 9
        found = await find_launch(host, WHOLE, known=(), script=script, since=since)
        assert found[new] is sure
        assert all(this is (sure and group == new) for group, this in found.items())


# What ``ps`` printed for a paused stand-in timer, kept as it was captured: procps
# 3.3.10 in a centos:7 container, and procps-ng 4 on a current guest.
MEASURED_CENTOS7 = """\
    191     191 Ts   otto-measure:pause -c sleep 3 && date +%s.%N > /tmp/otto-measure-fired && sleep 1 && echo done >> /tmp/otto-measure-fired
    193     191 T    sleep 3
"""  # noqa: E501 - a capture is kept as it was printed
MEASURED_MODERN = """\
 146291  146291 Ts   otto-measure:pause -c sleep 3 && date +%s.%N > /tmp/otto-measure-fired && sleep 1 && echo done >> /tmp/otto-measure-fired
 146293  146291 T    sleep 3
"""  # noqa: E501 - a capture is kept as it was printed
MEASURED_SCRIPT = (
    "date +%s.%N > /tmp/otto-measure-fired && sleep 1 && echo done >> /tmp/otto-measure-fired"
)

ANY_SIDE = Selector(port=5201)
# group_listing()'s lines for a real timer of ANY_SIDE on band 4 of
# eth1.100, as otto 0.23 started it, kept as they were printed. Never written by the product:
# that is what these check.
SELECTOR_LISTINGS = {
    "centos7": """\
     16      16 Ss   otto-impair:v3:edge:eth1.100:5201::: -c sleep 600 && tc filter del dev eth1.100 parent 1: pref 440 protocol ip u32 && tc filter del dev eth1.100 parent 1: pref 441 protocol ip u32 && tc filter del dev eth1.100 parent 1: pref 1440 protocol ip u32 && tc filter del dev eth1.100 parent 1: pref 1441 protocol ip u32 && tc qdisc del dev eth1.100 parent 1:4 handle 40: && if ! tc qdisc show dev eth1.100 | grep -q "parent 1:"; then tc qdisc del dev eth1.100 root; fi
     19      16 S    sleep 600
""",  # noqa: E501 - a capture is kept as it was printed
    "modern": """\
 751567  751567 Ss   otto-impair:v3:edge:eth1.100:5201::: -c sleep 600 && tc filter del dev eth1.100 parent 1: pref 440 protocol ip u32 && tc filter del dev eth1.100 parent 1: pref 441 protocol ip u32 && tc filter del dev eth1.100 parent 1: pref 1440 protocol ip u32 && tc filter del dev eth1.100 parent 1: pref 1441 protocol ip u32 && tc qdisc del dev eth1.100 parent 1:4 handle 40: && if ! tc qdisc show dev eth1.100 | grep -q "parent 1:"; then tc qdisc del dev eth1.100 root; fi
""",  # noqa: E501 - a capture is kept as it was printed
}


class TestClearScriptIn:
    """A timer's own clear command, as ``ps`` prints it, compared whole."""

    @pytest.mark.parametrize(
        "listing", [MEASURED_CENTOS7, MEASURED_MODERN], ids=["centos7", "modern"]
    )
    def test_a_measured_listing_gives_the_whole_script_back(self, listing: str) -> None:
        [[leader, child]] = parse_group_listing(listing).values()
        assert clear_script_in(leader.args) == MEASURED_SCRIPT
        assert clear_script_in(child.args) is None
        assert leader.stopped
        assert child.stopped

    @pytest.mark.parametrize("userland", SELECTOR_LISTINGS)
    def test_a_captured_selector_timer_carries_an_earlier_ottos_script(self, userland: str) -> None:
        listing = SELECTOR_LISTINGS[userland]
        [[leader, *_child]] = parse_group_listing(listing).values()
        wanted = earlier_selector_clear_script(NetEmImpairer(), DEV, band=4, selector=ANY_SIDE)
        assert clear_script_in(leader.args) == wanted
        for cut in (1, 20, len(wanted) - 1):
            assert clear_script_in(leader.args[:-cut]) != wanted

    @pytest.mark.parametrize("pad", ["", " ", "\n"], ids=["bare", "trailing space", "newline"])
    def test_the_whole_script_comes_back(self, pad: str) -> None:
        assert clear_script_in(f"{PORT_TAG} -c sleep 30 && {SCRIPT}{pad}") == SCRIPT

    @pytest.mark.parametrize("cut", [1, 20, len(SCRIPT) - 1])
    def test_a_line_that_was_cut_short_never_reads_as_the_whole_script(self, cut: int) -> None:
        assert clear_script_in(f"{PORT_TAG} -c sleep 30 && {SCRIPT[:-cut]}") != SCRIPT

    @pytest.mark.parametrize("args", ["", WHOLE, f"{WHOLE} -c sleep 30", "sleep 30", "bash -c x"])
    def test_a_line_that_is_no_timer_has_none(self, args: str) -> None:
        assert clear_script_in(args) is None


class TestTheNoticeOnAForcedExit:
    """A forced exit abandons the undo: what is left paused has to be said by then."""

    def test_it_writes_the_last_text_and_goes_away_when_there_is_none(
        self, monkeypatch, capfd
    ) -> None:
        hooks = catch_force_exit_hooks(monkeypatch)
        notice = ForcedExitNotice()
        notice.say("")
        assert hooks == [], "a call that has nothing to say registers nothing"
        notice.say("one thing")
        notice.say("another thing")
        [hook] = hooks
        hook()
        assert capfd.readouterr().err == "otto: another thing\n"
        notice.say("")
        assert hooks == []

    @pytest.mark.asyncio
    async def test_the_hook_is_in_place_before_the_first_signal(self, monkeypatch) -> None:
        hooks = catch_force_exit_hooks(monkeypatch)
        host = _host(WHOLE_LINE)
        registered: list[int] = []
        host.timers.when("kill -STOP", lambda: registered.append(len(hooks)))
        await pause_timers(host, _any, [], on_held=lambda: ForcedExitNotice().say("held"))
        assert registered == [1]
