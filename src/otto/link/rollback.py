"""What a rollback finds of what was there before, and what it says about it.

:mod:`otto.link.sitecore` puts a change back, in its order. When that did not
work, it asks here what of the earlier impairment is as it has to be, what of
otto's has to go, and what a person is told to run. Nothing here reads or
changes a host.
"""

from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from typing_extensions import final

from ..host.daemon import signal_groups_command
from .commands import covers, live_guard
from .derive import addressing_of_host
from .host_slot import device_can_be_left
from .model import Way
from .params import (
    Guard,
    ImpairmentParams,
    ScopedState,
    Selector,
    Unfinished,
    collides,
    equivalent,
    is_the_same_but_for_rounding,
    selector_order,
)
from .placement import device_named
from .receive import NOT_CREATED, is_lone_root, qdisc_command
from .roots import RootKind, Write, is_kernels, is_shared
from .site import container_repair_scope, host_impair_line, host_look_line, host_repair_line
from .target import by_hand, enters_network, runner_of, sent_to

if TYPE_CHECKING:
    from .site import Site
    from .sitecore import SiteChange, SiteView, TreeOutputs


@final
@dataclass(frozen=True, slots=True)
class Part:
    """One state of what a change is about: of its port, or of the whole site."""

    params: ImpairmentParams | None = None
    """What is impaired there; ``None`` for nothing."""

    band: int | None = None
    """The band of a port that is impaired."""

    half: bool = False
    """Some of the filters of that port are missing."""

    bare: bool = False
    """Nothing is impaired, for this port or any other, and a root is there all the same."""

    raw: str = ""
    """What the host printed, of a tree in which otto cannot tell this part."""

    asked: bool = field(default=False, compare=False)
    """:attr:`params` are what otto asked for, and not what the host printed."""

    @property
    def impairs(self) -> bool:
        """Whether something is impaired there, as far as otto can tell."""
        return self.params is not None or bool(self.raw)

    def reads_as(self, now: "Part") -> bool:
        """Whether *now*, which was read, is this state."""
        if self.params is None or now.params is None:
            return self == now
        if self.asked:
            same = equivalent(a=self.params, b=now.params)
        else:
            same = is_the_same_but_for_rounding(before=self.params, now=now.params)
        return same and self == replace(now, params=self.params)


CHANGED_SINCE = "somebody else has changed the impairment since"

NOTHING = Part()
"""The part of a change that impairs nothing, and has left no root."""


@final
@dataclass(frozen=True, slots=True)
class Found:
    """What a read found of a change's own part, and beside it."""

    part: Part
    rest: ScopedState
    """The tree without that part. It has the ports of others."""

    unfinished: bool = False
    """The tree is one that the change left between two of its commands."""

    guards: int | None = None
    """How many commands of the guard took effect, when it is not all there."""


def part_of(tree: ScopedState, port: Selector | None, *, asked: bool = False) -> Part:
    """Return what *tree*, one that otto can read, has for *port*, or for the whole site.

    With *asked* otto has *tree* only in mind, and did not read it.
    """
    if port is None:
        return Part(tree.whole, asked=asked)
    band, params = tree.selectors.get(port, (None, None))
    return Part(params, band, asked=asked)


def find(change: "SiteChange", view: "SiteView") -> Found:
    """Return what *view* has of what *change* is about, on the device, used or not."""
    if view.outputs is None:
        return Found(NOTHING, ScopedState.clean())
    return find_in(change, view.outputs)


def find_in(change: "SiteChange", outputs: "TreeOutputs") -> Found:
    """Return :func:`find` of what was read on a device."""
    tree, port = outputs.state, change.selector
    if tree.kind == "foreign" or any(state.half for state in change.states):
        left = _left_by(change, outputs)
        if left is not None and (left.half or left.guards is not None):
            part = (
                Part(bare=not left.rest.selectors)
                if left.params is None
                else Part(left.params, _band_of(change), left.half)
            )
            return Found(part, left.rest, True, left.guards)
    if tree.kind == "clean":
        return Found(Part(bare=not is_kernels(outputs.root, tree)), tree)
    if tree.kind == ("whole" if port is None else "scoped"):
        return Found(part_of(tree, port), without_port(tree, port))
    return Found(Part(raw=f"{outputs.qdisc}\n{outputs.filters}"), ScopedState.clean())


