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
import enum
import functools
import logging
import math
import re
from collections.abc import Awaitable, Callable, Collection, Generator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NoReturn

from typing_extensions import final

from ..host import daemon
from ..host.errors import UnsupportedOnUserlandError
from .commands import (
    TimerScript,
    clear_script_in,
    earlier_selector_clear_script,
    earlier_whole_clear_script,
    ensure_can_build,
    live_guard,
    selector_clear_script,
    site_plan,
    timer_argv,
    whole_clear_script,
)
from .hostio import (
    VERIFY_FAILED,
    ImpairmentRefusedError,
    LinkCommandFailedError,
    LinkHostUnreachableError,
    said_by,
    text_of,
)
from .hostio import root_run as _root_run
from .model import Way
from .netem import unmodelled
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
from .placement import LinkInfo, device_named, may_be_a_number, parse_ip_link
from .receive import (
    HOOK,
    NOT_CREATED,
    CommandRejectedError,
    HookKind,
    OwnDevice,
    ReceiveSide,
    ReceiveUnsupportedError,
    attach,
    clears_root,
    device_up_command,
    ensure_filters_readable,
    ensure_qdiscs_readable,
    ensure_receive_works,
    ensure_usable,
    filter_command,
    foreign_part,
    foreign_qdisc,
    has_own_hook,
    has_root_like,
    hook_advice,
    hook_removal_command,
    is_own,
    loss,
    make_device,
    not_made,
    own_devices,
    owns_root,
    parsing_answer,
    qdisc_command,
    read_links,
    read_listing,
    read_receive_side,
    remove_device,
    roots_pattern,
    run_checked,
    serving_device,
)
from .rollback import (
    CHANGED_SINCE,
    NOTHING,
    Found,
    Part,
    bare_repair,
    clears_unmarked,
    cut_short,
    ends_timers,
    find,
    find_in,
    finds_timers,
    gone_text,
    in_the_way,
    is_gone,
    is_guarded,
    look_line,
    may_restore,
    not_known,
    part_of,
    repair_and_scope,
    repair_clears,
    repair_lines,
    shows_qdiscs,
    unexplained,
    what_is_left,
    with_part,
    without_port,
)
from .roots import Ownership, RootKind, Write, is_kernels, may_write, root_kind
from .sentinel import ImpairTimer, timer_sentinel
from .site import Owner, Site, SiteRecord, site_on
from .target import by_hand, enters_network, has_timers, of_container, runner_of
from .timers import (
    ForcedExitNotice,
    HeldTimer,
    confirm_timer,
    continue_timers,
    discard_groups,
    discard_timers,
    find_launch,
    finish_timers,
    hold_timers,
    identify_timers,
    left_behind,
    pause_timers,
    pids_text,
    review_timers,
    scan_all_timers,
)
from .turns import turns_on

if TYPE_CHECKING:
    from .protect import ProtectedTraffic

logger = logging.getLogger(__name__)

_SELECTOR_BANDS = range(FIRST_SELECTOR_BAND, FIRST_SELECTOR_BAND + MAX_SELECTORS)
"""The bands of a tree that a port-scoped impairment can have."""

Launch = Callable[[Any, str, list[str]], Awaitable[Any]]
"""Starts one sentinel-tagged daemon: called as ``launch(host, sentinel, argv)``."""


def wants_timer(
    merged: ImpairmentParams, expire: int | None, *, until: float | None = None
) -> bool:
    """Whether a change that leaves *merged* applied starts an expire timer.

    One is asked for by the seconds it waits, or by the moment *until* which it
    does. A change that leaves nothing applied has nothing for a timer to clear.
    """
    return (expire is not None or until is not None) and not merged.is_empty()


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

    plain: bool
    """:attr:`qdisc` is what ``tc qdisc show`` prints, and not another command of the impairer's."""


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

    @property
    def root(self) -> RootKind:
        """What is at the root of :attr:`device`; nothing when there is no such device."""
        return RootKind.NONE if self.outputs is None else self.outputs.root

    @property
    def detached(self) -> bool:
        """Whether there is a receiving side, and nothing is sent to otto's device."""
        return self.side is not None and self.side.detached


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
    links: dict[str, LinkInfo] | None = None,
) -> SiteView:
    """Read *site* on *host*: the tree, and for a receiving site what leads to it.

    What leads to it is read last (:func:`~otto.link.receive.read_receive_side`).
    *ownership* is :func:`read_tree`'s. With ``MARK``, whether the tree on otto's
    own device keeps it there is for :func:`~otto.link.roots.may_write` to say,
    whose *begun* it is, used or not. *complete* is :func:`read_tree`'s too,
    and holds for the reads of what leads to the tree as well. *seen* gets the
    tree of a receiving site as soon as it is read, for a caller to whom it
    counts though a later read fails. *links* are the host's devices, for a caller
    that has just read them.
    """
    if site.way is Way.OUT:
        outputs = await read_tree(
            host,
            impairer,
            site.netdev,
            ownership=ownership,
            complete=complete,
            address=site.address,
        )
        return SiteView(outputs.state, site.netdev, None, outputs)
    clean = ScopedState.clean()
    if links is None:
        links = await read_links(host, strict=complete)
    device = serving_device(host, site.netdev, links, site.target)
    outputs = None
    if is_own(links.get(device)):
        outputs = await read_tree(
            host, impairer, device, site.way, ownership=ownership, complete=complete
        )
        if seen is not None:
            seen(outputs)
    side = await read_receive_side(
        host, site.netdev, links=links, strict=complete, target=site.target
    )
    lost = loss(host, site.netdev, side)
    if side.info is None or outputs is None:
        return SiteView(clean, None, side, lost=lost)
    tree = clean if side.detached else outputs.state
    # Whether the device has to stay is decided here for one that serves an interface, and in
    # `why_unused_stays` for one that serves none.
    kept = foreign_part(impairer, side.device, outputs.qdisc)
    if side.hook is HookKind.FOREIGN:
        # Whatever such a hook does, what it may send there passes a device without a tree.
        hook = "a clsact" if side.clsact else "an ingress"
        kept = (
            f"its ingress hook holds something {NOT_CREATED}"
            if side.feeds and not side.clsact
            else f"{site.netdev} has {hook} hook {NOT_CREATED}, which may send packets to it"
        )
    elif not kept and (
        tree.kind == "foreign"
        if ownership is Ownership.LINK
        else _is_not_ottos_to_remove(outputs.root, detached=side.detached, begun=begun)
    ):
        kept = foreign_qdisc(side.device)
    if kept and lost:
        kept = f"{kept}, and {lost}"
        if not side.gone:
            kept += f": {by_hand(host, device_up_command(side.device))} ends that"
    return SiteView(tree, side.device, side, outputs, kept, lost)


def _is_not_ottos_to_remove(root: RootKind, *, detached: bool, begun: bool) -> bool:
    """Whether a device of otto's has a tree that does not show otto's mark, and so has to stay."""
    return root is not RootKind.NONE and not may_write(
        root, Write.REMOVE, Ownership.MARK, own_device=True, detached=detached, begun=begun
    )


async def why_unused_stays(host: Any, impairer: LinkImpairer, own: OwnDevice) -> str:
    """Return why *own*, which serves no interface, has to stay on *host*, or ``""``.

    It may go when everything on it is otto's: a tree by its mark, whole or half
    built, and on the device of a trial the hook that a trial puts there. What
    the impairer cannot tell is not otto's. This changes nothing. A filter on
    another interface that sends packets to the device is not seen.

    Raises:
        LinkCommandFailedError: a read failed, or its answer does not say what is there.
        LinkHostUnreachableError: the host did not answer.
    """
    with _judging(host, own.name, strict=True):
        outputs = await read_tree(
            host, impairer, own.name, Way.IN, ownership=Ownership.MARK, complete=True
        )
        own_hook = await has_own_hook(host, own, outputs.qdisc)
    why = foreign_part(impairer, own.name, outputs.qdisc, own_hook=own_hook)
    if not why and _is_not_ottos_to_remove(outputs.root, detached=True, begun=False):
        why = foreign_qdisc(own.name)
    return why


async def discard_unused(host: Any, impairer: LinkImpairer, own: OwnDevice) -> str:
    """Remove *own*, which served no interface when it was found, or return why it stays.

    One that is already gone is a success. What somebody puts on it between
    the look and the removal is not seen.

    Raises:
        LinkCommandFailedError: a step failed, or the device could not be read.
        LinkHostUnreachableError: the host did not answer.
    """
    # A change of the interface can be trying out the device now.
    async with turns_on(site_on(host, own.netdev or own.name, Way.IN, index=own.index)):
        links = await read_links(host, strict=True)
        if own.name not in links:
            return ""
        if not any(now == own and now.index == own.index for now in own_devices(links)):
            return f"{own.name} is another device now, or for another interface"
        why = await why_unused_stays(host, impairer, own)
        if not why:
            await remove_device(host, own.name, complete=True)
        return why


