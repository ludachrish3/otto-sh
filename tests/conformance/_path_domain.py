"""Which cells the path contracts run on, how their names are built, and their known failures.

A path contract asks the same questions of every transfer backend, and a
backend's answer does not change from one host of a kind to the next. So the
domain takes every cell of one element per kind, which crosses every term
with every backend that element offers, and one cell of each other element
of the kind, which still reaches every host.
"""

import functools
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from tests._fixtures.remote_names import remote_name
from tests.conformance._known_failure import KnownFailure
from tests.conformance._parts import parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import base_label, cell_label
from tests.conformance._spaces import venue_space

NAME_LIMIT = 32
"""The longest basename a Zephyr guest takes; every name a path contract lands stays within it."""


def path_applies(resolved: ResolvedCell) -> bool:
    """Whether a path contract can be asked on *resolved* at all: it has somewhere to put a file."""
    return resolved.remote_scratch is not None


def path_domain(space: "Sequence[ResolvedCell]") -> "frozenset[str]":
    """The labels of the cells of *space* a path contract runs on.

    Among the cells with a remote scratch directory, grouped by kind: every
    cell of the element with the most such cells in its group (a tie goes to
    the element whose name sorts first), and the first cell, in the space's
    order, of every other element of the group.
    """
    by_kind: "dict[str, dict[str, list[ResolvedCell]]]" = {}
    for resolved in space:
        if not path_applies(resolved):
            continue
        elements = by_kind.setdefault(resolved.kind, {})
        elements.setdefault(resolved.cell.element, []).append(resolved)
    chosen: "set[str]" = set()
    for elements in by_kind.values():
        richest = min(elements, key=lambda element: (-len(elements[element]), element))
        for element, cells in elements.items():
            kept = cells if element == richest else cells[:1]
            chosen.update(cell_label(resolved) for resolved in kept)
    return frozenset(chosen)


def path_draw(space: "Sequence[ResolvedCell]", _venue: str) -> "frozenset[str]":
    """:func:`path_domain`, as a module declares its draw (``drawn``): one rule in every venue."""
    return path_domain(space)


@functools.cache
def _venue_domain(extras: "tuple[str, ...]") -> "frozenset[str]":
    return path_domain(venue_space(extras))


def in_path_domain(resolved: ResolvedCell, extras: "tuple[str, ...]" = ()) -> bool:
    """Whether *resolved* is in the path domain of the venue's whole space.

    *extras* are the extra cells the asking module draws
    (``tests/conformance/_spaces.py``, ``extras_of``): its space is the
    venue's with those added.
    """
    return base_label(resolved) in _venue_domain(extras)


def run_token() -> str:
    """Six hex characters unique to one test run, carried by every name it lands."""
    return uuid.uuid4().hex[:6]


def path_name(worker_id: str, token: str, suffix: str) -> str:
    """A name a path contract lands: the worker, the run's token, then *suffix*."""
    return remote_name(worker_id, f"{token}{suffix}")


def use_name(suffixes: "Mapping[str, str]", worker_id: str, token: str, use: str) -> str:
    """The name a path contract lands for *use*, by its module's *suffixes*."""
    return path_name(worker_id, token, suffixes[use])


@dataclass(frozen=True)
class Known:
    """A known product break of one item on one transfer backend or one kind of cell."""

    issue: str
    """The issue that tracks it, as ``#NNNN``."""

    what: str
    """What breaks, in a reader's words."""

    parts: "tuple[str, ...] | Callable[[ResolvedCell], tuple[str, ...]]"
    """The exact parts of the item the break fails, or how to read them off the cell where
    they depend on it (the forms an answer contract runs there)."""


EVERY = "*"
"""The key of a :func:`known_item_failure` row that holds on every cell."""


def known_item_failure(
    table: "Mapping[tuple[str, str], Known | None]", resolved: ResolvedCell, test_name: str
) -> "KnownFailure | None":
    """The known break *table* names for *test_name* on *resolved*'s kind or transfer backend.

    A row keyed by the cell's kind is the cell's own and wins over its
    transfer's; a kind's row of ``None`` says the item has no known break
    there. A row keyed by :data:`EVERY` holds on every cell no other row
    names. The expected failure is bounded by the break's exact set of
    failed parts.
    """
    rows = ((test_name, resolved.kind), (test_name, resolved.cell.transfer), (test_name, EVERY))
    known = next((table[row] for row in rows if row in table), None)
    if known is None:
        return None
    parts = known.parts(resolved) if callable(known.parts) else known.parts
    return KnownFailure(reason=f"{known.what} ({known.issue})", raises=parts_failed(*parts))
