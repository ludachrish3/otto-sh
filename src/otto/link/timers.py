"""The life of an expire timer on a host: find it, pause it, continue it, discard it, confirm it.

A timer is a shell that leads its own process group. The group's one other
member is its ``sleep`` until the time comes, and then whichever command of
its clear is running. So a timer is signalled as a group, and every question
about it (is it paused, is it gone, has it started its clear) is answered by
reading the host's processes back, never by ``kill``'s exit status or by
waiting a while.

Whoever changes an impairment pauses its timers first, so none of them can act
on a tree that is being changed, and then discards or continues them
(:mod:`otto.link.sitecore` decides which). A paused timer keeps its original
end time: continued after it, the timer clears at once.

The bounds here turn a hang into an error. Nothing waits for a fixed time.
"""

import contextlib
import math
import os
import re
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from typing_extensions import final

from ..host import daemon
from ..host.daemon import (
    GroupMember,
    group_listing,
    parse_group_listing,
    ps_failed,
    signal_groups_command,
)
from ..host.exit_status import ran_to_its_end
from .commands import TimerScript, as_seconds, timer_script_in
from .hostio import (
    LinkCommandFailedError,
    LinkHostUnreachableError,
    exec_read,
    exec_result,
    root_run,
)
from .sentinel import IMPAIR_PS_COMMAND, ImpairTimer, parse_impair_ps, parse_impair_timer

__all__ = [
    "TIMER_POLL_S",
    "TIMER_WAIT_S",
    "ForcedExitNotice",
    "HeldTimer",
    "confirm_timer",
    "continue_timers",
    "discard_groups",
    "discard_timers",
    "find_launch",
    "find_timers",
    "finish_timers",
    "hold_timers",
    "identify_timers",
    "left_behind",
    "pause_timers",
    "pids_text",
    "review_timers",
    "scan_all_timers",
    "scan_timers",
    "timer_groups",
]

TIMER_WAIT_S = 10.0
"""How long a timer gets to be seen paused, running, done or started, before that is an error."""

TIMER_POLL_S = 0.2
"""How often a host's processes are read again while a timer has not got there yet."""

_LAUNCH_SLACK_S = 3.0
"""How far the age that ``ps`` prints for a timer may be from its launch. That is whole seconds,
and the launch takes a moment."""

_SLEEP_RE = re.compile(r"sleep \d+")
_WAITING_MEMBERS = 2
"""A timer that has not started its clear is two processes: the shell and its ``sleep``."""

_Groups = dict[int, list[GroupMember]]


@final
@dataclass(slots=True)
class HeldTimer:
    """One timer that was paused, or found paused, and what to know before letting it go."""

    timer: ImpairTimer

    group: int
    """Its process group, which is also its shell's pid."""

    args: str
    """Its shell's command line, which holds its clear script."""

    found_stopped: bool
    """It was already paused when it was found, by an otto that still holds it or was killed.

    It is never continued, because otto cannot tell whether it may run.
    """

    clearing: bool = False
    """It is past its ``sleep``, so it has started its clear."""

    ends_at: float | None = None
    """When its ``sleep`` ends or ended, on :data:`otto.host.daemon.clock`; ``None`` when its age or
    the length of its sleep cannot be read. The age of its shell stands for that of the ``sleep``,
    and ``ps`` prints whole seconds, so it is about right and no better."""


@final
@dataclass(slots=True)
class ForcedExitNotice:
    """What otto prints about one host when it is forced to exit.

    A forced exit abandons whatever otto was undoing, and the warnings it had
    not given yet. The text is made whenever there is something new to say.
    The hook only writes it out, because it may run while another thread is
    stuck holding any lock.
    """

    text: bytes = b""
    """What the hook writes; empty when there is nothing to say."""

    _unregister: Callable[[], None] | None = field(default=None, repr=False)

    def say(self, text: str) -> None:
        """Make *text* what is printed; with an empty one, take the notice back."""
        self.text = f"otto: {text}\n".encode() if text else b""
        if text and self._unregister is None:
            # Imported here: only a call that has something to say needs the lifecycle.
            from ..lifecycle import register_force_exit_hook

            self._unregister = register_force_exit_hook(self._write)
        elif not text and self._unregister is not None:
            self._unregister()
            self._unregister = None

    def _write(self) -> None:
        if self.text:
            with contextlib.suppress(OSError):
                os.write(2, self.text)


