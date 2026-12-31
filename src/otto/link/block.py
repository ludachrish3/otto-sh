"""Impair interfaces for the length of a block, and put back what was there.

A block is two ordinary changes of :mod:`otto.link.sitecore`. Entering it is an
impair. Leaving it is an impair of the same **footprint**, which is the whole
site or its one selector, to exactly what was there when the block was entered.
All the steps of a change are the same in both: its timers are paused, the tree
is read, and a change that fails is rolled back.

An expire timer that was there before is discarded when the block is entered.
It could clear the block's impairment. If the footprint is to be cleared later
than the block is left, a new timer is started then, for about the same moment.

Nothing locks an interface, so leaving looks at the footprint first
(:func:`leaving`). When somebody else has changed it, it is left as it is, and
that is an error.
"""

import enum
import logging
import math
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import NoReturn

from typing_extensions import final

from ..host import daemon
from .commands import live_guard
from .hostio import ImpairmentRefusedError, ImpairmentRestoreError, LinkCommandFailedError, text_of
from .params import (
    Guard,
    ImpairmentParams,
    ScopedState,
    Selector,
    exactly,
    is_the_same_but_for_rounding,
    was_printed,
)
from .rollback import (
    bare_repair,
    cut_short,
    gone_text,
    impair_again,
    look_and_clear,
    look_line,
    part_of,
    repair_and_scope,
    repair_clears,
    shared_root,
    what_clears,
)
from .site import SiteRecord
from .sitecore import (
    Launch,
    Purpose,
    SiteChange,
    SiteView,
    UnfinishedCleanupError,
    allow_changes,
    ensure_device_queue,
    make_changes,
    protect_again,
    retire_changes,
    strange_in,
)
from .timers import ForcedExitNotice, pids_text
from .turns import turns_on

__all__ = [
    "Earlier",
    "Footprint",
    "Leaving",
    "PutBack",
    "Unlike",
    "footprint_of",
    "impaired_sites",
    "leaving",
    "put_back",
]

logger = logging.getLogger(__name__)

####################
#  What a footprint holds, and what to do about it
####################


class Unlike(enum.Enum):
    """What a footprint can hold besides an impairment that otto can read."""

    ABSENT = "absent"
    """Nothing. A selector is absent only where nothing of another kind hides it."""

    NOT_MINE = "not mine"
    """Somebody else's tree; or ports where the footprint is the whole site, or the other way."""

    UNREADABLE = "unreadable"
    """An impairment with something that otto cannot read, or could not write again."""


Footprint = ImpairmentParams | Unlike
"""What a footprint holds. It is the parameters of the impairment there, or why there are none."""


def footprint_of(state: ScopedState, selector: Selector | None) -> Footprint:
    """Return what the footprint of *selector*, or of the whole site, holds in *state*."""
    other = "scoped" if selector is None else "whole"
    if state.kind in ("foreign", other):
        return Unlike.NOT_MINE
    params = part_of(state, selector).params
    if params is None:
        return Unlike.ABSENT
    return params if was_printed(params) else Unlike.UNREADABLE


def _holds(change: SiteChange, view: SiteView) -> Footprint:
    """Return what the footprint of *change* holds in *view*, all of it or nothing.

    An impairment with somebody else's qdisc under it is not the block's to replace:
    that would go with it.
    """
    if shared_root(change, view):
        return Unlike.NOT_MINE
    if strange_in(change, view):
        return Unlike.UNREADABLE
    return footprint_of(view.tree, change.selector)


class Leaving(enum.Enum):
    """What becomes of a footprint when its block is left."""

    PUT_BACK = "put back"

    CONFLICT = "conflict"
    """Somebody else changed it, so it stays as it is."""

    FAILED = "failed"
    """Otto cannot say what is there."""


