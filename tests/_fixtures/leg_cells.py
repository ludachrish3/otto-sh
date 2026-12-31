"""A modelled cell's legs, built once for the unit tests of the contracts that ask them.

The bed builds a leg from a lab entry (``tests/conformance/_entry.py``, ``leg_cell`` and
``own_credential_cell``); a unit test has no entry, only a modelled cell and the hosts it
opens. The facts that make a cell a leg are set here as the bed's builders set them.
"""

import dataclasses
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from tests.conformance._entry import CHAINED, OWN_CREDENTIAL
from tests.conformance._resolved import ResolvedCell
from tests.conformance._transfer import signs_in_for_itself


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
        # *base*'s route is not this leg's, and there is no entry to read this one's from.
        route_facts=None,
    )
    built = dataclasses.replace(built, **facts)
    if built.switch_user == built.login:
        raise ValueError(f"the {leg} leg's second user {built.switch_user!r} is its login")
    return built
