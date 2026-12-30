"""The one place that orders the ``tc`` commands that change an interface.

:func:`site_commands` takes a netdev from what is there to exactly what is
wanted; every mutation (apply, merge, restore, repair, bed reap) asks it for
the commands instead of ordering the impairer's builders itself, and
:func:`timer_argv` is the one place a timer's command line is assembled.
"""

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from typing_extensions import final

from .hostio import ImpairmentRefusedError
from .params import Guard, ImpairmentParams, LinkImpairer, ScopedState, Selector
from .receive import own_device_condition, removal_script, root_condition

__all__ = [
    "SitePlan",
    "TimerScript",
    "clear_script_in",
    "covers",
    "earlier_selector_clear_script",
    "earlier_whole_clear_script",
    "ensure_can_build",
    "live_guard",
    "selector_clear_script",
    "selector_removal_commands",
    "single_command",
    "site_commands",
    "site_plan",
    "timer_argv",
    "timer_script_in",
    "whole_clear_script",
]


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class SitePlan:
    """The commands taking one netdev to a target, in the phases a change runs in.

    ``guard_phase`` puts the guard in place (a residual root's delete, the
    root, the guard filters) and is empty for a target without a guard. Then
    ``clear_first`` is the delete of an old root that a new scoped one without
    a guard is built on, if there is one: over what is left without it, the
    filters would be there twice. ``impair_phase`` is everything after it. A
    caller runs the guard phase, checks it took, and only then sends the rest.
    """

    guard_phase: tuple[str, ...]
    clear_first: tuple[str, ...]
    impair_phase: tuple[str, ...]
    new_root: bool
    """The commands take away what is there and build a root of their own."""


@final
@dataclass(frozen=True, slots=True, kw_only=True)
class _GuardRoute:
    """What a guarded target's guard phase sends: a delete first, a root, the guard filters.

    ``grow_from`` is the guard a live tree already holds: only the entries
    the target adds to it are sent.
    """

    clear: bool
    root: bool
    guards: bool
    grow_from: Guard | None = None


def selector_removal_commands(
    impairer: LinkImpairer, netdev: str, *, band: int, selector: Selector
) -> list[str]:
    """Return the commands removing one selector and keeping the scoped root."""
    return list(
        impairer.scoped_clear_selector_commands(netdev=netdev, band=band, selector=selector)
    )


def _over(
    impairer: LinkImpairer, params: ImpairmentParams, live: ImpairmentParams | None
) -> ImpairmentParams:
    """Return *params* as a builder needs them to replace *live*, which may be ``None``.

    What the kernel would keep of *live* is an explicit zero in them. It is named
    only where it is, so a ``tc`` that does not know an option is not asked for it.
    """
    if live is None:
        return params
    dropped = {
        name: "0" if name == "rate" else 0.0
        for name in impairer.kept_params
        if getattr(params, name) is None and getattr(live, name) is not None
    }
    return replace(params, **dropped)


def _addition_commands(
    impairer: LinkImpairer,
    netdev: str,
    *,
    band: int,
    selector: Selector,
    params: ImpairmentParams,
) -> Iterator[str]:
    """Yield a selector's band command, then each of its filter commands."""
    yield impairer.scoped_band_command(netdev=netdev, band=band, params=params)
    yield from impairer.scoped_filter_commands(netdev=netdev, band=band, selector=selector)


def _ensure_scoped(impairer: LinkImpairer) -> None:
    """Refuse a scoped state that *impairer* cannot build."""
    if not impairer.supports_selectors:
        raise ValueError(
            f"{type(impairer).__name__} does not support port-scoped impairment, "
            "so it cannot build a scoped state"
        )


def _clear_first(
    impairer: LinkImpairer,
    netdev: str,
    *,
    current: ScopedState | None,
    target: ScopedState,
    route: _GuardRoute | None,
) -> Iterator[str]:
    """Yield the delete that a new scoped root without a guard is built on, if one is needed."""
    if target.kind != "scoped" or route is not None:
        return
    if current is not None and (
        current.kind == "scoped" or (current.kind == "clean" and current.guard is None)
    ):
        return
    _ensure_scoped(impairer)
    yield impairer.clear_command(netdev)


