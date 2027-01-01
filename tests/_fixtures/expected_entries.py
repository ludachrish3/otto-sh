"""The expected results, replaced for one test, and the cells a behaviour is asked on.

A cell a test makes up is on no route of the committed file
(``tests/conformance/expected.toml``), so the test states what is expected of it.
"""

import collections
import functools
from collections.abc import Callable, Mapping

import pytest

from tests.conformance import _expected
from tests.conformance._obligations import asked_items
from tests.conformance._resolved import ResolvedCell
from tests.conformance._venue import VENUES


@functools.cache
def asked_cells() -> "Mapping[str, list[ResolvedCell]]":
    """By behaviour, every cell it is asked on, in either venue, drawn or not."""
    found: "dict[str, list[ResolvedCell]]" = collections.defaultdict(list)
    for venue in VENUES:
        for row, cell, _ in asked_items(venue):
            found[row.id].append(cell)
    return dict(found)


@pytest.fixture
def own_entries(monkeypatch: pytest.MonkeyPatch) -> "Callable[[str], None]":
    """A call that replaces the expected results to the end of the test: by its text, which is
    written as the committed file is, and nothing else."""

    def replace(text: str) -> None:
        made = _expected.by_behaviour(_expected.load(text))
        monkeypatch.setattr(_expected, "entries", lambda: made)

    return replace
