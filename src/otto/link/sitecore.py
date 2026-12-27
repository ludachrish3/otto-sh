"""Read, impair, clear and restore one interface on one host.

Every function here works on one :class:`~otto.link.site.Site` at a time and
knows nothing of a link's placements, its list of changed sites or its report:
:mod:`otto.link.manage` walks the sites and hands each one here. The order
of the host's commands is the contract: capability check, the protection
refusals, pause the timers, read, settle what the timers were doing, the
refusals, merge and validate, apply, read back, verify, launch the new timer
and confirm it, discard the old ones.

**An expire timer never acts on a tree that is being changed.** A change pauses
its own timers before it reads the tree (:mod:`otto.link.timers`). A change
that succeeds discards them; one that fails lets them run on with their
original end time. A timer may run on only while the tree still holds what it
clears, its footprint (:func:`footprints`): any other timer can only remove
somebody else's impairment, so it is discarded.

On an interface otto depends on, the change is built behind a guard that keeps
otto's own traffic unimpaired. The guard goes in first and is read back before
any impairment is sent.
"""

import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..host.errors import UnsupportedOnUserlandError
from .commands import (
    clear_script_in,
    selector_clear_script,
    site_plan,
    timer_argv,
    whole_clear_script,
)
from .hostio import (
    VERIFY_FAILED,
    LinkCommandFailedError,
)
from .hostio import exec_read as _exec
from .hostio import root_run as _root_run
from .params import (
    FIRST_SELECTOR_BAND,
    MAX_SELECTORS,
    Guard,
    ImpairmentParams,
    LinkImpairer,
    ScopedState,
    Selector,
    collides,
    equivalent,
)
from .placement import parse_ip_link
from .sentinel import ImpairTimer, timer_sentinel
from .site import Site, SiteOwner, SiteRecord
from .timers import (
    ForcedExitNotice,
    HeldTimer,
    confirm_timer,
    continue_timers,
    discard_launched,
    discard_timers,
    finish_timers,
    hold_timers,
    identify_timers,
    left_behind,
    pause_timers,
    pids_text,
    review_timers,
    scan_all_timers,
)

if TYPE_CHECKING:
    from .protect import ProtectedTraffic

logger = logging.getLogger(__name__)

Launch = Callable[[Any, str, list[str]], Awaitable[Any]]
"""Starts one sentinel-tagged daemon: called as ``launch(host, sentinel, argv)``."""


def wants_timer(merged: ImpairmentParams, expire: int | None) -> bool:
    """Whether a change that leaves *merged* applied starts an expire timer.

    A change that leaves nothing applied has nothing for a timer to clear.
    """
    return expire is not None and not merged.is_empty()


@final
@dataclass(frozen=True, slots=True)
class TreeOutputs:
    """One read of a site: what the host printed, and what the impairer made of it."""

    qdisc: str
    filters: str
    """Empty for an impairer whose read is one command."""

    state: ScopedState


async def read_site(host: Any, impairer: LinkImpairer, site: Site) -> ScopedState:
    """Read *site*'s impairment shape on *host*: :func:`read_tree`'s state."""
    return (await read_tree(host, impairer, site)).state


async def read_tree(host: Any, impairer: LinkImpairer, site: Site) -> TreeOutputs:
    """Read *site*'s full impairment shape on *host* as a :class:`~otto.link.params.ScopedState`.

    The outputs are kept beside it: a tree in the middle of a selector's clear
    reads as foreign, and only the outputs tell it from somebody else's.

    Scoped-capable and guard-capable impairers read qdisc + filters and
    discriminate all four kinds, with the guard a tree holds; legacy impairers
    keep their single-command read and can only ever report ``clean`` or
    ``whole`` (their read contract predates selectors).
    """
    netdev = site.netdev
    if impairer.supports_selectors or impairer.supports_guard:
        qdisc_cmd, filter_cmd = impairer.scoped_read_commands(netdev=netdev)
        qdisc_out = (await _exec(host, qdisc_cmd)).output
        filter_out = (await _exec(host, filter_cmd)).output
        state = impairer.parse_scoped(qdisc_output=qdisc_out, filter_output=filter_out)
        return TreeOutputs(qdisc_out, filter_out, state)
    output = (await _exec(host, impairer.read_command(netdev))).output
    params = impairer.parse_read(output)
    whole = ScopedState.whole_link(params=params) if params is not None else ScopedState.clean()
    return TreeOutputs(output, "", whole)


def ensure_not_foreign(host: Any, netdev: str, state: ScopedState) -> None:
    """Refuse to mutate a root qdisc otto did not generate.

    A ``ValueError``, matching the package's convention for a STRUCTURAL
    refusal: nothing failed, otto is declining. That is what makes a sweep skip
    the link rather than collect it as a failure — a foreign qdisc was never
    otto's impairment, so "repair every link" has nothing to do here. The
    single-link paths still refuse loudly: the CLI catches ``ValueError`` and
    ``RuntimeError`` alike.
    """
    if state.kind == "foreign":
        raise ValueError(
            f"{host.id}/{netdev} has a foreign qdisc otto did not create — "
            "refusing to modify it (clear it manually with tc if it is expendable)"
        )