def _left_by(change: "SiteChange", outputs: "TreeOutputs") -> Unfinished | None:
    """Return what the impairer says that *change* left on a device, or ``None``."""
    return change.impairer.parse_unfinished(
        qdisc_output=outputs.qdisc,
        filter_output=outputs.filters,
        band=_band_of(change),
        selector=change.selector,
        guard=change.guarding,
    )


def _band_of(change: "SiteChange") -> int | None:
    """Return the band that *change* used last, for its port."""
    return next((s.band for s in reversed(change.states) if s.band is not None), None)


def unexplained(change: "SiteChange", prior: "SiteView", view: "SiteView") -> str:
    """Say what is in the band of a port that *change* may have left half built, or ``""``.

    The first filters of a port alone can read as another port. Only the impairer can
    tell a part of its own from somebody else's port, and it need not know.
    """
    if view.outputs is None or not any(state.half for state in change.states):
        return ""
    if _left_by(change, view.outputs) is not None:
        return ""
    ports, band = view.outputs.state.selectors, _band_of(change)
    here = [p for p, (used, _) in ports.items() if used == band and p != change.selector]
    if change.selector is None or not here or here[0] in prior.tree.selectors:
        return ""
    advice = f"{repair_command(change, here[0])} clears it"
    return (
        f"{here[0].describe()} is impaired there now, and the impairer of {change.host.id} cannot "
        f"tell whether that is a part of {change.selector.describe()} or somebody else's: "
        f"{bare_repair(change) if view.detached else advice}"
    )


def without_port(tree: ScopedState, port: Selector | None) -> ScopedState:
    """Return *tree* without *port*, its guard kept; clean when no other port is left."""
    left = {} if port is None else {p: had for p, had in tree.selectors.items() if p != port}
    return replace(tree, selectors=left) if left else ScopedState.clean()


def with_part(
    change: "SiteChange", rest: ScopedState, part: Part, guard: Guard | None
) -> ScopedState:
    """Return *rest* with *part* beside it, behind *guard*."""
    if part.params is None:
        return replace(rest, guard=guard) if rest.selectors else ScopedState.clean()
    if change.selector is None or part.band is None:
        return ScopedState.whole_link(params=part.params, guard=guard)
    ports = {**rest.selectors, change.selector: (part.band, part.params)}
    return ScopedState.from_selectors(selectors=ports, guard=guard)


def in_the_way(
    change: "SiteChange", prior: "SiteView", view: "SiteView", found: Found, back: Part
) -> str:
    """Say what of somebody else's keeps *change* from undoing itself, or return ``""``.

    *change* may undo what its own commands can have made (:attr:`SiteChange.states
    <otto.link.sitecore.SiteChange.states>`), and nothing else. *back* is what it
    would put there.
    """
    port, there = change.selector, ScopedState.clean()
    if view.outputs is not None:
        there = view.outputs.state
    if shared_root(change, view) and not shared_root(change, prior):
        return f"a qdisc {NOT_CREATED} is there now"
    if not change.made(found.part):
        if there.kind == "scoped" and port is None:
            return f"somebody else impairs {_names(list(there.selectors))} there now"
        if there.kind == "whole" and port is not None:
            return "somebody else impairs all of it now"
        if view.root is not RootKind.NONE and not change.may(Write.REMOVE, view):
            return f"a qdisc {NOT_CREATED} is there now"
        return CHANGED_SINCE
    if back.params is None or port is None:
        return ""
    ports = found.rest.selectors.items()
    clash = [p for p, (taken, _) in ports if taken == back.band or collides(p, port)]
    return f"somebody else impairs {_names(clash)} there now, in its place" if clash else ""


