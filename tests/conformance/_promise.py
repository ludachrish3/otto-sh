"""What one item promises: the expected results of its route, with the parts the item has.

For the conftest, an item's body once its subjects are built, the page and the check for losses.
Whatever decides which parts an item has asks ``_expected_at.py`` instead: this module lists those
parts, so a decider asking here would call itself.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any

from otto.testing.route import whole_key
from tests.conformance import _expected
from tests.conformance._expected import (
    CONTRACT,
    CONTROL,
    ITEM,
    KNOWN_FAILURE,
    LEG,
    NOT_COVERED,
    REFUSES,
    Entry,
    ExpectedError,
    covers,
)
from tests.conformance._expected_at import answer, assert_row, axes_of, matching
from tests.conformance._obligations import asked_items, module_of, row_of
from tests.conformance._parts import KnownFailure, parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._route import route_taken
from tests.conformance._sample import cell_label
from tests.conformance._sinks import KnownLeak


def known_failure(
    resolved: ResolvedCell, behaviour: str, item: str = CONTRACT
) -> "KnownFailure | None":
    """The failure *behaviour*'s *item* is expected to end with on *resolved*'s route: exactly the
    parts the file says, each claimed by one entry.

    Raises:
        ExpectedError: two entries claim one part, or the item runs no named parts.
    """
    fails, hides = _failing(resolved, behaviour, item)
    if not fails:
        return None
    entries = {id(entry): entry for entry in matching(resolved, behaviour, KNOWN_FAILURE, item)}
    named = {id(entry) for entry in fails.values()}
    return KnownFailure(
        "; ".join(entry.sentence for one, entry in entries.items() if one in named),
        raises=parts_failed(*fails),
        hides=frozenset(hides),
    )


def known_leak(resolved: ResolvedCell, behaviour: str, item: str = CONTRACT) -> "KnownLeak | None":
    """The frame text a known defect leaves in the logs of *behaviour*'s *item* on *resolved*'s
    route, bounded to where it was seen."""
    entry = _leaking(resolved, behaviour, item)
    if entry is None or entry.leaks is None:
        return None
    return KnownLeak(entry.sentence, places=entry.leaks.places, text=entry.leaks.text)


def runnable(resolved: ResolvedCell, behaviour: str) -> "list[str]":
    """The parts of *behaviour* that can be asked on *resolved*'s route: those declared, without
    those the file says nothing can ask."""
    without = _claims(resolved, behaviour, NOT_COVERED)
    return [name for name in declared_parts(resolved, behaviour) if name not in without]


def declared_parts(resolved: ResolvedCell, behaviour: str) -> "list[str]":
    """Every part *behaviour*'s contract has on *resolved*'s route, as its module lists them.

    Raises:
        ExpectedError: there is no such behaviour.
    """
    assert_row(behaviour)
    contract = row_of(behaviour).contract
    listed = getattr(module_of(contract), "asked_parts", None)
    return [ITEM] if listed is None else listed(resolved, contract.partition("::")[2])


def _claims(
    resolved: ResolvedCell, behaviour: str, kind: str, item: str = CONTRACT
) -> "dict[str, Entry]":
    """The entry of *kind* for each declared part that has one."""
    entries = matching(resolved, behaviour, kind, item)
    return _claimed(resolved, behaviour, ((entry, entry.parts) for entry in entries))


def _failing(
    resolved: ResolvedCell, behaviour: str, item: str = CONTRACT
) -> "tuple[dict[str, Entry], dict[str, Entry]]":
    """The parts of this item that fail and those that hides, each with its entry."""
    fails = _claims(resolved, behaviour, KNOWN_FAILURE, item)
    if ITEM in fails:
        raise ExpectedError(f"{behaviour} has no named parts: name them before one is said to fail")
    failing = {id(entry): entry for entry in fails.values()}.values()
    hides = _claimed(resolved, behaviour, ((entry, entry.hides) for entry in failing))
    for part in fails.keys() & hides.keys():
        raise ExpectedError(f"{cell_label(resolved)}: {behaviour} both fails and hides {part!r}")
    return fails, hides


def _claimed(
    resolved: ResolvedCell, behaviour: str, entries: "Iterable[tuple[Entry, tuple[str, ...]]]"
) -> "dict[str, Entry]":
    """Each declared part that one of *entries* means by its patterns, with that one entry."""
    claimed: "dict[str, Entry]" = {}
    for entry, patterns in entries:
        for part in declared_parts(resolved, behaviour):
            if covers(patterns, part):
                if part in claimed:
                    raise ExpectedError(
                        f"{cell_label(resolved)}: {behaviour}.{entry.kind} has two entries for "
                        f"{part!r}: {claimed[part].sentence!r} and {entry.sentence!r}"
                    )
                claimed[part] = entry
    return claimed


def _leaking(resolved: ResolvedCell, behaviour: str, item: str) -> "Entry | None":
    """The one entry whose frame text leaks in *item*."""
    leaking = [entry for entry in matching(resolved, behaviour, KNOWN_FAILURE, item) if entry.leaks]
    if len(leaking) > 1:
        raise ExpectedError(f"{cell_label(resolved)}: {behaviour} has two entries that leak")
    return leaking[0] if leaking else None


@dataclass(frozen=True)
class RoutePromise:
    """What one asked route of one behaviour promises, every pattern expanded."""

    venue: str
    behaviour: str
    route: str
    """The whole key (``otto.testing.route.whole_key``)."""

    axes: "dict[str, str]"
    """The route axis by axis, as an entry's ``where`` names them, without the leg: two legs can
    share one route."""

    drawn: bool
    """Whether a run of every cell asks it."""

    parts: "dict[str, dict[str, Any]]"
    """Each part, with what is so of it beside that it works: ``refuses`` (the class), ``fails``
    or ``hidden`` (the issue) or ``not_covered`` (true). Empty for a part that works."""

    leaks: "dict[str, dict[str, Any]]"
    """By item, the issue, places and text of the frame text that leaks."""

    answer: "dict[str, object] | None"


@dataclass(frozen=True)
class PromisedItem:
    """One item a venue can be asked, with what the expected results say of it."""

    promise: RoutePromise
    resolved: ResolvedCell
    entries: "tuple[Entry, ...]"
    """Every entry of the file that is about its route, in file order, its control's too."""

    owners: "dict[str, dict[str, Entry]]"
    """By what is said of a part (``refuses``, ``not_covered``, ``fails``, ``hidden``), the one
    entry that says it of each."""