def ensure_selector_capable(host: Any, impairer: LinkImpairer) -> None:
    """Refuse ``--port`` routed to an impairer that cannot scope by selector."""
    if not impairer.supports_selectors:
        name = getattr(host, "impairer", None) or type(impairer).__name__
        raise ValueError(
            f"impairer {name!r} does not support port-scoped impairment (--port); "
            f"host {host.id!r} needs a selector-capable impairer"
        )


def ensure_guard_capable(host: Any, impairer: LinkImpairer, protection: "ProtectedTraffic") -> None:
    """Refuse an interface that needs a guard when the host's impairer cannot build one."""
    if protection.guard is None or impairer.supports_guard:
        return
    name = getattr(host, "impairer", None) or type(impairer).__name__
    leg = protection.legs[0].describe() if protection.legs else "traffic otto depends on"
    raise ValueError(
        f"refusing to impair {protection.netdev!r} on {host.id!r}: it carries {leg}, "
        f"and the host's impairer {name!r} cannot build a guard"
    )


def ensure_queue_length(host: Any, netdev: str, qlen: int) -> None:
    """Refuse a guarded tree on a device whose transmit queue length is 0."""
    if qlen == 0:
        raise ValueError(
            f"refusing to impair {netdev!r} on {host.id!r}: its transmit queue length is 0, "
            "and a guarded tree's bands are sized from it"
        )


def _port_spec(selector: Selector) -> str:
    """Return *selector*'s port as the CLI spells it: ``P`` or ``P:Q``."""
    return str(selector.port) if selector.end is None else f"{selector.port}:{selector.end}"


def _ensure_selector_spares_the_guard(
    host: Any, selector: Selector, protection: "ProtectedTraffic"
) -> None:
    """Refuse a selector whose range names a TCP port the guard keeps unimpaired."""
    guard = protection.guard
    if guard is None or "tcp" not in selector.protos:
        return
    for port in sorted(guard.source_ports | guard.destination_ports):
        if selector.port <= port <= selector.last:
            leg = next(
                (leg.describe() for leg in protection.legs if leg.port == port),
                "traffic otto depends on",
            )
            raise ValueError(
                f"refusing to impair port {_port_spec(selector)} on "
                f"{host.id!r}/{protection.netdev!r}: TCP port {port} carries {leg} "
                "and is kept unimpaired"
            )


async def _ensure_protection(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    selector: Selector | None,
    protection: "ProtectedTraffic | None",
) -> None:
    """Run every refusal *protection* brings, before anything on the host changes."""
    if protection is None:
        return
    if protection.refusal is not None:
        raise ValueError(protection.refusal)
    if protection.guard is None:
        return
    ensure_guard_capable(host, impairer, protection)
    if selector is not None:
        _ensure_selector_spares_the_guard(host, selector, protection)
    output = (await _exec(host, impairer.link_read_command(netdev=site.netdev))).output
    info = parse_ip_link(output).get(site.netdev)
    ensure_queue_length(host, site.netdev, 0 if info is None else info.qlen)


async def ensure_site_allowed(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    selector: Selector | None,
    protection: "ProtectedTraffic | None",
) -> None:
    """Run every refusal a change of *site* can meet before anything changes; change nothing.

    The selector capability, then the refusals *protection* brings. A caller
    changing several sites runs this for all of them first, so a refusal on
    one never comes after another was changed.
    """
    if selector is not None:
        ensure_selector_capable(host, impairer)
    await _ensure_protection(host, impairer, site, selector, protection)


def _target_guard(read: Guard | None, wanted: Guard | None) -> Guard | None:
    """Return the guard a change builds: what the live tree holds, grown by what is wanted.

    A guard is never narrowed on a live tree. A port that is no longer
    needed stays exempt until the tree is removed, which is safe.
    """
    if read is None:
        return wanted
    if wanted is None:
        return read
    return Guard(
        source_ports=read.source_ports | wanted.source_ports,
        destination_ports=read.destination_ports | wanted.destination_ports,
    )


def _live_guard(state: ScopedState) -> Guard | None:
    """Return the guard of a tree that carries an impairment, else ``None``."""
    return state.guard if state.kind in ("whole", "scoped") else None


def site_timers(
    site: Site, selector: Selector | None, *, everything: bool = False
) -> Callable[[ImpairTimer], bool]:
    """Return the test for the expire timers a change of *site* owns.

    A timer belongs to the interface it clears, not to the link that launched
    it: two links that place on one netdev act on one tree, so the link named
    in a timer's sentinel is a label and is not matched.

    ``everything=True`` takes every whole-link AND per-selector timer (bare
    repair). Otherwise ``selector=None`` takes only whole-link timers (scoped
    state can't hold them, exclusivity guarantees it) and ``selector=S`` only
    S's own. A sibling selector's timer is never signalled.
    """
    return lambda timer: timer.netdev == site.netdev and (everything or timer.selector == selector)


async def cancel_all_timers(host: Any) -> int:
    """Discard every live otto expire timer on *host*, whatever its link or netdev; the count.

    The bed reap's sweep: a timer is otto's by its sentinel, including one on a
    link a test created and never declared. They are killed as they run, since
    nothing they were to clear is kept. An interrupt waits for that.

    0 when *host* does not answer the scan: a reap has nothing to say about a
    host that is down. Everything after that raises, because timers were found
    and may still be there.
    """
    from ..lifecycle import compensate

    timers = await scan_all_timers(host)

    async def discard() -> int:
        found: list[HeldTimer] = []
        await identify_timers(host, timers, found)
        return await discard_timers(host, found)

    return await compensate(discard(), what=f"expire timers of {host.id}") if timers else 0