async def read_tree(
    host: Any,
    impairer: LinkImpairer,
    device: str,
    way: Way = Way.OUT,
    *,
    ownership: Ownership = Ownership.LINK,
    complete: bool = False,
    address: str = "",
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
    it. *ownership* says whose a tree is, and the impairer how it is read: through
    ``parse_scoped`` only when it promised that method, and else through ``parse_read``.

    With ``MARK`` a whole root without a guard also has to be alone: a
    qdisc somebody hung under it would be deleted with it. And on what an
    interface sends the filters are read only under a root of otto's shape, so that
    nobody else's can make the read fail.

    *complete* is for a caller who takes what is not in the answer for not
    there. An answer that does not say what is there is then a ``ValueError``
    (:func:`~otto.link.receive.ensure_qdiscs_readable`), or what ``MARK``
    makes of one. Without it such an answer is a clean device. Each command
    that is one of the plain listings is judged so, whatever the impairer
    supports. One that promises to understand them (``supports_host_scan``) is
    read by them. Of others' own commands otto sees no more than that they failed.

    An empty root of otto's shape on a device of otto's own reads as clean with
    an empty guard: it impairs nothing and still has to go. On any other
    interface it may be anybody's, so there it is just clean.

    *address* is what a command calls *device*, when that is not its name.

    Raises:
        LinkCommandFailedError: a read failed. With ``MARK`` also when it
            could not be sent, or the impairer cannot make sense of it: a
            ``ValueError`` would tell a caller that otto declines, and here
            otto does not know what is there.
        LinkHostUnreachableError: the host did not answer.
    """
    with _judging(host, device, strict=ownership is Ownership.MARK):
        return await _read_tree(
            host, impairer, address or device, way, ownership=ownership, complete=complete
        )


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
    promised = (complete or marked_only) and impairer.supports_host_scan
    scoped = promised or impairer.supports_selectors or impairer.supports_guard
    listing, filter_listing = qdisc_command(device), filter_command(device, "1:")
    if by_mark or promised:
        qdisc_cmd, filter_cmd = listing, filter_listing
    elif scoped:
        qdisc_cmd, filter_cmd = impairer.scoped_read_commands(netdev=device)
    else:
        qdisc_cmd, filter_cmd = impairer.read_command(device), ""
    if complete:
        qdisc_cmd = _that_can_fail(qdisc_cmd, listing)
    qdisc, filters = await read_listing(host, qdisc_cmd), ""
    if complete and qdisc_cmd == listing:
        ensure_qdiscs_readable(qdisc)
    filter_cmd = filters_under(qdisc, filter_cmd, device, complete=complete)
    if (by_mark or complete) and [qdisc_cmd, filter_cmd] == [listing, filter_listing]:
        filter_cmd = filter_cmd if _HANDLE_WITH_FILTERS in qdisc else ""
        if marked_only and way is Way.OUT and not _has_ottos_shape(impairer, qdisc):
            filter_cmd = ""  # The root alone says that the tree is somebody else's.
    if _NETEM_WITH_HANDLE in qdisc and filter_cmd == filter_listing:
        filter_cmd = ""  # It takes no filters, and the `tc` of BusyBox rejects the question.
    if filter_cmd:
        filters = await read_listing(host, filter_cmd)
    if filter_cmd == filter_listing:
        with parsing_answer(host, filter_listing, strict=True):
            ensure_filters_readable(filters)
    if scoped:
        state = impairer.parse_scoped(qdisc_output=qdisc, filter_output=filters)
    else:
        params = impairer.parse_read(qdisc)
        state = ScopedState.clean() if params is None else ScopedState.whole_link(params=params)
    root = root_kind(impairer, qdisc=qdisc, filters=filters, state=state, whole_only=not scoped)
    if by_mark and _is_somebody_elses(root, state, ownership, way):
        state = ScopedState.foreign()
    elif way is Way.IN and state == ScopedState.clean() and owns_root(impairer, qdisc):
        state = ScopedState.clean(guard=Guard())
    return TreeOutputs(qdisc, filters, state, root, plain=qdisc_cmd == listing)


def _has_ottos_shape(impairer: LinkImpairer, qdisc: str) -> bool:
    """Whether the root in *qdisc* can be *impairer*'s by its shape, and not only by its handle."""
    pattern = roots_pattern(impairer, port=None)
    return pattern is None or has_root_like(pattern, qdisc)


def filters_under(qdisc: str, command: str, device: str, *, complete: bool = False) -> str:
    """Return *command*, which lists the filters of *device*, as it has to be sent.

    *qdisc* is what the listing of the qdiscs said. Without a root that takes filters there are
    none, and an older ``tc`` fails when it is asked for them. Under one, or with *complete*, a
    failure or a message of ``tc`` has to show.
    """
    if complete or _HANDLE_WITH_FILTERS in qdisc:
        return _that_can_fail(command, filter_command(device, "1:"))
    return command


def _that_can_fail(command: str, listing: str) -> str:
    """Return *listing* when *command* is that, made so that its failure does not show."""
    return listing if re.sub(r"( 2>/dev/null| [|][|] true)+$", "", command) == listing else command


_HANDLE_WITH_FILTERS = " 1: root"
"""What ``tc qdisc show`` prints of a root that the listing of the filters asks for."""

_NETEM_WITH_HANDLE = "qdisc netem 1: root"
"""Such a root when it is a whole impairment that somebody else made."""


def _is_somebody_elses(root: RootKind, state: ScopedState, ownership: Ownership, way: Way) -> bool:
    """Whether a *root* that is judged by its mark is one that otto may never take away.

    Under the kernel's own root there is nothing of otto's to take away.
    """
    return not is_kernels(root, state) and not may_write(
        root, Write.REMOVE, ownership, own_device=way is Way.IN, detached=False, begun=True
    )


def ensure_not_foreign(change: "SiteChange", view: SiteView) -> None:
    """Refuse *change* when *view* found a tree that otto did not make."""
    if view.tree.kind == "foreign":
        _refuse_foreign(change, view)


def _refuse_foreign(change: "SiteChange", view: SiteView) -> NoReturn:
    """Refuse to mutate a root qdisc otto did not generate.

    An :class:`~otto.link.hostio.ImpairmentRefusedError`, a ``ValueError``: nothing
    failed, otto is declining. That is what makes a sweep skip
    the link rather than collect it as a failure — a foreign qdisc was never
    otto's impairment, so "repair every link" has nothing to do here. The
    single-link paths still refuse loudly: the CLI catches ``ValueError`` and
    ``RuntimeError`` alike.
    """
    if view.side is None and view.root is RootKind.UNMARKED:
        said = change.owner.unmarked(change.site)
        if said:
            raise ImpairmentRefusedError(f"{said}. {clears_unmarked(change)}")
    device = view.device or change.site.netdev
    where = f"{change.host.id}/{device}"
    if enters_network(change.host):
        # In a container nothing tells otto's tree from another one, so only a look is advised.
        named = change.site.dev(device)
        shown = by_hand(change.host, qdisc_command(named))
        if view.root is RootKind.PARTS:
            filters = by_hand(change.host, filter_command(named, "1:"))
            raise ImpairmentRefusedError(
                f"{where} has part of a tree with otto's mark, and otto cannot tell whether the "
                f"rest is somebody else's, so it does not touch it: {shown} and {filters} show "
                "what is there"
            )
        raise ImpairmentRefusedError(
            f"{where} has a qdisc that otto did not create, so otto does not touch what is "
            f"there: {shown} shows it"
        )
    if view.root is RootKind.PARTS:
        said = change.owner.in_part(device)
        if said:
            raise ImpairmentRefusedError(said)
    raise ImpairmentRefusedError(
        f"{where} has a foreign qdisc otto did not create — "
        "refusing to modify it (clear it manually with tc if it is expendable)"
    )


def _ensure_writable(change: "SiteChange", view: SiteView, write: Write) -> None:
    """Refuse the first *write* of a change to a root that is not otto's to replace or delete.

    For otto's own device :attr:`SiteView.kept` says it, whether it is used or not.
    """
    if view.side is None and not change.may(write, view):
        _refuse_foreign(change, view)


def _has_root_of_ottos(state: ScopedState) -> bool:
    """Whether *state* has something to clear: an impairment, or a guard that was left alone.

    A timer that is discarded between its last leaf and its root delete leaves one.
    """
    return state.kind != "clean" or state.guard is not None


def ensure_selector_capable(host: Any, impairer: LinkImpairer) -> None:
    """Refuse ``--port`` routed to an impairer that cannot scope by selector."""
    if not impairer.supports_selectors:
        machine = runner_of(host)
        name = getattr(machine, "impairer", None) or type(impairer).__name__
        raise ImpairmentRefusedError(
            f"impairer {name!r} does not support port-scoped impairment (--port); "
            f"host {machine.id!r}{of_container(host)} needs a selector-capable impairer"
        )


def ensure_guard_capable(host: Any, impairer: LinkImpairer, protection: "ProtectedTraffic") -> None:
    """Refuse an interface that needs a guard when the host's impairer cannot build one."""
    if protection.guard is None or impairer.supports_guard:
        return
    name = getattr(host, "impairer", None) or type(impairer).__name__
    leg = protection.legs[0].describe() if protection.legs else "traffic otto depends on"
    raise ImpairmentRefusedError(
        f"refusing to impair {protection.netdev!r} on {host.id!r}: it carries {leg}, "
        f"and the host's impairer {name!r} cannot build a guard"
    )


def ensure_ingress_capable(host: Any, impairer: LinkImpairer, site: Site, owner: Owner) -> None:
    """Refuse a receiving site when the host's impairer cannot be used on what is received.

    Decided from the impairer's class alone, so a dry run asks it too.
    """
    if site.way is Way.OUT or impairer.supports_ingress:
        return
    machine = runner_of(host)
    name = getattr(machine, "impairer", None) or type(impairer).__name__
    whose = f"the host's impairer {name!r}"
    if machine is not host:
        whose = f"the impairer {name!r} of {machine.id!r}"
    raise ReceiveUnsupportedError(
        f"refusing to impair what {host.id!r} receives on {site.netdev!r}: {whose} "
        f"can only impair what it sends; "
        f"impair only that with {owner.sends_only_hint(host.id)}"
    )


def ensure_queue_length(host: Any, netdev: str, qlen: int, *, guarded: bool) -> None:
    """Refuse a device whose transmit queue length is 0; *guarded* says why a guard needs one."""
    if qlen == 0:
        why = ", and a guarded tree's bands are sized from it" if guarded else ""
        raise ImpairmentRefusedError(
            f"refusing to impair {netdev!r} on {host.id!r}: its transmit queue length is 0{why}"
        )


def ensure_device_queue(change: "SiteChange", side: ReceiveSide) -> None:
    """Refuse otto's device on *side*, if there is one, when its transmit queue length is 0."""
    if side.info is not None:
        guarded = change.wanted_guard is not None
        ensure_queue_length(change.host, side.device, side.info.qlen, guarded=guarded)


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
            raise ImpairmentRefusedError(
                f"refusing to impair port {selector.port_text} on "
                f"{host.id!r}/{protection.netdev!r}: TCP port {port} carries {leg} "
                "and is kept unimpaired"
            )


async def ensure_protection(change: "SiteChange") -> None:
    """Run every refusal *change*'s protection brings, before anything on the host changes.

    The queue length is asked here for the device a site of what is sent has
    its tree on. A receiving site's device is looked at with its hook.
    """
    host, impairer, site, protection = change.host, change.impairer, change.site, change.protection
    if protection is not None:
        if protection.refusal is not None:
            raise ImpairmentRefusedError(protection.refusal)
        ensure_guard_capable(host, impairer, protection)
        if change.selector is not None:
            _ensure_selector_spares_the_guard(host, change.selector, protection)
    if change.wanted_guard is None or site.way is Way.IN:
        return
    output = await read_listing(host, impairer.link_read_command(netdev=site.netdev))
    with change.reading():
        links = parse_ip_link(output, strict=change.complete)
        info = links.get(device_named(site.netdev, links))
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
    host, impairer, site = change.host, change.impairer, change.site
    if change.selector is not None:
        ensure_selector_capable(host, impairer)
    ensure_ingress_capable(host, impairer, site, change.owner)
    await ensure_protection(change)
    if site.way is Way.IN:
        # Strict: a line that cannot be read may hide the device of an earlier trial.
        links = await read_links(host, strict=True)
        side = await change.receive_side(links)
        ensure_usable(host, site.netdev, side, change.owner)
        ensure_device_queue(change, side)
        if side.hook is not HookKind.OURS:
            await ensure_receive_works(
                host,
                site.netdev,
                links,
                impairer,
                change.owner,
                complete=change.complete,
                target=site.target,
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
        site.is_of(timer) and timer.way is site.way and (everything or timer.selector == selector)
    )


def timer_tag(owner: Owner, site: Site, selector: Selector | None) -> str:
    """Return the tag of the expire timer that *owner* starts for *selector*, or all, on *site*.

    It names the owner, the interface and the selector, so a later change finds the timer.
    """
    return timer_sentinel(owner.link_id, site.netdev, selector, site.way, names_way=owner.names_way)


async def cancel_all_timers(host: Any) -> int:
    """Discard every live otto expire timer on *host*, whatever its link or netdev; the count.

    The bed reap's sweep: a timer is otto's by its sentinel, including one on a
    link a test created and never declared. They are killed as they run, since
    nothing they were to clear is kept. An interrupt waits for that.

    0 when *host* does not answer the scan: a reap has nothing to say about a
    host that is down. Everything after that raises, because timers were found
    and may still be there.
    """
    timers, done = await scan_all_timers(host), Discarded()
    if timers:
        await discard_found(host, timers, done)
    return len(done.gone)


@final
@dataclass(slots=True)
class Discarded:
    """What became of timers that were to be discarded, by their process groups."""

    gone: list[int] = field(default_factory=list)
    """Those that were seen gone after otto ended them."""

    unconfirmed: list[int] = field(default_factory=list)
    """Those that otto meant to end, and that were not seen gone."""


async def discard_found(
    host: Any,
    timers: list[ImpairTimer],
    into: Discarded,
    *,
    still: Callable[[], Awaitable[bool]] | None = None,
) -> bool:
    """Discard the *timers* that a scan of *host* found, when nothing they were to clear is kept.

    Identifying them can wait for one that is just ending. So *still* is asked
    after that, also when none is left, and nothing is signalled when it says
    no or raises. The answer is what it said, and ``True`` without it.

    *into* is right at every moment, also after a failure. An interrupt waits
    until this is done.

    Raises:
        LinkCommandFailedError: a process is not a timer after all, or one
            survived, or ``ps`` could not list them. Also what *still* raises.
        LinkHostUnreachableError: *host* did not answer.
    """
    from ..lifecycle import compensate

    async def discard() -> bool:
        found: list[HeldTimer] = []
        await identify_timers(host, timers, found)
        if still is not None and not await still():
            return False
        into.unconfirmed += [timer.group for timer in found]
        meant = list(into.unconfirmed)
        try:
            await discard_timers(host, found)
        finally:
            into.unconfirmed[:] = [timer.group for timer in found]
            into.gone += [group for group in meant if group not in into.unconfirmed]
        return True

    return await compensate(discard(), what=f"expire timers of {host.id}")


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
    """Return the script of a timer that makes *clear* on *site*, whose tree is on *device*."""
    band, selector = clear
    source = site.netdev if site.way is Way.IN else None
    if selector is None:
        return whole_clear_script(impairer, device, source=source)
    return selector_clear_script(impairer, device, band=band, selector=selector, source=source)


def _earlier_clear_script(impairer: LinkImpairer, site: Site, device: str, clear: Clear) -> str:
    """Return the script of :func:`clear_script` that an earlier otto started, or ``""`` for none.

    Its timer may be asleep since. No earlier otto had one for what an interface receives.
    """
    band, selector = clear
    if site.way is Way.IN:
        return ""
    if selector is None:
        return earlier_whole_clear_script(impairer, device)
    return earlier_selector_clear_script(impairer, device, band=band, selector=selector)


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


class Purpose(enum.Enum):
    """What a change is for, beside what it changes."""

    CHANGE = "change"
    """Itself. An impair passes over what is there that otto cannot write again."""

    ENTER = "enter"
    """A block that puts back later what was there. So an earlier timer that otto could not start
    again refuses it, and a read with something that otto cannot write again verifies nothing."""

    LEAVE = "leave"
    """The end of such a block. What it found is over, so when it fails nothing is impaired again.
    What it is about is cleared, unless it has already what was asked and needs no timer. It reads
    as strictly as :attr:`ENTER`."""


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
    owner: Owner

    selector: Selector | None = None
    """The one selector to change; ``None`` for the whole link, or for everything in a clear."""

    protection: "ProtectedTraffic | None" = None
    """What the site has to keep unimpaired, as it was judged last."""

    timers: list[HeldTimer] = field(default_factory=list)
    """The timers paused for this change and not yet let go."""

    clears: dict[int, Clear | None] = field(default_factory=dict)
    """What each timer that was ever held here clears, by its group; ``None`` when otto cannot
    say. It stays when the timer is gone, because it still explains the band
    that timer left half cleared."""

    spent: list[int] = field(default_factory=list)
    """The groups of the timers that were asked to finish their clear, recorded before that."""

    stuck: list[int] = field(default_factory=list)
    """Those of them that did not, as the rollback found. They are left alone."""

    prior: SiteView | None = None
    """What was read, once every refusal has passed."""

    touched: bool = False
    """A command that changes the tree may have been sent, by otto or by a timer it started. A
    clear, which is not undone, has :attr:`clearing` instead."""

    clearing: bool = False
    """A command that clears the tree may have been sent."""

    created: set[str] = field(default_factory=set)
    """What the host said this change made to get at what the interface receives. A device is in it
    by its name, and :data:`~otto.link.receive.HOOK` until the redirect is in it. The record ends
    when the change is verified. From then on a timer can remove them, and what has the name after
    that can be somebody else's."""

    emptied: bool = False
    """The tree of a receiving site was left empty, so its redirect and device can go."""

    states: list[Part] = field(default_factory=list, kw_only=True)
    """What this change alone can have made, by now, of the thing it is about. That is the state
    it read, then those that its commands lead to. Several commands can have one entry, and
    it is there before they are sent. A read that verified the change starts the list anew. Nothing
    locks an interface, so a rollback and a take-down go ahead only over one of these
    (see :meth:`made`). Anything else is somebody else's."""

    rejected: str = field(default="", kw_only=True)
    """The first command that the host rejected when a tree was last sent, and what it said. The
    read after it judges the change, and whoever says that it failed says this too."""

    guarding: Guard | None = field(default=None, kw_only=True)
    """The guard whose commands this change has sent, or began to."""

    asked: Part | None = field(default=None, kw_only=True)
    """What this change is to make of what it is about."""

    undoing: bool = field(default=False, kw_only=True)
    """The site was changed and has to be put back, and it is not known yet how that went."""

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

    unfit: set[int] = field(default_factory=set)
    """The groups of the timers that may only be discarded, by the last tree that was read. It says
    nothing about whether that was tried."""

    leftovers: list[str] = field(default_factory=list)
    """One sentence for each thing left on the host that a person should know about."""

    unfinished: str = ""
    """The one of :attr:`leftovers` that is also an error, though the change is in place."""

    beside: list[str] = field(default_factory=list, kw_only=True)
    """What :attr:`leftovers` says of the receiving side, so what stayed beside the impairment."""

    notice: ForcedExitNotice = field(default_factory=ForcedExitNotice)
    """What :func:`report_left` would say now, in case otto is forced to exit before it does."""

    ownership: Ownership = field(default=Ownership.LINK, kw_only=True)
    """By what a tree on the site counts as otto's, for every read of this change."""

    complete: bool = field(default=False, kw_only=True)
    """Every read of this change has to say all that is there. One that was cut off is a failed
    read then, and never a clean interface."""

    unread: bool = field(default=False, kw_only=True)
    """A read of the site failed, so otto does not know what is there."""

    cleared: bool = field(default=False, kw_only=True)
    """An impairment was cleared, and read back as gone."""

    root_removed: bool = field(default=False, kw_only=True)
    """This change's own delete took the root away, as read back after it."""

    on_read: "Callable[[SiteChange, SiteView], None] | None" = field(default=None, kw_only=True)
    """Called by an impair with what is on the site once its timers are settled, before anything is
    refused or changed. When it raises, nothing was changed, and the timers run on."""

    purpose: Purpose = field(default=Purpose.CHANGE, kw_only=True)
    """What this change is for."""

    protect: "Callable[[], Awaitable[ProtectedTraffic]] | None" = field(default=None, kw_only=True)
    """Judges :attr:`protection` anew. A rollback asks it before it impairs anything again."""

    settled: Part | None = field(default=None, kw_only=True)
    """What a rollback left of what this change is about, as read back; ``None`` when it could not
    do what it was to do."""

    until: float | None = field(default=None, kw_only=True)
    """When the new timer is to clear the site, on :data:`otto.host.daemon.clock`, in place of a
    number of seconds from its launch."""

    guard: Guard | None = field(default=None, kw_only=True)
    """What the tree has to keep unimpaired besides what :attr:`protection` asks for."""

    script: TimerScript | None = field(default=None, kw_only=True)
    """What the new timer was started to do."""

    launched_at: float | None = field(default=None, kw_only=True)
    """When the launch of the new timer was sent, on the same clock."""

    verified: SiteView | None = field(default=None, kw_only=True)
    """What was read back after the change, and found to be what was asked."""

    survivors: dict[int, bool] = field(default_factory=dict, kw_only=True)
    """The groups of the earlier timers that did not go once the change was made. ``True`` is for
    one that was seen paused, ``False`` for one that may still be running."""

    timer_error: Exception | None = field(default=None, kw_only=True)
    """Why the discard of the timers that are in :attr:`survivors` failed."""

    gone: bool = field(default=False, kw_only=True)
    """The interface was in a container, and it was confirmed that it is not there any more."""

    device_settled: bool = field(default=False, kw_only=True)
    """The redirect and the device of an :attr:`emptied` site went, or it is known why not."""

    def again(self) -> "SiteChange":
        """Return a change of the same site for the same owner, of which nothing is done yet.

        This is the one list of what a change is asked to be. The rest is what
        it did, or how it was to be done this once.
        """
        return SiteChange(
            self.host,
            self.impairer,
            self.site,
            self.owner,
            self.selector,
            self.protection,
            ownership=self.ownership,
            complete=self.complete,
            protect=self.protect,
        )

    @property
    def to_undo(self) -> bool:
        """Whether the site is not to stay as it is when this change fails.

        One that leaves a block has that to do once it has found the block's
        impairment there, whether or not it sent a command by then.
        """
        return self.touched or (self.purpose is Purpose.LEAVE and self.prior is not None)

    @property
    def wanted_guard(self) -> Guard | None:
        """The guard this change asks for, whatever the live tree holds."""
        return _target_guard(self.guard, None if self.protection is None else self.protection.guard)

    @property
    def where(self) -> str:
        """The interface, as messages name it."""
        return self.site.describe()

    @property
    def outcome(self) -> ClearOutcome:
        """What a clear has done so far and has verified, also when it failed after that."""
        return ClearOutcome(
            self.cleared or self.removed,
            self.discarded,
            self.kept,
            root_removed=self.root_removed,
        )

    async def view(
        self, *, complete: bool = False, seen: Callable[[TreeOutputs], None] | None = None
    ) -> SiteView:
        """Read the site as strictly as this change has to judge it, or *complete* in any case.

        *seen* is :func:`view_site`'s.
        """
        complete = complete or self.complete
        with self.reading(complete=complete):
            return await view_site(
                self.host,
                self.impairer,
                self.site,
                ownership=self.ownership,
                complete=complete,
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
                address=self.site.dev(device),
            )

    async def receive_side(
        self, links: dict[str, LinkInfo] | None = None, *, complete: bool = False
    ) -> ReceiveSide:
        """Read what leads to a receiving site's tree, and not the tree, as :meth:`view` does."""
        complete = complete or self.complete
        with self.reading(complete=complete):
            return await read_receive_side(
                self.host, self.site.netdev, links=links, strict=complete, target=self.site.target
            )

    @contextlib.contextmanager
    def reading(self, *, complete: bool = False) -> Generator[None]:
        """Run one read, and note when it failed.

        With *complete* or :attr:`complete`, an answer that does not say what is
        there is such a failure.
        """
        try:
            with _judging(self.host, self.site.netdev, strict=complete or self.complete):
                yield
        except Exception:
            self.unread = True
            raise

    def may(self, write: Write, view: SiteView) -> bool:
        """Whether this change may do *write* to the root that *view* found, by what it did so far.

        A change asks this before the first command that puts a root there or deletes one, and
        again after a read that comes between two of them.
        """
        return may_write(
            view.root,
            write,
            self.ownership,
            own_device=view.side is not None,
            detached=view.detached,
            begun=self.touched,
        )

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
        with self.reading(complete=by_mark):
            return footprints(self.impairer, view.outputs, self.clears.values())

    def made(self, part: Part) -> bool:
        """Whether *part* is one of :attr:`states`."""
        return any(state.reads_as(part) for state in self.states)

    def left(self) -> list[str]:
        """Return a sentence for each thing left on the host, the timers still held included."""
        said = [*self.leftovers, *([cut_short(self)] if self.undoing else [])]
        if not self.timers:
            return said
        advice = ends_timers(self, [timer.group for timer in self.timers])
        return [*said, left_behind(self.host, self.timers, advice)]

    def note(self) -> None:
        """Bring the forced exit's text up to date with what is left now."""
        self.notice.say("; ".join(self.left()))

    def leave(self, sentence: str) -> None:
        """Record one more thing that is left on the host."""
        self.leftovers.append(sentence)
        self.note()

    def leave_beside(self, sentence: str) -> None:
        """Record what stays of the hook and the device, whoever it is that needs it."""
        self.beside.append(sentence)
        self.leave(sentence)


def clear_of(impairer: LinkImpairer, site: Site, timer: HeldTimer, device: str) -> Clear | None:
    """Return what *timer* clears on *site*, or ``None`` when otto cannot say.

    Its own clear script decides, compared exactly with the ones otto writes
    for *device*, which has the site's tree, and wrote before: the whole-link
    clear, or its selector's clear on one of the selector bands. ``None`` is a
    script otto does not know. An earlier otto wrote the interface's name as the
    lab had it, so it is compared with the name that the timer carries.
    """
    if device == site.netdev:
        device = timer.timer.netdev
    site = replace(site, netdev=timer.timer.netdev)
    script, selector = clear_script_in(timer.args), timer.timer.selector
    clears = [WHOLE_CLEAR]
    if selector is not None:
        clears = (
            [(band, selector) for band in _SELECTOR_BANDS] if impairer.supports_selectors else []
        )
    for script_of in (clear_script, _earlier_clear_script):
        for clear in clears:
            if script and script == script_of(impairer, site, device, clear):
                return clear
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


def _why_no_launch(host: Any) -> str:
    """Say why no timer can be started on *host*, or return ``""``. The launch asks the same."""
    try:
        daemon.refuse_if_launch_wrapper_needs_bash(host, attempted="an expire timer")
    except UnsupportedOnUserlandError as e:
        return str(e)
    return ""


def _ensure_can_come_back(change: SiteChange, device: str, found: list[HeldTimer]) -> None:
    """Refuse *change*, whose tree is on *device*, over a timer otto could not start again.

    That takes its end and what it clears, and that it was running: one that
    was found paused may be another otto's, and nobody can say whether it may go
    on. One that has begun to clear says of itself when it ended.
    """
    for timer in found:
        if timer.found_stopped:
            why = "it is paused, and otto cannot tell whether it may go on"
        elif timer.ends_at is None:
            why = "otto cannot read when it ends"
        elif clear_of(change.impairer, change.site, timer, device) is None:
            why = "otto does not know what it clears"
        else:
            why = _why_no_launch(change.host)
        if not why:
            continue
        raise ImpairmentRefusedError(
            f"the impairment on {change.where} could not be put back as it is, because of the "
            f"expire timer {timer.group} on {change.where}: {why}. If it was about to end, try "
            f"again; else first run {repair_and_scope(change, change.selector)}"
        )


async def _pause(change: SiteChange, *, everything: bool = False) -> None:
    """Pause the timers this change owns, with the forced exit's text ready before the signal.

    Where the host leaves no timer (:func:`~otto.link.target.has_timers`), it owns none.
    """
    if not has_timers(change.host):
        return
    covers, site = site_timers(change.site, change.selector, everything=everything), change.site
    unknown: list[ImpairTimer] = []

    def wanted(timer: ImpairTimer) -> bool:
        numbered = site.links is None and may_be_a_number(timer.netdev)
        if numbered and covers(replace(timer, netdev=site.netdev)):
            unknown.append(timer)
        return covers(timer)

    ready: Callable[[list[HeldTimer]], None] | None = None
    if change.purpose is Purpose.ENTER:
        device = site.netdev
        if site.way is Way.IN:
            with change.reading():
                links = await read_links(change.host, strict=change.complete)
                device = serving_device(change.host, site.netdev, links)
        ready = functools.partial(_ensure_can_come_back, change, device)
    await pause_timers(change.host, wanted, change.timers, on_held=change.note, ready=ready)
    for timer in unknown:
        change.leave(
            f"an expire timer (pid {timer.pid}) of an earlier otto was left alone and may still "
            f"clear {change.where}: its command names {timer.netdev!r}, which tc takes for the "
            f"number of an interface, and {change.host.id} could not list its interfaces"
        )
    change.note()


async def _pause_and_read(change: SiteChange, *, everything: bool = False) -> SiteView:
    """Pause the timers this change owns and settle them; return what the site holds then."""
    await _pause(change, everything=everything)
    view = await _settle(change)
    if change.ownership is Ownership.MARK and change.site.way is Way.OUT:
        # Discarding a timer takes several commands, and the mark is all that shows whose it is.
        # Otto's own device is not read again, because otto counts on one writer at a time there.
        view = await change.view()
    return view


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


class TimerFate(enum.Enum):
    """What becomes of a timer that a change holds."""

    FINISH = "finish"
    """It finishes the clear it has begun, before anything is done to the others."""

    RUN_ON = "run on"
    """It may go on, once the change is over."""

    DISCARD = "discard"
    STAY = "stay"
    """It stays as it is, and is said to be left."""


def timer_fate(
    *,
    untouchable: bool,
    unfit: bool,
    changed: bool,
    clearing: bool,
    footprint: bool | None,
    read: bool,
) -> TimerFate:
    """Decide what becomes of one timer. This is the one place that does.

    - *untouchable*: it was already paused when it was found, or it could not
      finish the clear it had begun. Nobody can say more about it.
    - *read*: the tree is known. Then *footprint* decides, which is whether
      what the timer clears is all there, ``False`` for a part of it, ``None`` for
      nothing. A clear stops at the first command that finds nothing to delete.
    - *clearing*: it has begun its clear. Then a part is what it has left to do.
    - *unfit*: the last tree that was known said to discard it. That stands when
      the tree is not known now.
    - *changed*: the change may have done something to the tree. If it has not,
      a tree that is not known has what the timer would have met without it.
    """
    if untouchable:
        return TimerFate.STAY
    if read:
        if clearing and footprint is not None:
            return TimerFate.FINISH
        return TimerFate.RUN_ON if footprint else TimerFate.DISCARD
    if unfit:
        return TimerFate.DISCARD
    return TimerFate.STAY if changed else TimerFate.RUN_ON


_Fates = dict[TimerFate, list[HeldTimer]]


def _judge(change: SiteChange, footprint: Mapping[int, bool | None] | None) -> _Fates:
    """Return the held timers by their :func:`timer_fate`; ``None`` = the tree is not known.

    *footprint* has an entry for each timer's group. Which of them are unfit is
    recorded here, before anything is done to any: a later read can fail.
    """
    chosen: _Fates = {fate: [] for fate in TimerFate}
    for timer in change.timers:
        fate = timer_fate(
            untouchable=timer.found_stopped or timer.group in change.stuck,
            unfit=timer.group in change.unfit,
            changed=change.touched or change.clearing,
            clearing=timer.clearing,
            footprint=footprint[timer.group] if footprint is not None else None,
            read=footprint is not None,
        )
        chosen[fate].append(timer)
    if footprint is not None:
        change.unfit = {timer.group for timer in chosen[TimerFate.DISCARD]}
    return chosen


async def _let_go(change: SiteChange, fates: _Fates, *, resume: bool) -> None:
    """Discard what is to go, and with *resume* let run on what may.

    Without it those stay paused, for a change that is still to come.
    """
    try:
        if resume:
            await _act_on(change, fates[TimerFate.RUN_ON], continue_timers)
    finally:
        await _discard(change, fates[TimerFate.DISCARD])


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
    while True:
        view = await change.view()
        for timer in change.timers:
            if timer.group not in change.clears:
                device = change.site.netdev if view.side is None else view.side.device
                change.clears[timer.group] = clear_of(change.impairer, change.site, timer, device)
        there = change.footprints(view)
        whole = {t.group: there.get(change.clears[t.group]) for t in change.timers}
        fates = _judge(change, whole)
        ripe = fates[TimerFate.FINISH]
        if not ripe:
            break
        change.spent.append(ripe[0].group)
        try:
            await _act_on(change, ripe[:1], finish_timers)
        except Exception as e:
            if not resume:
                raise
            change.stuck.append(ripe[0].group)
            change.leave(f"an expire timer on {change.where} was not settled: {e}")
    others = [clear[1] for clear, intact in there.items() if intact and clear and clear[1]]
    for timer in fates[TimerFate.DISCARD]:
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
                f"{repair_and_scope(change, clear[1])}"
            )
    await _let_go(change, fates, resume=resume)
    return view