async def timer_groups(host: Any) -> dict[int, list[GroupMember]]:
    """Read *host*'s process groups, without the processes that have already exited.

    The listing is not filtered, so one that worked holds at least the ``ps``
    that made it. One with no process in it, empty or not, is an answer that
    was lost or cut off, never a host where nothing runs.

    Raises:
        LinkCommandFailedError: ``ps`` could not list them, or otto cannot
            read a process in what came back. No caller may go on from it.
        LinkHostUnreachableError: *host* did not answer.
    """
    listed = (await exec_read(host, group_listing())).output
    if ps_failed(listed):
        raise LinkCommandFailedError(f"ps could not list the processes on {host.id}")
    everything = parse_group_listing(listed)
    if not everything:
        first = next(iter(listed.strip().splitlines()), "")
        raise LinkCommandFailedError(
            f"otto cannot read the process listing of {host.id}: "
            + (f"it begins {first!r}" if first else "it is empty")
        )
    groups = {
        group: [member for member in members if not member.gone]
        for group, members in everything.items()
    }
    return {group: members for group, members in groups.items() if members}


def _tag(member: GroupMember) -> str:
    """Return the first word of a process's command line, where a timer carries its tag."""
    return member.args.split(maxsplit=1)[0] if member.args else ""


def _leader(groups: _Groups, group: int) -> GroupMember | None:
    return next((m for m in groups.get(group, []) if m.pid == group), None)


def _is_waiting(groups: _Groups, group: int, *, tagged: Callable[[str], bool]) -> bool:
    """Whether *group* is a timer still in its ``sleep``: the *tagged* shell, and the ``sleep``."""
    members, leader = groups.get(group, []), _leader(groups, group)
    if leader is None or len(members) != _WAITING_MEMBERS:
        return False
    [other] = [m for m in members if m is not leader]
    return tagged(_tag(leader)) and _SLEEP_RE.fullmatch(other.args) is not None


async def review_timers(host: Any, timers: list[HeldTimer]) -> list[int]:
    """Bring *timers* up to date with *host*'s processes, and return the groups not wholly stopped.

    The one reading of a listing for held timers: one that is gone leaves the
    list, and each one left says whether it has started its clear.
    """
    groups = await timer_groups(host)
    timers[:] = [t for t in timers if t.group in groups]
    for timer in timers:
        timer.clearing = not _is_waiting(
            groups,
            timer.group,
            tagged=lambda tag, pid=timer.group: parse_impair_timer(pid, tag) is not None,
        )
    return _awake(groups, [t.group for t in timers])


def _awake(groups: _Groups, among: Iterable[int]) -> list[int]:
    """Return which groups *among* have a process that is not stopped: those a pause is sent to.

    Its shell alone does not tell. One that was stopped by hand may have left
    its ``sleep`` running.
    """
    return [group for group in among if any(not m.stopped for m in groups[group])]


def pids_text(groups: Iterable[int]) -> str:
    """Return the pids of the timers that lead *groups*, as every message prints them."""
    return ", ".join(str(group) for group in sorted(groups))


def left_behind(host: Any, timers: Iterable[HeldTimer], advice: str) -> str:
    """Say what *timers* may do when otto lets go of them now, with the *advice* to end that."""
    return (
        f"expire timer(s) {pids_text(t.group for t in timers)} on {host.id} may be left behind: a "
        "paused one never clears its impairment, and a running one may still clear the "
        f"interface: {advice}"
    )


async def _until(check: Callable[[], Awaitable[bool]], *, failed: Callable[[], str]) -> None:
    """Poll *check* until it is true; raise *failed*'s sentence when the bound runs out.

    On :mod:`otto.host.daemon`'s clock and sleep, so a test moves both.
    """
    from ..utils import WaitTimeoutError, wait_for_async

    try:
        await wait_for_async(
            check,
            TIMER_WAIT_S,
            interval=TIMER_POLL_S,
            on_timeout=failed,
            clock=daemon.clock,
            sleep=daemon.sleep,
        )
    except WaitTimeoutError as e:
        raise LinkCommandFailedError(str(e)) from None


