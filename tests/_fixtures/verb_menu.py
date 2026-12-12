"""Reuse host verb discovery within one shim fixture write, never across a comparison."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from otto.cli import expose
from tests._fixtures import suite_caches


@contextmanager
def stable_verb_menu(*, enabled: "bool | None" = None) -> Iterator[None]:
    """Share only within a fixed, bootstrapped world and verify it before returning.

    The suite's ``verb-menu`` cache (:mod:`tests._fixtures.suite_caches`):
    *enabled* left at ``None`` asks the registry, so ``OTTO_TEST_CACHE_OFF``
    switches it off; a test passes a value to pin either state.

    The writer builds the whole menu for each host verb, class by class, then
    looks up individual classes again to find inherited verbs: the per-class
    discovery is what repeats, so that is what is kept. The registry walk
    stays live. Each class is checked against live discovery when the block
    ends, in insertion order, and callers get fresh containers.
    """
    if enabled is None:
        enabled = suite_caches.enabled(suite_caches.VERB_MENU.name)
    if not enabled:
        yield
        return

    discover = expose.collect_exposed_methods
    methods: dict[type, dict[str, str]] = {}

    def for_class(cls: type) -> dict[str, str]:
        if cls not in methods:
            methods[cls] = discover(cls)
        return methods[cls].copy()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(expose, "collect_exposed_methods", for_class)
        yield

    for cls, saved in methods.items():
        assert list(discover(cls).items()) == list(saved.items()), f"verbs changed on {cls}"