def _unfinished_clear(
    change: SiteChange, selector: Selector, view: SiteView, others: list[Selector]
) -> str:
    """Say that *selector*'s clear is half done, and what removing the rest by hand takes along.

    Where the interfaces are changed from the host's parent, it says only how to look at what
    is left: what otto cannot read there, it names no command that removes.
    """
    said = f"the clear of port {selector.describe()} on {change.where} did not finish"
    if view.outputs is None or view.outputs.state.kind != "foreign" or view.device is None:
        return f"{said}: only an empty root was left of it"
    named = ", ".join(other.describe() for other in others)
    if enters_network(change.host):
        said += (
            ", and otto cannot read what is left of it, so it names nothing that removes it: "
            f"{shows_qdiscs(change, view.device)} shows it"
        )
        if not others:
            return said
        return f"{said}. The other ports there ({named}) are impaired under the same root"
    said += (
        ", and otto cannot read what is left of it: "
        f"{by_hand(change.host, change.impairer.clear_command(view.device))} removes "
        f"it, and every other impairment on {view.device} with it"
    )
    if not others:
        return said
    said += f" ({named})"
    if not finds_timers(change):
        # Such a timer would also clear what somebody impairs on that band next.
        theirs = [t.group for t in change.timers if t.timer.selector in others]
        if not theirs:
            return said
        return (
            f"{said}. Their expire timer(s) {pids_text(theirs)} may clear what is impaired "
            f"there next: {ends_timers(change, theirs)}"
        )
    return (
        f"{said}. Then run {repair_lines(change, others)}, which ends their timers, "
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
        for change in changes:
            if change.unfinished and await _is_gone_for_good(change):
                await _settle_gone(change, say=change.purpose is not Purpose.LEAVE)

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
    except Exception as e:  # noqa: BLE001 - the change stands, whatever went wrong here
        change.timer_error = e
        try:
            running = await review_timers(host, timers)
        except Exception:  # noqa: BLE001 - nothing is known, so any of them may run
            running = [t.group for t in timers]
        _count_discarded(change)
        paused = [t.group for t in timers if t.group not in running]
        change.survivors.update({t.group: t.group in paused for t in timers})
        timers.clear()
        if paused:
            change.leftovers.append(
                f"earlier expire timer(s) {pids_text(paused)} on {host.id} could not be removed; "
                "they are paused, so they cannot clear anything"
            )
        if running:
            change.unfinished = (
                f"an earlier expire timer on {host.id} (pid {pids_text(running)}) could not be "
                f"removed and may still clear {change.site.netdev}: {ends_timers(change, running)}"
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
            f"{bare_repair(change)}"
        )
        change.unfinished = "; ".join(filter(None, [change.unfinished, said]))
        change.leave_beside(said)
    change.device_settled = True


def _takes_root(change: SiteChange, view: SiteView) -> bool:
    """Whether a take-down deletes the root on otto's own device.

    For a link that is every root of the kind and handle that otto writes,
    altered or not, when the device goes: the root goes with it anyway.
    """
    if view.outputs is None or view.root is RootKind.NONE:
        return False
    placed = change.ownership is Ownership.LINK and not view.kept
    return change.may(Write.REMOVE, view) or (
        placed and owns_root(change.impairer, view.outputs.qdisc)
    )


def _is_for_another(change: SiteChange, view: SiteView) -> bool:
    """Whether *view* has something on otto's device that *change* was not asked to end.

    Another otto can impair the interface before the redirect and the device are
    removed, and may not be done with it yet.
    """
    found = find(change, view)
    return bool(found.rest.selectors) or not change.made(found.part)


def _has_what_is_asked(change: SiteChange, tree: ScopedState) -> bool:
    """Whether *tree* has the impairment that *change* is about: its port's, or any at all."""
    if change.selector is not None:
        return change.selector in tree.selectors
    return tree.kind in ("whole", "scoped")


async def _take_down(change: SiteChange, seen: SiteView | None = None) -> None:
    """Remove all otto made for what *change*'s interface receives, and see that it went.

    The one removal, for an ended impairment, a killed install and an undone
    one, and always in this order: the tree, then the redirect, then the
    device. So nothing is impaired after the first step. A tree of its own that
    cannot be cleared does not stop the rest, which ends its effect as well. A
    redirect that cannot be removed does, because without its device it would
    drop what the interface receives. Every failure is in the error raised,
    also when the host stops answering on the way.

    What :attr:`SiteView.kept` speaks of stays, and is recorded. All of it stays
    when the tree has an impairment that *change* was not asked to end.

    Every read has to say all that is there, and one that does not ends the
    take-down: a redirect that otto misses would lose its device, and with it
    all that the interface receives. *seen* is such a view, if the caller has one.
    """
    host, impairer = change.host, change.impairer
    wrong: list[RuntimeError] = []
    view: SiteView | None = None
    theirs = False
    try:
        view = seen or await change.view(complete=True)
        if view.side is None or _is_for_another(change, view):
            return
        if view.device is not None and _takes_root(change, view):
            there = _has_what_is_asked(change, view.tree)

            def record(outputs: TreeOutputs, there: bool = there) -> None:
                if outputs.state == ScopedState.clean():
                    change.cleared = change.cleared or there
                    change.root_removed = change.root_removed or not wrong

            try:
                change.states.append(NOTHING)
                await run_checked(host, impairer.clear_command(view.device))
            except (LinkCommandFailedError, LinkHostUnreachableError) as e:
                wrong.append(e)
            view = await change.view(complete=True, seen=record)
            theirs = _is_for_another(change, view)
            if view.outputs and view.outputs.state != ScopedState.clean() and (theirs or not wrong):
                left = f"[{_describe_tree(view.outputs.state)}]"
                left = f"now has {left}, somebody else's" if theirs else f"still has {left}"
                wrong.append(LinkCommandFailedError(f"{view.device} {left}"))
        change.kept = view.kept
        if not view.kept and view.side is not None and not theirs:
            await _remove_path(change, view.side)
    except (LinkCommandFailedError, LinkHostUnreachableError) as e:
        wrong.append(e)
    if wrong:
        lost = any(isinstance(e, LinkHostUnreachableError) for e in wrong)
        said = "; ".join(dict.fromkeys(str(e) for e in wrong))
        raise (LinkHostUnreachableError if lost else LinkCommandFailedError)(said)
    if view is not None and view.kept:
        impaired = view.outputs is not None and view.outputs.state.kind != "clean"
        said = "may still be impaired" if impaired else "is not impaired any more"
        change.leave_beside(
            f"{change.where} {said}, but otto's device {view.device} was kept, because {view.kept}"
        )


async def _remove_path(change: SiteChange, side: ReceiveSide) -> None:
    """Remove the redirect of *side* and otto's device, or say what of it is not otto's.

    *side* is the last thing that was read, so nobody's filter goes with the
    hook. An empty hook does not show who made it, so it goes only when this
    change made it. A redirect to a device that is gone may be somebody else's.

    The read after the hook went says whether the device is still the one that
    *side* has, by its address and its index. Another one of that name stays.
    """
    host, netdev, created = change.host, change.site.netdev, change.created
    if side.hook is HookKind.OURS or (side.hook is HookKind.EMPTY and HOOK in created):
        await run_checked(host, hook_removal_command(change.site.address))
        created.discard(HOOK)
        now = await change.receive_side(complete=True)
        if now.hook is not HookKind.NONE:
            raise LinkCommandFailedError(f"the receive hook of {netdev} did not go away")
        if side.info is not None and (now.info is None or now.info.index != side.info.index):
            created.discard(side.device)
            if now.info is not None or now.taken:
                change.kept = f"{side.device} is another device now, which {NOT_CREATED}"
                change.leave_beside(f"{change.where} is not impaired any more, but {change.kept}")
            return
    elif side.hook is HookKind.EMPTY:
        change.leave_beside(
            f"{change.where} has an empty ingress hook, and otto cannot tell who made it: "
            f"{hook_advice(host, netdev, 'removes it')}"
        )
    elif side.gone:
        change.leave_beside(f"{change.where}: {loss(host, netdev, side)}")
    if side.info is not None:
        await remove_device(host, side.device, complete=True)
        created.discard(side.device)
        change.removed = True


async def undo_changes(changes: list[SiteChange], exc: BaseException) -> None:
    """Put every one of *changes* back, the last one first, and say what could not be.

    For the handler that caught *exc* and raises it again. An interrupt waits
    until this is done, and *exc* is not replaced by one.
    """
    from ..lifecycle import compensate, held_cancellation

    try:
        await compensate(_put_back(changes, exc), what="link rollback", held=held_cancellation(exc))
    finally:
        report_left(changes)


async def _put_back(changes: list[SiteChange], exc: BaseException) -> None:
    """Undo each change, then let its timers run on. A clear is not undone but finished.

    The new timer goes first, so it cannot clear what is restored. Each step
    runs even when the one before it failed, and what could not be put back is
    recorded rather than raised: the error that caused the undo is the one the
    caller raises.

    Every read from here on has to say all that is there. A rollback deletes and
    replaces by what it read, so what a listing left out would be lost. After a
    read that failed it changes nothing more, with one exception: the timers are
    judged by a complete read of their own, because one that is left paused never
    clears anything.

    Of an interface that is gone with its container's network nothing is put back. That is
    asked after a failure alone: the one that led here, and one of the undo itself.
    """
    failed = isinstance(exc, Exception)
    for change in changes:
        # One that a deadline keeps from its turn is told too.
        change.undoing = change.to_undo or change.clearing
        change.note()
    for change in reversed(changes):
        change.complete, change.unread = True, False
        if change.sentinel is not None:
            await _undo_launch(change, change.sentinel)
        if failed and await _is_gone_for_good(change):
            await _settle_gone(change, say=False)
            continue
        before = len(change.leftovers)
        if change.prior is not None:
            if change.to_undo:
                await _undo_change(change, change.prior)
        elif change.emptied:
            await _retire_device(change)
        change.undoing = False
        settled = change.settled is not None and change.settled.params is not None
        if settled and change.purpose is Purpose.LEAVE:
            # They were to clear what was there before.
            await _retire_timers(change)
        await _give_back_timers(change)
        if len(change.leftovers) > before and await _is_gone_for_good(change):
            await _settle_gone(change, say=not failed)


async def _is_gone_for_good(change: SiteChange) -> bool:
    """Whether *change*'s interface is gone with a container's network, for after a failure."""
    if change.site.target is None:
        return False
    from .container import Presence, presence  # which only a container needs

    change.gone = await presence(change.host, change.site.target.index) is Presence.GONE
    return change.gone


async def _settle_gone(change: SiteChange, *, say: bool) -> None:
    """Forget what is left of *change*, whose interface is gone with its container's network.

    With *say* the log has that the interface is gone; else the caller tells it.
    """
    change.leftovers.clear()
    change.beside.clear()
    change.created.clear()
    change.unfinished, change.undoing, change.emptied = "", False, False
    change.settled = NOTHING
    if say:
        change.leave(gone_text(change.site.host_id, change.site.netdev))


def _raise_gone(changes: list[SiteChange], exc: BaseException) -> None:
    """Raise that an interface of *changes* is gone in place of *exc*, the failure it led to."""
    gone = next((change.site for change in changes if change.gone), None)
    if gone is not None and isinstance(exc, Exception):
        raise LinkCommandFailedError(gone_text(gone.host_id, gone.netdev)) from exc


async def _undo_launch(change: SiteChange, sentinel: str) -> None:
    """Discard the new timer, or record that one may be left.

    One that was confirmed is known by its group. One that was not is looked
    for, and another otto's can look the same: what does not show that it is
    this launch is left alone, and said.
    """
    why = "its launch was never seen to end"
    try:
        ours, others = change.launched, list[int]()
        if change.unaccounted and change.script is not None and change.launched_at is not None:
            found = await find_launch(
                change.host,
                sentinel,
                known={t.group for t in change.timers},
                script=change.script,
                since=change.launched_at,
            )
            ours = [group for group, this in found.items() if this]
            others = [group for group, this in found.items() if not this]
        await discard_groups(change.host, ours)
        if others:
            why = f"timer(s) {pids_text(others)} may be it, or another otto's, and were left alone"
        elif ours or not change.unaccounted:
            return
    except Exception as e:  # noqa: BLE001 - the undo goes on; the caller raises its own error
        why = str(e)
    change.leave(
        f"a new expire timer may still clear {change.where} after it was put back "
        f"({why}): {repair_clears(change, change.selector)}, and removes that timer"
    )


async def _undo_change(change: SiteChange, prior: SiteView) -> None:
    """Restore *prior* and check it by reading it back, or say what is not as it was.

    Only what *change* is about is restored, and only over what its own commands
    can have made (:func:`~otto.link.rollback.in_the_way`). A *change* that leaves
    a block restores nothing. otto's login can have come to the
    interface since, so nothing is impaired again, and no device that impairs is
    connected again, before the host was asked what to keep now
    (:func:`_judge_again`). When that refuses, or cannot be told, what this change
    made goes, and what was there before does not come back. The restore keeps any
    guard the live tree holds. When nothing was redirected before, what this change
    made is removed.

    When the restore failed, :func:`_clean_up` decides about what is left.
    """
    failed = f"{change.where} was not put back as it was"
    unsafe = ""
    try:
        view = await change.view()
        unsure = unexplained(change, prior, view)
        if unsure:
            change.leave(f"{failed}: {unsure}")
            return
        found = find(change, view)
        back = _aim(change, prior, view, found)
        theirs = _is_another_calls(change, view) or in_the_way(change, prior, view, found, back)
        if theirs:
            if not _is_as_before(change, prior, view, back):
                change.leave(f"{failed}: {theirs}")
            return
        served = view.side is None or view.side.feeds
        stays = served and back.reads_as(found.part) and change.purpose is not Purpose.LEAVE
        if back.params is not None and not stays:
            unsafe = await _judge_again(change)
            if unsafe:
                back = NOTHING
                failed = f"{failed}: {unsafe}; so it is left without the impairment it had"
        # A redirect to a device that impaired nothing was somebody's before.
        kept = prior.side is None or (prior.tree.kind == "clean" and prior.side.feeds)
        if not kept and back.params is None and not found.rest.selectors:
            await _take_down(change, view)
            change.settled = NOTHING
            if unsafe:
                change.leave(failed)
            return
    except Exception as e:  # noqa: BLE001 - as above
        change.leave(not_known(change, prior, failed, e))
        return
    try:
        wrong = await _make(change, prior, view, found, back)
    except Exception as e:  # noqa: BLE001 - as above
        if change.unread:
            change.leave(not_known(change, prior, failed, e))
            return
        wrong = str(e)
    if wrong is not None:
        left = await _clean_up(change, prior, back, f"{failed}: {wrong}")
        if left:
            change.leave(left)
        return
    change.settled = back
    if unsafe:
        change.leave(failed)


def _aim(change: SiteChange, prior: SiteView, view: SiteView, found: Found) -> Part:
    """Return what a rollback of *change* is to leave of what it is about."""
    if change.purpose is not Purpose.LEAVE:
        return part_of(prior.tree, change.selector)
    asked = change.until is None and change.asked
    stands = asked and asked.reads_as(found.part) and not strange_in(change, view)
    return found.part if stands else NOTHING


async def _make(
    change: SiteChange, prior: SiteView, view: SiteView, found: Found, back: Part
) -> str | None:
    """Make *back* of the part that *found* has, beside what others have; say what is wrong then."""
    if found.unfinished and found.rest.selectors:
        await _remove_own(change, view, found)
        view = await change.view()
        found = find(change, view)
        if found.unfinished or not change.made(found.part):
            return CHANGED_SINCE
    nothing = back.params is None and found.part.params is None
    if nothing and found.rest.selectors and is_guarded(change, prior, view.tree.guard):
        return None
    guard = prior.tree.guard
    if change.protection is not None:
        guard = _target_guard(guard, change.protection.guard)
    tree = with_part(change, found.rest, back, guard)
    built = await _connect(change, tree, view, afresh=found.unfinished)
    view = await change.view()
    wrong = _missing_from(change, built, view, served=True)
    if wrong is None and tree.kind == "clean" and not is_gone(prior, view):
        wrong = "its root qdisc is still there"
    return wrong


async def _remove_own(change: SiteChange, view: SiteView, found: Found) -> None:
    """Take away the part that *found* has, and complete the guard it was built behind.

    The root goes when nobody else has anything on it. Some of the commands can
    find nothing to delete, so the caller reads what they did.
    """
    host, impairer, part = change.host, change.impairer, found.part
    device = change.site.dev(view.device or change.site.netdev)
    if not found.rest.selectors:
        change.states.append(NOTHING)
        await _root_run(host, impairer.clear_command(device))
        return
    commands: list[str] = []
    if found.guards is not None and change.guarding is not None:
        guards = impairer.guard_filter_commands(netdev=device, guard=change.guarding)
        commands += guards[found.guards :]
    if part.params is not None and part.band is not None and change.selector is not None:
        change.states += [replace(part, half=True), NOTHING]
        commands += impairer.scoped_clear_selector_commands(
            netdev=device, band=part.band, selector=change.selector
        )
    for command in commands:
        await _root_run(host, command)


async def protect_again(change: SiteChange) -> None:
    """Ask the host what to keep unimpaired now, and run what refuses *change* over that.

    Raises:
        ImpairmentRefusedError: nothing may be impaired there, or the host did not say
            what to keep, so nobody knows that it is safe.
    """
    if change.protect is None:
        return
    try:
        change.protection = await change.protect()
        await ensure_protection(change)
    except Exception as e:
        raise ImpairmentRefusedError(text_of(e)) from e


async def _judge_again(change: SiteChange) -> str:
    """Run :func:`protect_again`, and say why nothing may be impaired, or ``""``."""
    try:
        await protect_again(change)
    except ImpairmentRefusedError as e:
        return text_of(e)
    return ""


def _is_another_calls(change: SiteChange, view: SiteView) -> str:
    """Say that otto's device in *view* is another call's, or return ``""``.

    The host rejected this call's create of it, so it was there. Neither it nor
    its tree nor the redirect to it may be touched.
    """
    if view.device is None or not_made(view.device) not in change.created:
        return ""
    return f"a device {view.device} that this call did not make is there now"


def _is_as_before(change: SiteChange, prior: SiteView, view: SiteView, back: Part) -> bool:
    """Whether *view* has *back*, behind a guard that is good enough, and all it had before."""
    found = find(change, view)
    if found.unfinished or not back.reads_as(replace(found.part, bare=False)):
        return False
    alone = view.side is None or (view.side.hook is HookKind.OURS and not view.lost)
    if not alone or (prior.side is not None and not prior.side.feeds):
        return False
    if back.params is None and not found.rest.selectors:
        return is_gone(prior, view)
    return is_guarded(change, prior, view.tree.guard)


async def _clean_up(change: SiteChange, prior: SiteView, back: Part, said: str) -> str:
    """Remove what a failed restore left of otto's, and return what to say; empty for nothing.

    What is exactly as it was stays, when its guard is as good as it has to be.
    So does every port that *change* is not about. Everything else that *change*
    made goes, because nothing would clear it: a timer and a repair line name what
    was there, and not what is left.
    """
    try:
        view = await change.view()
        found = find(change, view)
        theirs = _is_another_calls(change, view) or in_the_way(change, prior, view, found, NOTHING)
        if theirs and view.tree.kind != "foreign":
            return f"{said}. In its place, {theirs}"
        if _is_as_before(change, prior, view, back):
            change.settled = back
            return ""
        ottos = view.root in (RootKind.OURS, RootKind.PARTS, RootKind.UNSURE, RootKind.EMPTY)
        ottos = ottos and not theirs and change.may(Write.REMOVE, view)
        if is_gone(prior, view) or not ottos:
            return said + what_is_left(change, prior, view)
        if view.side is None or found.rest.selectors:
            await _remove_own(change, view, found)
        else:
            await _take_down(change, view)
        view = await change.view()
    except Exception as e:  # noqa: BLE001 - as in _put_back, the caller raises its own error
        return not_known(change, prior, said, e)
    if find(change, view).part == NOTHING:
        change.settled = NOTHING
        if prior.tree.kind == "clean" and is_gone(prior, view):
            return ""
    return said + what_is_left(change, prior, view)


async def _give_back_timers(change: SiteChange) -> None:
    """Let the timers a failed change paused run on, where the tree still holds what they clear.

    By the same steps and the same judgement as before a change, whether or
    not that had finished. One whose end time has passed clears its footprint
    at once, as it was meant to. One that cannot be paused is judged too: it
    is left running over its footprint, and discarded over anything else. When
    the tree cannot be read, :func:`timer_fate` says what they may do. Those that
    stay as they are are for :func:`report_left`. An impairment that is left
    without a timer that works is said.
    """
    try:
        if change.timers or change.spent:
            try:
                await hold_timers(change.host, change.timers)
            except Exception:  # noqa: BLE001 - the next read decides
                await review_timers(change.host, change.timers)
            change.note()
            await _resume(change)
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
            f"will not clear the impairment on {change.site.netdev}: {ends_timers(change, paused)}"
        )
    unread = [
        group for group, clear in change.clears.items() if clear is None and group not in held
    ]
    if unread:
        change.leave(
            f"expire timer(s) {pids_text(unread)} on {change.host.id} were removed, because otto "
            f"cannot read what they clear: an impairment they were to clear on "
            f"{change.site.netdev} stays until you run "
            f"{repair_and_scope(change, change.selector)}"
        )
    change.note()