async def scan_timers(host: Any, wanted: Callable[[ImpairTimer], bool]) -> list[ImpairTimer]:
    """Return the timers *host* lists that *wanted* accepts.

    Raises:
        LinkCommandFailedError: ``ps`` could not list them.
        LinkHostUnreachableError: *host* did not answer.
    """
    listed = (await exec_read(host, IMPAIR_PS_COMMAND)).output
    return [timer for timer in _timers_in(host, listed) if wanted(timer)]


async def scan_all_timers(host: Any) -> list[ImpairTimer]:
    """Return every timer *host* lists, and none when *host* does not answer.

    A connection lost in the middle of the scan is no answer either: it comes
    back as a result with no exit status.

    Raises:
        LinkCommandFailedError: *host* answered, and ``ps`` could not list them.
    """
    try:
        result = await exec_result(host, IMPAIR_PS_COMMAND)
    except LinkHostUnreachableError:
        return []
    if not result.is_ok and not ran_to_its_end(result):
        return []
    result.raise_for_status(error=LinkCommandFailedError, host=host.id)
    return _timers_in(host, result.output)


def _timers_in(host: Any, listed: str) -> list[ImpairTimer]:
    """Return the timers in the scan's output, or raise when it says that ``ps`` failed."""
    if ps_failed(listed):
        raise LinkCommandFailedError(f"ps could not list the expire timers on {host.id}")
    return parse_impair_ps(listed)


async def pause_timers(
    host: Any,
    wanted: Callable[[ImpairTimer], bool],
    into: list[HeldTimer],
    *,
    on_held: Callable[[], None] | None = None,
    ready: Callable[[list[HeldTimer]], None] | None = None,
) -> None:
    """Pause every timer on *host* that *wanted* accepts, and list each one in *into*.

    With no such timer this is one command. A timer is put in *into* before
    the first signal is sent, and leaves it only when it is seen gone. So
    *into* is right at every moment, for a caller that is cancelled or whose
    host stops answering half-way. *on_held* runs between the two.

    *ready* gets the timers that were found before any of that. When it raises,
    nothing was signalled and *into* has none of them.

    A timer found already paused is listed as :attr:`HeldTimer.found_stopped`.
    One that is past its sleep is listed as :attr:`HeldTimer.clearing` and
    stays paused: whether it may finish depends on the tree, which the caller
    reads.

    Raises:
        LinkHostUnreachableError: *host* did not answer.
        LinkCommandFailedError: ``ps`` failed, a process that carries a
            timer's tag is not a timer (nothing is signalled then), or a
            timer was not seen paused in time.
    """
    found: list[HeldTimer] = []
    awake = await find_timers(host, wanted, found)
    if not found:
        return
    if ready is not None:
        ready(found)
    into.extend(found)
    if on_held is not None:
        on_held()
    await _stop(host, into, awake)


async def find_timers(
    host: Any, wanted: Callable[[ImpairTimer], bool], found: list[HeldTimer]
) -> list[int]:
    """List in *found* every timer on *host* that *wanted* accepts, and when each one ends.

    None is touched. Returns the groups of those that are not all stopped. With
    no such timer this is one command. The errors are :func:`identify_timers`'s.
    """
    timers = await scan_timers(host, wanted)
    scanned = daemon.clock()
    return await identify_timers(host, timers, found, scanned=scanned) if timers else []


async def hold_timers(host: Any, timers: list[HeldTimer]) -> None:
    """Make sure every one of *timers* is paused, and read again which have started to clear.

    For a caller that was interrupted while it paused them, and cannot know
    how far that got. A timer that is gone leaves the list.
    """
    if not timers:
        return
    awake = await review_timers(host, timers)
    if awake:
        await _stop(host, timers, awake)


