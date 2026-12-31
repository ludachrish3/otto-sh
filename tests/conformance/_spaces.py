"""The venue's whole space of cells, resolved once, and the extra spaces a module may add.

What the draw, the domains and the list of what a run owes are all taken from.
No pytest here: the conftest draws from it, and code outside a pytest session
reads the same space.
"""

from collections.abc import Callable, Mapping

from tests._fixtures.support_matrix import CONTAINERS, FTP_JAIL, MAIN
from tests.conformance import _container_cells, _ftp_jail_cell
from tests.conformance._bed import bed_space
from tests.conformance._cells import hermetic_space, resolve_space
from tests.conformance._resolved import ResolvedCell
from tests.conformance._venue import BED

# Resolved once, at import (the conftest's), because the sampler draws from it and
# pytest needs the parameter list before collection finishes.
# Cheap enough to sit on the collection path of every path-less run in the
# suite: measured at 0.01s for the hermetic venue's 8 cells, because
# `_cells.resolve_space` deliberately starts no daemon and fetches nothing at
# resolve time. The BED venue's 55 cells resolve in 0.018s once imported
# (re-measured after the console rows; 0.06s cold and 0.011s warm when the
# space was 51) — RE-MEASURED, and the host-build count in this comment was
# wrong before: it is 65 builds through otto's factory over 16 distinct
# elements, not nineteen. Three questions are asked per element (its kind, its
# scratch directory and its vocabulary, each of which builds the host to read
# otto's answer) on top of the menus `axis_space` reads per lab, and `test1`
# is crossed under two labs. A cell's route adds one build per element and term
# (23, 0.07s: `_bed.bed_route_facts`). That cost is paid only under
# `OTTO_CONFORMANCE_BED=1`, which no default lane sets.
_SPACE = resolve_space()

# An empty space is the one failure this suite could not otherwise report. Every
# contract would be parametrized over nothing, collect zero items, and the lane
# would pass — the "green run that asserted nothing" that the whole venue design
# exists to make impossible. Written for "the venue that can shrink", which now
# exists: `hermetic_space()` always contains the local cell and `bed_space()`
# cannot come back empty either (`axis_space` RAISES on a lab no host declares),
# so neither venue can fire this from real data — which is why
# `tests/unit/test_conformance_cells.py` injects an empty bed space and observes
# this refusal, rather than leaving it as a check nothing has ever reached.
if not _SPACE:
    raise RuntimeError(
        "the conformance venue resolved ZERO cells, so every contract below would "
        "be parametrized over nothing and the lane would report green having "
        "asserted nothing -- see tests/conformance/_cells.py"
    )


#: The names a contract module may set True to also draw an extra space of
#: cells, each with that space and the word its draw is logged with, which is also
#: its name in a row's ``Domain.spaces``. A space is asked for the selected venue, or
#: for the one it is given. Absent or
#: False: the module draws exactly what it would if the extra cells did not exist.
EXTRA_CELLS: "dict[str, tuple[Callable[..., list[ResolvedCell]], str]]" = {
    "CONTAINER_CELLS": (_container_cells.container_space, CONTAINERS),
    "FTP_JAIL_CELLS": (_ftp_jail_cell.ftp_jail_space, FTP_JAIL),
}


def extras_of(names: "Mapping[str, object]") -> "tuple[str, ...]":
    """The names of :data:`EXTRA_CELLS` a module's *names* set True, in that table's order."""
    return tuple(name for name in EXTRA_CELLS if names.get(name, False) is True)


def venue_space(extras: "tuple[str, ...]" = ()) -> "list[ResolvedCell]":
    """The venue's resolved space, the one every draw here is taken from.

    With *extras* (names of :data:`EXTRA_CELLS`), a copy of it with those
    spaces added; the venue's own list is never widened. A contract module
    that judges a cell against the whole space reads this rather than
    resolving a second time.
    """
    if not extras:
        return _SPACE
    return _with_extras(_SPACE, extras)


def _with_extras(
    main: "list[ResolvedCell]", extras: "tuple[str, ...]", venue: "str | None" = None
) -> "list[ResolvedCell]":
    """A copy of *main* with the space of each of *extras* after it, in *venue* or the selected."""
    return [*main, *(cell for flag in extras for cell in EXTRA_CELLS[flag][0](venue))]


def every_space() -> "tuple[str, ...]":
    """The name of every space there is: the main one, and each of :data:`EXTRA_CELLS`."""
    return (MAIN, *(name for _cells, name in EXTRA_CELLS.values()))


def space_of(venue: str, spaces: "tuple[str, ...]") -> "list[ResolvedCell]":
    """The cells of *venue* in *spaces* (``Domain.spaces``), whichever venue this process is in.

    What :func:`venue_space` gives a run in that venue, read from the same
    :data:`EXTRA_CELLS`.
    """
    main = bed_space() if venue == BED else hermetic_space()
    named = tuple(flag for flag, (_cells, name) in EXTRA_CELLS.items() if name in spaces)
    return _with_extras(main, named, venue)
