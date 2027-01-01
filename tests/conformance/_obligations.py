"""What the conformance suite owes, listed apart from what it collects.

An obligation is one row of the matrix (``SURFACES``) at one key: the axes of a
route the row's result can differ by. The list is made from the rows' own
statements and the venues' spaces, with no pytest session and no collection, so
a test that quietly stopped being collected is seen as evidence missing from
the list rather than as a list that got shorter. No host is opened.

Evidence is one collected item, named by its whole route: a key may be asked
over two transfers on purpose, and losing one of them is a loss.
"""

import functools
import inspect
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from types import ModuleType
from typing import Any, NamedTuple

from otto.testing.route import Route, route_key, whole_key
from tests._fixtures.support_matrix import SURFACES, Surface
from tests.conformance._entry import (
    ALL_LEGS,
    ALL_LOGINS,
    DECLARABLE_ENTRIES,
    HOOKED,
    OWN_LANDING,
    Selection,
    crossed,
    module_draw,
    module_of,
    selected_cells,
)
from tests.conformance._observation import OBSERVATION, contract_of, surface_for
from tests.conformance._resolved import ResolvedCell
from tests.conformance._route import route_taken
from tests.conformance._sample import TERMINAL_WORDS, cell_label
from tests.conformance._spaces import every_space, space_of
from tests.conformance._venue import BED, BED_ONLY_MODULES, VENUES


def _no_container(resolved: ResolvedCell) -> "str | None":
    facts = resolved.route_facts
    if facts is None or facts.container is None:
        return "the device runs no container"
    return None


DOES_NOT_APPLY: "dict[str, Callable[[ResolvedCell], str | None]]" = {
    "failure-container-stop": _no_container,
}
"""Per row, why it cannot be asked of a host at all, or ``None`` where it can.

For a row about a thing the host does not have, where no measurement could ever
answer. Everything else a row leaves out is its module's own rule
(:func:`applicability`), whose reason is that function's docstring.
"""


@dataclass(frozen=True, slots=True)
class Obligation:
    """One row at one key, and whether the suite asks it there."""

    behaviour: str
    """The row's id."""

    key: str
    """The route's key over the axes the row observes (``otto.testing.route.route_key``)."""

    routes: "tuple[Route, ...]"
    """Every route of the row's domain under the key."""

    drawn: "tuple[Route, ...]"
    """Those of :attr:`routes` a run of every cell collects. Empty where the row is not
    asked, and where its draw leaves the key out on purpose (the path contracts' does)."""

    asked: bool
    """Whether the row can be asked at this key."""

    reason: str
    """Why it is not asked; empty when it is."""


class Evidence(NamedTuple):
    """One collected item of a row: the row, the key it answers and the one route it took."""

    behaviour: str
    key: str
    route: str
    """The whole key (``otto.testing.route.whole_key``)."""


SAMPLED_AWAY = "sampled-away"
"""An asked key with no evidence because the row's draw leaves it out."""

MISSING = "missing"
"""Evidence the row's draw keeps and collection does not have."""


class Gap(NamedTuple):
    """Something asked and not collected."""

    behaviour: str
    key: str
    route: str
    """The whole key that was not collected; empty for a key the draw leaves out whole."""

    why: str
    """:data:`SAMPLED_AWAY` or :data:`MISSING`."""


@dataclass(frozen=True, slots=True)
class Account:
    """The four comparisons of :func:`account`, and what nobody owes. Each is sorted."""

    not_collected: "tuple[Gap, ...]"
    """Asked, and not collected."""

    unowed: "tuple[Evidence, ...]"
    """Collected, and under no asked obligation."""

    sampled_away: "tuple[Evidence, ...]"
    """Collected, and not selected by a smaller run."""

    not_completed: "tuple[Evidence, ...]"
    """Selected, and with no record of this run."""

    not_published: "tuple[tuple[str, str], ...]"
    """The row and key of each obligation, asked or not, the matrix file does not hold."""


class _Rule(NamedTuple):
    applies: "Callable[[ResolvedCell], bool]"
    says: str
    """The rule in words: the first paragraph of its docstring, on one line."""