####################
#  What one change owes: its timers, and the tree it started from
####################


class UnfinishedCleanupError(LinkCommandFailedError):
    """The change was made; what was to be cleaned up after it is not accounted for.

    The impairment asked for (or the clear) is in place and verified, and
    nothing was rolled back. The message says what is left and what it may
    still do, for instance an earlier expire timer that could not be killed,
    or that the host could not say anything about.
    """


Clear = tuple[int, Selector | None]
"""What a timer clears: a selector's band and the selector, or :data:`WHOLE_CLEAR`."""

WHOLE_CLEAR: Clear = (0, None)
"""The clear of a whole-link impairment."""


@final
@dataclass(slots=True)
class SiteChange:
    """One change of one site: what it changes, and what it has done so far.

    What was done is recorded before the command it speaks of is sent, so the
    record is right when that command is cancelled or its answer is lost, and
    the change can be put back at any moment.
    """

    host: Any
    impairer: LinkImpairer
    site: Site
    owner: SiteOwner

    selector: Selector | None = None
    """The one selector to change; ``None`` for the whole link, or for everything in a clear."""

    protection: "ProtectedTraffic | None" = None

    timers: list[HeldTimer] = field(default_factory=list)
    """The timers paused for this change and not yet let go."""

    clears: dict[int, Clear | None] = field(default_factory=dict)
    """What each timer that was ever held here clears, by its group; ``None`` when otto cannot
    say. It stays when the timer is gone, because it still explains the band
    that timer left half cleared."""

    prior: ScopedState | None = None
    """The state read, once every refusal has passed."""

    touched: bool = False
    """A command that changes the tree may have been sent."""

    sentinel: str | None = None
    """The new timer's sentinel, once its launch may have been sent."""

    launched: list[int] = field(default_factory=list)
    """The process groups seen carrying the new timer's sentinel."""

    unaccounted: bool = False
    """The host may have started the new timer, and it has not been seen running or done."""

    discarded: int = 0
    """How many earlier timers were discarded and seen gone."""

    leftovers: list[str] = field(default_factory=list)
    """One sentence for each thing left on the host that a person should know about."""

    unfinished: str = ""
    """The one of :attr:`leftovers` that is also an error, though the change is in place."""

    notice: ForcedExitNotice = field(default_factory=ForcedExitNotice)
    """What :func:`report_left` would say now, in case otto is forced to exit before it does."""

    @property
    def where(self) -> str:
        """The interface, as messages name it."""
        return f"{self.host.id}/{self.site.netdev}"

    @property
    def repair(self) -> str:
        """The command that clears what this change works on, timers included."""
        return repair_line(self.owner.name, self.selector)

    def left(self) -> list[str]:
        """Return a sentence for each thing left on the host, the timers still held included."""
        held = [left_behind(self.host, self.timers, self.repair)] if self.timers else []
        return [*self.leftovers, *held]

    def note(self) -> None:
        """Bring the forced exit's text up to date with what is left now."""
        self.notice.say("; ".join(self.left()))

    def leave(self, sentence: str) -> None:
        """Record one more thing that is left on the host."""
        self.leftovers.append(sentence)
        self.note()


def clear_of(impairer: LinkImpairer, site: Site, timer: HeldTimer) -> Clear | None:
    """Return what *timer* clears on *site*, or ``None`` when otto cannot say.

    Its own clear script decides, compared exactly with the ones otto writes:
    the whole-link clear, or its selector's clear on one of the selector
    bands. ``None`` is a script otto spells differently now.
    """
    script, selector = clear_script_in(timer.args), timer.timer.selector
    if selector is None:
        return WHOLE_CLEAR if script == whole_clear_script(impairer, site.netdev) else None
    if impairer.supports_selectors:
        for band in range(FIRST_SELECTOR_BAND, FIRST_SELECTOR_BAND + MAX_SELECTORS):
            if script == selector_clear_script(impairer, site.netdev, band=band, selector=selector):
                return band, selector
    return None


def footprints(
    impairer: LinkImpairer, tree: TreeOutputs, clears: Collection[Clear | None]
) -> dict[Clear | None, bool]:
    """Return every impairment on *tree* by what clears it, and whether all of it is there.

    A clear of *clears* that is not in the answer has no footprint. A
    selector's clear is several commands, so its impairment can be half
    cleared (``False``), and then the tree reads as foreign, or as clean when
    only an empty root is left. Several clears can have stopped in the middle
    at once, and one half-cleared band makes the tree foreign for all of them,
    so *clears* is every clear the change knows of. A whole-link clear is one
    command, so its footprint is there or it is not.
    """
    if tree.state.kind == "whole":
        return {WHOLE_CLEAR: True}
    there: dict[Clear | None, bool] = {
        (band, selector): True for selector, (band, _params) in tree.state.selectors.items()
    }
    half = {(c[0], c[1]) for c in clears if c is not None and c[1] is not None}
    if half and not there:
        progress = impairer.scoped_clear_progress(
            qdisc_output=tree.qdisc, filter_output=tree.filters, clears=half
        )
        there.update(progress.items())
    return there