def leaving(
    *,
    now: Footprint,
    applied: Footprint,
    expire: int | None,
    launched_at: float | None,
    clock: float,
) -> Leaving:
    """Decide what becomes of a footprint that holds *now*. This is the one place that does.

    *applied* is what the block read back when it had made its change.
    *launched_at* is a moment before the block's own timer began its *expire*
    seconds, ``None`` when it started none, and *clock* is the time of *now*.

    An empty footprint is what that timer leaves. It cannot have cleared it
    sooner than *expire* seconds after its launch, so before that somebody else
    did. After it, the two are not told apart.
    """
    if now is Unlike.UNREADABLE:
        return Leaving.FAILED
    if isinstance(now, ImpairmentParams) and isinstance(applied, ImpairmentParams):
        same = is_the_same_but_for_rounding(before=applied, now=now)
    else:
        same = now is applied
    expired = (
        now is Unlike.ABSENT
        and launched_at is not None
        and expire is not None
        and clock - launched_at >= expire
    )
    return Leaving.PUT_BACK if same or expired else Leaving.CONFLICT


@final
@dataclass(frozen=True, slots=True)
class Earlier:
    """What a footprint held when a block was entered."""

    footprint: Footprint
    """An impairment, or nothing. No block is entered over anything else."""

    ends_at: float | None = None
    """When its expire timer was to clear it, the first one if there were several; ``None`` for
    never."""

    guard: Guard | None = None
    """What its tree kept unimpaired."""


@final
@dataclass(frozen=True, slots=True)
class PutBack:
    """What a footprint is to hold after the block."""

    params: ImpairmentParams
    """Exactly these; empty for nothing."""

    until: float | None = None
    """When a new timer is to clear it; ``None`` for no timer."""

    guard: Guard | None = None
    """What the tree has to keep unimpaired at least."""

    @property
    def rebuilds(self) -> bool:
        """Whether something is impaired by it."""
        return not self.params.is_empty()


def put_back(earlier: Earlier, *, clock: float, survivors: bool) -> PutBack:
    """Return what to put back for *earlier*, at the time *clock*.

    An impairment whose timer would have cleared it by now is not put back.
    With *survivors*, a timer of it may still be there, and it gets no second one.
    """
    ended = earlier.ends_at is not None and earlier.ends_at <= clock
    if ended or not isinstance(earlier.footprint, ImpairmentParams):
        return PutBack(ImpairmentParams())
    until = None if survivors else earlier.ends_at
    return PutBack(earlier.footprint, until, earlier.guard)


####################
#  One site of a block
####################


class _ConflictError(Exception):
    """Somebody else changed what the block had impaired. It is for this module alone."""


class _Progress(enum.Enum):
    """How far leaving the block has got with one site."""

    NOT_REACHED = "not reached"
    BEGUN = "begun"
    RESTORED = "restored"
    """The footprint holds what it held before. What was to be cleaned up may still be there."""


def _what(footprint: Footprint) -> str:
    """Return *footprint* in words."""
    if isinstance(footprint, ImpairmentParams):
        return f"[{footprint.describe()}]"
    return "no impairment" if footprint is Unlike.ABSENT else "an impairment of another kind"


def _timers_left(change: SiteChange) -> dict[int, bool]:
    """Return the timers *change* was to end and did not, and whether each was seen paused.

    One it still holds is there because the change was cut short.
    """
    return {**{timer.group: False for timer in change.timers}, **change.survivors}