async def identify_timers(
    host: Any,
    timers: list[ImpairTimer],
    found: list[HeldTimer],
    *,
    scanned: float | None = None,
) -> list[int]:
    """List in *found* the process group each scanned timer leads; return those not all stopped.

    A timer that ended since the scan has no process left and is passed over.
    One whose shell ended before the command it started is waited for. A
    process that only mentions a timer's tag never settles, and is the error
    this raises: its group is not otto's to signal.

    *scanned* is when the scan showed their ages. Without it none of them says
    when it ends.
    """
    ages = {timer.pid: timer.age_seconds for timer in timers}
    by_group: dict[int, HeldTimer] = {}
    unsettled: list[int] = []
    awake: list[int] = []

    async def settled() -> bool:
        groups = await timer_groups(host)
        group_of = {m.pid: m.group for members in groups.values() for m in members}
        by_group.clear()
        unsettled.clear()
        for timer in timers:
            # A command the shell is about to start still shows the shell's own
            # command line, so the scan can list one timer under two pids.
            group = group_of.get(timer.pid, timer.pid)
            if group not in groups:
                continue
            leader = _leader(groups, group)
            if leader is None or parse_impair_timer(timer.pid, _tag(leader)) != timer:
                unsettled.append(timer.pid)
                continue
            by_group[group] = HeldTimer(
                replace(timer, pid=group, age_seconds=ages.get(group)),
                group,
                leader.args,
                found_stopped=leader.stopped,
                ends_at=_end_of(leader.args, ages.get(group), scanned),
            )
        awake[:] = _awake(groups, by_group)
        return not unsettled

    await _until(
        settled,
        failed=lambda: (
            f"process {pids_text(unsettled)} on {host.id} carries an expire timer's tag, but otto "
            "cannot tell that it is one, so nothing was paused and nothing was changed"
        ),
    )
    found.extend(by_group.values())
    return awake


def _end_of(args: str, age: int | None, scanned: float | None) -> float | None:
    """Return when the timer with the command line *args*, *age* seconds old at *scanned*, ends."""
    script = timer_script_in(args)
    if script is None or age is None or scanned is None:
        return None
    ends = scanned - as_seconds(age) + script.sleep
    return ends if math.isfinite(ends) else None


async def _stop(host: Any, timers: list[HeldTimer], running: list[int]) -> None:
    """Pause the groups *running*, then wait until everything in *timers* is paused or gone."""
    if running:
        await root_run(host, signal_groups_command("STOP", running))
    awake: list[int] = []

    async def stopped() -> bool:
        awake[:] = await review_timers(host, timers)
        return not awake

    await _until(
        stopped,
        failed=lambda: f"the expire timer(s) {pids_text(awake)} on {host.id} could not be paused",
    )


async def continue_timers(host: Any, timers: list[HeldTimer]) -> None:
    """Let *timers* run on, leaving out those that were found paused.

    Each one leaves the list once it is seen running or gone. When only some
    of them got the signal, the others stay listed and are named in the error.
    """
    await _let_go(
        host, timers, "continued", done=lambda members: not any(m.stopped for m in members)
    )


async def finish_timers(host: Any, timers: list[HeldTimer]) -> None:
    """Let *timers* finish the clear they have started, and wait until each one is gone.

    Those found paused are left out, as in :func:`continue_timers`.
    """
    await _let_go(host, timers, "seen to finish its clear", done=lambda members: not members)


async def _let_go(
    host: Any,
    timers: list[HeldTimer],
    what: str,
    *,
    done: Callable[[list[GroupMember]], bool],
) -> None:
    """Continue *timers* and wait until *done* holds for each one's processes."""
    waiting = {t.group for t in timers if not t.found_stopped}
    if not waiting:
        return
    await root_run(host, signal_groups_command("CONT", waiting))

    async def settled() -> bool:
        groups = await timer_groups(host)
        waiting.difference_update([g for g in waiting if done(groups.get(g, []))])
        timers[:] = [t for t in timers if t.found_stopped or t.group in waiting]
        return not waiting

    await _until(
        settled,
        failed=lambda: f"the expire timer(s) {pids_text(waiting)} on {host.id} could not be {what}",
    )