async def _resume(change: SiteChange) -> None:
    """Settle *change*'s timers by the tree, or without it when it cannot be read.

    That it was not read is raised when a timer stays as it is because of that.
    """
    change.unread = False
    try:
        await _settle(change, resume=True)
    except Exception:
        if not change.unread:
            raise
        await _let_go(change, _judge(change, None), resume=True)
        if any(not timer.found_stopped for timer in change.timers):
            raise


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


def _assign_band(owner: Owner, site: Site, state: ScopedState) -> int:
    """Lowest free selector band; a full tree is a loud cap error."""
    used = {band for band, _params in state.selectors.values()}
    for band in _SELECTOR_BANDS:
        if band not in used:
            return band
    raise ImpairmentRefusedError(
        f"{owner.subject(site)} already has {MAX_SELECTORS} port-scoped impairments"
        f"{owner.on(site)} (limit {MAX_SELECTORS}) — repair one first"
    )


def _ensure_no_collision(owner: Owner, site: Site, state: ScopedState, selector: Selector) -> None:
    """Refuse *selector* when it overlaps an existing one without strict nesting.

    Nothing failed, otto is declining, and no state has been touched.
    Overlapping selectors must nest so "the narrowest wins" always names one of them; see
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
        raise ImpairmentRefusedError(
            f"{selector.describe()} collides with {existing.describe()} on "
            f"{owner.place(site)}: {reason}, overlapping ports {span}. "
            f"Clear it first ({owner.repair_line(existing)}), {narrow}"
            "or choose a non-overlapping range."
        )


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


def strange_in(change: SiteChange, view: SiteView, *, everywhere: bool = False) -> str:
    """Return what *view* has where *change* works that otto cannot write again, or ``""``.

    *everywhere* takes in the ports that *change* is not about. Of a read that is
    no plain ``tc`` listing, only the impairer knows.
    """
    outputs = view.outputs
    if outputs is None or not outputs.plain:
        return ""
    if everywhere or change.selector is None:
        return unmodelled(outputs.qdisc)
    band, _params = outputs.state.selectors.get(change.selector, (None, None))
    return "" if band is None else unmodelled(outputs.qdisc, band=band)


def _missing_from(
    change: SiteChange, target: ScopedState, view: SiteView, *, served: bool
) -> str | None:
    """Return :func:`_shortfall`, and for a block also what otto cannot read of its own part.

    An impairment that was read in part can still be the one that had to go.
    """
    wrong = _shortfall(target, view, served=served)
    strange = "" if change.purpose is Purpose.CHANGE else strange_in(change, view)
    return f"otto cannot read {strange!r} in what is there" if strange and not wrong else wrong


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
    rebuild: bool = False,
) -> bool:
    """Take *device* from *current* to *target*: the guard first, checked, then the impairment.

    Returns whether every command of the impairment's part succeeded. For a
    clean *target* that part is the one delete of the root.

    Each guard phase command must succeed, and the guard read back must be
    the target's, before anything impaired is sent. That read must not show
    an impairment that somebody else has put there since either. When the guard phase
    fails, that is raised, and nothing is deleted: nothing is impaired there
    that was not before, and the rollback reads what is there before it
    removes any of it.

    A *rebuild* stops when the delete that it begins with is rejected: over
    what is left, it would add filters that are there already, and no repair
    can read that tree. A change that impairs something stops at the first
    command that is rejected. One that clears goes on. Both are judged by the
    read after them.
    """
    host, impairer = change.host, change.impairer
    change.rejected = ""
    plan = site_plan(
        impairer, change.site.dev(device), current=current, target=target, refresh=refresh
    )
    if plan.new_root:
        change.states += [NOTHING, Part(bare=True)]
    if plan.guard_phase:
        change.guarding = target.guard
    for command in plan.guard_phase:
        result = await _root_run(host, command)
        if not result.is_ok:
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{device}: {command!r} did not succeed"
                f"{': ' + result.msg if result.msg else ''}"
            )
    if plan.guard_phase:
        outputs = await change.read_tree(device)
        if not change.made(find_in(change, outputs).part):
            raise LinkCommandFailedError(f"{host.id}/{device}: {CHANGED_SINCE}")
        read = outputs.state.guard
        if read != target.guard:
            raise LinkCommandFailedError(
                f"guard failed on {host.id}/{device}: the guard read back is "
                f"{_describe_guard(read)}, not {_describe_guard(target.guard)}"
            )

    async def send(command: str) -> bool:
        ran = await _root_run(host, command)
        if not ran.is_ok and not change.rejected:
            change.rejected = CommandRejectedError(host, command, said_by(ran)).what
        return ran.is_ok

    succeeded = True
    for command in plan.clear_first:
        await (run_checked(host, command) if rebuild else send(command))
    after, last = part_of(target, change.selector, asked=True), len(plan.impair_phase)
    of = after if after.params is not None else part_of(current, change.selector)
    for nth, command in enumerate(plan.impair_phase, 1):
        if nth == last:
            change.states.append(after)
        elif nth == 1:
            change.states.append(replace(of, half=True))
        succeeded = await send(command) and succeeded
        if not succeeded and after.params is not None:
            break
    return succeeded


@contextlib.contextmanager
def _with_what_was_rejected(change: SiteChange) -> Generator[None]:
    """Add the command of *change* that the host rejected to the error of a read that judges it."""
    try:
        yield
    except (LinkCommandFailedError, LinkHostUnreachableError) as e:
        if change.rejected and change.rejected not in str(e):
            e.args = (f"{e}; {change.rejected}",)
        raise


async def _connect(
    change: SiteChange, target: ScopedState, view: SiteView, *, afresh: bool = False
) -> ScopedState:
    """Put *target* on the site, which is as *view* says, and return the tree that was built.

    With *afresh* nothing of the tree there is kept.

    For what the interface receives, it makes what is missing: the device, and
    the redirect when the interface has no hook. So it serves a new
    impairment, and one that is put back after a timer removed any of it. That
    tree is checked, its guard included, before a redirect is made, so no
    packet meets a tree that was not checked. The caller checks the site.

    Raises:
        LinkCommandFailedError: a command failed, or somebody has put a hook on
            the interface since it was read.
        ImpairmentRefusedError: the device has a qdisc of somebody else's.
    """
    host, netdev = change.host, change.site.netdev
    current = view.outputs.state if view.outputs else ScopedState.clean()
    current = ScopedState.foreign() if afresh else current
    device = netdev if view.side is None else view.side.device
    if not may_restore(change, view, target):
        _refuse_foreign(change, view)
    if view.device is None:
        await make_device(host, device, change.created, complete=change.complete)
    built = target
    if target.kind != "clean" or not is_gone(change.prior, view):
        built = await rebuild_tree(change, device, target, current)
    if view.side is None:
        return built
    with _with_what_was_rejected(change):
        wrong = _difference(built, (await change.read_tree(device)).state)
        if wrong is not None:
            raise LinkCommandFailedError(f"{VERIFY_FAILED} on {host.id}/{device}: {wrong}")
    if view.side.hook is HookKind.NONE:
        await attach(host, change.site.address, device, change.created)
    return built


def _describe_guard(guard: Guard | None) -> str:
    """Return a guard's exempt traffic as one line for error text."""
    return "no guard" if guard is None else "[" + ", ".join(guard.describe()) + "]"