def _scoped_commands(
    impairer: LinkImpairer,
    netdev: str,
    *,
    current: ScopedState | None,
    target: ScopedState,
    refresh: Selector | None,
    root_sent: bool = False,
) -> Iterator[str]:
    _ensure_scoped(impairer)
    if current is not None and current.kind == "scoped":
        for selector, (band, _params) in target.selectors.items():
            kept = current.selectors.get(selector)
            if kept is not None and kept[0] != band:
                raise ValueError(
                    f"{selector.describe()} is in band {kept[0]} and cannot move to band "
                    f"{band}: a selector keeps its band for as long as it exists"
                )
        for selector, (band, _params) in current.selectors.items():
            if selector not in target.selectors:
                yield from selector_removal_commands(impairer, netdev, band=band, selector=selector)
        for selector, (band, params) in target.selectors.items():
            kept = current.selectors.get(selector)
            if kept is None:
                yield from _addition_commands(
                    impairer, netdev, band=band, selector=selector, params=params
                )
            elif kept[1] != params or selector == refresh:
                over = _over(impairer, params, kept[1])
                yield impairer.scoped_band_command(netdev=netdev, band=band, params=over)
        return
    if not root_sent:
        yield impairer.scoped_root_command(netdev=netdev)
    for selector, (band, params) in target.selectors.items():
        yield from _addition_commands(impairer, netdev, band=band, selector=selector, params=params)


def covers(wider: Guard, narrower: Guard) -> bool:
    """Whether *wider* keeps every port *narrower* keeps."""
    return wider.source_ports >= narrower.source_ports and (
        wider.destination_ports >= narrower.destination_ports
    )


def _guard_route(current: ScopedState | None, target: ScopedState) -> _GuardRoute:
    """Decide how a guarded *target* is reached from *current*, refusing what tc cannot do safely.

    A ``1:`` prio root that carries an impairment is never replaced with
    another band count. A guard only grows on a live tree: guard entries of
    one kind share a pref, and tc deletes a pref whole, so a stale port
    cannot go while the others stay. A root whose handle differs (a whole
    netem root) is replaced in one command, which drops its impairment with
    it. A delete comes first only where nothing is impaired.
    """
    if current is None or current.kind == "foreign":
        return _GuardRoute(clear=True, root=True, guards=True)
    if current.kind == "clean":
        return _GuardRoute(clear=current.guard is not None, root=True, guards=True)
    if current.kind == "whole" and current.guard is None:
        return _GuardRoute(clear=target.kind == "scoped", root=True, guards=True)
    if current.kind != target.kind:
        raise ValueError(
            f"a live {current.kind} prio root cannot take a {target.kind} tree: "
            "its band count would change under its leaves"
        )
    if current.guard is None:
        # A live plain scoped tree: the root stays, the guards go in front.
        return _GuardRoute(clear=False, root=False, guards=True)
    _ensure_guard_grows(current, target)
    return _GuardRoute(clear=False, root=False, guards=True, grow_from=current.guard)


def _ensure_guard_grows(current: ScopedState, target: ScopedState) -> None:
    """Refuse a *target* that would narrow or drop the guard of the live tree *current*."""
    if current.guard is None or current.kind in ("clean", "foreign"):
        return
    if target.kind == "clean":
        return
    if target.guard is None or not covers(target.guard, current.guard):
        raise ValueError(
            "a guard only grows on a live tree: the target guard must keep every port "
            "the tree's guard keeps"
        )


def ensure_can_build(impairer: LinkImpairer, target: ScopedState) -> None:
    """Refuse a *target* with a guard when *impairer* cannot build one."""
    if target.guard is None or target.kind == "clean" or impairer.supports_guard:
        return
    raise ImpairmentRefusedError(
        f"{type(impairer).__name__} cannot build a guard, so it cannot build a guarded state"
    )


def _route_for(
    impairer: LinkImpairer, current: ScopedState | None, target: ScopedState
) -> _GuardRoute | None:
    """Check *target* can be built and return its guard route; ``None`` when it has no guard."""
    if target.kind == "foreign":
        raise ValueError("a foreign qdisc is not a state otto builds")
    if target.guard is None or target.kind == "clean":
        if current is not None:
            _ensure_guard_grows(current, target)
        return None
    ensure_can_build(impairer, target)
    return _guard_route(current, target)


def _guard_phase(
    impairer: LinkImpairer, netdev: str, *, route: _GuardRoute, target: ScopedState
) -> Iterator[str]:
    """Yield a guarded target's guard phase: a delete, the root, the guards, as *route* says."""
    if target.guard is None:
        return
    if route.clear:
        yield impairer.clear_command(netdev)
    if route.root:
        shape = "whole" if target.kind == "whole" else "scoped"
        yield impairer.guarded_root_command(netdev=netdev, shape=shape)
    if route.guards:
        wanted = impairer.guard_filter_commands(netdev=netdev, guard=target.guard)
        if route.grow_from is None:
            yield from wanted
        else:
            # Each entry is its own command, so the entries the live guard
            # already holds are the commands its own guard would send.
            held = set(impairer.guard_filter_commands(netdev=netdev, guard=route.grow_from))
            yield from (command for command in wanted if command not in held)


