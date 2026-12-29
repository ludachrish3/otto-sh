"""Read, impair, clear and restore an interface on a host.

Every function here works on one :class:`~otto.link.site.Site` at a time, and
:func:`impair_sites` on several that are impaired together or not at all.
Nothing here knows of a link's placements or its report:
:mod:`otto.link.manage` finds the sites and hands them here. The order of the
host's commands is the contract: capability check, the protection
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

What an interface receives is impaired by the same tree on a device of otto's
own (:mod:`otto.link.receive`). :func:`view_site` finds the device a site's
tree sits on, and from there both ways take the same path. The device is
installed before the traffic is sent through it, with its tree already
checked, and taken away once every interface of the call has been changed.
"""

import contextlib
import logging
from collections.abc import Awaitable, Callable, Collection, Generator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from typing_extensions import final

from ..host.daemon import signal_groups_command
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
    LinkHostUnreachableError,
)
from .hostio import exec_read as _exec
from .hostio import root_run as _root_run
from .model import Way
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
from .placement import LinkInfo, parse_ip_link
from .receive import (
    HOOK,
    NOT_CREATED,
    HookKind,
    ReceiveSide,
    ReceiveUnsupportedError,
    attach,
    ensure_filters_readable,
    ensure_qdiscs_readable,
    ensure_receive_works,
    ensure_usable,
    filter_command,
    foreign_part,
    foreign_qdisc,
    hook_removal_command,
    ifb_name,
    interface_index,
    is_foreign_root,
    is_lone_root,
    is_own,
    loss,
    make_device,
    owns_root,
    qdisc_command,
    read_links,
    read_receive_side,
    remove_device,
    run_checked,
)
from .roots import Ownership, RootKind, Write, may_write, root_kind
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
    """One read of a device: what the host printed, and what the impairer made of it."""

    qdisc: str
    filters: str
    """Empty for an impairer whose read is one command."""

    state: ScopedState

    root: RootKind
    """What the root is by itself, whoever's :attr:`state` takes it for."""


@final
@dataclass(frozen=True, slots=True)
class SiteView:
    """What one read found on a site: its tree, the device that holds it, and the way there.

    Everything otto decides about a site, it decides from one of these.
    """

    tree: ScopedState
    """What is impaired. Clean when nothing is sent to :attr:`device`, whatever is on it."""

    device: str | None
    """The device the tree sits on, which is the site's own netdev or the ``ifb`` device otto made
    for what it receives. ``None`` when there is no such device."""

    side: ReceiveSide | None = None
    """What the netdev has on its receiving side; ``None`` for a site of what it sends."""

    outputs: TreeOutputs | None = field(default=None, compare=False, repr=False)
    """What is on *device*, used or not; ``None`` when it was not read."""

    kept: str = ""
    """Why otto's device has to stay, impaired or not; empty when it may go."""

    lost: str = ""
    """That all the netdev receives is lost, and why (:func:`~otto.link.receive.loss`)."""


async def read_site(host: Any, impairer: LinkImpairer, site: Site) -> ScopedState:
    """Read *site*'s impairment shape on *host*: :func:`view_site`'s tree."""
    return (await view_site(host, impairer, site)).tree


async def view_site(
    host: Any,
    impairer: LinkImpairer,
    site: Site,
    *,
    ownership: Ownership = Ownership.LINK,
    complete: bool = False,
    begun: bool = False,
    seen: Callable[[TreeOutputs], None] | None = None,
) -> SiteView:
    """Read *site* on *host*: the tree, and for a receiving site what leads to it.

    What leads to it is read last (:func:`~otto.link.receive.read_receive_side`).
    *ownership* is :func:`read_tree`'s. With ``MARK``, whether the tree on otto's
    own device keeps it there is for :func:`~otto.link.roots.may_write` to say,
    whose *begun* it is, used or not. *complete* is :func:`read_tree`'s too,
    and holds for the reads of what leads to the tree as well. *seen* gets the
    tree of a receiving site as soon as it is read, for a caller to whom it
    counts though a later read fails.
    """
    if site.way is Way.OUT:
        outputs = await read_tree(
            host, impairer, site.netdev, ownership=ownership, complete=complete
        )
        return SiteView(outputs.state, site.netdev, None, outputs)
    links, clean = await read_links(host, strict=complete), ScopedState.clean()
    device = ifb_name(interface_index(host, site.netdev, links))
    outputs = None
    if is_own(links.get(device)):
        outputs = await read_tree(
            host, impairer, device, site.way, ownership=ownership, complete=complete
        )
        if seen is not None:
            seen(outputs)
    side = await read_receive_side(host, site.netdev, links=links, strict=complete)
    lost = loss(host.id, site.netdev, side)
    if side.info is None or outputs is None:
        return SiteView(clean, None, side, lost=lost)
    detached = not (side.feeds or side.clsact)
    tree = clean if detached else outputs.state
    # Whether the device has to stay is decided here and nowhere else.
    kept = foreign_part(impairer, side.device, outputs.qdisc)
    if side.clsact:
        kept = f"{site.netdev} has a clsact hook {NOT_CREATED}, which may send packets to it"
    elif side.feeds and side.hook is HookKind.FOREIGN:
        kept = f"its ingress hook holds something {NOT_CREATED}"
    elif not kept and (
        tree.kind == "foreign"
        if ownership is Ownership.LINK
        else _is_not_ottos_to_remove(outputs.root, detached=detached, begun=begun)
    ):
        kept = foreign_qdisc(side.device)
    if kept and lost:
        kept = f"{kept}, and {lost}"
        if not side.gone:
            kept += f": 'sudo ip link set dev {side.device} up' on {host.id} ends that"
    return SiteView(tree, side.device, side, outputs, kept, lost)


def _is_not_ottos_to_remove(root: RootKind, *, detached: bool, begun: bool) -> bool:
    """Whether a device of otto's has a tree that does not show otto's mark, and so has to stay."""
    return root is not RootKind.NONE and not may_write(
        root, Write.REMOVE, Ownership.MARK, own_device=True, detached=detached, begun=begun
    )