async def _pause(change: SiteChange, *, everything: bool = False) -> None:
    """Pause the timers this change owns, with the forced exit's text ready before the signal."""
    wanted = site_timers(change.site, change.selector, everything=everything)
    await pause_timers(change.host, wanted, change.timers, on_held=change.note)
    change.note()


async def _act_on(
    change: SiteChange,
    chosen: list[HeldTimer],
    action: Callable[[Any, list[HeldTimer]], Awaitable[object]],
) -> None:
    """Run *action* on *chosen*, and take each timer it settled out of *change*, failed or not."""
    left = list(chosen)
    try:
        await action(change.host, left)
    finally:
        change.timers[:] = [t for t in change.timers if t not in chosen or t in left]
        change.note()


async def _discard(change: SiteChange, chosen: list[HeldTimer]) -> None:
    """Discard *chosen*, and count those that were seen gone."""
    held = len(change.timers)
    try:
        await _act_on(change, chosen, discard_timers)
    finally:
        change.discarded += held - len(change.timers)


async def _settle(change: SiteChange, *, resume: bool = False) -> ScopedState:
    """Settle what the held timers were doing, and return the state of the tree after that.

    One that is in the middle of a clear of what is there finishes it first.
    One at a time, reading the tree again after each: the last one to finish
    deletes the root, and that changes what the others would find. The others
    may run on only while their footprint is whole, since a clear stops at the
    first command that finds nothing to delete: they stay paused, or run on
    with *resume*. The rest could only do harm and are discarded. A clear that
    stays half done is recorded, since no timer and no repair will finish it.

    One that was found paused stays exactly so. One that cannot finish its
    clear is an error before a change. With *resume* it is recorded and left
    alone, still held, so that the others get their due.
    """
    stuck: list[int] = []
    while True:
        tree = await read_tree(change.host, change.impairer, change.site)
        for timer in change.timers:
            if timer.group not in change.clears:
                change.clears[timer.group] = clear_of(change.impairer, change.site, timer)
        there = footprints(change.impairer, tree, change.clears.values())
        whole = {t.group: there.get(change.clears[t.group]) for t in change.timers}
        ours = [t for t in change.timers if not t.found_stopped and t.group not in stuck]
        ripe = [t for t in ours if t.clearing and whole[t.group] is not None]
        if not ripe:
            break
        try:
            await _act_on(change, ripe[:1], finish_timers)
        except Exception as e:
            if not resume:
                raise
            stuck.append(ripe[0].group)
            change.leave(f"an expire timer on {change.where} was not settled: {e}")
    others = [clear[1] for clear, intact in there.items() if intact and clear and clear[1]]
    for timer in ours:
        if whole[timer.group] is False and timer.timer.selector is not None:
            change.leave(_unfinished_clear(change, timer.timer.selector, tree.state, others))
    try:
        if resume:
            await _act_on(change, [t for t in ours if whole[t.group]], continue_timers)
    finally:
        await _discard(change, [t for t in ours if not whole[t.group]])
    return tree.state


def _unfinished_clear(
    change: SiteChange, selector: Selector, state: ScopedState, others: list[Selector]
) -> str:
    """Say that *selector*'s clear is half done, and what removing the rest by hand takes along."""
    said = f"the clear of port {selector.describe()} on {change.where} did not finish"
    if state.kind != "foreign":
        return f"{said}: only an empty root was left of it"
    said += (
        ", and otto cannot read what is left of it: "
        f"'sudo {change.impairer.clear_command(change.site.netdev)}' on {change.host.id} removes "
        f"it, and every other impairment on {change.site.netdev} with it"
    )
    if others:
        said += (
            f" ({', '.join(other.describe() for other in others)}). Then run "
            f"'{repair_line(change.owner.name, None)}', which removes their timers, and impair "
            "those again"
        )
    return said


async def retire_changes(changes: list[SiteChange], *, made: str) -> None:
    """Discard the timers *changes* paused, now that all are verified, and say what is left.

    Nothing is undone when a timer cannot be discarded: the changes are in
    place. *made* says so, in the error for a timer that may still run.

    Raises:
        UnfinishedCleanupError: a timer could not be discarded and may still run.
    """
    # Imported in the calls that change a host: at module scope it would load for every --help.
    from ..lifecycle import compensate

    async def retire() -> None:
        for change in changes:
            await _retire_timers(change)

    try:
        await compensate(retire(), what="discarding earlier expire timers")
    finally:
        report_left(changes)
    unfinished = [change.unfinished for change in changes if change.unfinished]
    if unfinished:
        raise UnfinishedCleanupError(f"{made}, but {'; '.join(unfinished)}")


async def _retire_timers(change: SiteChange) -> None:
    """Discard *change*'s timers; one that stays, paused or not, is recorded and never raised."""
    host, timers = change.host, change.timers
    try:
        await _discard(change, timers)
    except Exception:  # noqa: BLE001 - the change stands, whatever went wrong here
        held = len(timers)
        try:
            running = await review_timers(host, timers)
        except Exception:  # noqa: BLE001 - nothing is known, so any of them may run
            running = [t.group for t in timers]
        change.discarded += held - len(timers)
        paused = [t.group for t in timers if t.group not in running]
        timers.clear()
        if paused:
            change.leftovers.append(
                f"earlier expire timer(s) {pids_text(paused)} on {host.id} could not be removed; "
                "they are paused, so they cannot clear anything"
            )
        if running:
            change.unfinished = (
                f"an earlier expire timer on {host.id} (pid {pids_text(running)}) could not be "
                f"removed and may still clear {change.site.netdev}: run '{change.repair}'"
            )
            change.leftovers.append(change.unfinished)
        change.note()


