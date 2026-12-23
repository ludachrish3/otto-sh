"""A collection-time rule that fails the offender instead of crashing xdist's controller.

Raising ``pytest.UsageError`` from ``pytest_collection_modifyitems`` is an xdist CONTROLLER crash
under ``-n``: any exception from a hook that fires after a worker's ``pytest_sessionstart`` (every
collection-time hook does) dies as ``INTERNALERROR`` in ``xdist/dsession.py``, and the message is
lost. The way out is *deferred* enforcement, spelled once here for every rule that has to
judge items at collection:

- collection stamps each violation on the offending item (:meth:`Deferred.stamp`) and, after
  ``-m``/``-k`` deselection, puts back any offender that filtering removed
  (:meth:`Deferred.restore`), so no lane can deselect a violation into silence;
- the ``pytest_runtest_setup`` hook fails the stamped item before any fixture runs
  (:meth:`Deferred.fail`), with the rule's message as the offender's own failure.

A rule that may abort a session which runs nothing (``--collect-only``) or runs in one process
(no xdist worker) asks :func:`may_raise_now` and raises there: the message is then the
session's. ``tests/e2e/conftest.py`` never does (its rule must stay quiet when nothing runs);
``tests/_fixtures/bed_parts_hooks.py`` does. The reproduction is pinned by
``tests/e2e/test_marker_rule_deferral.py``.
"""

from __future__ import annotations

import os
from typing import Any

import pytest


def in_worker() -> bool:
    """Whether this process is an xdist worker (the controller and a plain session are not)."""
    return bool(os.environ.get("PYTEST_XDIST_WORKER"))


def may_raise_now(config: Any) -> bool:
    """Whether raising ``UsageError`` at collection is safe: nothing runs, or no worker exists."""
    return bool(config.option.collectonly) or not in_worker()


class Deferred:
    """The stamp, the restore and the setup failure of one rule, sharing one stash key."""

    def __init__(self, title: str) -> None:
        self.title = title
        self._key: "pytest.StashKey[list[str]]" = pytest.StashKey()

    def stamp(self, item: Any, lines: list[str]) -> None:
        """Record *lines* on *item* for :meth:`fail`."""
        item.stash[self._key] = lines

    def restore(self, items: list[Any], offenders: list[Any]) -> None:
        """Put back every offender that deselection removed from *items*, in offender order.

        Deterministic (same stamp pass, same order on every worker), so distributed collection
        stays consistent. The terminal may count the same node id both deselected and errored.
        """
        for item in offenders:
            if item not in items:
                items.append(item)

    def fail(self, item: Any) -> None:
        """Fail *item* at setup with its stamped lines, if it has any."""
        lines = item.stash.get(self._key, None)
        if lines:
            pytest.fail(self.title + ":\n  " + "\n  ".join(lines), pytrace=False)
