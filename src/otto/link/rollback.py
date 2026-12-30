"""What a rollback finds of what was there before, and what it says about it.

:mod:`otto.link.sitecore` puts a change back, in its order. When that did not
work, it asks here what of the earlier impairment is as it has to be, what of
otto's has to go, and what a person is told to run. Nothing here reads or
changes a host.
"""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from typing_extensions import final

from .commands import covers, live_guard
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
from .receive import NOT_CREATED, qdisc_command
from .roots import RootKind, Write, is_kernels, is_shared

if TYPE_CHECKING:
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


def cut_short(change: "SiteChange") -> str:
    """Say that putting *change* back was cut short, what shows its state and what clears it."""
    before = change.prior is not None and change.prior.tree
    said = f"putting {change.where} back was cut short. otto does not know what is there now; "
    said += f"look with '{change.owner.look_line}'. "
    said += f"{repair_command(change, change.selector)} clears "
    said += "it" if change.selector else "all that is impaired there"
    had = before and (before.kind == "whole" or change.selector in before.selectors)
    return f"{said}, what was there before too" if had else said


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


def repair_command(change: "SiteChange", port: Selector | None) -> str:
    """Name the command that clears *port*, or everything, and that it takes a link's other way."""
    return f"'{change.owner.repair_line(port)}'{change.owner.both_ways}"


def repair_lines(change: "SiteChange", ports: list[Selector]) -> str:
    """Return for each of *ports* the command that clears it, or ends a timer that it left."""
    return ", ".join(repair_command(change, port) for port in ports)


def bare_repair(change: "SiteChange") -> str:
    """Name the command that also removes otto's redirect and device, and what goes with them."""
    others = "" if change.selector is None else ", which clears every other port there too"
    return f"run {repair_command(change, None)}{others}"


def not_known(change: "SiteChange", prior: "SiteView", said: str, e: Exception) -> str:
    """Add to *said* that *e* left otto without a view of the interface, and what to do."""
    said += f". otto does not know what is there now ({e}); look with '{change.owner.look_line}'"
    if prior.side is not None and not prior.side.feeds:
        return f"{said}, and if anything of this is left, {bare_repair(change)}"
    if change.selector in prior.tree.selectors or prior.tree.kind == "whole":
        return said
    return f"{said}, and run {repair_command(change, change.selector)} if anything of this is left"


def what_is_left(change: "SiteChange", prior: "SiteView", view: "SiteView") -> str:
    """Say what *view* has of *prior* after a restore that failed, and what to do.

    To clear a port is only advised for one that was not there before. A tree
    that otto cannot read does not show which ports are gone.
    """
    state = ScopedState.clean() if view.outputs is None else view.outputs.state
    device = view.device or change.site.netdev
    shown = f"; '{qdisc_command(device)}' on {change.host.id} shows what is there"
    if state.kind == "foreign":
        ports = _names(list(prior.tree.selectors)) or "it"
        return f". otto cannot read what is there now: {ports} may still be impaired{shown}"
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
