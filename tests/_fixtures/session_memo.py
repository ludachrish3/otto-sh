"""Share a value across fixture bindings in one pytest session.

A test module may be loaded both by basename and by dotted name. Each
binding of a session fixture gets a separate cache, but all bindings see
the same config stash and import this key from the same helper module.
"""

from collections.abc import Callable
from typing import TypeVar, cast

import pytest

_T = TypeVar("_T")
_KEPT: "pytest.StashKey[dict[str, object]]" = pytest.StashKey()


def per_session(name: str, stash: pytest.Stash, make: "Callable[[], _T]") -> _T:
    """Keep *make*'s first result for *name* on the requesting session's config."""
    kept = stash.setdefault(_KEPT, {})
    if name not in kept:
        kept[name] = make()
    return cast("_T", kept[name])
