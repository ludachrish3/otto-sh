"""The one place that orders the ``tc`` commands that change an interface.

:func:`site_commands` takes a netdev from what is there to exactly what is
wanted; every mutation (apply, merge, restore, repair, bed reap) asks it for
the commands instead of ordering the impairer's builders itself, and
:func:`timer_argv` is the one place a timer's command line is assembled.
"""

from collections.abc import Iterator

from .params import ImpairmentParams, LinkImpairer, ScopedState, Selector

__all__ = [
    "selector_clear_script",
    "selector_removal_commands",
    "single_command",
    "site_commands",
    "timer_argv",
    "whole_clear_script",
]


def selector_removal_commands(
    impairer: LinkImpairer, netdev: str, *, band: int, selector: Selector
) -> list[str]:
    """Return the commands removing one selector and keeping the scoped root."""
    return list(
        impairer.scoped_clear_selector_commands(netdev=netdev, band=band, selector=selector)
    )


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


def _scoped_commands(
    impairer: LinkImpairer,
    netdev: str,
    *,
    current: ScopedState | None,
    target: ScopedState,
    refresh: Selector | None,
) -> Iterator[str]:
    if not impairer.supports_selectors:
        raise ValueError(
            f"{type(impairer).__name__} does not support port-scoped impairment, "
            "so it cannot build a scoped state"
        )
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
                yield impairer.scoped_band_command(netdev=netdev, band=band, params=params)
        return
    if current is None or current.kind != "clean":
        yield impairer.clear_command(netdev)
    yield impairer.scoped_root_command(netdev=netdev)
    for selector, (band, params) in target.selectors.items():
        yield from _addition_commands(impairer, netdev, band=band, selector=selector, params=params)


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
    commands, in the order they are sent.
    """
    if target.kind == "foreign":
        raise ValueError("a foreign qdisc is not a state otto builds")
    if target.kind == "clean":
        yield impairer.clear_command(netdev)
    elif target.kind == "whole":
        if target.whole is None:
            raise ValueError("a whole-link state needs its parameters")
        yield impairer.apply_command(netdev, params=target.whole)
    else:
        yield from _scoped_commands(
            impairer, netdev, current=current, target=target, refresh=refresh
        )


def single_command(impairer: LinkImpairer, netdev: str, target: ScopedState) -> str:
    """Return the one command taking *netdev* to a whole or clean *target*."""
    return next(site_commands(impairer, netdev, current=None, target=target))


def timer_argv(clear_script: str, expire: int) -> list[str]:
    """Return a detached timer's command line: sleep *expire* seconds, then run *clear_script*."""
    return ["bash", "-c", f"sleep {int(expire)} && {clear_script}"]


def whole_clear_script(impairer: LinkImpairer, netdev: str) -> str:
    """Return the script that removes everything otto put on *netdev*."""
    return " && ".join(site_commands(impairer, netdev, current=None, target=ScopedState.clean()))


def selector_clear_script(
    impairer: LinkImpairer, netdev: str, *, band: int, selector: Selector
) -> str:
    """Return the script that removes one selector, then the root when no filter is left."""
    filter_read = impairer.scoped_read_commands(netdev=netdev)[1]
    return (
        " && ".join(selector_removal_commands(impairer, netdev, band=band, selector=selector))
        + ' && if [ -z "$('
        + filter_read
        + ')" ]; then '
        + whole_clear_script(impairer, netdev)
        + "; fi"
    )
