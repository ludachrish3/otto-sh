"""A cell and a call, as the route they take (``otto.testing.route.Route``).

A cell's label says which device, connection and transfer it is about; a route
says every choice on the way, so two measurements can be told apart, or held to
one answer, by what they really went through.
"""

import functools
from collections.abc import Mapping

from otto.testing.route import Route
from tests._fixtures.profiles import axes_for, axis_space
from tests.conformance._bed import BED_LABS, NETCAT_ONLY_ELEMENTS
from tests.conformance._entry import MARKING_SETUP_HOOK, SWITCHES_FROM_THE_LOGIN
from tests.conformance._resolved import ResolvedCell, RouteFacts
from tests.conformance._sample import TERMINAL_WORDS, cell_label

NONE = "none"
"""The value of an axis that has none on this route."""


@functools.cache
def _profiles() -> "Mapping[str, str]":
    elements = {cell.element for lab in BED_LABS for cell in axis_space(lab)}
    return {element: axes_for(element).userland for element in {*elements, *NETCAT_ONLY_ELEMENTS}}


def profile_for(element: str) -> str:
    """The userland of *element*, by the lab's own axis; :data:`NONE` for one that is in no lab
    (the runner itself, a BusyBox artifact, a container)."""
    return _profiles().get(element, NONE)


def route_taken(resolved: ResolvedCell) -> Route:
    """*resolved*'s route by its own entry; an item that names none has none."""
    return route_of(resolved, entry=resolved.entry or NONE)


def route_of(resolved: ResolvedCell, *, entry: str) -> Route:
    """The route of a call through *entry* on *resolved*'s host.

    *entry* is the entry the item really uses (:data:`NONE` for an item that declares
    none), which is no fact of the cell.

    Raises:
        ValueError: *resolved* states no route facts, as a cell a test models does not; or it
            has a login on this entry whose chain does not resolve, which otto refuses.
    """
    facts = resolved.route_facts
    if facts is None:
        raise ValueError(f"{cell_label(resolved)} states no route facts: no venue resolved it")
    login, chain = login_and_chain(resolved, facts, resolved.asked_login, entry)
    if login is not None and chain is None:
        raise ValueError(f"{cell_label(resolved)}: the login {login!r} resolves to no account")
    transfer = resolved.cell.transfer or NONE
    if facts.transfer_login is not None:
        transfer += f"+login:{facts.transfer_login}"
    return Route(
        specimen=f"{resolved.cell.element}/{facts.host_id}",
        profile=profile_for(resolved.cell.element),
        host_class=facts.host_class,
        connection=resolved.cell.term,
        path=facts.path,
        command_frame=facts.command_frame,
        landing=facts.landing_frame + (f"+{MARKING_SETUP_HOOK}" if resolved.hooked else ""),
        entry=entry,
        login=">".join(chain) if chain else NONE,
        terminal=TERMINAL_WORDS[resolved.terminal],
        transfer=transfer,
        venue=facts.venue,
    )


def login_and_chain(
    resolved: ResolvedCell, facts: RouteFacts, named: "str | None", entry: str
) -> "tuple[str | None, tuple[str, ...] | None]":
    """The account a call through *entry* that asks for *named* ends as, or asks for, and the
    chain to it.

    The session's own login, or none named, is reached as the session is. Where *entry* switches
    a session open as that login (:data:`~tests.conformance._entry.SWITCHES_FROM_THE_LOGIN`),
    any other account is reached by that chain and then each switch. By any other entry it is
    reached as the lab entry declares it, whether or not the host then lets it in; one the lab
    entry does not declare (root) by ``su`` from the session's login.
    """
    if named is None or named == resolved.login:
        return resolved.login, facts.login_chain
    by_su = (f"su:{named}",)
    if entry in SWITCHES_FROM_THE_LOGIN:
        own = facts.login_chain
        return named, None if own is None else (*own, *facts.switches.get(named, by_su))
    if named in facts.declared_chains:
        return named, facts.declared_chains[named]
    return named, (*(facts.login_chain or ()), *by_su)