def applicability(module: ModuleType) -> "_Rule | None":
    """Where *module*'s contracts can be asked at all, with no draw in it; ``None`` for everywhere.

    A module with a draw says it in ``applies``; for any other its ``applicable_cell`` is it.
    Read off the module at each call, so a rule replaced for a session is the one used.
    """
    rule = getattr(module, "applies", None) or getattr(module, "applicable_cell", None)
    if rule is None:
        return None
    return _Rule(rule, " ".join((inspect.getdoc(rule) or "").split("\n\n")[0].split()))


def key_of(contract: str, resolved: ResolvedCell) -> str:
    """The key *resolved* answers for *contract*: its row's, or its label where it is no row."""
    row = surface_for(contract)
    return cell_label(resolved) if row is None else route_key(route_taken(resolved), row.observes)


def evidence_of(contract: str, resolved: ResolvedCell) -> "Evidence | None":
    """The evidence an item of *contract* on *resolved* is; ``None`` where that is no row."""
    row = surface_for(contract)
    return None if row is None else _evidence(row, route_taken(resolved))


def evidence_key(item: "str | Mapping[str, Any]") -> "Evidence | None":
    """The evidence a collected node id or a record is.

    ``None`` for one that is no row's: a control or a witness, each accounted beside its
    contract. And for a record that observed nothing: an exclusion says the row was not
    asked there, so it completes no item. The cell is found by its label, which names one
    route.

    Raises:
        ValueError: it is a row's, on a cell no venue has.
    """
    if isinstance(item, str):
        contract, label = contract_of(item), item.partition("[")[2].removesuffix("]")
    elif item["kind"] != OBSERVATION:
        return None
    else:
        contract, label = item["contract"], item["cell_label"]
    row = surface_for(contract)
    if row is None:
        return None
    route = _routes_by_label().get(label)
    if route is None:
        raise ValueError(f"{contract}: no venue has a cell {label!r}")
    return _evidence(row, route)


def excluded(
    contract: str, module: ModuleType, cells: "list[ResolvedCell]"
) -> "list[ResolvedCell]":
    """The first of *cells* at each key *contract*, in *module*, cannot be asked at.

    One cell per key and never one a draw left out: a run says once that a row does not
    apply, and a row that does apply is not excluded by the cells it was not sampled on.
    """
    rule = applicability(module)
    first: "dict[str, ResolvedCell]" = {}
    for resolved in cells:
        if rule is not None and not rule.applies(resolved):
            first.setdefault(key_of(contract, resolved), resolved)
    return list(first.values())


@functools.cache
def obligations(venue: str) -> "tuple[Obligation, ...]":
    """Every row at every key of its domain in *venue*, sorted by row and key."""
    found = [owed for row, space in _spaces(venue) for owed in _obligations_of(row, venue, space)]
    return tuple(sorted(found, key=lambda owed: (owed.behaviour, owed.key)))


def account(
    owed: "Iterable[Obligation]",
    *,
    collected: "Iterable[Evidence]",
    selected: "Iterable[Evidence]",
    completed: "Iterable[Evidence]",
    published: "Iterable[tuple[str, str]]",
) -> Account:
    """Compare what is *owed* with a whole collection, a run's selection, its records and the file.

    *collected* is every cell's collection and *selected* the run's own, which a sample of
    the cells makes smaller. *completed* is the evidence this run left a record of, never an
    earlier one's. *published* is the row and key of each entry of the matrix file.
    """
    owed = list(owed)
    have, chosen = set(collected), set(selected)
    answered = {(one.behaviour, one.key) for one in have}
    gaps: "list[Gap]" = []
    due: "set[Evidence]" = set()
    for one in owed:
        if not one.asked:
            continue
        due |= {Evidence(one.behaviour, one.key, whole_key(route)) for route in one.routes}
        expected = {Evidence(one.behaviour, one.key, whole_key(route)) for route in one.drawn}
        gaps += [Gap(*evidence, why=MISSING) for evidence in expected - have]
        if not expected and (one.behaviour, one.key) not in answered:
            gaps.append(Gap(one.behaviour, one.key, route="", why=SAMPLED_AWAY))
    return Account(
        not_collected=tuple(sorted(gaps)),
        unowed=tuple(sorted(have - due)),
        sampled_away=tuple(sorted(have - chosen)),
        not_completed=tuple(sorted(chosen - set(completed))),
        not_published=tuple(sorted({(one.behaviour, one.key) for one in owed} - set(published))),
    )


def selection_for(row: Surface) -> Selection:
    """What *row* says each of its cells is asked, as its contract's markers say it."""
    asked = row.domain
    return Selection(asked.entries, asked.legs, asked.terminals, asked.landings, asked.logins)


