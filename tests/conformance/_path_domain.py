"""Which cells the path contracts run on, how their names are built, and their known failures.

A path contract asks the same questions of every transfer backend, and a
backend's answer does not change from one host of a kind to the next. So the
domain takes every cell of one element per kind, which crosses every term
with every backend that element offers, and one cell of each other element
of the kind, which still reaches every host.
"""

import functools
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from tests.conformance import conftest as _conformance_conftest
from tests.conformance._known_failure import KnownFailure
from tests.conformance._parts import parts_failed
from tests.conformance._resolved import ResolvedCell
from tests.conformance._sample import cell_label
from tests.conftest import remote_name

NAME_LIMIT = 32
"""The longest basename a Zephyr guest takes; every name a path contract lands stays within it."""


def path_domain(space: "Sequence[ResolvedCell]") -> "frozenset[str]":
    """The labels of the cells of *space* a path contract runs on.

    Among the cells with a remote scratch directory, grouped by kind: every
    cell of the element with the most such cells in its group (a tie goes to
    the element whose name sorts first), and the first cell, in the space's
    order, of every other element of the group.
    """
    by_kind: "dict[str, dict[str, list[ResolvedCell]]]" = {}
    for resolved in space:
        if resolved.remote_scratch is None:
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


@functools.cache
def _venue_domain(extras: "tuple[str, ...]") -> "frozenset[str]":
    return path_domain(_conformance_conftest.venue_space(extras))


def in_path_domain(resolved: ResolvedCell, extras: "tuple[str, ...]" = ()) -> bool:
    """Whether *resolved* is in the path domain of the venue's whole space.

    *extras* are the extra cells the asking module draws
    (``tests/conformance/conftest.py``, ``extras_of``): its space is the
    venue's with those added.
    """
    return cell_label(resolved) in _venue_domain(extras)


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

    parts: "tuple[str, ...]"
    """The exact parts of the item the break fails."""


def known_item_failure(
    table: "Mapping[tuple[str, str], Known | None]", resolved: ResolvedCell, test_name: str
) -> "KnownFailure | None":
    """The known break *table* names for *test_name* on *resolved*'s kind or transfer backend.

    A row keyed by the cell's kind is the cell's own and wins over its
    transfer's; a kind's row of ``None`` says the item has no known break
    there. The expected failure is bounded by the break's exact set of
    failed parts.
    """
    key = (test_name, resolved.kind)
    known = table[key] if key in table else table.get((test_name, resolved.cell.transfer))
    if known is None:
        return None
    return KnownFailure(reason=f"{known.what} ({known.issue})", raises=parts_failed(*known.parts))
