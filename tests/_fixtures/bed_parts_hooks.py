"""The collection and setup hooks of the bed-parts guard (tests/_fixtures/bed_parts.py).

Raising ``pytest.UsageError`` at collection is an xdist controller crash that hides the
message (tests/_fixtures/deferred_violations.py), so the hooks split by where they run:

- a session that runs nothing (``--collect-only``) or runs in one process raises at the end of
  collection: the message is the session's;
- in an xdist worker the misplaced items are stamped, any that ``-m`` or ``-k`` deselected
  are put back, and the setup hook fails each at setup with its own line.

Both halves judge every item collected, deselected ones included: the guard looks at a copy of
the list taken before deselection, after every conftest's stamps (the hook is a wrapper, so its
second half runs after all of them). ``make_hooks`` builds the two hook functions so the root
conftest, which knows the BusyBox and Zephyr spellings, and the probe test, which does not,
share one implementation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest

from tests._fixtures import bed_parts
from tests._fixtures.deferred_violations import Deferred, may_raise_now
from tests._fixtures.paths import TESTS_ROOT


def whole_files_collected(config: Any) -> bool:
    """Whether whole files are collected on purpose: collect-only, no node id, no --lf or --ff.

    The node ids are read from the parsed collection arguments (`config.args`), which hold
    what an `@file` argument file expanded to as well as what the command line named. A run
    with no path (the configured test paths) names none, so it collects whole files.

    Under a node id, `--lf` or `--ff` a file's marked siblings are not all there, and the file
    rule would count marks it cannot see; `make collect-check` collects the whole tree at every
    Python tip and judges every file.
    """
    option = config.option
    named = any("::" in str(arg) for arg in config.args)
    return bool(option.collectonly) and not (
        named or getattr(option, "lf", False) or getattr(option, "failedfirst", False)
    )


def make_hooks(
    extra_tokens: Iterable[str],
    guest_groups: Iterable[str],
    root: Path = TESTS_ROOT,
) -> tuple[Callable[..., Any], Callable[..., Any]]:
    """Return ``(collection hook, setup hook)``; bind them to ``pytest_``-prefixed names."""
    rule = Deferred("a bed test is in the wrong part of `make coverage-bed` (#1769)")
    tokens, groups = frozenset(extra_tokens), frozenset(guest_groups)

    @pytest.hookimpl(wrapper=True, tryfirst=True, specname="pytest_collection_modifyitems")
    def collection(config: Any, items: list[Any]) -> Any:
        everything = list(items)
        result = yield
        found = bed_parts.guard_items(
            everything, tokens, groups, root, whole_files=whole_files_collected(config)
        )
        if found and may_raise_now(config):
            raise pytest.UsageError(bed_parts.report([line for _item, line in found]))
        by_item: dict[Any, list[str]] = {}
        for item, line in found:
            by_item.setdefault(item, []).append(line)
        for item, lines in by_item.items():
            rule.stamp(item, lines)
        rule.restore(items, list(by_item))
        return result

    @pytest.hookimpl(tryfirst=True, specname="pytest_runtest_setup")
    def setup(item: Any) -> None:
        rule.fail(item)

    return collection, setup