def _impair_phase(
    impairer: LinkImpairer,
    netdev: str,
    *,
    current: ScopedState | None,
    target: ScopedState,
    refresh: Selector | None,
    route: _GuardRoute | None,
) -> Iterator[str]:
    """Yield what follows the guard phase: a plain target's whole sequence, or a guarded leaf."""
    if target.kind == "clean":
        yield impairer.clear_command(netdev)
    elif target.kind == "whole":
        if target.whole is None:
            raise ValueError("a whole-link state needs its parameters")
        same_root = current is not None and (current.guard is None) == (target.guard is None)
        params = _over(impairer, target.whole, current.whole if current and same_root else None)
        if target.guard is None:
            yield impairer.apply_command(netdev, params=params)
        else:
            yield impairer.guarded_leaf_command(netdev=netdev, params=params)
    elif route is None:
        yield from _scoped_commands(
            impairer, netdev, current=current, target=target, refresh=refresh
        )
    else:
        # The guard phase built the root, or kept a live scoped one: diff
        # against the live tree, or add every selector to the fresh root.
        live = current is not None and current.kind == "scoped" and not route.root
        yield from _scoped_commands(
            impairer,
            netdev,
            current=current if live else ScopedState.clean(),
            target=target,
            refresh=refresh,
            root_sent=True,
        )


def site_plan(
    impairer: LinkImpairer,
    netdev: str,
    *,
    current: ScopedState | None,
    target: ScopedState,
    refresh: Selector | None = None,
) -> SitePlan:
    """Return the commands taking *netdev* from *current* to exactly *target*, in their phases.

    The phases hold what :func:`site_commands` yields, in the same order.
    Only a target with a guard has a guard phase.
    """
    route = _route_for(impairer, current, target)
    guard = (
        () if route is None else tuple(_guard_phase(impairer, netdev, route=route, target=target))
    )
    impair = tuple(
        _impair_phase(
            impairer, netdev, current=current, target=target, refresh=refresh, route=route
        )
    )
    first = tuple(_clear_first(impairer, netdev, current=current, target=target, route=route))
    live = current is not None and current.kind == "scoped"
    fresh = target.kind == "scoped" and not live if route is None else route.clear or route.root
    return SitePlan(guard_phase=guard, clear_first=first, impair_phase=impair, new_root=fresh)


def site_commands(
    impairer: LinkImpairer,
    netdev: str,
    *,
    current: ScopedState | None,
    target: ScopedState,
    refresh: Selector | None = None,
) -> Iterator[str]:
    """Yield the ordered commands that take *netdev* from *current* to exactly *target*.

    ``current=None`` means unknown (a rollback, a restore, a sweep), so the
    tree is cleared before it is rebuilt. *refresh* names the one selector
    the caller is writing: its band command is sent even when its parameters
    equal what is there. A generator on purpose: a caller runs each command
    as it is yielded, so the impairer's builders are called between the
    commands, in the order they are sent. A target with a guard yields its
    guard phase first (see :func:`site_plan`).
    """
    route = _route_for(impairer, current, target)
    if route is not None:
        yield from _guard_phase(impairer, netdev, route=route, target=target)
    yield from _clear_first(impairer, netdev, current=current, target=target, route=route)
    yield from _impair_phase(
        impairer, netdev, current=current, target=target, refresh=refresh, route=route
    )


def single_command(impairer: LinkImpairer, netdev: str, target: ScopedState) -> str:
    """Return the one command taking *netdev* to a whole or clean *target* without a guard.

    A guarded target is several commands that depend on what is there, so it
    is refused here.
    """
    if target.guard is not None:
        raise ValueError("a guarded target is not one command; build it with site_commands")
    return next(site_commands(impairer, netdev, current=None, target=target))


def timer_argv(clear_script: str, expire: int) -> list[str]:
    """Return a detached timer's command line: sleep *expire* seconds, then run *clear_script*."""
    return ["bash", "-c", f"sleep {int(expire)} && {clear_script}"]


def as_seconds(number: int | str) -> float:
    """Return *number*, of any size, as seconds; infinite when it is too large for a float."""
    try:
        return float(number)
    except OverflowError:  # an int; a text of that size is infinite by itself
        return math.inf


_TIMER_ARGS_RE = re.compile(r"\S+ -c sleep (?P<sleep>\d+) && (?P<clear>.+)")