async def read_tree(
    host: Any,
    impairer: LinkImpairer,
    device: str,
    way: Way = Way.OUT,
    *,
    ownership: Ownership = Ownership.LINK,
    complete: bool = False,
) -> TreeOutputs:
    """Read *device*'s full impairment shape on *host* as a :class:`~otto.link.params.ScopedState`.

    The outputs are kept beside it: a tree in the middle of a selector's clear
    reads as foreign, and only the outputs tell it from somebody else's.

    Scoped-capable and guard-capable impairers read qdisc + filters and
    discriminate all four kinds, with the guard a tree holds; legacy impairers
    keep their single-command read and can only ever report ``clean`` or
    ``whole`` (their read contract predates selectors).

    Where only a tree with otto's own mark is otto's, the read is strict: on a
    device of otto's own (*way* ``IN``), and on any with ``MARK`` for
    *ownership*. Then every read must succeed, and a whole root without
    otto's handle is somebody else's, also when the impairer reads nothing in
    it. ``MARK`` reads through ``parse_scoped`` whatever the impairer
    supports, as :attr:`~otto.link.params.LinkImpairer.supports_host_scan`
    promises.

    With ``MARK`` a whole root without a guard also has to be alone: a
    qdisc somebody hung under it would be deleted with it.

    *complete* is for a caller who takes what is not in the answer for not
    there. An answer that does not say what is there is then a ``ValueError``
    (:func:`~otto.link.receive.ensure_qdiscs_readable`), or what ``MARK``
    makes of one. Without it such an answer is a clean device. It needs the
    plain listings, which only an impairer with ``supports_host_scan`` promises
    to understand. Of another one's own commands otto sees no more than that
    they failed.

    An empty root of otto's shape on a device of otto's own reads as clean with
    an empty guard: it impairs nothing and still has to go. On any other
    interface it may be anybody's, so there it is just clean.

    Raises:
        LinkCommandFailedError: a read failed. With ``MARK`` also when it
            could not be sent, or the impairer cannot make sense of it: a
            ``ValueError`` would tell a caller that otto declines, and here
            otto does not know what is there.
        LinkHostUnreachableError: the host did not answer.
    """
    with _judging(host, device, strict=ownership is Ownership.MARK):
        return await _read_tree(host, impairer, device, way, ownership=ownership, complete=complete)


@contextlib.contextmanager
def _judging(host: Any, device: str, *, strict: bool) -> Generator[None]:
    """With *strict*, make a ``ValueError`` over what is on *device* a failed read.

    Everything that has the impairer judge a tree by its mark alone runs in
    this. A refusal of otto's own does not: there it is known what is there.
    """
    try:
        yield
    except ValueError as e:
        if not strict:
            raise
        raise LinkCommandFailedError(f"{host.id}/{device} could not be read: {e}") from e


async def _read_tree(
    host: Any,
    impairer: LinkImpairer,
    device: str,
    way: Way,
    *,
    ownership: Ownership,
    complete: bool,
) -> TreeOutputs:
    """Read *device* for :func:`read_tree`, which says what the read has to show."""
    marked_only = ownership is Ownership.MARK
    by_mark = marked_only or way is Way.IN
    whole_answer = complete and impairer.supports_host_scan
    scoped = marked_only or whole_answer or impairer.supports_selectors or impairer.supports_guard
    filters = ""
    if by_mark or whole_answer:
        qdisc = (await _exec(host, qdisc_command(device))).output
        if " 1: root" in qdisc:
            filters = (await _exec(host, filter_command(device, "1:"))).output
        if complete:
            ensure_qdiscs_readable(qdisc)
            ensure_filters_readable(filters)
    elif scoped:
        qdisc_cmd, filter_cmd = impairer.scoped_read_commands(netdev=device)
        qdisc = (await _exec(host, qdisc_cmd)).output
        filters = (await _exec(host, filter_cmd)).output
    else:
        qdisc = (await _exec(host, impairer.read_command(device))).output
    if scoped:
        state = impairer.parse_scoped(qdisc_output=qdisc, filter_output=filters)
    else:
        params = impairer.parse_read(qdisc)
        state = ScopedState.clean() if params is None else ScopedState.whole_link(params=params)
    root = root_kind(impairer, qdisc=qdisc, filters=filters, state=state)
    shared = (
        marked_only and state.kind == "whole" and state.guard is None and not is_lone_root(qdisc)
    )
    if shared or (by_mark and (state.legacy or is_foreign_root(impairer, qdisc))):
        state = ScopedState.foreign()
    elif way is Way.IN and state == ScopedState.clean() and owns_root(impairer, qdisc):
        state = ScopedState.clean(guard=Guard())
    return TreeOutputs(qdisc, filters, state, root)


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


def ensure_ingress_capable(host: Any, impairer: LinkImpairer, site: Site, owner: SiteOwner) -> None:
    """Refuse a receiving site when the host's impairer cannot be used on what is received.

    Decided from the impairer's class alone, so a dry run asks it too.
    """
    if site.way is Way.OUT or impairer.supports_ingress:
        return
    name = getattr(host, "impairer", None) or type(impairer).__name__
    raise ReceiveUnsupportedError(
        f"refusing to impair what {host.id!r} receives on {site.netdev!r}: the host's impairer "
        f"{name!r} can only impair what it sends; "
        f"impair only that with {owner.sends_only_hint(host.id)}"
    )


def ensure_queue_length(host: Any, netdev: str, qlen: int, *, guarded: bool) -> None:
    """Refuse a device whose transmit queue length is 0; *guarded* says why a guard needs one."""
    if qlen == 0:
        why = ", and a guarded tree's bands are sized from it" if guarded else ""
        raise ValueError(
            f"refusing to impair {netdev!r} on {host.id!r}: its transmit queue length is 0{why}"
        )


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
                f"refusing to impair port {selector.port_text} on "
                f"{host.id!r}/{protection.netdev!r}: TCP port {port} carries {leg} "
                "and is kept unimpaired"
            )