def shared_root(change: "SiteChange", view: "SiteView") -> bool:
    """Whether *view* has somebody else's qdisc under the root of its impairment."""
    outputs = view.outputs
    return outputs is not None and is_shared(
        change.impairer, qdisc=outputs.qdisc, state=outputs.state
    )


def gone_text(host_id: str, netdev: str = "") -> str:
    """Say that a container has not the network any more in which otto was at work.

    That it is so was confirmed. *netdev* is the interface, once that is known: when only that
    is gone, the network is still there, and so can be otto's device in it.
    """
    left = f". If only that interface went, {device_can_be_left(host_id)}" if netdev else ""
    what = f"{host_id}/{netdev}" if netdev else f"the network of {host_id}"
    return (
        f"{what} is gone, because the container was restarted, removed or disconnected. What "
        f"otto had impaired there went with it, so there is nothing to put back{left}"
    )


def cut_short(change: "SiteChange") -> str:
    """Say that putting *change* back was cut short, what shows its state and what clears it."""
    before = change.prior is not None and change.prior.tree
    said = f"putting {change.where} back was cut short. {look_and_clear(change)}"
    had = before and (before.kind == "whole" or change.selector in before.selectors)
    return f"{said}, what was there before too" if had else said


def look_and_clear(change: "SiteChange") -> str:
    """Say of a site whose state is not known what shows it, and then what clears it."""
    look = f"otto does not know what is there now; look with '{look_line(change)}'"
    return f"{look}. {repair_clears(change, change.selector)}"


def may_restore(change: "SiteChange", view: "SiteView", tree: ScopedState) -> bool:
    """Whether *tree* may take the place of what *view* found; a clean one also of nothing."""
    if tree.kind == "clean":
        return is_gone(change.prior, view) or change.may(Write.REMOVE, view)
    return change.may(Write.PUT, view)


def is_gone(prior: "SiteView | None", view: "SiteView") -> bool:
    """Whether *view* has no root but the kernel's own, or the empty one that *prior* had.

    That one is left as it is, whoever made it: it impairs nothing.
    """
    if view.outputs is None:
        return True
    before = prior is not None and view.root is prior.root is RootKind.EMPTY
    return before or is_kernels(view.root, view.outputs.state)


def _has_host_form(change: "SiteChange") -> bool:
    """Whether the host's own verbs reach the interface of *change*."""
    if enters_network(change.host):
        return change.impairer.supports_host_scan
    return hasattr(change.host, "repair") and change.impairer.supports_host_scan


def look_line(change: "SiteChange") -> str:
    """Return the command that shows what is on the interface of *change*.

    The host's own, as in :func:`repair_command`.
    """
    if _has_host_form(change):
        return host_look_line(change.site.host_id)
    return change.owner.look_line


def repair_command(change: "SiteChange", port: Selector | None) -> str:
    """Name the command that clears *port*, or everything, on the interface of *change*.

    It is the host's own repair, which names that interface. The repair of a link
    asks the route again, and that can lead to another interface by then. Where the
    host has no such command it is the link's, which takes the other way too.
    """
    if _has_host_form(change):
        site = _as_called_now(change)
        line = f"'{host_repair_line(site.host_id, site.netdev, site.way, port)}'"
        if not enters_network(change.host):
            return line
        return line + container_repair_scope(site.host_id, runner_of(change.host).id)
    return f"'{change.owner.repair_line(port)}'{change.owner.both_ways}"


def impair_again(change: "SiteChange", params: ImpairmentParams, expire: int | None) -> str:
    """Return the command that sets *params* again where *change* is about, or ``""``.

    It is the host's own (:func:`repair_command`), and it refuses what otto's
    login needs. The impair of a link would take the other way too. Of the
    interfaces it does not declare, the host impairs only the one that otto logs in
    through. This does not know which that is, so it names no command for any of them.
    A container impairs each of its interfaces.
    """
    site = _as_called_now(change)
    if not _has_host_form(change):
        return ""
    if not enters_network(change.host):
        declared = addressing_of_host(change.host).interfaces
        if site.netdev not in {device_named(name, site.links or {}) for name in declared}:
            return ""
    return f"'{host_impair_line(site, params, change.selector, expire)}'"