async def undo_changes(changes: list[SiteChange], exc: BaseException) -> None:
    """Put every one of *changes* back, the last one first, and say what could not be.

    For the handler that caught *exc* and raises it again. An interrupt waits
    until this is done, and *exc* is not replaced by one.
    """
    from ..lifecycle import compensate, held_cancellation

    try:
        await compensate(_put_back(changes), what="link rollback", held=held_cancellation(exc))
    finally:
        report_left(changes)


async def _put_back(changes: list[SiteChange]) -> None:
    """Undo each change, then let its timers run on.

    The new timer goes first, so it cannot clear what is restored. Each step
    runs even when the one before it failed, and what could not be put back is
    recorded rather than raised: the error that caused the undo is the one the
    caller raises.

    If a sibling selector's own timer fires between a change's read and its
    verify, the verify fails on the missing sibling and this restores a
    selector that has just expired. Nothing locks the tree across that window.
    """
    for change in reversed(changes):
        if change.sentinel is not None:
            await _undo_launch(change, change.sentinel)
        if change.prior is not None and (change.touched or change.sentinel is not None):
            await _undo_change(change, change.prior)
        await _give_back_timers(change)


async def _undo_launch(change: SiteChange, sentinel: str) -> None:
    """Discard the new timer, or record that one may be left."""
    why = "its launch was never seen to end"
    try:
        known = {t.group for t in change.timers}
        await discard_launched(change.host, sentinel, known=known, seen=change.launched)
        if change.launched or not change.unaccounted:
            return
    except Exception as e:  # noqa: BLE001 - the undo goes on; the caller raises its own error
        why = str(e)
    change.leave(
        f"a new expire timer may still clear {change.where} after it was put back "
        f"({why}): '{change.repair}' removes that timer and the impairment"
    )


async def _undo_change(change: SiteChange, prior: ScopedState) -> None:
    """Restore *prior* and check it by reading it back.

    It is restored behind the protection's guard, not only the one read before
    the change: a leg that became protected is never restored unguarded. The
    restore also keeps any guard the live tree holds.
    """
    host, impairer, site = change.host, change.impairer, change.site
    if change.protection is not None and prior.kind in ("whole", "scoped"):
        prior = replace(prior, guard=_target_guard(prior.guard, change.protection.guard))
    try:
        target = await restore_site(host, impairer, site, prior)
        wrong = _difference(target, await read_site(host, impairer, site))
    except Exception as e:  # noqa: BLE001 - as above
        wrong = str(e)
    if wrong is not None:
        change.leave(
            f"{change.where} was not put back as it was: {wrong}; '{change.repair}' clears it"
        )


async def _give_back_timers(change: SiteChange) -> None:
    """Let the timers a failed change paused run on, where the tree still holds what they clear.

    By the same steps and the same judgement as before a change, whether or
    not that had finished. One whose end time has passed clears its footprint
    at once, as it was meant to. One that cannot be paused is judged too: it
    is left running over its footprint, and discarded over anything else. When
    the tree cannot be read they stay as they are, for :func:`report_left`.
    An impairment that is left without a timer that works is said.
    """
    try:
        if change.timers:
            try:
                await hold_timers(change.host, change.timers)
            except Exception:  # noqa: BLE001 - the next read decides
                await review_timers(change.host, change.timers)
            change.note()
            await _settle(change, resume=True)
    except Exception as e:  # noqa: BLE001 - as in _put_back, the caller raises its own error
        change.leave(f"the expire timers on {change.where} were not settled: {e}")
    held = {t.group: t.found_stopped for t in change.timers}
    # One that was paused when this call found it is left exactly so.
    paused = [group for group, found_stopped in held.items() if found_stopped]
    change.timers[:] = [t for t in change.timers if not t.found_stopped]
    if paused:
        change.leave(
            f"expire timer(s) {pids_text(paused)} on {change.host.id} were already paused, and "
            f"will not clear the impairment on {change.site.netdev}: run '{change.repair}'"
        )
    unread = [
        group for group, clear in change.clears.items() if clear is None and group not in held
    ]
    if unread:
        change.leave(
            f"expire timer(s) {pids_text(unread)} on {change.host.id} were removed, because otto "
            f"cannot read what they clear: an impairment they were to clear on "
            f"{change.site.netdev} stays until you run '{change.repair}'"
        )
    change.note()


def report_left(changes: list[SiteChange]) -> None:
    """Log one warning per host naming everything *changes* left there.

    An error that will be raised as well is among it: whoever collects that
    error may not come to print it. A forced exit has nothing to add then.
    """
    by_host: dict[str, list[str]] = {}
    for change in changes:
        by_host.setdefault(change.host.id, []).extend(change.left())
    for host_id, said in by_host.items():
        if said:
            logger.warning(f"otto link: {host_id}: {'; '.join(dict.fromkeys(said))}")
    for change in changes:
        change.notice.say("")