@dataclass(slots=True)
class _Stay:
    """One site for the length of the block: what was there, and how leaving it went.

    How it went is kept here and not returned, because a cancellation takes the
    place of what a coroutine returns.
    """

    entry: SiteChange
    """The change that entered the block."""

    expire: int | None
    earlier: Earlier = Earlier(Unlike.ABSENT)
    back: PutBack = PutBack(ImpairmentParams())
    exit: SiteChange | None = None
    """The change that leaves it."""

    progress: _Progress = _Progress.NOT_REACHED
    failure: Exception | None = None
    withheld: Exception | None = None
    """Why the earlier impairment may not come back, though its block is left."""

    left: str = ""
    """What clears what is there, when otto saw that and did not put the earlier one back."""

    @property
    def gone(self) -> bool:
        """Whether the interface was in a container, and is confirmed to be gone."""
        return self.entry.gone or (self.exit is not None and self.exit.gone)

    @property
    def reason(self) -> Exception | None:
        """The error behind what :meth:`account` says."""
        if self.exit is not None and self.progress is _Progress.RESTORED:
            return self.withheld or self.exit.timer_error or self.failure
        return self.failure

    def remember(self, change: SiteChange, view: SiteView) -> None:
        """Keep what the footprint holds in *view*, on the way in."""
        if shared_root(change, view):
            raise ImpairmentRefusedError(
                f"refusing to impair {change.where} for a block: {what_clears(change, view)}"
            )
        # Of every port: to put one back can take a new root, and that takes all of them along.
        strange = strange_in(change, view, everywhere=True)
        there = footprint_of(view.tree, change.selector)
        if strange or there is Unlike.UNREADABLE:
            what = f"otto cannot write {strange!r} again" if strange else "otto cannot read it"
            raise ImpairmentRefusedError(
                f"{change.where} has an impairment that could not be put back as it is: {what}. "
                + (what_clears(change, view) or f"'{look_line(change)}' shows what is there")
            )
        ends = [timer.ends_at for timer in change.timers if timer.ends_at is not None]
        # Over what is not otto's the change itself is refused next, with the words of an impair.
        self.earlier = Earlier(there, min(ends, default=None), live_guard(view.tree))

    async def put_back(self, *, launch: Launch) -> None:
        """Put the footprint back, if it is still the block's.

        The interface can have come to carry otto's session since the block was
        entered. So whatever is impaired again is built behind the guard that is
        needed now, beside the one there was. When no guard would do, or the host
        does not say what is needed, the earlier impairment stays away, and the
        one of the block goes all the same.
        """
        self.progress = _Progress.BEGUN
        self.back = put_back(
            self.earlier, clock=daemon.clock(), survivors=bool(_timers_left(self.entry))
        )
        try:
            await self._change_back(launch)
        except ImpairmentRefusedError as e:
            if not self.back.rebuilds:
                raise
            self.withheld, self.back = e, PutBack(ImpairmentParams())
            await self._change_back(launch)

    async def _change_back(self, launch: Launch) -> None:
        """Make the footprint hold what :attr:`back` says."""
        change = self.exit = self.entry.again()
        change.on_read, change.protection = self.look, None
        change.until, change.guard = self.back.until, self.back.guard
        change.purpose = Purpose.LEAVE
        if self.back.rebuilds:
            await protect_again(change)
        # Not `allow_changes`: it also looks at the receive hook before the timers are paused, and
        # the block's own timer may be removing that just then.
        try:
            await make_changes([change], exactly(self.back.params), expire=None, launch=launch)
        except Exception as e:
            if change.settled is None:
                raise
            # It is told what came of it, and not how: the footprint was read after that.
            if change.settled.params is None and self.back.rebuilds:
                self.withheld = e
        self.progress = _Progress.RESTORED
        await retire_changes([change], made=f"{change.where} was put back")

    def look(self, change: SiteChange, view: SiteView) -> None:
        """Raise when the footprint in *view* is not to be put back, or cannot be.

        Raises:
            _ConflictError: somebody else changed it.
            LinkCommandFailedError: otto cannot say what is there.
            ImpairmentRefusedError: the device otto made has no queue.
        """
        verified = self.entry.verified or view  # a block is left only once it was verified
        applied = footprint_of(verified.tree, change.selector)
        now = _holds(change, view)
        decided = leaving(
            now=now,
            applied=applied,
            expire=self.expire,
            launched_at=self.entry.launched_at,
            clock=daemon.clock(),
        )
        if decided is not Leaving.PUT_BACK:
            self.left = what_clears(change, view)
        if decided is Leaving.FAILED:
            strange = strange_in(change, view)
            what = f"otto cannot read {strange!r}" if strange else "otto cannot read its parameters"
            raise LinkCommandFailedError(f"{what} in what is there")
        if decided is Leaving.CONFLICT:
            raise _ConflictError(
                f"it has {_what(now)} now, where the block left {_what(applied)}, so somebody else "
                "changed it"
            )
        if self.back.rebuilds and view.side is not None:
            ensure_device_queue(change, view.side)

    def account(self) -> str:
        """Say what of this site is not as it was before the block; empty when all of it is.

        Of one that is gone, nothing is left there to put back.
        """
        if self.gone:
            return ""
        where = self.entry.where
        still = f"The impairment of the block may still be there. {look_and_clear(self.entry)}"
        if self.progress is _Progress.NOT_REACHED:
            return f"{where} was not put back, because otto was stopped before its turn. {still}"
        if self.progress is _Progress.RESTORED:
            left = "; ".join(self._left_beside())
            if self.withheld is not None:
                return self._kept_away(text_of(self.withheld)) + (f". Also, {left}" if left else "")
            return f"{where} was put back, but {left}" if left else ""
        if self.failure is None:
            return cut_short(self.entry)
        if isinstance(self.failure, _ConflictError):
            left = f", and {self.left}" if self.left else ""
            return (
                f"{where} was not put back: {self.failure}. It was left as it is{left}. "
                f"Before the block it had {_what(self.earlier.footprint)}"
            )
        why = ". Then: ".join(text_of(e) for e in (self.withheld, self.failure) if e is not None)
        if self.left:
            still = f"It was left as it is, and {self.left}"
        return f"{where} was not put back: {why}. {still}"

    def _kept_away(self, why: str) -> str:
        """Say that the site has neither impairment, *why*, and what sets the earlier one again."""
        held, ends_at = self.earlier.footprint, self.earlier.ends_at
        port = self.entry.selector
        said = (
            f"{self.entry.where} was not put back: {why}. "
            f"{'It' if port is None else port.describe()} is not impaired now. "
            f"Before the block it had {_what(held)}"
        )
        if not isinstance(held, ImpairmentParams):
            return said
        left = None if ends_at is None else math.ceil(ends_at - daemon.clock())
        if left is not None and left <= 0:
            return f"{said}, whose time is over"
        command = impair_again(self.entry, held, left)
        return f"{said}. Once that has changed, {command} sets it again" if command else said

    def _left_beside(self) -> list[str]:
        """Say what is left beside the footprint, now that it is as it was."""
        where, change = self.entry.where, self.exit or self.entry
        left = _timers_left(change)
        said = [
            f"an expire timer (pid {group}) "
            + (
                f"is still there: it is paused, and would clear {where} if it went on"
                if paused
                else f"may still be running, and clear {where}"
            )
            for group, paused in sorted(left.items())
        ]
        gone = _timers_left(self.entry).keys() - left.keys()
        if gone and self.back.rebuilds and self.earlier.ends_at is not None:
            said.append(
                f"the impairment there has no expire timer any more, because the one it had "
                f"(pid {pids_text(gone)}) was not seen to end in time"
            )
        if said:
            also = ", and ends its timers" if left else ""
            said[-1] += f". {repair_clears(self.entry, self.entry.selector)}{also}"
        if change.emptied and not change.device_settled:
            said.append(
                f"otto was stopped before what it redirects from {where} was seen to be "
                f"removed: {bare_repair(change)}"
            )
        return [*said, *change.beside]