def _as_called_now(change: "SiteChange") -> "Site":
    """Return the site of *change* with the name that its interface had in the last listing.

    An interface of a container is bound by its index, which it keeps when it gets a new name:
    a command for a person names it as the host calls it now. Any other interface is bound by
    its name.
    """
    site, host = change.site, change.host
    if site.target is None:
        return site
    return replace(site, netdev=host.name_of(site.target.index, site.netdev))


def repair_and_scope(change: "SiteChange", port: Selector | None) -> str:
    """Name the command that clears *port*, and say when it clears every port."""
    return repair_command(change, port) + ("" if port else f", which clears {_cleared_with(port)}")


def repair_clears(change: "SiteChange", port: Selector | None) -> str:
    """Say in a sentence which command clears *port*, or everything."""
    return f"{repair_command(change, port)} clears {_cleared_with(port)}"


def _cleared_with(port: Selector | None) -> str:
    return "every port there" if port is None else "it"


def repair_lines(change: "SiteChange", ports: list[Selector]) -> str:
    """Return for each of *ports* the command that clears it, or ends a timer that it left."""
    return ", ".join(repair_command(change, port) for port in ports)


def finds_timers(change: "SiteChange") -> bool:
    """Whether the repair that :func:`repair_command` names finds a timer without its impairment."""
    return _has_host_form(change) or change.owner.finds_timers


def ends_timers(change: "SiteChange", timers: Collection[int]) -> str:
    """Say what ends the expire timers *timers*, by their groups, when otto could not."""
    if finds_timers(change):
        return f"run {repair_and_scope(change, change.selector)}"
    kill = signal_groups_command("KILL", timers)
    return f"'sudo {kill}' on {sent_to(change.host).id} ends that"


def bare_repair(change: "SiteChange") -> str:
    """Name the command that also removes otto's redirect and device, and what goes with them."""
    if change.selector is None:
        return f"run {repair_and_scope(change, None)}"
    return f"run {repair_command(change, None)}, which clears every other port there too"


def shows_qdiscs(change: "SiteChange", device: str) -> str:
    """Return what a person runs to see the qdiscs on *device*."""
    return by_hand(change.host, qdisc_command(device), root=False)


def clears_unmarked(change: "SiteChange") -> str:
    """Say what clears a netem root without otto's mark, which the host's own verbs refuse.

    The repair of a link takes such a root for otto's. It deletes the root, and
    with it whatever somebody else has put under it.
    """
    netdev = change.site.netdev
    if enters_network(change.host):  # no release of otto left one without its mark there
        return f"{shows_qdiscs(change, netdev)} shows it"
    return (
        "An earlier release of otto may have placed it. If so, 'otto link repair <link>' clears "
        f"it when a link places on {netdev}. That also removes every qdisc under it, whoever "
        f"made it: {shows_qdiscs(change, netdev)} shows them"
    )


def what_clears(change: "SiteChange", view: "SiteView") -> str:
    """Say what clears the impairment that *view* has where *change* is about; empty for none.

    The repair of a port refuses a whole impairment, and the one of all ports
    ends each of them. No repair clears what otto did not create, and the one of the
    host refuses a root without otto's mark.
    """
    tree, device = view.tree, view.device or change.site.netdev
    unmarked = view.root is RootKind.UNMARKED
    alone = view.outputs is not None and is_lone_root(view.outputs.qdisc)
    # No otto placed one without its mark on its own device, or hung something under it.
    nobodys = unmarked and (change.site.way is Way.IN or not alone)
    if nobodys or shared_root(change, view) or (tree.kind == "foreign" and not unmarked):
        shown = f"{shows_qdiscs(change, device)} shows it"
        return f"otto did not create what is there, so it does not clear it: {shown}"
    if unmarked and _has_host_form(change):
        return f"it has no mark of otto's. {clears_unmarked(change)}"
    if tree.kind == "whole":
        return f"{repair_command(change, None)} clears {'all of ' if change.selector else ''}it"
    if tree.kind == "scoped" and change.selector is None:
        return repair_clears(change, None)
    if change.selector in tree.selectors:
        return repair_clears(change, change.selector)
    return ""