def _assign_band(link_id: str, host: Any, netdev: str, state: ScopedState) -> int:
    """Lowest free selector band; a full tree is a loud cap error."""
    used = {band for band, _params in state.selectors.values()}
    for band in range(FIRST_SELECTOR_BAND, FIRST_SELECTOR_BAND + MAX_SELECTORS):
        if band not in used:
            return band
    raise ValueError(
        f"link {link_id} already has {MAX_SELECTORS} port-scoped impairments on "
        f"{host.id}/{netdev} (limit {MAX_SELECTORS}) — repair one first"
    )


def repair_line(link: str, selector: Selector | None) -> str:
    """Build the exact ``otto link repair`` line that clears *selector* on *link*, or all of it."""
    if selector is None:
        return f"otto link repair {link}"
    flags = f"--port {_port_spec(selector)}"
    if selector.proto:
        flags += f" --proto {selector.proto}"
    if selector.side:
        flags += f" --side {selector.side}"
    return f"otto link repair {link} {flags}"


def _ensure_no_collision(
    host: Any, owner: SiteOwner, site: Site, state: ScopedState, selector: Selector
) -> None:
    """Refuse *selector* when it overlaps an existing one without strict nesting.

    A ``ValueError`` — the structural refusal: nothing failed, otto is
    declining, and no state has been touched. Overlapping selectors must nest
    so "the narrowest wins" always names one of them; see
    :func:`~otto.link.params.collides`.
    """
    for existing in state.selectors:
        if not collides(selector, existing):
            continue
        same_scope = selector.protos == existing.protos and selector.sides == existing.sides
        reason = "same scope" if same_scope else "neither scope is narrower"
        lo, hi = max(selector.port, existing.port), min(selector.last, existing.last)
        span = str(lo) if lo == hi else f"{lo}:{hi}"
        # A selector that already names both proto and side has no narrower
        # scope, so offering to narrow it would be advice nobody can follow.
        narrow = (
            "narrow it (--proto/--side on the CLI, proto/side on the API) so it "
            f"nests inside {existing.describe()}, "
            if selector.proto is None or selector.side is None
            else ""
        )
        raise ValueError(
            f"{selector.describe()} collides with {existing.describe()} on "
            f"{owner.name} {owner.direction} "
            f"({host.id}/{site.netdev}): {reason}, overlapping ports {span}. "
            f"Clear it first ({repair_line(owner.name, existing)}), {narrow}"
            "or choose a non-overlapping range."
        )


def _without_selector(state: ScopedState, selector: Selector) -> ScopedState:
    """*state* with *selector* removed, its guard kept; a tree left with no selector is clean."""
    left = {sel: entry for sel, entry in state.selectors.items() if sel != selector}
    return replace(state, selectors=left) if left else ScopedState.clean()


def _selector_map(state: ScopedState) -> dict[Selector, ImpairmentParams]:
    """Return *state*'s selector -> params mapping, dropping the bands."""
    return {sel: params for sel, (_band, params) in state.selectors.items()}


def _describe_tree(state: ScopedState) -> str:
    """Human summary of a site's tree for error text."""
    if state.kind == "whole" and state.whole is not None:
        return state.whole.describe()
    if state.kind == "scoped":
        return ", ".join(
            f"{sel.describe()} [{params.describe()}]"
            for sel, params in _selector_map(state).items()
        )
    return state.kind


def _difference(target: ScopedState, observed: ScopedState) -> str | None:
    """Say how *observed* differs in meaning from *target*, or return ``None`` when it does not.

    The one comparison of a tree read back with the tree that was wanted. tc
    canonicalizes on display, so parameters are compared by meaning
    (:func:`~otto.link.params.equivalent`), and an impaired tree must hold
    exactly the target's guard. Each selector must be on the band the target
    gives it, because the clear of its expire timer names that band.
    """
    same = observed.kind == target.kind
    if same and target.kind == "whole":
        same = equivalent(
            a=observed.whole or ImpairmentParams(), b=target.whole or ImpairmentParams()
        )
    if same and target.kind == "scoped":
        same = set(observed.selectors) == set(target.selectors) and all(
            equivalent(a=observed.selectors[sel][1], b=params)
            and observed.selectors[sel][0] == band
            for sel, (band, params) in target.selectors.items()
        )
    if not same:
        return f"expected [{_describe_tree(target)}], observed [{_describe_tree(observed)}]"
    if observed.kind in ("whole", "scoped") and observed.guard != target.guard:
        return (
            f"expected guard {_describe_guard(target.guard)}, "
            f"observed {_describe_guard(observed.guard)}"
        )
    return None


def _verify(host: Any, site: Site, target: ScopedState, observed: ScopedState) -> None:
    """Raise when the tree read back after a change is not the one the change was to build."""
    wrong = _difference(target, observed)
    if wrong is not None:
        raise LinkCommandFailedError(f"{VERIFY_FAILED} on {host.id}/{site.netdev}: {wrong}")