@final
@dataclass(frozen=True, slots=True)
class TimerScript:
    """What a timer was started to do."""

    sleep: float
    """How many seconds it waits first; infinite for a number that is too large for a float."""

    clear: str
    """The script it runs then."""


def timer_script_in(args: str) -> TimerScript | None:
    """Return what the running timer with the command line *args* does; ``None`` for no timer.

    The inverse of :func:`timer_argv`, on the line ``ps`` prints: the timer's
    tag in place of ``bash``, then ``-c`` and the script. The script comes
    back whole, for an exact comparison with the one otto writes.
    """
    found = _TIMER_ARGS_RE.fullmatch(args.strip())
    return None if found is None else TimerScript(as_seconds(found["sleep"]), found["clear"])


def clear_script_in(args: str) -> str | None:
    """Return the clear script alone of :func:`timer_script_in`."""
    script = timer_script_in(args)
    return None if script is None else script.clear


def whole_clear_script(
    impairer: LinkImpairer, netdev: str, *, source: str | None = None, any_root: bool = False
) -> str:
    """Return the script that removes a whole-link impairment and all that is on its root.

    It looks first, and does nothing when *netdev* has another root by then: a
    timer comes due long after it was started. With *any_root* it takes a
    port's root of otto's as well.

    With *source*, *netdev* is the device otto redirects what *source*
    receives to. The script then clears it only while the device is otto's too,
    and removes the redirect and the device after it.
    """
    root = root_condition(impairer, netdev, port=None if any_root else False)
    if root is None:
        return earlier_whole_clear_script(impairer, netdev)
    return _around(source, netdev, [root, impairer.clear_command(netdev)])


def selector_clear_script(
    impairer: LinkImpairer, netdev: str, *, band: int, selector: Selector, source: str | None = None
) -> str:
    """Return the script that removes one selector, then the root when nothing impaired is left.

    It looks before the first delete whether *netdev* has the root of a port
    impairment, and again before it deletes that root. A read that failed or
    was cut off ends it, with the other selectors in place.

    With *source*, as in :func:`whole_clear_script`.
    """
    root = root_condition(impairer, netdev, port=True)
    if root is None:
        return earlier_selector_clear_script(impairer, netdev, band=band, selector=selector)
    steps = [
        root,
        *selector_removal_commands(impairer, netdev, band=band, selector=selector),
        *_empty_root_removal(impairer, netdev, root),
    ]
    return _around(source, netdev, steps)


def _around(source: str | None, netdev: str, steps: list[str]) -> str:
    """Join the *steps* that clear *netdev*, with what a device that serves *source* needs."""
    if source is not None:
        steps = [own_device_condition(netdev), *steps, removal_script(source, netdev)]
    return " && ".join(steps)


def _empty_root_removal(impairer: LinkImpairer, netdev: str, root: str) -> list[str]:
    """Return what deletes a port's root once it impairs nothing; nothing when none can tell that.

    *root* is the test for such a root. The text of a leaf tells that it is
    empty, or else the impairer's own test.
    """
    clear = impairer.clear_command(netdev)
    if impairer.own_leaf:
        empty = root_condition(impairer, netdev, port=True, refused=[impairer.own_leaf])
        return [empty or root, clear]
    condition = impairer.scoped_empty_condition(netdev=netdev)
    if condition is None:
        return []
    return [root, f"if {condition}; then {clear}; fi"]


def earlier_whole_clear_script(impairer: LinkImpairer, netdev: str) -> str:
    """Return the script that a whole-link timer of an earlier otto runs: it deletes any root.

    An impairer that cannot tell its roots still has it.
    """
    return impairer.clear_command(netdev)


def earlier_selector_clear_script(
    impairer: LinkImpairer, netdev: str, *, band: int, selector: Selector
) -> str:
    """Return the script that a selector's timer of an earlier otto runs.

    An impairer that cannot tell its roots still has it. The impairer names
    the test for an empty tree. One that names none gets the plain test, true
    when no filter is left on the root.
    """
    removal = " && ".join(selector_removal_commands(impairer, netdev, band=band, selector=selector))
    condition = impairer.scoped_empty_condition(netdev=netdev)
    if condition is None:
        condition = '[ -z "$(' + impairer.scoped_read_commands(netdev=netdev)[1] + ')" ]'
    return f"{removal} && if {condition}; then {impairer.clear_command(netdev)}; fi"


def live_guard(state: ScopedState) -> Guard | None:
    """Return the guard of a tree that carries an impairment, else ``None``."""
    return state.guard if state.kind in ("whole", "scoped") else None
