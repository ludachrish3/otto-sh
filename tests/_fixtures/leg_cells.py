"""A modelled cell's legs, built once for the unit tests of the contracts that ask them.

The bed builds a leg from a lab entry (``tests/conformance/_entry.py``, ``leg_cell`` and
``own_credential_cell``); a unit test has no entry, only a modelled cell and the hosts it
opens. The facts that make a cell a leg are set here as the bed's builders set them.
"""

import dataclasses
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, TypeVar

from tests._fixtures.support_matrix import row_of
from tests.conformance._entry import CHAINED, OWN_CREDENTIAL
from tests.conformance._obligations import items_of
from tests.conformance._parts import KnownFailure, PartsFailed, parts_failed
from tests.conformance._promise import known_failure
from tests.conformance._resolved import ResolvedCell
from tests.conformance._transfer import signs_in_for_itself

Item = "tuple[Callable[..., Awaitable[None]], Callable[..., Awaitable[None]]]"
"""The test of a row, and the control beside it."""

_Failed = TypeVar("_Failed", bound=AssertionError)


def modelled_leg(
    base: ResolvedCell,
    leg: str,
    open_host: "Callable[[], AbstractAsyncContextManager[Any]]",
    *,
    login: "str | None" = None,
    middle: str = "modelled-middle",
    **facts: Any,
) -> ResolvedCell:
    """*base*'s *leg*, its own host opened by *open_host* and its files placed through
    *base*'s; *facts* replaced.

    A path leg's login is *login*, by default *base*'s second user, reached from *base*'s
    login (through *middle* on the chained leg). Its own second user is *base*'s, or
    *base*'s login where that one is the leg's login. A transfer that signs in for itself
    does so as the account the leg connected as, and on the own-credential leg, whose login
    is *base*'s, as *base*'s second user.

    Raises:
        ValueError: the leg's second user would be its login, which no leg the bed builds
            has.
    """
    own = leg == OWN_CREDENTIAL
    account = base.login if own else login or base.switch_user
    swapped = account == base.switch_user
    built = dataclasses.replace(
        base,
        open_host=open_host,
        leg=leg,
        login=account,
        hops=() if own else (base.login, middle) if leg == CHAINED else (base.login,),
        proxied_login=not own,
        login_sudo=base.switch_user_sudo if swapped else base.login_sudo,
        switch_user=base.login if swapped else base.switch_user,
        switch_user_sudo=base.login_sudo if swapped else base.switch_user_sudo,
        transfer_login=(
            (base.switch_user if own else base.login)
            if signs_in_for_itself(base.cell.transfer)
            else None
        ),
        open_setup_host=base.open_host,
        setup_login=base.login,
        setup_term=base.cell.term,
        # *base*'s route is not this leg's, and there is no entry to read this one's from.
        route_facts=None,
    )
    built = dataclasses.replace(built, **facts)
    if built.switch_user == built.login:
        raise ValueError(f"the {leg} leg's second user {built.switch_user!r} is its login")
    return built


def on_leg(behaviour: str, leg: str, *parts: str) -> "list[str]":
    """*parts* as the tests name them where they run a cell's items as one:
    ``<behaviour>[<leg>]:<part>``, since two legs ask parts of the same names and one fixed alone
    must not look as both broken. A part asked beside no leg keeps its name."""
    return [f"{behaviour}[{leg}]:{part}" if leg else part for part in parts]


def items_of_rows(
    rows: "Iterable[str]", resolved: ResolvedCell
) -> "list[tuple[str, ResolvedCell]]":
    """Every item of *resolved*, each by its row of *rows* and with its own cell."""
    return [(row, cell) for row in rows for cell in items_of(row_of(row), [resolved])]


async def run_each(items: "Mapping[str, Item]", resolved: ResolvedCell, *args: Any) -> None:
    """Runs every item of *resolved*, *items* by row, with *args* after its cell, and fails once,
    with every part any of them failed (:func:`on_leg`) and what each said; any other error ends
    it."""
    asked = items_of_rows(items, resolved)
    assert asked, "the cell has no item"
    failed: "set[str]" = set()
    said: "list[str]" = []
    for row, cell in asked:
        parts = await _failed_by(items[row][0](cell, *args), PartsFailed)
        if parts is not None:
            failed.update(on_leg(row, cell.leg, *parts.parts))
            said.append(str(parts))
    if failed:
        raise parts_failed(*failed)("\n".join(said))


async def control_each(items: "Mapping[str, Item]", resolved: ResolvedCell, *args: Any) -> None:
    """Runs the control beside every item of *resolved* as :func:`run_each` does, and fails once
    with what each that failed said."""
    asked = items_of_rows(items, resolved)
    said = [await _failed_by(items[row][1](cell, *args), AssertionError) for row, cell in asked]
    assert not any(said), "\n".join(str(failed) for failed in said if failed)


async def _failed_by(test: "Awaitable[None]", how: "type[_Failed]") -> "_Failed | None":
    try:
        await test
    except how as failed:
        return failed
    return None


def known_of_each(rows: "Iterable[str]", resolved: ResolvedCell) -> "KnownFailure | None":
    """What the items of *resolved* are expected to fail by, together, their parts named by
    :func:`on_leg`."""
    parts: "set[str]" = set()
    reasons = []
    for row, cell in items_of_rows(rows, resolved):
        if (known := known_failure(cell, row)) is not None:
            parts.update(on_leg(row, cell.leg, *known.raises.parts))
            reasons.append(known.reason)
    return KnownFailure("; ".join(reasons), raises=parts_failed(*parts)) if parts else None