def exempt_of(state: ScopedState) -> list[str]:
    """Return the traffic a read tree keeps unimpaired, as reports print it."""
    guard = live_guard(state)
    return guard.describe() if guard is not None else []


async def _ensure_timer_clears(
    change: SiteChange, view: SiteView, device: str, clear: Clear
) -> None:
    """Refuse to start a timer over a root that its script will leave alone.

    The parameters were as asked, and the root is not the one otto sent: one
    without otto's mark that was there before, whose replacement was rejected.
    It is judged by what the script will read, which an impairer with a read
    of its own did not show yet. A script that does not look is not judged.
    """
    pattern = roots_pattern(change.impairer, port=clear[1] is not None)
    if pattern is None:
        return
    if view.outputs is not None and view.outputs.plain:
        qdisc = view.outputs.qdisc
    else:
        qdisc = await read_listing(change.host, qdisc_command(device))
    if not has_root_like(pattern, qdisc):
        raise LinkCommandFailedError(
            f"{VERIFY_FAILED} on {change.host.id}/{device}: its root qdisc is not the one "
            f"otto sent, so the expire timer would not clear it; {bare_repair(change)}, "
            "and impair it again"
        )


def _sleep_until(moment: float) -> int:
    """Return how long a timer that is launched now sleeps to end at *moment*, a second at least."""
    return max(1, math.ceil(moment - daemon.clock()))