async def _ensure_protection(change: "SiteChange") -> None:
    """Run every refusal *change*'s protection brings, before anything on the host changes.

    The queue length is asked here for the device a site of what is sent has
    its tree on. A receiving site's device is looked at with its hook.
    """
    host, impairer, site, protection = change.host, change.impairer, change.site, change.protection
    if protection is None:
        return
    if protection.refusal is not None:
        raise ValueError(protection.refusal)
    if protection.guard is None:
        return
    ensure_guard_capable(host, impairer, protection)
    if change.selector is not None:
        _ensure_selector_spares_the_guard(host, change.selector, protection)
    if site.way is Way.IN:
        return
    output = (await _exec(host, impairer.link_read_command(netdev=site.netdev))).output
    with change.reading():
        info = parse_ip_link(output, strict=change.complete).get(site.netdev)
    ensure_queue_length(host, site.netdev, 0 if info is None else info.qlen, guarded=True)


async def ensure_site_allowed(change: "SiteChange") -> None:
    """Run every refusal *change* can meet before anything changes; change nothing.

    The selector capability, then the refusals its protection brings, then for
    a receiving site its hook and a trial of what an install needs
    (:func:`~otto.link.receive.ensure_receive_works`). An interface whose
    hook holds otto's redirect needs no trial: the host has shown all of it.
    A caller changing several sites runs this for all of them first, so a
    refusal on one never comes after another was changed.
    """
    host, impairer, site, protection = change.host, change.impairer, change.site, change.protection
    if change.selector is not None:
        ensure_selector_capable(host, impairer)
    ensure_ingress_capable(host, impairer, site, change.owner)
    await _ensure_protection(change)
    if site.way is Way.IN:
        links = await read_links(host, strict=change.complete)
        side = await change.receive_side(links)
        ensure_usable(host.id, site.netdev, side, change.owner)
        if side.info is not None:
            guarded = protection is not None and protection.guard is not None
            ensure_queue_length(host, side.device, side.info.qlen, guarded=guarded)
        if side.hook is not HookKind.OURS:
            await ensure_receive_works(
                host, site.netdev, links, impairer, change.owner, complete=change.complete
            )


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
    return lambda timer: (
        timer.netdev == site.netdev
        and timer.way is site.way
        and (everything or timer.selector == selector)
    )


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


def clear_script(impairer: LinkImpairer, site: Site, device: str, clear: Clear) -> str:
    """Return the script a timer runs to make *clear* on *site*, whose tree is on *device*."""
    source = site.netdev if site.way is Way.IN else None
    band, selector = clear
    if selector is None:
        return whole_clear_script(impairer, device, source=source)
    return selector_clear_script(impairer, device, band=band, selector=selector, source=source)


