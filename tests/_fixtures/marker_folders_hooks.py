"""The hooks of the marker table (tests/_fixtures/marker_folders.py): what a run skips and refuses.

Both halves judge the same paths, :func:`_judged`: a folder that the refusal
does not watch is never skipped either. The refusal takes the shape of the
bed-parts guard (tests/_fixtures/bed_parts_hooks.py), for the reasons given
there: it reads every item collected after all markers are on it, and in an
xdist worker it fails the offender at setup, since raising would crash the
controller and lose the message.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from tests._fixtures.deferred_violations import Deferred, may_raise_now
from tests._fixtures.marker_folders import MARKER_FOLDERS, may_select, misplaced
from tests._fixtures.paths import CHECKOUT_ROOT


def _judged(config: Any, path: Path) -> "PurePosixPath | None":
    """*path* from the checkout's root when it lies in the suite's ``testpaths``, else None.

    The projects of the fixtures lie beside those folders, and a run of otto's
    own over one of them has another root.
    """
    if config.rootpath != CHECKOUT_ROOT or not path.is_relative_to(CHECKOUT_ROOT):
        return None
    found = PurePosixPath(path.relative_to(CHECKOUT_ROOT).as_posix())
    roots = config.getini("testpaths")
    return found if any(found.is_relative_to(root) for root in roots) else None


def rules_out(config: Any, path: Path) -> bool:
    """Whether the run's marker expression can match no test in *path*, a folder or a module."""
    expression = config.option.markexpr
    if not expression:
        return False
    judged = _judged(config, path)
    return judged is not None and not may_select(expression, judged)


def make_hooks() -> "tuple[Callable[..., Any], Callable[..., Any]]":
    """Return ``(collection hook, setup hook)``; bind them to ``pytest_``-prefixed names."""
    title = (
        "a test is marked for lanes that do not read its folder: move the test, or add its "
        "folder to the marker's row of MARKER_FOLDERS in tests/_fixtures/marker_folders.py"
    )
    rule = Deferred(title)

    @pytest.hookimpl(wrapper=True, tryfirst=True, specname="pytest_collection_modifyitems")
    def collection(config: Any, items: "list[Any]") -> Any:
        everything = list(items)
        result = yield
        found: "list[tuple[Any, str]]" = []
        for item in everything:
            path = _judged(config, item.path)
            markers = (
                misplaced(path, (marker.name for marker in item.iter_markers())) if path else []
            )
            found += [
                (item, f"{path}: {marker} (read in {', '.join(MARKER_FOLDERS[marker])})")
                for marker in markers
            ]
        if found and may_raise_now(config):
            lines = dict.fromkeys(line for _item, line in found)
            raise pytest.UsageError(title + ":\n  " + "\n  ".join(lines))
        by_item: "dict[Any, list[str]]" = {}
        for item, line in found:
            by_item.setdefault(item, []).append(line)
        for item, lines_of_item in by_item.items():
            rule.stamp(item, lines_of_item)
        rule.restore(items, list(by_item))
        return result

    @pytest.hookimpl(tryfirst=True, specname="pytest_runtest_setup")
    def setup(item: Any) -> None:
        rule.fail(item)

    return collection, setup