####################
#  The block
####################


@dataclass(slots=True)
class _Block:
    """All sites of one block."""

    stays: list[_Stay]
    launch: Launch

    async def leave(self, exc: BaseException | None) -> None:
        """Put every site back, for a body that ended with *exc*, or returned.

        An interface that is gone with a container's network has nothing to put back. That is
        no error: a body may restart its container. A warning says it, once for both ways.

        Raises:
            ImpairmentRestoreError: the body returned, and not everything is as it was. Of a body
                that raised, a warning says so.
            asyncio.CancelledError: a cancellation came while this ran, or is *exc*. It waits
                until this is done.
        """
        said = await self._leave(exc)
        if gone := self._gone():
            logger.warning(f"otto link: {gone}")
        if said and exc is not None:
            logger.warning(f"otto link: {said}")
        elif said:
            first = next(filter(None, (stay.reason for stay in reversed(self.stays))), None)
            raise ImpairmentRestoreError(said) from first

    async def give_up(self, exc: UnfinishedCleanupError) -> NoReturn:
        """Put every site back, because *exc* says that something earlier is still there.

        What *exc* says was true before that, so the error says what is there after it.

        Raises:
            LinkCommandFailedError: always, unless a cancellation came while this ran.
        """
        entries = [stay.entry for stay in self.stays]
        timers = [group for entry in entries for group in _timers_left(entry)]
        why = [
            f"what otto redirects from {e.where} was not wholly removed"
            for e in entries
            if e.beside
        ]
        if timers:
            why.insert(0, f"the earlier expire timer(s) {pids_text(timers)} could not be removed")
        cause = next(filter(None, (entry.timer_error for entry in entries)), exc)
        said = await self._leave(None) or self._gone() or "Everything is as it was before"
        raise LinkCommandFailedError(
            f"the block was not entered, because {' and '.join(why)}. {said}"
        ) from cause

    async def _leave(self, exc: BaseException | None) -> str:
        """Put every site back, whatever interrupts it, and return what is not as it was."""
        from ..lifecycle import compensate, held_cancellation

        held = None if exc is None else held_cancellation(exc)
        try:
            await compensate(self._put_all_back(), what="the end of a block", held=held)
        except BaseException:
            if said := "; ".join(filter(None, [self._account(), self._gone()])):
                logger.warning(f"otto link: {said}")
            raise
        return self._account()

    async def _put_all_back(self) -> None:
        """Put the sites back, the last one first, whatever happens to one of them."""
        async with turns_on(*(stay.entry.site for stay in self.stays)):
            for stay in reversed(self.stays):
                try:
                    await stay.put_back(launch=self.launch)
                except Exception as e:  # noqa: BLE001, PERF203 - it is told when all were tried
                    stay.failure = e

    def _account(self) -> str:
        """Return the text of the error or the warning; empty when all is as it was."""
        said = [stay.account() for stay in reversed(self.stays)]
        return "; ".join(filter(None, said))

    def _gone(self) -> str:
        """Say which interfaces are gone, each once; empty when all are there, as far as asked."""
        sites = [stay.entry.site for stay in self.stays if stay.gone]
        return "; ".join(dict.fromkeys(gone_text(site.host_id, site.netdev) for site in sites))

    def ensure_settled(self) -> None:
        """Refuse to go on while an earlier timer is still there, paused or not.

        Nobody would end one that is paused, and it would be found by whatever
        changes the site next.
        """
        left = [group for stay in self.stays for group in _timers_left(stay.entry)]
        if left:
            raise UnfinishedCleanupError(f"expire timer(s) {pids_text(left)} are still there")

    def forced_exit_text(self) -> str:
        """Say what a forced exit may leave impaired, and what clears it."""
        sites: dict[str, list[str]] = {}
        for stay in self.stays:
            entry = stay.entry
            advice = f"look with '{look_line(entry)}', and run "
            advice += repair_and_scope(entry, entry.selector)
            sites.setdefault(advice, []).append(entry.where)
        return "; ".join(
            f"{', '.join(where)} may still be impaired by a block that did not end: {advice}"
            for advice, where in sites.items()
        )


