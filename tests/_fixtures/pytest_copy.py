"""A copy of the running pytest's code under the same version, its rewriter changed or not.

pytest names the bytecode of a module it rewrote for its version
(``<stem>.<tag>-pytest-<version>.pyc``) and validates it by the test source's
time and size alone. A pytest whose rewriter changed under the same version
(patched in place, built from another commit) therefore finds the bytecode
the one before it wrote and serves it. A copy made here stands in for such a
pytest: put the returned directory on ``PYTHONPATH`` and an interpreter imports
the copy's packages in place of the installed ones, while the installed
distribution's metadata (its version, its entry points) stays where it is.
"""

import importlib.util
import shutil
from pathlib import Path

from scripts.source_mtimes import REWRITER_PACKAGES

ADDED_TEST = "test_added_by_another_rewriter"
"""The failing test the changed rewriter adds to every module it rewrites."""

_CHANGE = f"""

_rewrite_asserts_as_installed = rewrite_asserts


def rewrite_asserts(mod, *args, **kwargs):
    _rewrite_asserts_as_installed(mod, *args, **kwargs)
    mod.body.extend(ast.parse("def {ADDED_TEST}():\\n    raise AssertionError('new')\\n").body)
"""
"""Appended to ``_pytest/assertion/rewrite.py``: the module calls ``rewrite_asserts`` by
its global name, so the rewriter now adds :data:`ADDED_TEST` to what it emits."""


def pytest_copy(dest: Path, *, rewriter_changed: bool = False) -> Path:
    """Copy the pytest this interpreter imports into *dest*; *dest*, for ``PYTHONPATH``.

    With *rewriter_changed*, every module the copy rewrites carries one more
    test, which fails: a run that passes under the copy ran bytecode the
    installed pytest rewrote.
    """
    for package in REWRITER_PACKAGES:
        spec = importlib.util.find_spec(package)
        assert spec is not None, f"no {package} to copy"
        assert spec.submodule_search_locations, f"{package} is not a package"
        [location] = spec.submodule_search_locations
        shutil.copytree(location, dest / package, ignore=shutil.ignore_patterns("__pycache__"))
    if rewriter_changed:
        rewrite = dest / "_pytest" / "assertion" / "rewrite.py"
        source = rewrite.read_text()
        moved = "pytest's rewriter is no longer where this copy changes it"
        assert "\nimport ast\n" in source, moved
        assert "\ndef rewrite_asserts(" in source, moved
        rewrite.write_text(source + _CHANGE)
    return dest
