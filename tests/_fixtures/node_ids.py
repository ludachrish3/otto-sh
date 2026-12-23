"""The bracketed parametrize id at the end of a node id: one pattern, one reader."""

from __future__ import annotations

import re

NODEID_ID = re.compile(r"\[([^\[\]]*)\](?:@[^\[\]]*)?$")
"""The id of ``file::test[a-b]`` or ``file::test[a-b]@group`` (xdist appends the group).

The id itself never contains a bracket, so one pattern answers where it ends for every
reader of it (tests/integration/conftest.py, tests/_fixtures/bed_parts.py)."""


def param_id_parts(nodeid: str) -> set[str]:
    """Return the ``-`` separated components of *nodeid*'s parametrize id; empty if it has none."""
    match = NODEID_ID.search(nodeid)
    return set(match.group(1).split("-")) if match else set()


def tokens_named(value: object, tokens: "frozenset[str] | set[str]") -> set[str]:
    """Return the *tokens* one parameter value names, at any nesting of tuples and lists.

    A guest row does not always arrive in one shape: a backend id as a scalar
    (``"busybox_1161"``) or a ``(transfer, ne)`` pair (``("shell", "bb1161")``). Shared by the
    host conftest's xdist grouping and the bed-parts guard, so both read a parameter the same way.
    """
    if isinstance(value, str):
        return {value} & tokens
    if isinstance(value, tuple | list):
        return set().union(*(tokens_named(v, tokens) for v in value)) if value else set()
    return set()
