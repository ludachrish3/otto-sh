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


# ── a plugin that is there but fails to load ─────────────────────────────────


@pytest.mark.parametrize(
    ("files", "cause"),
    [
        ({"pck/__init__.py": "raise RuntimeError('parent broke')\n"}, RuntimeError),
        ({"pck/__init__.py": "import otto_no_such_dependency\n"}, ImportError),
        ({"pck/__init__.py": "raise ValueError('parent refused')\n"}, ValueError),
        ({"pck/plug.py": "import otto_no_such_dependency\n"}, ImportError),
        ({"pck/plug.py": "raise RuntimeError('plugin broke')\n"}, RuntimeError),
    ],
    ids=[
        "parent-raises",
        "parent-lacks-a-dependency",
        "parent-value-error",
        "plugin-lacks-a-dependency",
        "plugin-raises",
    ],
)
def test_a_plugin_that_fails_to_load_is_reported_with_its_project_and_cause(
    files, cause, one_project, site, tmp_path
):
    """Not "not installed", and not a bare traceback: the entry, the project, and why."""
    _write(site, {"pck/__init__.py": "", "pck/plug.py": "", **files})
    one_project(files={"tests/test_passes.py": _PASSES}, extra='pytest_plugins = ["pck.plug"]')
    with pytest.raises(PytestPluginsError) as raised:
        _run(tmp_path)
    message = str(raised.value)
    assert "project 'sut'" in message
    assert "pytest_plugins" in message
    assert "'pck.plug'" in message
    assert "failed to load" in message
    assert "not an installed" not in message
    chain = []
    error: BaseException | None = raised.value
    while error is not None:
        chain.append(error)
        error = error.__cause__
    assert any(isinstance(e, cause) for e in chain[1:])


def test_what_this_process_has_imported_does_not_change_what_is_installed(
    one_project, tmp_path, monkeypatch
):
    """A module only in ``sys.modules`` is not installed: the answer is the same in every process.

    An embedding program may put a module there with no spec and no file.
    Counting it would make the same settings valid in one process and an
    error in the next (docs/contributing.md, "Never branch on import state").
    """
    import types

    module = types.ModuleType("otto_embedded_plugin")
    module.__spec__ = None
    monkeypatch.setitem(sys.modules, "otto_embedded_plugin", module)
    one_project(
        files={"tests/test_passes.py": _PASSES},
        extra='pytest_plugins = ["otto_embedded_plugin"]',
    )
    with pytest.raises(PytestPluginsError, match="not an installed pytest plugin"):
        _run(tmp_path)


# ── entry points resolve as pluggy resolves them ─────────────────────────────


def _fixture_module(name: str) -> str:
    """A plugin module defining fixture *name*, returning its own name."""
    return f"import pytest\n\n\n@pytest.fixture\ndef {name}():\n    return {name!r}\n"


def _distribution(site: Path, dist: str, entry_points: dict[str, str], files: dict[str, str]):
    """Install distribution *dist* under *site*: ``pytest11`` *entry_points*, and *files*."""
    info = site / f"{dist}-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist}\nVersion: 1.0\n")
    lines = "".join(f"{name} = {target}\n" for name, target in entry_points.items())
    (info / "entry_points.txt").write_text(f"[pytest11]\n{lines}")
    _write(site, files)


