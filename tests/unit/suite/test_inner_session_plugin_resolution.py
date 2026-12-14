"""How ``otto test`` resolves a project's ``pytest_plugins`` before its sessions (#2007).

Every entry is resolved once, before any session starts, without running
any of the project's code: an entry that names nothing installed is a
settings error then. Importing a plugin, and every package above it, is the
session's own work, inside the guards every test file and conftest loads
under; a plugin that fails there is reported naming the project, the key
and the entry.

The plugins here are real files on ``sys.path`` and real distributions, as
pip would leave them: a ``dist-info`` directory with a ``pytest11`` entry
point.
"""

import os
import sys
from pathlib import Path

import pytest

from otto.suite.run import PytestPluginsError, run_tests

_PASSES = "def test_passes():\n    pass\n"


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def site(tmp_path, monkeypatch) -> Path:
    """A directory on ``sys.path`` (first), for the modules and distributions a test installs."""
    path = tmp_path / "site"
    path.mkdir()
    monkeypatch.syspath_prepend(str(path))
    return path


def _run(tmp_path: Path) -> int:
    return run_tests(all_tests=True, output_dir=tmp_path / "out").exit_code


# ── resolving runs none of the project's code ────────────────────────────────


def test_a_missing_leaf_runs_none_of_its_parent_package(one_project, tmp_path, monkeypatch):
    """The package above a plugin is not imported to look for the plugin.

    Importing it ran project code outside the guards a session imports
    project code under, and wrote its bytecode into the project.
    """
    sut = one_project(
        files={
            "tests/test_passes.py": _PASSES,
            "pylib/pck/__init__.py": (
                "from pathlib import Path\n\nPath(__file__).with_name('ran').touch()\n"
            ),
        },
        extra='libs = ["pylib"]\npytest_plugins = ["pck.missing"]',
    )
    monkeypatch.syspath_prepend(str(sut / "pylib"))
    with pytest.raises(PytestPluginsError, match=r"'pck\.missing'"):
        _run(tmp_path)
    assert not (sut / "pylib" / "pck" / "ran").exists()
    assert not list(sut.rglob("__pycache__"))


def test_a_parent_package_that_registers_is_refused_as_its_plugin_would_be(
    one_project, tmp_path, monkeypatch
):
    """The package above a plugin is imported where a test file is: its registration is refused."""
    from otto.registry import RegistrationRefused

    sut = one_project(
        files={
            "tests/test_passes.py": _PASSES,
            "pylib/pck/__init__.py": (
                "from dataclasses import dataclass\n\n"
                "from otto.params import register_options\n\n\n"
                "@dataclass\nclass PckOptions:\n    level: int = 0\n\n\n"
                "register_options(PckOptions, verbs=['test'])\n"
            ),
            "pylib/pck/plug.py": "",
        },
        extra='libs = ["pylib"]\npytest_plugins = ["pck.plug"]',
    )
    monkeypatch.syspath_prepend(str(sut / "pylib"))
    with pytest.raises(RegistrationRefused):
        _run(tmp_path)


def test_a_plugin_installed_after_a_miss_is_found_by_the_next_run(one_project, site, tmp_path):
    """A module written after a lookup missed it is found, though its directory's mtime held.

    The finder caches a directory's listing keyed on its mtime, which a fast
    write can leave unchanged.
    """
    one_project(
        files={"tests/test_late.py": "def test_late(late):\n    assert late == 1\n"},
        extra='pytest_plugins = ["otto_late_plugin"]',
    )
    with pytest.raises(PytestPluginsError, match="'otto_late_plugin'"):
        _run(tmp_path)
    before = site.stat()
    (site / "otto_late_plugin.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef late():\n    return 1\n"
    )
    os.utime(site, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert _run(tmp_path) == 0
    sys.modules.pop("otto_late_plugin", None)