@final
@dataclass(frozen=True, slots=True)
class ClearOutcome:
    """What clearing one site did."""

    cleared: bool
    """``True`` when state was removed and verified gone."""

    timers_cancelled: int
    """How many expire timers were discarded and seen gone."""

    kept: str = ""
    """Why otto's redirect and device are still there, though nothing is impaired; else empty."""

    root_removed: bool = False
    """``True`` when this clear's own delete took the root away and the read after it showed that,
    also when there was only a guard left on it. An impairment that went by itself, or that somebody
    else deleted first, may make :attr:`cleared` true and never this."""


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

    spent: list[int] = field(default_factory=list)
    """The groups of the timers that were asked to finish their clear, recorded before that."""

    prior: SiteView | None = None
    """What was read, once every refusal has passed."""

    touched: bool = False
    """A command that changes the tree may have been sent."""

    created: set[str] = field(default_factory=set)
    """What the host said this change made to get at what the interface receives. A device is in it
    by its name, and :data:`~otto.link.receive.HOOK` until the redirect is in it. The record ends
    when the change is verified. From then on a timer can remove them, and what has the name after
    that can be somebody else's."""

    emptied: bool = False
    """The tree of a receiving site was left empty, so its redirect and device can go."""

    removed: bool = False
    """The device of a receiving site was removed."""

    kept: str = ""
    """Why it was not, on a site that is not impaired any more."""

    sentinel: str | None = None
    """The new timer's sentinel, once its launch may have been sent."""

    launched: list[int] = field(default_factory=list)
    """The process groups seen carrying the new timer's sentinel."""

    unaccounted: bool = False
    """The host may have started the new timer, and it has not been seen running or done."""

    discarded: int = 0
    """How many earlier timers were discarded and seen gone."""

    unconfirmed: set[int] = field(default_factory=set)
    """The groups of timers that were discarded, and not seen gone yet."""

    leftovers: list[str] = field(default_factory=list)
    """One sentence for each thing left on the host that a person should know about."""

    unfinished: str = ""
    """The one of :attr:`leftovers` that is also an error, though the change is in place."""

    notice: ForcedExitNotice = field(default_factory=ForcedExitNotice)
    """What :func:`report_left` would say now, in case otto is forced to exit before it does."""

    ownership: Ownership = field(default=Ownership.LINK, kw_only=True)
    """By what a tree on the site counts as otto's, for every read of this change."""

    complete: bool = field(default=False, kw_only=True)
    """Every read of this change has to say all that is there. One that was cut off is a failed
    read then, and never a clean interface."""

    cleared: bool = field(default=False, kw_only=True)
    """An impairment was cleared, and read back as gone."""

    root_removed: bool = field(default=False, kw_only=True)
    """This change's own delete took the root away, as read back after it."""

    @property
    def where(self) -> str:
        """The interface, as messages name it."""
        return self.site.describe()

    @property
    def repair(self) -> str:
        """The command that clears what this change works on, timers included."""
        return self.owner.repair_line(self.selector)

    @property
    def outcome(self) -> ClearOutcome:
        """What a clear has done so far and has verified, also when it failed after that."""
        return ClearOutcome(
            self.cleared or self.removed, self.discarded, self.kept, root_removed=self.root_removed
        )

    async def view(self, *, seen: Callable[[TreeOutputs], None] | None = None) -> SiteView:
        """Read the site as strictly as this change has to judge it.

        *seen* is :func:`view_site`'s.
        """
        with self.reading():
            return await view_site(
                self.host,
                self.impairer,
                self.site,
                ownership=self.ownership,
                complete=self.complete,
                begun=self.touched,
                seen=seen,
            )

    async def read_tree(self, device: str) -> TreeOutputs:
        """Read the tree on *device*, the site's own or otto's for it, as strictly as :meth:`view`.

        For a look at the tree alone, while what leads to it is not at issue.
        """
        with self.reading():
            return await read_tree(
                self.host,
                self.impairer,
                device,
                self.site.way,
                ownership=self.ownership,
                complete=self.complete,
            )

    async def receive_side(self, links: dict[str, LinkInfo] | None = None) -> ReceiveSide:
        """Read what leads to a receiving site's tree, and not the tree, as strictly as the rest."""
        with self.reading():
            return await read_receive_side(
                self.host, self.site.netdev, links=links, strict=self.complete
            )

    def reading(self) -> contextlib.AbstractContextManager[None]:
        """Return the context in which an answer that does not say what is there is a failed read.

        Without :attr:`complete` it changes nothing.
        """
        return _judging(self.host, self.site.netdev, strict=self.complete)

    def footprints(self, view: SiteView) -> dict[Clear | None, bool]:
        """Return :func:`footprints` of what the timers held so far clear on *view*.

        Where only the mark counts, an empty root without a guard has none. It
        may be somebody else's, put there after a timer emptied otto's, and that
        timer's next command would delete it. If it is otto's own, it stays:
        it impairs nothing. On a device of otto's own such a root is otto's,
        and does not read as clean.
        """
        if view.outputs is None:
            return {}
        by_mark = self.ownership is Ownership.MARK
        if by_mark and view.outputs.state == ScopedState.clean():
            return {}
        with _judging(self.host, self.site.netdev, strict=by_mark or self.complete):
            return footprints(self.impairer, view.outputs, self.clears.values())

    def advice(self, timers: Collection[int]) -> str:
        """Say what ends the expire timers *timers*, by their groups, when otto could not.

        A repair does, if it finds a timer whose impairment is gone.
        """
        if self.owner.finds_timers:
            return f"run '{self.repair}'"
        kill = signal_groups_command("KILL", timers)
        return f"'sudo {kill}' on {self.host.id} ends that"

    def left(self) -> list[str]:
        """Return a sentence for each thing left on the host, the timers still held included."""
        if not self.timers:
            return list(self.leftovers)
        advice = self.advice([timer.group for timer in self.timers])
        return [*self.leftovers, left_behind(self.host, self.timers, advice)]

    def note(self) -> None:
        """Bring the forced exit's text up to date with what is left now."""
        self.notice.say("; ".join(self.left()))

    def leave(self, sentence: str) -> None:
        """Record one more thing that is left on the host."""
        self.leftovers.append(sentence)
        self.note()


def clear_of(impairer: LinkImpairer, site: Site, timer: HeldTimer, device: str) -> Clear | None:
    """Return what *timer* clears on *site*, or ``None`` when otto cannot say.

    Its own clear script decides, compared exactly with the ones otto writes
    for *device*, which has the site's tree: the whole-link clear, or its
    selector's clear on one of the selector bands. ``None`` is a script otto
    spells differently now.
    """
    script, selector = clear_script_in(timer.args), timer.timer.selector
    clears = [WHOLE_CLEAR]
    if selector is not None:
        bands = range(FIRST_SELECTOR_BAND, FIRST_SELECTOR_BAND + MAX_SELECTORS)
        clears = [(band, selector) for band in bands] if impairer.supports_selectors else []
    return next((c for c in clears if script == clear_script(impairer, site, device, c)), None)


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
    change.unconfirmed.difference_update(t.group for t in chosen)
    try:
        await action(change.host, left)
    finally:
        change.timers[:] = [t for t in change.timers if t not in chosen or t in left]
        change.note()


async def _discard(change: SiteChange, chosen: list[HeldTimer]) -> None:
    """Discard *chosen*, and count those that were seen gone."""
    groups = [t.group for t in chosen]
    try:
        await _act_on(change, chosen, discard_timers)
    finally:
        change.unconfirmed.update(groups)
        _count_discarded(change)


def _count_discarded(change: SiteChange) -> None:
    """Count every discarded timer that the last listing has shown to be gone.

    For after each listing. The one that follows the signal can be lost, and
    one that is read later shows it as well. A timer that otto let run on since
    is not awaited here, so one that ended by its own clear is not counted.
    """
    gone = change.unconfirmed.difference(t.group for t in change.timers)
    change.discarded += len(gone)
    change.unconfirmed -= gone