@pytest.fixture
def two_sites(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """Two directories on ``sys.path``, the first ahead of the second."""
    first, second = tmp_path / "site1", tmp_path / "site2"
    first.mkdir()
    second.mkdir()
    monkeypatch.syspath_prepend(str(second))
    monkeypatch.syspath_prepend(str(first))
    return first, second


@pytest.fixture
def dupes(two_sites) -> None:
    """Two distributions with an entry point ``dupe`` each: the first on the path wins (pluggy)."""
    first, second = two_sites
    _distribution(
        first, "dupe_one", {"dupe": "firstplug"}, {"firstplug.py": _fixture_module("first")}
    )
    _distribution(
        second, "dupe_two", {"dupe": "secondplug"}, {"secondplug.py": _fixture_module("second")}
    )


def test_an_entry_point_and_the_module_it_loads_are_one_plugin_however_installed(
    dupes, one_project, tmp_path
):
    """``dupe`` loads the first distribution's ``firstplug``: ``firstplug`` is the same plugin."""
    one_project(
        files={"tests/test_d.py": "def test_d(first):\n    assert first == 'first'\n"},
        extra='pytest_plugins = ["dupe", "firstplug"]',
    )
    assert _run(tmp_path) == 0


def test_the_module_a_shadowed_entry_point_names_is_a_plugin_of_its_own(
    dupes, one_project, tmp_path
):
    """The second ``dupe`` never loads, so ``secondplug`` is not the plugin ``dupe`` names."""
    one_project(
        files={
            "tests/test_d.py": (
                "def test_d(first, second):\n    assert (first, second) == ('first', 'second')\n"
            )
        },
        extra='pytest_plugins = ["dupe", "secondplug"]',
    )
    assert _run(tmp_path) == 0


def test_two_entry_points_into_one_module_are_two_plugins(site, one_project, tmp_path):
    """``bundle:one`` and ``bundle:two`` are two objects; ``pytest -p one -p two`` loads both."""
    bundle = (
        "import pytest\n\n\n"
        "class One:\n    @pytest.fixture\n    def one_fixture(self):\n        return 1\n\n\n"
        "class Two:\n    @pytest.fixture\n    def two_fixture(self):\n        return 2\n\n\n"
        "one = One()\ntwo = Two()\n"
    )
    _distribution(site, "bundle", {"one": "bundle:one", "two": "bundle:two"}, {"bundle.py": bundle})
    one_project(
        files={
            "tests/test_b.py": (
                "def test_b(one_fixture, two_fixture):\n    assert one_fixture + two_fixture == 3\n"
            )
        },
        extra='pytest_plugins = ["one", "two"]',
    )
    assert _run(tmp_path) == 0


def test_an_entry_point_of_a_second_distribution_of_one_name_is_found(
    two_sites, one_project, tmp_path
):
    """Two distributions whose names normalise alike, on two path entries: pytest loads both."""
    first, second = two_sites
    _distribution(
        first, "Otto_Twin", {"twin_a": "twin_a_mod"}, {"twin_a_mod.py": _fixture_module("twin_a")}
    )
    _distribution(
        second, "otto_twin", {"twin_b": "twin_b_mod"}, {"twin_b_mod.py": _fixture_module("twin_b")}
    )
    one_project(
        files={"tests/test_t.py": "def test_t(twin_b):\n    assert twin_b == 'twin_b'\n"},
        extra='pytest_plugins = ["twin_b"]',
    )
    assert _run(tmp_path) == 0


# ── a plugin loaded by entry point, named again by its module ────────────────


@pytest.mark.parametrize(
    "dependency", ["pytest_timeout", "pytest_asyncio.plugin", "pytest_randomly"]
)
@pytest.mark.parametrize("random_order", [True, False], ids=["random", "no-random"])
def test_a_project_plugin_may_declare_one_of_otto_s_plugins_by_module(
    dependency, random_order, one_project, site, tmp_path
):
    """A plugin's ``pytest_plugins`` naming one otto loads by entry point loads nothing twice."""
    from otto.suite.run import RunOptions

    _write(site, {"otto_dep_plugin.py": f"pytest_plugins = [{dependency!r}]\n"})
    one_project(
        files={"tests/test_passes.py": _PASSES},
        extra='pytest_plugins = ["otto_dep_plugin"]',
    )
    result = run_tests(
        all_tests=True,
        run_options=RunOptions(random_order=random_order),
        output_dir=tmp_path / "out",
    )
    assert result.exit_code == 0


def test_a_plugin_the_project_names_by_entry_point_may_be_named_by_module_elsewhere(
    one_project, tmp_path, monkeypatch
):
    """``pytest_plugins = ["anyio"]`` and ``PYTEST_PLUGINS=anyio.pytest_plugin`` are one plugin."""
    monkeypatch.setenv("PYTEST_PLUGINS", "anyio.pytest_plugin")
    one_project(
        files={
            "tests/test_a.py": (
                "def test_a(request):\n"
                "    assert request.config.pluginmanager.has_plugin('anyio')\n"
            )
        },
        extra='pytest_plugins = ["anyio"]',
    )
    assert _run(tmp_path) == 0


# ── a kept-out plugin under another entry point's name ───────────────────────


@pytest.mark.parametrize("target", ["pytest_cov.plugin", "tach.pytest_plugin"])
def test_an_entry_point_that_loads_a_kept_out_plugin_is_refused(
    target, site, one_project, tmp_path
):
    """An alias of tach's or pytest-cov's plugin is refused before the session imports it.

    ``tach`` here is a stand-in written under the test's own path entry:
    tach's native extension must never load in a test process (#193).
    """
    assert "tach" not in sys.modules
    _distribution(
        site,
        "kept_out_aliases",
        {"keptalias": target},
        {"tach/__init__.py": "", "tach/pytest_plugin.py": ""},
    )
    one_project(files={"tests/test_passes.py": _PASSES}, extra='pytest_plugins = ["keptalias"]')
    with pytest.raises(PytestPluginsError, match="never loads") as raised:
        _run(tmp_path)
    assert "'keptalias'" in str(raised.value)
    assert "tach" not in sys.modules