async def discard_timers(host: Any, timers: list[HeldTimer]) -> int:
    """Kill *timers* and return how many were seen gone; each one leaves the list then.

    A paused timer that is killed never runs its clear.

    Raises:
        LinkCommandFailedError: a timer is still there, or ``ps`` could not say.
        LinkHostUnreachableError: *host* did not answer.
    """
    if not timers:
        return 0
    count, left = len(timers), [t.group for t in timers]
    try:
        await _kill_groups(host, left)
    finally:
        timers[:] = [t for t in timers if t.group in left]
    return count


async def _kill_groups(host: Any, left: list[int]) -> None:
    """Kill the groups *left*, take each one that is seen gone out of it, and raise for the rest."""

    async def scan() -> list[int]:
        groups = await timer_groups(host)
        left[:] = [group for group in left if group in groups]
        return left

    await root_run(host, signal_groups_command("KILL", left))
    if await daemon.rescan_until_exited(scan, bool):
        raise LinkCommandFailedError(
            f"the expire timer(s) {pids_text(left)} on {host.id} survived their kill"
        )


async def confirm_timer(
    host: Any,
    sentinel: str,
    *,
    known: Collection[int],
    seen: list[int],
    cleared: Callable[[], Awaitable[bool]],
    script: TimerScript | None = None,
) -> int:
    """Wait until the timer just launched with *sentinel* is in its ``sleep``, and return its pid.

    *sentinel* is any tag that :func:`~otto.host.daemon.launch_command` was
    given for a :func:`~otto.link.commands.timer_argv`, an expire timer's or not.

    *known* are the groups that carried *sentinel* before the launch. Every
    other group that shows up with it, and with *script* if there is one, is
    added to *seen* at once, whatever state it is in.

    A short timer on a slow host may be done before it is looked for. So 0 is
    returned when nothing of the new timer is left and *cleared* says that
    the tree is what the timer leaves behind.

    Raises:
        LinkCommandFailedError: neither happened within the bound, or ``ps``
            could not list the processes.
        LinkHostUnreachableError: *host* did not answer.
    """
    running: list[int] = []

    async def accounted_for() -> bool:
        groups = await timer_groups(host)
        seen.extend(
            group
            for group, members in groups.items()
            if group not in known
            and group not in seen
            and any(
                _tag(m) == sentinel and script in (None, timer_script_in(m.args)) for m in members
            )
        )
        running[:] = [
            group
            for group in seen
            if _is_waiting(groups, group, tagged=lambda tag: tag == sentinel)
            and not any(member.stopped for member in groups[group])
        ]
        if running:
            return True
        return not any(group in groups for group in seen) and await cleared()

    await _until(accounted_for, failed=lambda: f"the expire timer did not start on {host.id}")
    return running[0] if running else 0


async def find_launch(
    host: Any, sentinel: str, *, known: Collection[int], script: TimerScript, since: float
) -> dict[int, bool]:
    """Return the timers with *sentinel* that are not in *known*, by their groups.

    For a launch that was never confirmed. The value says whether it is that
    launch: the only one that runs *script*, and as old as a launch at *since*
    is. Another otto can have started one like it for the same site since.
    """
    found: list[HeldTimer] = []
    like = parse_impair_timer(0, sentinel)
    await find_timers(host, lambda timer: replace(timer, pid=0) == like, found)
    new = [timer for timer in found if timer.group not in known]
    alike = [
        timer.group
        for timer in new
        if timer_script_in(timer.args) == script
        and timer.ends_at is not None
        and abs(timer.ends_at - script.sleep - since) <= _LAUNCH_SLACK_S
    ]
    return {timer.group: alike == [timer.group] for timer in new}


async def discard_groups(host: Any, launched: Collection[int]) -> None:
    """Kill the timers *launched*, by their groups, as far as they are still there.

    A group is killed by its number, even when the shell that carried the tag
    is gone and only a command it started is left.
    """
    groups = await timer_groups(host)
    left = [group for group in launched if group in groups]
    if left:
        await _kill_groups(host, left)