async def _settle(change: SiteChange, *, resume: bool = False) -> SiteView:
    """Settle what the held timers were doing, and return what the site holds after that.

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

    A clear can also end on a command that failed, and its timer is gone all
    the same. What it left is an impairment without a timer. A change that
    succeeds replaces or clears that, so it is said with *resume*.
    """
    stuck: list[int] = []
    while True:
        view = await change.view()
        for timer in change.timers:
            if timer.group not in change.clears:
                device = change.site.netdev if view.side is None else view.side.device
                change.clears[timer.group] = clear_of(change.impairer, change.site, timer, device)
        there = change.footprints(view)
        whole = {t.group: there.get(change.clears[t.group]) for t in change.timers}
        ours = [t for t in change.timers if not t.found_stopped and t.group not in stuck]
        ripe = [t for t in ours if t.clearing and whole[t.group] is not None]
        if not ripe:
            break
        change.spent.append(ripe[0].group)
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
            change.leave(_unfinished_clear(change, timer.timer.selector, view, others))
    if resume:
        timed = {change.clears[t.group] for t in change.timers if whole[t.group]}
        gone = [g for g in change.spent if g not in whole]
        for clear in dict.fromkeys(change.clears[group] for group in gone):
            if clear is None or clear in timed or clear not in there:
                continue
            if clear[1] is not None and not there[clear]:
                change.leave(_unfinished_clear(change, clear[1], view, others))
                continue
            what = f"of port {clear[1].describe()} " if clear[1] else ""
            change.leave(
                f"the impairment {what}on {change.where} has no expire timer any more, because "
                "the one it had ended without clearing it: it stays until you run "
                f"'{change.owner.repair_line(clear[1])}'"
            )
    try:
        if resume:
            await _act_on(change, [t for t in ours if whole[t.group]], continue_timers)
    finally:
        await _discard(change, [t for t in ours if not whole[t.group]])
    return view


def _unfinished_clear(
    change: SiteChange, selector: Selector, view: SiteView, others: list[Selector]
) -> str:
    """Say that *selector*'s clear is half done, and what removing the rest by hand takes along."""
    said = f"the clear of port {selector.describe()} on {change.where} did not finish"
    if view.outputs is None or view.outputs.state.kind != "foreign" or view.device is None:
        return f"{said}: only an empty root was left of it"
    said += (
        ", and otto cannot read what is left of it: "
        f"'sudo {change.impairer.clear_command(view.device)}' on {change.host.id} removes "
        f"it, and every other impairment on {view.device} with it"
    )
    if not others:
        return said
    said += f" ({', '.join(other.describe() for other in others)})"
    if not change.owner.finds_timers:
        # Such a timer would also clear what somebody impairs on that band next.
        theirs = [t.group for t in change.timers if t.timer.selector in others]
        if not theirs:
            return said
        return (
            f"{said}. Their expire timer(s) {pids_text(theirs)} may clear what is impaired "
            f"there next: {change.advice(theirs)}"
        )
    return (
        f"{said}. Then run '{change.owner.repair_line(None)}', which removes their timers, "
        "and impair those again"
    )


async def retire_changes(changes: list[SiteChange], *, made: str) -> None:
    """Finish *changes*, now that all are verified, and say what is left.

    The timers they paused are discarded first. Then the redirect and the
    device of each receiving site whose tree is empty go. Nothing is undone
    when one of them cannot be removed: the changes are in place. *made* says
    so, in the error.

    Raises:
        UnfinishedCleanupError: a timer could not be discarded and may still
            run, or a redirect or a device of otto's could not be removed.
    """
    # Imported in the calls that change a host: at module scope it would load for every --help.
    from ..lifecycle import compensate

    async def retire() -> None:
        for change in changes:
            await _retire_timers(change)
        for change in changes:
            if change.emptied:
                await _retire_device(change)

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
        try:
            running = await review_timers(host, timers)
        except Exception:  # noqa: BLE001 - nothing is known, so any of them may run
            running = [t.group for t in timers]
        _count_discarded(change)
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
                f"removed and may still clear {change.site.netdev}: {change.advice(running)}"
            )
            change.leftovers.append(change.unfinished)
        change.note()


async def _retire_device(change: SiteChange) -> None:
    """Remove what is left for *change*'s interface now that its tree is empty; never raise."""
    try:
        await _take_down(change)
    except Exception as e:  # noqa: BLE001 - the change stands, whatever went wrong here
        said = (
            f"what otto redirects from {change.where} was not wholly removed ({e}): "
            f"run '{change.repair}'"
        )
        change.unfinished = "; ".join(filter(None, [change.unfinished, said]))
        change.leave(said)


def _has_what_is_asked(change: SiteChange, tree: ScopedState) -> bool:
    """Whether *tree* has the impairment that *change* is about: its port's, or any at all."""
    if change.selector is not None:
        return change.selector in tree.selectors
    return tree.kind in ("whole", "scoped")


async def _take_down(change: SiteChange) -> None:
    """Remove all otto made for what *change*'s interface receives, and see that it went.

    The one removal, for an ended impairment, a killed install and an undone
    one, and always in this order: the tree, then the redirect, then the
    device. So nothing is impaired after the first step. A tree that cannot
    be cleared does not stop the rest, which ends its effect as well. A
    redirect that cannot be removed does, because without its device it would
    drop what the interface receives. Every failure is in the error raised,
    also when the host stops answering on the way.

    What :attr:`SiteView.kept` speaks of stays, and is recorded.
    """
    host, impairer = change.host, change.impairer
    wrong: list[RuntimeError] = []
    view: SiteView | None = None
    try:
        view = await change.view()
        if view.side is None:
            return
        if view.device is not None and view.outputs and owns_root(impairer, view.outputs.qdisc):
            there = _has_what_is_asked(change, view.tree)

            def record(outputs: TreeOutputs, there: bool = there) -> None:
                if outputs.state == ScopedState.clean():
                    change.cleared = change.cleared or there
                    change.root_removed = change.root_removed or not wrong

            try:
                await run_checked(host, impairer.clear_command(view.device))
            except (LinkCommandFailedError, LinkHostUnreachableError) as e:
                wrong.append(e)
            view = await change.view(seen=record)
            if view.outputs and view.outputs.state != ScopedState.clean() and not wrong:
                left = _describe_tree(view.outputs.state)
                wrong.append(LinkCommandFailedError(f"{view.device} still has [{left}]"))
        change.kept = view.kept
        if not view.kept and view.side is not None:
            await _remove_path(change, view.side)
    except (LinkCommandFailedError, LinkHostUnreachableError) as e:
        wrong.append(e)
    if wrong:
        lost = any(isinstance(e, LinkHostUnreachableError) for e in wrong)
        said = "; ".join(dict.fromkeys(str(e) for e in wrong))
        raise (LinkHostUnreachableError if lost else LinkCommandFailedError)(said)
    if view is not None and view.kept:
        change.leave(
            f"{change.where} is not impaired any more, but otto's device {view.device} was kept, "
            f"because {view.kept}"
        )


