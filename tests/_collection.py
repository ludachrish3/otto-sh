"""Path membership shared by the tier and grouping hooks during collection."""

from collections.abc import Iterator
from pathlib import Path

import pytest

_PARENTS = pytest.StashKey[frozenset[Path]]()


def items_under(items: list[pytest.Item], root: Path) -> Iterator[pytest.Item]:
    """Yield the current items below *root*, in collection order.

    Each file collector owns its enclosing directories. Share only that
    immutable fact across hooks: a hook can remove items, and rows from one
    file can need different groups. A custom item with its own path must
    still be classified by that path.
    """
    for item in items:
        file = item.getparent(pytest.File)
        if file is None or file.path != item.path:
            parents = item.path.parents
        else:
            parents = file.stash.get(_PARENTS, None)
            if parents is None:
                parents = file.stash[_PARENTS] = frozenset(file.path.parents)
        if root in parents:
            yield item