def not_known(change: "SiteChange", prior: "SiteView", said: str, e: Exception) -> str:
    """Add to *said* that *e* left otto without a view of the interface, and what to do."""
    said += f". otto does not know what is there now ({e}); look with '{look_line(change)}'"
    if prior.side is not None and not prior.side.feeds:
        return f"{said}, and if anything of this is left, {bare_repair(change)}"
    if change.selector in prior.tree.selectors or prior.tree.kind == "whole":
        return said
    return (
        f"{said}, and if anything of this is left, run {repair_and_scope(change, change.selector)}"
    )


def what_is_left(change: "SiteChange", prior: "SiteView", view: "SiteView") -> str:
    """Say what *view* has of *prior* after a restore that failed, and what to do.

    To clear a port is only advised for one that was not there before. A tree
    that otto cannot read does not show which ports are gone.
    """
    state = ScopedState.clean() if view.outputs is None else view.outputs.state
    device = view.device or change.site.netdev
    shown = f"; {shows_qdiscs(change, device)} shows what is there"
    if state.kind == "foreign":
        ports = _names(list(prior.tree.selectors)) or "it"
        return f". otto cannot read what is there now: {ports} may still be impaired{shown}"
    if view.root is RootKind.SHARED:
        return f". A qdisc {NOT_CREATED} is under otto's, and a repair would remove it too{shown}"
    if view.root is RootKind.UNMARKED and _has_host_form(change):
        return f". A netem qdisc without otto's mark is there, which that repair refuses{shown}"
    if state.kind == "whole":
        return f"; all traffic there is impaired now; {bare_repair(change)}"
    said = _what_went(change, prior, state)
    # Any other port that was not there is somebody else's.
    own = find(change, view).part
    new = [p for p, (b, _) in state.selectors.items() if b == own.band]
    new = [p for p in new if p not in prior.tree.selectors]
    installed = view.side is not None and view.device is not None and state.kind == "clean"
    if new:
        said += f"; {repair_lines(change, new)} clears {_names(new)}"
    elif installed and not view.root is prior.root is RootKind.EMPTY:
        said += f"; {bare_repair(change)}"
    return said or shown


def _names(ports: list[Selector]) -> str:
    return ", ".join(port.describe() for port in ports)


def _what_went(change: "SiteChange", prior: "SiteView", state: ScopedState) -> str:
    """Say what of *prior* is not in *state*; empty when all of it is.

    The timers of a port this change was not asked about are not paused, and not
    its own to discard.
    """
    if prior.tree.kind == "whole":
        return ". Nothing is impaired there any more" if state.kind == "clean" else ""
    ports = sorted(
        (p for p in prior.tree.selectors if p not in state.selectors), key=selector_order
    )
    if not ports:
        return ""
    are = "is" if len(ports) == 1 else "are"
    said = f". {_names(ports)} {are} not impaired {'as before' if state.selectors else 'any more'}"
    others = [port for port in ports if port != change.selector]
    if others:
        said += f"; an expire timer of {_names(others)} may still run: "
        said += f"{repair_lines(change, others)} ends it"
    return said


def is_guarded(change: "SiteChange", prior: "SiteView", guard: Guard | None) -> bool:
    """Whether an impairment behind *guard* may stay: it keeps all it has to, or all it kept.

    A guard that only failed to grow made nothing worse.
    """
    needed = None if change.protection is None else change.protection.guard
    if needed is None:
        return True
    had = live_guard(prior.tree)
    return guard is not None and (covers(guard, needed) or (had is not None and covers(guard, had)))