async def _remove_path(change: SiteChange, side: ReceiveSide) -> None:
    """Remove the redirect of *side* and otto's device, or say what of it is not otto's.

    *side* is the last thing that was read, so nobody's filter goes with the
    hook. An empty hook does not show who made it, so it goes only when this
    change made it. A redirect to a device that is gone may be somebody else's.
    """
    host, netdev, created = change.host, change.site.netdev, change.created
    if side.hook is HookKind.OURS or (side.hook is HookKind.EMPTY and HOOK in created):
        await run_checked(host, hook_removal_command(netdev))
        created.discard(HOOK)
        hook = (await change.receive_side()).hook
        if hook is not HookKind.NONE:
            raise LinkCommandFailedError(f"the receive hook of {netdev} did not go away")
    elif side.hook is HookKind.EMPTY:
        change.leave(
            f"{change.where} has an empty ingress hook, and otto cannot tell who made it: "
            f"'sudo {hook_removal_command(netdev)}' on {host.id} removes it"
        )
    elif side.gone:
        change.leave(f"{change.where}: {loss(host.id, netdev, side)}")
    if side.info is not None:
        await remove_device(host, side.device, complete=change.complete)
        created.discard(side.device)
        change.removed = True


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
    """Undo each change, then let its timers run on. A clear is not undone but finished.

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
        if change.prior is not None:
            if change.touched or change.sentinel is not None:
                await _undo_change(change, change.prior)
        elif change.emptied:
            await _retire_device(change)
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


async def _undo_change(change: SiteChange, prior: SiteView) -> None:
    """Restore *prior* and check it by reading it back.

    It is restored behind the protection's guard, not only the one read before
    the change: a leg that became protected is never restored unguarded. The
    restore also keeps any guard the live tree holds. When nothing was
    redirected before, what this change made is removed.
    """
    tree, wrong = prior.tree, None
    if change.protection is not None and tree.kind in ("whole", "scoped"):
        tree = replace(tree, guard=_target_guard(tree.guard, change.protection.guard))
    try:
        if prior.side is not None and not prior.side.feeds:
            await _take_down(change)
        else:
            tree = await _connect(change, tree, await change.view())
            view = await change.view()
            wrong = _shortfall(tree, view, served=True)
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
        if change.timers or change.spent:
            try:
                await hold_timers(change.host, change.timers)
            except Exception:  # noqa: BLE001 - the next read decides
                await review_timers(change.host, change.timers)
            change.note()
            await _settle(change, resume=True)
    except Exception as e:  # noqa: BLE001 - as in _put_back, the caller raises its own error
        change.leave(f"the expire timers on {change.where} were not settled: {e}")
    _count_discarded(change)
    held = {t.group: t.found_stopped for t in change.timers}
    # One that was paused when this call found it is left exactly so.
    paused = [group for group, found_stopped in held.items() if found_stopped]
    change.timers[:] = [t for t in change.timers if not t.found_stopped]
    if paused:
        change.leave(
            f"expire timer(s) {pids_text(paused)} on {change.host.id} were already paused, and "
            f"will not clear the impairment on {change.site.netdev}: {change.advice(paused)}"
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


def _assign_band(owner: SiteOwner, site: Site, state: ScopedState) -> int:
    """Lowest free selector band; a full tree is a loud cap error."""
    used = {band for band, _params in state.selectors.values()}
    for band in range(FIRST_SELECTOR_BAND, FIRST_SELECTOR_BAND + MAX_SELECTORS):
        if band not in used:
            return band
    raise ValueError(
        f"{owner.subject(site)} already has {MAX_SELECTORS} port-scoped impairments on "
        f"{site.host_id}/{site.netdev} (limit {MAX_SELECTORS}) — repair one first"
    )


def _ensure_no_collision(
    owner: SiteOwner, site: Site, state: ScopedState, selector: Selector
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
            f"({site.describe()}): {reason}, overlapping ports {span}. "
            f"Clear it first ({owner.repair_line(existing)}), {narrow}"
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


def _shortfall(target: ScopedState, view: SiteView, *, served: bool) -> str | None:
    """Say what *view* lacks of a site that holds *target*, or ``None`` when it lacks nothing.

    :func:`_difference` of the trees. A receiving site that is to be *served*
    also needs its hook to hold otto's redirect alone, to a device that is up,
    whether or not the tree there impairs anything.
    """
    if view.side is not None and served:
        if view.side.hook is not HookKind.OURS:
            return "what it receives does not go through otto's device alone"
        if view.lost:
            return view.lost
    return _difference(target, view.tree)


async def _apply(
    change: SiteChange,
    device: str,
    *,
    current: ScopedState,
    target: ScopedState,
    refresh: Selector | None = None,
) -> bool:
    """Take *device* from *current* to *target*: the guard first, checked, then the impairment.

    Returns whether every command of the impairment's part succeeded. For a
    clean *target* that part is the one delete of the root.

    Each guard phase command must succeed, and the guard read back must be
    the target's, before anything impaired is sent. When the guard phase
    fails after changing the host, the whole tree is deleted and the failure
    is raised: a tree with half a guard is not one otto can read or repair,
    and an unimpaired interface is the safe outcome. The one exception is a
    tree that already held a guard, which this phase only adds ports to: its
    entries are whole, so it is left as it is.
    """
    host, impairer = change.host, change.impairer
    plan = site_plan(impairer, device, current=current, target=target, refresh=refresh)
    grows = _live_guard(current) is not None
    changed = False
    for command in plan.guard_phase:
        result = await _root_run(host, command)
        if not result.is_ok:
            if changed and not grows:
                await _root_run(host, impairer.clear_command(device))
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{device}: {command!r} did not succeed"
                f"{': ' + result.msg if result.msg else ''}"
            )
        changed = True
    if plan.guard_phase:
        read = (await change.read_tree(device)).state.guard
        if read != target.guard:
            if not grows:
                await _root_run(host, impairer.clear_command(device))
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{device}: the guard read back is "
                f"{_describe_guard(read)}, not {_describe_guard(target.guard)}"
            )
    succeeded = True
    for command in plan.impair_phase:
        succeeded = (await _root_run(host, command)).is_ok and succeeded
    return succeeded


async def _connect(change: SiteChange, target: ScopedState, view: SiteView) -> ScopedState:
    """Put *target* on the site, which is as *view* says, and return the tree that was built.

    For what the interface receives, it makes what is missing: the device, and
    the redirect when the interface has no hook. So it serves a new
    impairment, and one that is put back after a timer removed any of it. That
    tree is checked, its guard included, before a redirect is made, so no
    packet meets a tree that was not checked. The caller checks the site.

    Raises:
        LinkCommandFailedError: a command failed, or somebody has put a hook on
            the interface since it was read.
        ValueError: the device has a qdisc of somebody else's.
    """
    host, impairer, netdev = change.host, change.impairer, change.site.netdev
    current = view.outputs.state if view.outputs else ScopedState.clean()
    if view.side is None:
        return await rebuild_tree(change, netdev, target, current)
    device = view.side.device
    if view.device is None:
        await make_device(host, device, change.created, complete=change.complete)
    elif view.outputs is not None and is_foreign_root(impairer, view.outputs.qdisc):
        ensure_not_foreign(host, device, ScopedState.foreign())
    built = await rebuild_tree(change, device, target, current)
    wrong = _difference(built, (await change.read_tree(device)).state)
    if wrong is not None:
        raise LinkCommandFailedError(f"{VERIFY_FAILED} on {host.id}/{device}: {wrong}")
    if view.side.hook is HookKind.NONE:
        await attach(host, netdev, device, change.created)
    return built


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
    sentinel = timer_sentinel(
        change.owner.link_id, change.site.netdev, change.selector, change.site.way
    )

    async def cleared() -> bool:
        try:
            return _difference(after, (await change.view()).tree) is None
        except LinkCommandFailedError:
            return False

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

    clear: Clear
    """What the timer that ends it clears."""

    after: ScopedState
    """What that timer leaves."""

    refresh: Selector | None = None
    """The selector whose band is written even when its parameters stay the same."""


def _whole_target(params: ImpairmentParams, state: ScopedState, guard: Guard | None) -> _Target:
    """Merge *params* over the whole-link state; a merge to empty clears the interface."""
    merged = params.merged_over(base=state.whole or ImpairmentParams())
    merged.validate()
    clean = ScopedState.clean()
    target = clean if merged.is_empty() else ScopedState.whole_link(params=merged, guard=guard)
    return _Target(merged, target, WHOLE_CLEAR, clean)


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
        return _Target(merged, without, WHOLE_CLEAR, without)
    band = _assign_band(change.owner, change.site, state) if prior is None else prior[0]
    target = ScopedState.from_selectors(
        selectors={**state.selectors, selector: (band, merged)}, guard=guard
    )
    return _Target(merged, target, (band, selector), without, refresh=selector)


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

    A receiving site that nothing is redirected from gets a device with the
    tree on it, and the redirect (``_connect``), after a device that a
    killed install left for this interface is gone. With one in use, only the
    tree changes. A tree that is left empty keeps its device until
    :func:`retire_changes`.
    """
    host, impairer, site = change.host, change.impairer, change.site
    selector, protection, owner = change.selector, change.protection, change.owner
    if not checked:
        await ensure_site_allowed(change)
    await _pause(change)
    view = await _settle(change)
    state = view.tree
    if view.side is not None:
        ensure_usable(host.id, site.netdev, view.side, owner)
    ensure_not_foreign(host, view.device or site.netdev, state)
    if view.kept:
        raise ValueError(f"refusing to impair {change.where}: {view.kept}")
    if selector is None and state.kind == "scoped":
        raise ValueError(
            f"{owner.subject(site)} has port-scoped impairments — "
            "repair them first or impair with --port"
        )
    if selector is not None and state.kind == "whole":
        raise ValueError(f"{owner.subject(site)} has a {owner.whole} impairment — repair it first")
    if selector is not None:
        _ensure_no_collision(owner, site, state, selector)
    change.prior = view
    guard = _target_guard(_live_guard(state), None if protection is None else protection.guard)
    target = (
        _whole_target(params, state, guard)
        if selector is None
        else _selector_target(change, selector, params, state, guard)
    )
    device = site.netdev if view.side is None else view.side.device
    if view.side is not None and not view.side.feeds:
        change.touched = True
        if view.device is not None:
            await _take_down(change)
            view = await change.view()
        if target.state.kind != "clean":
            await _connect(change, target.state, view)
    elif selector is None or target.state != state:
        change.touched = True
        await _apply(change, device, current=state, target=target.state, refresh=target.refresh)
    read = await change.view()
    wrong = _shortfall(target.state, read, served=target.state.kind != "clean")
    if wrong is not None:
        raise LinkCommandFailedError(f"{VERIFY_FAILED} on {host.id}/{device}: {wrong}")
    change.created.clear()
    change.emptied = read.side is not None and target.state.kind == "clean"
    if expire is not None and wants_timer(target.params, expire):
        argv = timer_argv(clear_script(impairer, site, device, target.clear), expire)
        await _start_timer(change, argv, launch=launch, after=target.after)
    exempt = tuple(exempt_of(read.tree))
    return SiteRecord(site.host_id, site.netdev, site.way, target.params, selector, exempt=exempt)


