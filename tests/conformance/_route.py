"""A cell and a call, as the route they take (``otto.testing.route.Route``).

A cell's label says which device, connection and transfer it is about; a route
says every choice on the way, so two measurements can be told apart, or held to
one answer, by what they really went through.
"""

from otto.testing.route import Route
from tests.conformance._entry import LOGIN, MARKING_SETUP_HOOK, command_line_user
from tests.conformance._observation import profile_for
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label

NONE = "none"
"""The value of an axis that has none on this route."""

UNSET = "unset"
"""The ``terminal`` of a call that names none."""


def route_of(resolved: ResolvedCell, *, entry: str, terminal: str = UNSET) -> Route:
    """The route of a call through *entry* on *resolved*'s host.

    *entry* is the entry the item really uses (:data:`NONE` for an item that declares
    none) and *terminal* the terminal it asks for; neither is a fact of the cell.

    Raises:
        ValueError: *resolved* states no route facts, as a cell a test models does not; or it
            has a login on this entry whose chain does not resolve, which otto refuses.
    """
    facts = resolved.route_facts
    if facts is None:
        raise ValueError(f"{cell_label(resolved)} states no route facts: no venue resolved it")
    named = command_line_user(resolved) if entry == LOGIN else None
    login, chain = (
        (resolved.login, facts.login_chain) if named is None else (named, facts.command_line_chain)
    )
    if login is not None and chain is None:
        raise ValueError(f"{cell_label(resolved)}: the login {login!r} resolves to no account")
    transfer = resolved.cell.transfer or NONE
    if facts.transfer_login is not None:
        transfer += f"+login:{facts.transfer_login}"
    return Route(
        specimen=f"{resolved.cell.element}/{facts.host_id}",
        profile=profile_for(resolved.cell.element) or NONE,
        host_class=facts.host_class,
        connection=resolved.cell.term,
        path=facts.path,
        command_frame=facts.command_frame,
        landing=facts.landing_frame + (f"+{MARKING_SETUP_HOOK}" if resolved.hooked else ""),
        entry=entry,
        login=">".join(chain) if chain else NONE,
        terminal=terminal,
        transfer=transfer,
        venue=facts.venue,
    )