async def _start_timer(
    change: SiteChange,
    clear: str,
    expire: int | None,
    *,
    launch: Launch,
    there: ScopedState,
    after: ScopedState,
) -> int:
    """Launch the timer that runs *clear* over *there*.

    See it running, or done and the tree as *after*.

    It sleeps *expire* seconds, or until :attr:`SiteChange.until`, counted when
    everything else is done. Returns the timer's process id, or 0 for one that
    is done.

    One shielded step: an interrupt waits until the timer is accounted for,
    since a launch cut in half would leave a timer nobody knows of.
    """
    host = change.host
    sentinel = timer_tag(change.owner, change.site, change.selector)

    async def cleared() -> bool:
        try:
            return _difference(after, (await change.view()).tree) is None
        except LinkCommandFailedError:
            return False

    before = change.touched

    async def launch_and_confirm() -> int:
        change.unaccounted = True
        seconds = _sleep_until(change.until) if change.until is not None else expire or 0
        argv = timer_argv(clear, seconds)
        change.script = TimerScript(seconds, clear)
        change.launched_at = daemon.clock()
        try:
            await launch(host, sentinel, argv)
        except (LinkCommandFailedError, UnsupportedOnUserlandError):
            # The host rejected it, or was never asked. After any other error
            # it may have started the timer before its answer was lost.
            change.unaccounted, change.touched = False, before
            raise
        known = {t.group for t in change.timers}
        pid = await confirm_timer(
            host,
            sentinel,
            known=known,
            seen=change.launched,
            cleared=cleared,
            script=change.script,
        )
        change.unaccounted, change.launched = False, [pid] if pid else []
        return pid

    from ..lifecycle import compensate

    change.sentinel, change.touched = sentinel, True
    # What its clear goes through.
    whole = part_of(there, change.selector, asked=True)
    change.states += [replace(whole, half=True), Part(bare=True), NOTHING]
    return await compensate(launch_and_confirm(), what=f"expire timer launch on {host.id}")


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