async def impair_sites(
    changes: list[SiteChange],
    params: ImpairmentParams,
    *,
    expire: int | None,
    launch: Launch,
    made: str,
) -> list[SiteRecord]:
    """Impair every site of *changes* with *params*, or leave each as it was; what was verified.

    Every refusal that needs no tree is raised first, for every site, before
    any timer is paused. Those that need the tree come from
    :func:`impair_site`, once that site's timers are paused. That site is not
    changed then, the earlier ones are put back, and the timers run on.

    Once all are verified, nothing is rolled back any more. *made* says in the
    error of :func:`retire_changes` that they are.

    Raises:
        ValueError: a refusal.
        LinkCommandFailedError: a command or a read failed, or did not take.
        UnfinishedCleanupError: every site was impaired, and a timer or a
            device that had to go may still be there.
    """
    if len({change.site for change in changes}) != len(changes):
        raise AssertionError("one interface is changed once, for whoever asks for it")
    for change in changes:
        await ensure_site_allowed(change)
    begun: list[SiteChange] = []
    records: list[SiteRecord] = []
    try:
        for change in changes:
            # Listed before its first command: a failure on this one must undo
            # what it had done too, not only what the earlier ones had.
            begun.append(change)
            records.append(
                await impair_site(change, params, expire=expire, launch=launch, checked=True)
            )
    except BaseException as exc:
        # An interrupt must leave nothing half impaired either.
        await undo_changes(begun, exc)
        raise
    await retire_changes(changes, made=made)
    return records


