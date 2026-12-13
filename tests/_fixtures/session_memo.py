"""One value per pytest session, whichever test module, or copy of one, asks for it.

A session fixture bound in several test modules gets one cache per binding, and a test
module another module imports is loaded twice: once by pytest under its basename (the
`tests/unit` tree has no `__init__.py`) and once under its dotted name. Neither the
fixture's cache nor a global of that module is then one per process. This module is only
ever imported as `tests._fixtures.session_memo`, so what it keeps is.

A session is named by its base temp directory (`tmp_path_factory.getbasetemp()`), which
pytest makes per session and per xdist worker.
"""

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar, cast

_T = TypeVar("_T")

_KEPT: "dict[tuple[str, Path], object]" = {}


def per_session(name: str, basetemp: Path, make: "Callable[[], _T]") -> _T:
    """The session's *name* value: *make*'s result, made on the session's first request."""
    key = (name, basetemp)
    if key not in _KEPT:
        _KEPT[key] = make()
    return cast("_T", _KEPT[key])


def forget(name: str, basetemp: Path) -> None:
    """Drop the session's *name* value, so the next request makes it again."""
    _KEPT.pop((name, basetemp), None)