def _merged(params: ImpairmentParams, there: ImpairmentParams | None) -> ImpairmentParams:
    """Merge *params* over what is *there*, and refuse a mix that cannot be applied."""
    merged = params.merged_over(base=there or ImpairmentParams())
    try:
        merged.validate()
    except ValueError as e:
        raise ImpairmentRefusedError(str(e)) from e
    return merged


def _whole_target(params: ImpairmentParams, state: ScopedState, guard: Guard | None) -> _Target:
    """Merge *params* over the whole-link state; a merge to empty clears the interface."""
    merged = _merged(params, state.whole)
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
    merged = _merged(params, None if prior is None else prior[1])
    without = state if prior is None else without_port(state, selector)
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

    The change is built behind the guard the live tree holds, grown by the one
    it asks for (:attr:`SiteChange.wanted_guard`), if there is any. A refused
    request changes nothing, and leaves a running timer running. *checked*
    means the caller already ran :func:`ensure_site_allowed` for this site.

    A receiving site that nothing is redirected from gets a device with the
    tree on it, and the redirect (``_connect``), after a device that a
    killed install left for this interface is gone. With one in use, only the
    tree changes. A tree that is left empty keeps its device until
    :func:`retire_changes`.
    """
    host, impairer, site = change.host, change.impairer, change.site
    selector, owner = change.selector, change.owner
    if not checked:
        await ensure_site_allowed(change)
    view = await _pause_and_read(change)
    if change.on_read is not None:
        change.on_read(change, view)
    state = view.tree
    if view.side is not None:
        ensure_usable(host, site.netdev, view.side, owner)
    ensure_not_foreign(change, view)
    if view.kept:
        raise ImpairmentRefusedError(f"refusing to impair {change.where}: {view.kept}")
    _ensure_writable(change, view, Write.PUT)
    if selector is None and state.kind == "scoped":
        raise ImpairmentRefusedError(
            f"{owner.subject(site)} has port-scoped impairments — "
            "repair them first or impair with --port"
        )
    if selector is not None and state.kind == "whole":
        raise ImpairmentRefusedError(
            f"{owner.subject(site)} has a {owner.whole} impairment — repair it first"
        )
    if selector is not None:
        _ensure_no_collision(owner, site, state, selector)
    change.prior, change.states = view, [find(change, view).part]
    guard = _target_guard(live_guard(state), change.wanted_guard)
    target = (
        _whole_target(params, state, guard)
        if selector is None
        else _selector_target(change, selector, params, state, guard)
    )
    change.asked = part_of(target.state, change.selector, asked=True)
    device = site.netdev if view.side is None else view.side.device
    if view.side is not None and not view.side.feeds:
        change.touched = True
        if view.device is not None:
            await _take_down(change)
            view = await change.view()
            if view.tree.kind != "clean":
                raise LinkCommandFailedError(f"somebody else impairs {change.where} now")
        if target.state.kind != "clean":
            await _connect(change, target.state, view)
    elif view.side is None and target.state.kind == "clean" and not _has_root_of_ottos(state):
        pass  # There is nothing to clear, and an empty root can be anybody's.
    elif selector is None or target.state != state:
        ensure_can_build(impairer, target.state)
        change.touched = True
        await _apply(change, device, current=state, target=target.state, refresh=target.refresh)
    with _with_what_was_rejected(change):
        read = await change.view()
        wrong = _missing_from(change, target.state, read, served=target.state.kind != "clean")
        if wrong is not None:
            raise LinkCommandFailedError(f"{VERIFY_FAILED} on {host.id}/{device}: {wrong}")
    change.verified = read
    change.created.clear()
    change.emptied = read.side is not None and target.state.kind == "clean"
    # A device that is not in use yet can have the impairment that somebody else is about to
    # connect. The site is clean then, and what is on the device is not what this change made.
    there = find(change, read).part
    change.states = [there if there.impairs == change.asked.impairs else NOTHING]
    timer = None
    if wants_timer(target.params, expire, until=change.until):
        await _ensure_timer_clears(change, read, device, target.clear)
        clear = clear_script(impairer, site, device, target.clear)
        timer = await _start_timer(
            change, clear, expire, launch=launch, there=target.state, after=target.after
        )
    exempt = tuple(exempt_of(read.tree))
    return SiteRecord(
        site.host_id, site.netdev, site.way, target.params, selector, exempt=exempt, timer=timer
    )


async def impair_sites(
    changes: list[SiteChange],
    params: ImpairmentParams,
    *,
    expire: int | None,
    launch: Launch,
    made: str,
) -> list[SiteRecord]:
    """Impair every site of *changes* with *params*, or leave each as it was; what was verified.

    :func:`allow_changes`, then :func:`make_changes`. Once all are verified,
    nothing is rolled back any more. *made* says in the error of
    :func:`retire_changes` that they are.

    Raises:
        ImpairmentRefusedError: otto declines to change one of the sites.
        LinkCommandFailedError: a command or a read failed, or did not take.
        UnfinishedCleanupError: every site was impaired, and a timer or a
            device that had to go may still be there.
    """
    async with turns_on(*(change.site for change in changes)):
        await allow_changes(changes)
        records = await make_changes(changes, params, expire=expire, launch=launch)
        await retire_changes(changes, made=made)
    return records


async def allow_changes(changes: list[SiteChange]) -> None:
    """Raise every refusal of *changes* that needs no tree, before any timer is paused."""
    if len({change.site for change in changes}) != len(changes):
        raise AssertionError("one interface is changed once, for whoever asks for it")
    try:
        for change in changes:
            await ensure_site_allowed(change)
    except Exception as e:
        # A refusal too: what a host cannot do is found by a command that fails.
        if changes and await _is_gone_for_good(changes[0]):
            _raise_gone(changes, e)
        raise


async def make_changes(
    changes: list[SiteChange], params: ImpairmentParams, *, expire: int | None, launch: Launch
) -> list[SiteRecord]:
    """Impair every site of *changes*, which are allowed; when one fails, put all of them back.

    A refusal that needs the tree comes from :func:`impair_site`, once that
    site's timers are paused. That site is not changed then, the earlier ones
    are put back, and the timers run on.

    When this returns, the timers it paused are still paused, for
    :func:`retire_changes`.
    """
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
        _raise_gone(begun, exc)
        raise
    return records


async def clear_site(change: SiteChange) -> ClearOutcome:
    """Clear *change*'s site (or just its selector) and discard its timers, verifying the clear.

    Without a selector: clears EVERYTHING otto put on the netdev —
    whole-link or the entire scoped tree — and discards every whole-link and
    per-selector timer; a netdev that is already clean is skipped. With
    one: clears just that selector (deleting the root when it is the
    last one) and discards only its own timer; a selector that isn't present
    clears nothing. An interrupt waits until the clear of a selector is done,
    because it is several commands. Every clear is verified by a post-clear re-read: a clear
    that silently didn't take is a loud, host-named failure.

    The timers are paused while this runs. When it fails or is cancelled, each
    one whose impairment is still whole runs on with its original end time.

    On a receiving site the redirect and otto's device go with the last
    impairment. Without a selector so does what an install that was killed left
    there, which counts as cleared. With one, only what the clear of a last
    selector left. A hook that holds something of somebody else's stays,
    with the device, and a warning says so.

    Whatever is raised, :attr:`SiteChange.outcome` still says what was done
    before that: what was cleared, how many timers went, and why a device stayed.

    Raises:
        ImpairmentRefusedError: otto declines, for instance over somebody else's
            tree, or a redirect to a device that is gone.
        UnfinishedCleanupError: the clear was made and verified, and one of the
            timers could not be discarded and may still run, or the redirect
            or the device could not be removed.
    """
    if change.selector is not None:
        ensure_selector_capable(change.host, change.impairer)
    async with turns_on(change.site):
        try:
            await _clear(change)
        except BaseException as exc:
            await undo_changes([change], exc)
            _raise_gone([change], exc)
            raise
        await retire_changes([change], made=f"the clear on {change.where} was made")
    return change.outcome


async def _clear(change: SiteChange) -> None:
    """Pause the timers, clear and verify; *change* says whether there was something to clear."""
    site, selector = change.site, change.selector
    view = await _pause_and_read(change, everything=selector is None)
    state, device = view.tree, view.device or site.netdev
    ensure_not_foreign(change, view)
    change.states = [find(change, view).part]
    if view.side is not None and view.side.gone:
        # Like a foreign tree: nothing shows whose the redirect is, and the link is not in order.
        raise ImpairmentRefusedError(f"{change.where}: {view.lost}")
    if site.way is Way.IN and state.kind == "clean":
        # Nothing is impaired. What is left there goes as it does after a clear.
        change.emptied = selector is None or _is_left_by_a_port(change.impairer, view)
        change.clearing = change.emptied
        if not change.emptied and view.device is not None:
            change.kept = view.kept or "a repair without --port removes it"
        return
    if selector is None:
        if not _has_root_of_ottos(state):
            return
        target = ScopedState.clean()
    else:
        if state.kind == "whole":
            raise ImpairmentRefusedError(
                f"{change.owner.subject(site)} has a {change.owner.whole} impairment — "
                "repair it without --port"
            )
        if selector not in state.selectors:
            return
        target = without_port(state, selector)
    _ensure_writable(change, view, Write.REMOVE)
    ensure_can_build(change.impairer, target)
    # Said first, so that a clear that is cut short is finished and not left half done.
    change.clearing = True
    change.emptied = site.way is Way.IN and target.kind == "clean"

    async def clear() -> None:
        with _with_what_was_rejected(change):
            await send()

    async def send() -> None:
        sent = await _apply(change, device, current=state, target=target)
        outputs = await change.read_tree(device)
        still = outputs.state
        gone = (
            still.kind == "clean" and still.guard is None
            if selector is None
            else still.kind in ("clean", "scoped") and selector not in still.selectors
        )
        # What was to go went, also when something beside it is not as it was.
        change.cleared = gone and state.kind != "clean"
        if outputs.root is RootKind.NONE:
            change.states = [NOTHING]
        wrong = _difference(target, still) if gone else _still_there(change)
        if wrong is not None:
            raise LinkCommandFailedError(f"repair failed on {change.where}: {wrong}")
        change.root_removed = sent and target.kind == "clean"

    if site.way is Way.OUT and selector is None:
        await clear()
    else:
        # A selector is several commands. A half cleared one reads as somebody else's tree.
        from ..lifecycle import compensate

        await compensate(clear(), what=f"the clear on {change.where}")


def _still_there(change: SiteChange) -> str:
    """Say that what a clear was to take away is still there, wholly or in part.

    A port goes in several commands. When the host rejected one of them, some of the others may
    have taken part of it away, and nobody but a person can tell what to do with the rest.
    """
    if change.selector is None or not change.rejected:
        return "impairment still present"
    return (
        f"{change.rejected}; port {change.selector.describe()} may be partly removed: "
        f"'{look_line(change)}' shows what is left"
    )


def _is_left_by_a_port(impairer: LinkImpairer, view: SiteView) -> bool:
    """Whether otto's own device has what the clear of its last port leaves until the end.

    That is the root of the ports, with no more than a guard on it. A device
    without it is left by an impair, and the repair of one port was not asked
    to end that.
    """
    if view.outputs is None or view.outputs.state.kind != "clean":
        return False
    return _has_root_of_ottos(view.outputs.state) and clears_root(
        impairer, view.outputs.qdisc, port=True
    )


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
        state = replace(state, guard=_target_guard(live_guard(current), state.guard))
    await _apply(change, device, current=current, target=state, rebuild=True)
    return state