async def _apply(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    *,
    current: ScopedState,
    target: ScopedState,
    refresh: Selector | None = None,
) -> None:
    """Take *site* from *current* to *target*: the guard first, checked, then the impairment.

    Each guard phase command must succeed, and the guard read back must be
    the target's, before anything impaired is sent. When the guard phase
    fails after changing the host, the whole tree is deleted and the failure
    is raised: a tree with half a guard is not one otto can read or repair,
    and an unimpaired interface is the safe outcome. The one exception is a
    tree that already held a guard, which this phase only adds ports to: its
    entries are whole, so it is left as it is.
    """
    plan = site_plan(impairer, site.netdev, current=current, target=target, refresh=refresh)
    grows = _live_guard(current) is not None
    changed = False
    for command in plan.guard_phase:
        result = await _root_run(host, command)
        if not result.is_ok:
            if changed and not grows:
                await _root_run(host, impairer.clear_command(site.netdev))
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{site.netdev}: {command!r} did not succeed"
                f"{': ' + result.msg if result.msg else ''}"
            )
        changed = True
    if plan.guard_phase:
        read = (await read_site(host, impairer, site)).guard
        if read != target.guard:
            if not grows:
                await _root_run(host, impairer.clear_command(site.netdev))
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{site.netdev}: the guard read back is "
                f"{_describe_guard(read)}, not {_describe_guard(target.guard)}"
            )
    for command in plan.impair_phase:
        await _root_run(host, command)


def _describe_guard(guard: Guard | None) -> str:
    """Return a guard's exempt traffic as one line for error text."""
    return "no guard" if guard is None else "[" + ", ".join(guard.describe()) + "]"


def exempt_of(state: ScopedState) -> list[str]:
    """Return the traffic a read tree keeps unimpaired, as reports print it."""
    guard = _live_guard(state)
    return guard.describe() if guard is not None else []


async def _start_timer(
    change: SiteChange, argv: list[str], *, launch: Launch, after: ScopedState
) -> None:
    """Launch the new timer *argv*, and see it running, or done and the tree reading as *after*.

    The sentinel names the link, the netdev and the selector, so a later
    change finds the timer. One shielded step: an interrupt waits until the
    timer is accounted for, since a launch cut in half would leave a timer
    nobody knows of.
    """
    host = change.host
    sentinel = timer_sentinel(change.owner.link_id, change.site.netdev, change.selector)

    async def cleared() -> bool:
        try:
            read = await read_site(host, change.impairer, change.site)
        except LinkCommandFailedError:
            return False
        return _difference(after, read) is None

    async def launch_and_confirm() -> None:
        change.unaccounted = True
        try:
            await launch(host, sentinel, argv)
        except (LinkCommandFailedError, UnsupportedOnUserlandError):
            # The host rejected it, or was never asked. After any other error
            # it may have started the timer before its answer was lost.
            change.unaccounted = False
            raise
        known = {t.group for t in change.timers}
        await confirm_timer(host, sentinel, known=known, seen=change.launched, cleared=cleared)
        change.unaccounted = False

    from ..lifecycle import compensate

    change.sentinel = sentinel
    await compensate(launch_and_confirm(), what=f"expire timer launch on {host.id}")


@final
@dataclass(frozen=True, slots=True)
class _Target:
    """What an impair is to build on its site."""

    params: ImpairmentParams
    """The parameters merged over what was there; empty for a clear."""

    state: ScopedState

    clear: str
    """The script of the timer that clears it again."""

    after: ScopedState
    """What that timer leaves."""

    refresh: Selector | None = None
    """The selector whose band is written even when its parameters stay the same."""


def _whole_target(
    change: SiteChange, params: ImpairmentParams, state: ScopedState, guard: Guard | None
) -> _Target:
    """Merge *params* over the whole-link state; a merge to empty clears the interface."""
    merged = params.merged_over(base=state.whole or ImpairmentParams())
    merged.validate()
    clean = ScopedState.clean()
    target = clean if merged.is_empty() else ScopedState.whole_link(params=merged, guard=guard)
    return _Target(merged, target, whole_clear_script(change.impairer, change.site.netdev), clean)


def _selector_target(
    change: SiteChange,
    selector: Selector,
    params: ImpairmentParams,
    state: ScopedState,
    guard: Guard | None,
) -> _Target:
    """Merge *params* over *selector*'s own state; a merge to empty leaves the other selectors."""
    prior = state.selectors.get(selector)
    merged = params.merged_over(base=ImpairmentParams() if prior is None else prior[1])
    merged.validate()
    without = state if prior is None else _without_selector(state, selector)
    if without.kind == "scoped":
        without = replace(without, guard=guard)
    if merged.is_empty():
        return _Target(merged, without, "", without)
    netdev = change.site.netdev
    band = (
        _assign_band(change.owner.link_id, change.host, netdev, state)
        if prior is None
        else prior[0]
    )
    target = ScopedState.from_selectors(
        selectors={**state.selectors, selector: (band, merged)}, guard=guard
    )
    script = selector_clear_script(change.impairer, netdev, band=band, selector=selector)
    return _Target(merged, target, script, without, refresh=selector)


