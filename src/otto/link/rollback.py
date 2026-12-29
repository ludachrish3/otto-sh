"""What a rollback finds of what was there before, and what it says about it.

:mod:`otto.link.sitecore` puts a change back, in its order. When that did not
work, it asks here what of the earlier impairment is as it has to be, what of
otto's has to go, and what a person is told to run. Nothing here reads or
changes a host.
"""

from typing import TYPE_CHECKING

from .commands import covers, live_guard
from .params import Guard, ScopedState, Selector, selector_order
from .receive import qdisc_command
from .roots import RootKind, Write, is_kernels

if TYPE_CHECKING:
    from .sitecore import SiteChange, SiteView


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


def _repair(change: "SiteChange", port: Selector | None) -> str:
    """Name the command that clears *port*, or everything, and that it takes a link's other way."""
    both = "" if change.owner.name is None else " (both directions)"
    return f"'{change.owner.repair_line(port)}'{both}"


def repair_lines(change: "SiteChange", ports: list[Selector]) -> str:
    """Return for each of *ports* the command that clears it, or ends a timer that it left."""
    return ", ".join(_repair(change, port) for port in ports)


def bare_repair(change: "SiteChange") -> str:
    """Name the command that also removes otto's redirect and device, and what goes with them."""
    others = "" if change.selector is None else ", which clears every other port there too"
    return f"run {_repair(change, None)}{others}"


def not_known(change: "SiteChange", prior: "SiteView", said: str, e: Exception) -> str:
    """Add to *said* that *e* left otto without a view of the interface, and what to do."""
    said += f". otto does not know what is there now ({e}); look with '{change.owner.look_line}'"
    if prior.side is not None and not prior.side.feeds:
        return f"{said}, and if anything of this is left, {bare_repair(change)}"
    if change.selector in prior.tree.selectors or prior.tree.kind == "whole":
        return said
    return f"{said}, and run {_repair(change, change.selector)} if anything of this is left"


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
    new = [port for port in state.selectors if port not in prior.tree.selectors]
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


def is_ottos_to_remove(change: "SiteChange", prior: "SiteView", view: "SiteView") -> bool:
    """Whether what a failed restore left is otto's own, and was not there before."""
    ottos = (RootKind.OURS, RootKind.PARTS, RootKind.UNSURE, RootKind.EMPTY)
    return view.root in ottos and not is_gone(prior, view) and change.may(Write.REMOVE, view)


def is_guarded(change: "SiteChange", prior: "SiteView", guard: Guard | None) -> bool:
    """Whether an impairment behind *guard* may stay: it keeps all it has to, or all it kept.

    A guard that only failed to grow made nothing worse.
    """
    needed = None if change.protection is None else change.protection.guard
    if needed is None:
        return True
    had = live_guard(prior.tree)
    return guard is not None and (covers(guard, needed) or (had is not None and covers(guard, had)))