async def clear_site(change: SiteChange) -> ClearOutcome:
    """Clear *change*'s site (or just its selector) and discard its timers, verifying the clear.

    Without a selector: clears EVERYTHING otto put on the netdev —
    whole-link or the entire scoped tree — and discards every whole-link and
    per-selector timer; a netdev that is already clean is skipped. With
    one: clears just that selector (deleting the root when it is the
    last one) and discards only its own timer; a selector that isn't present
    clears nothing. Every clear is verified by a post-clear re-read: a clear
    that silently didn't take is a loud, host-named failure.

    The timers are paused while this runs. When it fails or is cancelled, each
    one whose impairment is still whole runs on with its original end time.

    On a receiving site the redirect and otto's device go with the last
    impairment, and so does what an install that was killed left there, which
    counts as cleared. A hook that holds something of somebody else's stays,
    with the device, and a warning says so.

    Whatever is raised, :attr:`SiteChange.outcome` still says what was done
    before that: what was cleared, how many timers went, and why a device stayed.

    Raises:
        ValueError: a refusal, for instance somebody else's tree, or a redirect
            to a device that is gone.
        UnfinishedCleanupError: the clear was made and verified, and one of the
            timers could not be discarded and may still run, or the redirect
            or the device could not be removed.
    """
    if change.selector is not None:
        ensure_selector_capable(change.host, change.impairer)
    try:
        await _clear(change)
    except BaseException as exc:
        await undo_changes([change], exc)
        raise
    await retire_changes([change], made=f"the clear on {change.where} was made")
    return change.outcome


async def _clear(change: SiteChange) -> None:
    """Pause the timers, clear and verify; *change* says whether there was something to clear."""
    host, site, selector = change.host, change.site, change.selector
    await _pause(change, everything=selector is None)
    view = await _settle(change)
    if change.ownership is Ownership.MARK:
        # Discarding a timer takes several commands, and the mark is all that shows whose it is.
        view = await change.view()
    state, device = view.tree, view.device or site.netdev
    ensure_not_foreign(host, device, state)
    if view.side is not None and view.side.gone:
        # Like a foreign tree: nothing shows whose the redirect is, and the link is not in order.
        raise ValueError(f"{change.where}: {view.lost}")
    if site.way is Way.IN and state.kind == "clean":
        # Nothing is impaired. What is left there goes as it does after a clear.
        change.emptied = True
        return
    if selector is None:
        # A clean state that still holds a guard is a root a timer left behind
        # when it was discarded between its last leaf and its root delete.
        if state.kind == "clean" and state.guard is None:
            return
        target = ScopedState.clean()
    else:
        if state.kind == "whole":
            raise ValueError(
                f"{change.owner.subject(site)} has a {change.owner.whole} impairment — "
                "repair it without --port"
            )
        if selector not in state.selectors:
            return
        target = _without_selector(state, selector)
    # Said first, so that a clear that is cut short is finished and not left half done.
    change.emptied = site.way is Way.IN and target.kind == "clean"

    async def clear() -> None:
        sent = await _apply(change, device, current=state, target=target)
        still = (await change.read_tree(device)).state
        gone = (
            still.kind == "clean" and still.guard is None
            if selector is None
            else still.kind in ("clean", "scoped") and selector not in still.selectors
        )
        # What was to go went, also when something beside it is not as it was.
        change.cleared = gone and state.kind != "clean"
        wrong = _difference(target, still) if gone else "impairment still present"
        if wrong is not None:
            raise LinkCommandFailedError(f"repair failed on {change.where}: {wrong}")
        change.root_removed = sent and target.kind == "clean"

    if site.way is Way.OUT:
        await clear()
    else:
        # A selector is several commands. A half cleared one reads as somebody else's tree.
        from ..lifecycle import compensate

        await compensate(clear(), what=f"the clear on {change.where}")


async def rebuild_tree(
    change: SiteChange, device: str, state: ScopedState, current: ScopedState
) -> ScopedState:
    """Rebuild *device*'s tree from *current*, as just read, to *state*.

    Returns the state it really built, for the caller to check against.

    A foreign state (or a whole one with no parameters) is not something otto
    builds, so it becomes one root delete. A guard on the live tree is kept
    and grown by *state*'s, never narrowed, and it goes in before the
    impairment.
    """
    if state.kind == "foreign" or (state.kind == "whole" and state.whole is None):
        state = ScopedState.clean()
    if state.kind != "clean":
        state = replace(state, guard=_target_guard(_live_guard(current), state.guard))
    await _apply(change, device, current=current, target=state)
    return state