def promised_items(venue: str) -> "Iterator[PromisedItem]":
    """Every item *venue* can be asked, drawn or not, each leg and each kind of host its own.

    Raises:
        ExpectedError: the file names a behaviour that no row is.
    """
    for behaviour in _expected.entries():
        assert_row(behaviour)
    for row, resolved, drawn in asked_items(venue):
        about = tuple(
            entry
            for kind in _expected.KINDS
            for item in (CONTRACT, CONTROL)
            for entry in matching(resolved, row.id, kind, item)
        )
        owners = _owners_of(resolved, row.id)
        promise = _promise_of(venue, row.id, resolved, drawn, owners)
        yield PromisedItem(promise, resolved, about, owners)


def promises(venue: str) -> "list[RoutePromise]":
    """What every asked route of every behaviour promises in *venue*, drawn or not.

    Raises:
        ExpectedError: the file names a behaviour that no row is, or two items on one route
            promise different things.
    """
    found: "dict[tuple[str, str], RoutePromise]" = {}
    for one in promised_items(venue):
        made = one.promise
        key = (made.behaviour, made.route)
        known = found.setdefault(key, made)
        if replace(known, drawn=made.drawn) != made:
            raise ExpectedError(f"{cell_label(one.resolved)}: another item of {key} promises more")
        found[key] = replace(known, drawn=known.drawn or made.drawn)
    return [found[key] for key in sorted(found)]


def _owners_of(resolved: ResolvedCell, behaviour: str) -> "dict[str, dict[str, Entry]]":
    fails, hidden = _failing(resolved, behaviour)
    return {
        "refuses": _claims(resolved, behaviour, REFUSES),
        "not_covered": _claims(resolved, behaviour, NOT_COVERED),
        "fails": fails,
        "hidden": hidden,
    }


def _promise_of(
    venue: str,
    behaviour: str,
    resolved: ResolvedCell,
    drawn: bool,
    owners: "dict[str, dict[str, Entry]]",
) -> RoutePromise:
    parts: "dict[str, dict[str, Any]]" = {name: {} for name in declared_parts(resolved, behaviour)}
    for word, claimed in owners.items():
        for part, entry in claimed.items():
            said = {"refuses": entry.refusal, "not_covered": True}.get(word, entry.issue)
            parts[part][word] = said
    leaks = {
        item: {"issue": entry.issue, "places": sorted(entry.leaks.places), "text": entry.leaks.text}
        for item in (CONTRACT, CONTROL)
        if (entry := _leaking(resolved, behaviour, item)) is not None and entry.leaks is not None
    }
    found = answer(resolved, behaviour)
    return RoutePromise(
        venue=venue,
        behaviour=behaviour,
        route=whole_key(route_taken(resolved)),
        axes={axis: value for axis, value in axes_of(resolved).items() if axis != LEG},
        drawn=drawn,
        parts=parts,
        leaks=leaks,
        answer=None if found is None else dict(found),
    )


def failing_routes(venue: str) -> "Iterator[tuple[Entry, ResolvedCell]]":
    """Each known failure beside each asked cell of *venue* it fails or leaks on, drawn or not,
    in file order. A control's leak only where the contract beside it does not have that issue."""
    for row, resolved, _drawn in asked_items(venue):
        fails, _hides = _failing(resolved, row.id)
        leaks = [_leaking(resolved, row.id, item) for item in (CONTRACT, CONTROL)]
        seen = [*fails.values(), *(entry for entry in leaks if entry is not None)]
        issues = {entry.issue for entry in seen if entry.item == CONTRACT}
        for entry in {id(one): one for one in seen}.values():
            if entry.item == CONTRACT or entry.issue not in issues:
                yield entry, resolved
