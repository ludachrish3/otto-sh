"""Reuse host verb discovery within one shim fixture write or corpus comparison."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from otto.cli import expose


@contextmanager
def stable_verb_menu(*, enabled: bool = True) -> Iterator[None]:
    """Share only within a fixed, bootstrapped world and verify it before returning.

    The writer requests the whole menu for each host verb, then looks up
    individual classes again to find inherited verbs. The union alone cannot
    detect a change to a class whose verbs another class already supplied.
    Keep insertion order in both checks and give callers fresh containers.
    """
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
        menu = list(expose.iter_exposed_verbs())
        patch.setattr(expose, "iter_exposed_verbs", lambda: list(menu))
        yield

    for cls, saved in methods.items():
        assert list(discover(cls).items()) == list(saved.items()), f"verbs changed on {cls}"
    assert list(expose.iter_exposed_verbs()) == menu, "the real verb menu changed"