@asynccontextmanager
async def impaired_sites(
    changes: list[SiteChange],
    params: ImpairmentParams,
    *,
    expire: int | None,
    launch: Launch,
    made: str,
) -> AsyncGenerator[list[SiteRecord], None]:
    """Impair every site of *changes* with *params* while the body runs; yield what was verified.

    When it ends, however it ends, each site gets back what its footprint held
    before. A cancellation waits for that. *made* is
    :func:`~otto.link.sitecore.retire_changes`'s.

    Every site is put back by itself, and one that cannot be does not stop the
    others.

    Raises:
        ImpairmentRefusedError: otto declines to change a site, or could not put
            back what is there. That can be found at a later site too. The earlier ones
            are then put back, or a warning says which was not.
        LinkCommandFailedError: a command or a read failed on the way in, or
            something earlier could not be removed. The body did not run. Every
            site is as it was, or the error or the log says what is not.
        ImpairmentRestoreError: the body returned, and not everything is as it
            was before.
    """
    block = _Block([_Stay(change, expire) for change in changes], launch)
    for stay in block.stays:
        stay.entry.purpose = Purpose.ENTER
        stay.entry.on_read = stay.remember
    notice = ForcedExitNotice()
    try:
        async with turns_on(*(change.site for change in changes)):
            await allow_changes(changes)
            notice.say(block.forced_exit_text())
            records = await make_changes(changes, params, expire=expire, launch=launch)
            # From here on nothing is rolled back. The sites are left, whatever happens.
            try:
                await retire_changes(changes, made=made)
                block.ensure_settled()
            except BaseException as exc:
                if isinstance(exc, UnfinishedCleanupError):
                    await block.give_up(exc)
                await block.leave(exc)
                raise
        # The body has no turn, so that it can change the same interfaces.
        try:
            yield records
        except BaseException as exc:
            await block.leave(exc)
            raise
        await block.leave(None)
    finally:
        notice.say("")