def items_of(row: Surface, space: "list[ResolvedCell]") -> "list[ResolvedCell]":
    """Each item of *row* on the cells of *space*, drawn or not: every variant it asks for
    (:func:`~tests.conformance._entry.crossed`) that its module's rule takes."""
    rule = applicability(module_of(row.contract))
    asked = crossed(space, selection_for(row))
    return [resolved for resolved in asked if rule is None or rule.applies(resolved)]


def asked_items(venue: str) -> "Iterator[tuple[Surface, ResolvedCell, bool]]":
    """Every item *venue* can be asked, with its row, and whether a run of every cell draws it."""
    for row, space in _spaces(venue):
        kept = _drawn_labels(row.contract, space, venue, selection_for(row))
        for resolved in items_of(row, space):
            yield row, resolved, cell_label(resolved) in kept


def row_of(row_id: str) -> Surface:
    """The row whose id is *row_id*."""
    return next(row for row in SURFACES if row.id == row_id)


def _rows(venue: str) -> "Iterator[Surface]":
    """The rows *venue* asks: a module collected on the bed alone is not the runner's."""
    for row in SURFACES:
        file = row.contract.partition("::")[0].rpartition("/")[2]
        if venue == BED or file not in BED_ONLY_MODULES:
            yield row


def _spaces(venue: str) -> "Iterator[tuple[Surface, list[ResolvedCell]]]":
    """Each row *venue* asks with the cells of its domain, each set of them made once."""
    rows = list(_rows(venue))
    made = {named: space_of(venue, named) for named in {row.domain.spaces for row in rows}}
    for row in rows:
        yield row, made[row.domain.spaces]


def _obligations_of(
    row: Surface, venue: str, space: "list[ResolvedCell]"
) -> "Iterator[Obligation]":
    module = module_of(row.contract)
    rule = applicability(module)
    cannot = DOES_NOT_APPLY.get(row.id)
    selection = selection_for(row)
    kept = _drawn_labels(row.contract, space, venue, selection)
    by_key: "dict[str, list[ResolvedCell]]" = {}
    for resolved in crossed(space, selection):
        by_key.setdefault(route_key(route_taken(resolved), row.observes), []).append(resolved)
    for key, cells in by_key.items():
        # Two routes with one key get one answer (`tests/unit/test_conformance_route.py`), so
        # the first one's is the key's.
        reason = (cannot(cells[0]) if cannot is not None else None) or ""
        if not reason and rule is not None and not rule.applies(cells[0]):
            reason = f"asked only on: {rule.says}"
        yield Obligation(
            behaviour=row.id,
            key=key,
            routes=tuple(route_taken(cell) for cell in cells),
            drawn=()
            if reason
            else tuple(route_taken(cell) for cell in cells if cell_label(cell) in kept),
            asked=not reason,
            reason=reason,
        )


def _drawn_labels(
    contract: str, space: "list[ResolvedCell]", venue: str, selection: Selection
) -> "frozenset[str]":
    """The labels a run of every cell parametrizes *contract* over, before its module's rule."""
    draw = module_draw(contract)
    kept = None if draw is None else draw(space, venue)
    return frozenset(cell_label(resolved) for resolved in selected_cells(space, selection, kept))


def _evidence(row: Surface, route: Route) -> Evidence:
    return Evidence(row.id, route_key(route, row.observes), whole_key(route))


@functools.cache
def _routes_by_label() -> "dict[str, Route]":
    """The route of every variant of every cell of both venues, by its label."""
    return {
        cell_label(resolved): route_taken(resolved)
        for venue in VENUES
        for resolved in every_variant(space_of(venue, every_space()))
    }


def every_variant(space: "list[ResolvedCell]") -> "list[ResolvedCell]":
    """Each cell of *space* in every variant a contract can ask for, with no entry and by each.

    An account is named by a call, so one is asked by an entry alone."""
    asked = Selection((), tuple(ALL_LEGS), tuple(TERMINAL_WORDS.values()))
    by_entry = replace(
        asked,
        entries=tuple(DECLARABLE_ENTRIES),
        landings=(OWN_LANDING, HOOKED),
        logins=tuple(ALL_LOGINS),
    )
    return [*crossed(space, asked), *crossed(space, by_entry)]
