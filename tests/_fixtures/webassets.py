"""Registry of (module, attribute) pairs that resolve in-package web artifacts.

The unit lane neutralizes every entry (root ``neutralized_webassets`` fixture,
autouse under tests/unit/) so unit tests can NEVER see a real built bundle —
absence of a monkeypatch must fail identically on every machine, not pass on
whichever dev box happens to have run ``make web`` (issue #175). The drift
guard (tests/unit/test_webassets_guard.py) pins every ``otto._webassets.ALL``
entry to at least one consumer here whose code reads its constant, imported
from ``otto._webassets.artifacts`` (the defining module, as otto's own code
spells it) or read as ``_webassets.<NAME>``.
"""

import importlib
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

#: (import path, attribute) for every module-global that points at a
#: registered build artifact. New artifacts add their consumer(s) here.
CONSUMERS: tuple[tuple[str, str], ...] = (
    ("otto.monitor.server", "_STATIC_DIR"),
    ("otto.coverage.renderer.spa_renderer", "STATIC_DIR"),
)


def neutralized(void: Path) -> Iterator[Path]:
    """Point every :data:`CONSUMERS` global below *void* for one test; yield *void*.

    The body of the root ``neutralized_webassets`` fixture, whose docstring
    says why the patch is a private ``MonkeyPatch`` and why *void* is one
    path per worker. *void* must not exist: afterwards, a test that left
    anything there is failed by name and what it left is removed, so the next
    test on the worker starts blind again.

    It runs around every unit test, so it takes a loaded consumer from
    ``sys.modules`` (``import_module`` takes the import lock even for one) and
    asks the filesystem once, with ``lexists``: a dangling link is something left
    there too (#1988: 24 µs a test down to 8).
    """
    patch = pytest.MonkeyPatch()
    for module_name, attr in CONSUMERS:
        module = sys.modules.get(module_name) or importlib.import_module(module_name)
        patch.setattr(module, attr, void / module_name.rpartition(".")[2])
    yield void
    patch.undo()
    if os.path.lexists(void):
        if void.is_dir() and not void.is_symlink():
            shutil.rmtree(void)
        else:
            void.unlink()
        pytest.fail(
            f"this test created {void}, the path every unit test's webasset consumers "
            "are pointed at because it does not exist. Write the test's bundle under "
            "tmp_path and point the consumer at it, as hermetic_monitor_dist and "
            "hermetic_covapp_bundle do.",
            pytrace=False,
        )
