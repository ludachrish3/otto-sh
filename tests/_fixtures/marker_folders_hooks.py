"""The hooks of the marker table (tests/_fixtures/marker_folders.py): what a run skips and refuses.

Both halves judge the same paths, :func:`_judged`: a folder that the refusal
does not watch is never skipped either. The refusal takes the shape of the
bed-parts guard (tests/_fixtures/bed_parts_hooks.py), for the reasons given
there: it reads every item collected after all markers are on it, and in an
xdist worker it fails the offender at setup, since raising would crash the
controller and lose the message.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from tests._fixtures.deferred_violations import Deferred, may_raise_now
from tests._fixtures.marker_folders import (
    MARKER_FOLDERS,
    WRITTEN_MARKERS,
    may_select,
    misplaced,
    misread,
)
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
    if judged is None:
        return False
    # Read only where the text can settle something: a module, and an expression that asks.
    names_one = any(marker in expression for marker in WRITTEN_MARKERS)
    asks = names_one and path.suffix == ".py" and path.is_file()
    return not may_select(expression, judged, path.read_text(encoding="utf-8") if asks else None)


def make_hooks() -> "tuple[Callable[..., Any], Callable[..., Any]]":
    """Return ``(collection hook, setup hook)``; bind them to ``pytest_``-prefixed names."""
    title = (
        "a test would be skipped by a lane that should run it (tests/_fixtures/marker_folders.py)"
    )
    rule = Deferred(title)
    source_of = functools.cache(lambda path: path.read_text(encoding="utf-8"))

    def faults(config: Any, item: Any) -> "list[str]":
        path = _judged(config, item.path)
        if path is None:
            return []
        markers = {marker.name for marker in item.iter_markers()}
        found = [
            f"{path}: {marker} (read in {', '.join(MARKER_FOLDERS[marker])}): move the test, or "
            "add its folder to the marker's row of MARKER_FOLDERS"
            for marker in misplaced(path, markers)
        ]
        found.extend(
            f"{path}: {marker} is read from the module's text, and a test differs: write the "
            "marker out on the test or once for the whole module, or remove the module's line"
            for marker in misread(source_of(item.path), markers)
        )
        return found

    @pytest.hookimpl(wrapper=True, tryfirst=True, specname="pytest_collection_modifyitems")
    def collection(config: Any, items: "list[Any]") -> Any:
        everything = list(items)
        result = yield
        found = [(item, fault) for item in everything for fault in faults(config, item)]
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