async def impair_site(
    change: SiteChange,
    params: ImpairmentParams,
    *,
    expire: int | None,
    launch: Launch,
    checked: bool = False,
) -> SiteRecord:
    """Impair a site with *params* (merge-read-modify-replace, verified); return what was verified.

    The order is the contract: the selector capability check (it reads
    ``host.impairer``, so it takes the real host), the refusals the protection
    brings (its own refusal, an impairer that cannot build a guard, a
    selector naming a protected port, a queue length of 0), pause the
    site's timers, read, settle what those timers were doing, the foreign
    refusal, the two exclusivity refusals, the collision refusal, then the
    merge and its validation, apply, read back, verify, and launch the timer
    through *launch* and see it running when :func:`wants_timer` says so.

    *change* records what was done, as it is done. The caller owns what comes
    after: :func:`undo_changes` when this or a later site fails, and
    :func:`retire_changes` once every site has been changed. The paused timers
    are still paused when this returns.

    With a protection, the change is built behind a guard: the one the live
    tree holds, grown by the one it asks for. A refused request changes
    nothing, and leaves a running timer running. *checked* means the caller
    already ran :func:`ensure_site_allowed` for this site.
    """
    host, impairer, site = change.host, change.impairer, change.site
    selector, protection, link_id = change.selector, change.protection, change.owner.link_id
    if not checked:
        await ensure_site_allowed(host, impairer, site, selector, protection)
    await _pause(change)
    state = await _settle(change)
    ensure_not_foreign(host, site.netdev, state)
    if selector is None and state.kind == "scoped":
        raise ValueError(
            f"link {link_id} has port-scoped impairments — repair them first or impair with --port"
        )
    if selector is not None and state.kind == "whole":
        raise ValueError(f"link {link_id} has a whole-link impairment — repair it first")
    if selector is not None:
        _ensure_no_collision(host, change.owner, site, state, selector)
    change.prior = state
    guard = _target_guard(_live_guard(state), None if protection is None else protection.guard)
    target = (
        _whole_target(change, params, state, guard)
        if selector is None
        else _selector_target(change, selector, params, state, guard)
    )
    if selector is None or target.state != state:
        change.touched = True
        await _apply(
            host, impairer, site, current=state, target=target.state, refresh=target.refresh
        )
    observed = await read_site(host, impairer, site)
    _verify(host, site, target.state, observed)
    if expire is not None and wants_timer(target.params, expire):
        argv = timer_argv(target.clear, expire)
        await _start_timer(change, argv, launch=launch, after=target.after)
    exempt = tuple(exempt_of(observed))
    return SiteRecord(site.host_id, site.netdev, site.way, target.params, selector, exempt=exempt)


@final
@dataclass(frozen=True, slots=True)
class ClearOutcome:
    """What clearing one site did."""

    cleared: bool
    """``True`` when state was removed and verified gone."""

    timers_cancelled: int
    """How many expire timers were discarded and seen gone."""


async def clear_site(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    owner: SiteOwner,
    *,
    selector: Selector | None,
) -> ClearOutcome:
    """Clear *site* (or just *selector*) and discard its timers, verifying the clear.

    Bare (``selector=None``): clears EVERYTHING otto put on the netdev —
    whole-link or the entire scoped tree — and discards every whole-link and
    per-selector timer; a netdev that is already clean is skipped. With
    *selector*: clears just that selector (deleting the root when it is the
    last one) and discards only its own timer; a selector that isn't present
    clears nothing. Every clear is verified by a post-clear re-read: a clear
    that silently didn't take is a loud, host-named failure.

    The timers are paused while this runs. When it fails or is cancelled, each
    one whose impairment is still whole runs on with its original end time.

    Raises:
        UnfinishedCleanupError: the clear was made and verified, and one of the
            timers could not be discarded and may still run.
    """
    if selector is not None:
        ensure_selector_capable(host, impairer)
    change = SiteChange(host, impairer, site, owner, selector)
    try:
        cleared = await _clear(change)
    except BaseException as exc:
        await undo_changes([change], exc)
        raise
    await retire_changes([change], made=f"the clear on {change.where} was made")
    return ClearOutcome(cleared, change.discarded)


async def _clear(change: SiteChange) -> bool:
    """Pause the timers, clear and verify; ``True`` when there was something to clear."""
    host, impairer, site, selector = change.host, change.impairer, change.site, change.selector
    await _pause(change, everything=selector is None)
    state = await _settle(change)
    ensure_not_foreign(host, site.netdev, state)
    if selector is None:
        # A clean state that still holds a guard is a root a timer left behind
        # when it was discarded between its last leaf and its root delete.
        if state.kind == "clean" and state.guard is None:
            return False
        target = ScopedState.clean()
    else:
        if state.kind == "whole":
            raise ValueError(
                f"link {change.owner.link_id} has a whole-link impairment — "
                "repair it without --port"
            )
        if selector not in state.selectors:
            return False
        target = _without_selector(state, selector)
    await _apply(host, impairer, site, current=state, target=target)
    still = await read_site(host, impairer, site)
    gone = (
        still.kind == "clean" and still.guard is None
        if selector is None
        else still.kind in ("clean", "scoped") and selector not in still.selectors
    )
    if not gone:
        raise LinkCommandFailedError(f"repair failed on {change.where}: impairment still present")
    return state.kind != "clean"


async def restore_site(
    host: Any, impairer: LinkImpairer, site: Site, state: ScopedState
) -> ScopedState:
    """Rebuild *site* to *state* (clean / whole params / full scoped mapping).

    Returns the state it really built, for the caller to check against.

    A foreign state (or a whole one with no parameters) is not something otto
    builds, so it becomes one root delete. The site is read first and the
    rebuild goes from what is there: a guard on the live tree is kept and
    grown by *state*'s, never narrowed, and it goes in before the impairment.
    """
    if state.kind == "foreign" or (state.kind == "whole" and state.whole is None):
        state = ScopedState.clean()
    current = await read_site(host, impairer, site)
    if state.kind != "clean":
        state = replace(state, guard=_target_guard(_live_guard(current), state.guard))
    await _apply(host, impairer, site, current=current, target=state)
    return state
