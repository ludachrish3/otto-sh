"""The items of one real collection, and where a session keeps it.

Here, and not beside the tests that read it (tests/unit/test_lane_invariants.py), because pytest
loads a test module under a name of its own: a module that other test modules import exists
twice, and so would its item class and its key.
"""

import dataclasses
from collections.abc import Callable

import pytest


@dataclasses.dataclass(frozen=True)
class CollectedItem:
    """One collected item: pytest's node id and the marker names it resolved."""

    nodeid: str
    markers: "frozenset[str]"

    @property
    def path(self) -> str:
        """The file the item was collected from, relative to the checkout root."""
        return self.nodeid.split("::", 1)[0]


COLLECTOR: "pytest.StashKey[Callable[[tuple[str, ...]], list[CollectedItem]]]" = pytest.StashKey()
"""The session's one collector, on its config. A fixture that a module imports is a fixture of its
own to pytest, so the session scope alone gave every importing module its own collection."""
