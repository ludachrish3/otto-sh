"""What the expected results say of one route, asked for one part that the caller names.

For whatever decides which subjects, parts, legs or judges an item has: nothing here lists an
item's parts, so those deciders can ask it while they make that list. With the parts:
``_promise.py``.
"""

from collections.abc import Mapping

from otto.testing.route import Route
from tests._fixtures.support_matrix import SURFACES
from tests.conformance import _expected
from tests.conformance._expected import (
    CONTRACT,
    EXPECTS,
    KNOWN_FAILURE,
    LEG,
    REFUSES,
    Entry,
    ExpectedError,
)
from tests.conformance._resolved import ResolvedCell
from tests.conformance._route import NONE, route_taken
from tests.conformance._sample import TERMINAL_WORDS, cell_label

DIRECT = "direct"
"""The ``path`` of a route with no host before its own."""

_ROWS = frozenset(row.id for row in SURFACES)

_CLASS_OF_FAMILY = {"embedded": "zephyr"}
"""The registered host class of a modelled cell's family, where the two words differ."""


def assert_row(behaviour: str) -> None:
    """Raises :class:`ExpectedError` where no row is *behaviour*."""
    if behaviour not in _ROWS:
        raise ExpectedError(f"there is no behaviour {behaviour!r}")


def breaks(
    resolved: ResolvedCell, behaviour: str, part: str, item: str = CONTRACT
) -> "Entry | None":
    """The known failure that fails *part* of *behaviour* on *resolved*'s route, if one does."""
    return _only(resolved, matching(resolved, behaviour, KNOWN_FAILURE, item), part)


def refusal(resolved: ResolvedCell, behaviour: str, part: str = _expected.ITEM) -> "Entry | None":
    """The refusal of otto's own that *part* of *behaviour* owes on *resolved*'s route, if any."""
    return _only(resolved, matching(resolved, behaviour, REFUSES), part)


def answer(resolved: ResolvedCell, behaviour: str) -> "Mapping[str, object] | None":
    """What *behaviour* answers on *resolved*'s route where that differs by route."""
    found = _only(resolved, matching(resolved, behaviour, EXPECTS), None)
    return None if found is None else found.answer


def matching(
    resolved: ResolvedCell, behaviour: str, kind: str, item: str = CONTRACT
) -> "list[Entry]":
    """The entries of *kind* about *behaviour*'s *item* on *resolved*'s route, in file order.

    Raises:
        ExpectedError: there is no such behaviour, or the cell does not state what an entry asks.
    """
    assert_row(behaviour)
    listed = [
        entry
        for entry in _expected.entries().get(behaviour, ())
        if (entry.kind, entry.item) == (kind, item)
    ]
    stated = axes_of(resolved) if listed else {}
    found = []
    for entry in listed:
        if any(stated[axis] not in entry.where[axis] for axis in entry.where if axis in stated):
            continue
        unstated = [axis for axis in entry.where if axis not in stated]
        if unstated:
            raise ExpectedError(
                f"{cell_label(resolved)} does not state its {unstated}, which {entry.behaviour}"
                f".{entry.kind} ({entry.sentence}) asks for"
            )
        found.append(entry)
    return found


def _only(resolved: ResolvedCell, entries: "list[Entry]", part: "str | None") -> "Entry | None":
    """The one of *entries* that names *part*, or the one there is where no part is asked for."""
    found = [e for e in entries if part is None or _expected.covers(e.parts, part)]
    if len(found) > 1:
        raise ExpectedError(
            f"{cell_label(resolved)}: {found[0].behaviour}.{found[0].kind} {part!r} is in "
            f"{len(found)} entries: {[entry.sentence for entry in found]}"
        )
    return found[0] if found else None


def axes_of(resolved: ResolvedCell) -> "dict[str, str]":
    """*resolved*'s route as ``where`` compares it: each axis, its venue, and the leg.

    A cell a test models has no route: it answers the axes it states itself.
    """
    if resolved.route_facts is not None:
        return {**route_axes(route_taken(resolved)), LEG: resolved.leg}
    stated = {
        "specimen": resolved.cell.element,
        "connection": resolved.cell.term,
        "transfer": resolved.cell.transfer or NONE,
        "entry": resolved.entry or NONE,
        "terminal": TERMINAL_WORDS[resolved.terminal],
        LEG: resolved.leg,
    }
    if resolved.family:
        stated["host_class"] = _CLASS_OF_FAMILY.get(resolved.family, resolved.family)
    if not resolved.leg:
        stated["login"] = resolved.asked_login or resolved.login or NONE
    return stated


def route_axes(route: Route) -> "dict[str, str]":
    """*route* axis by axis, as the file spells each: the specimen without its host's id, the
    transfer without the account it signs in as, and the path's hosts joined by ``>``."""
    return {
        **{axis: getattr(route, axis) for axis in _expected.AXES if axis != LEG},
        "specimen": route.specimen.partition("/")[0],
        "transfer": route.transfer.partition("+login:")[0],
        "path": ">".join(route.path) or DIRECT,
    }
