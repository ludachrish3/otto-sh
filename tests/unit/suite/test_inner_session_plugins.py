"""``otto test``'s session loads otto's plugins and the ones a project names, no others (#2007).

pytest's plugin autoload imports every installed ``pytest11`` plugin into a
session, and reads every installed distribution's metadata to find them, on
every run. ``otto test``'s session switches it off: it loads the plugins otto
runs with, and an installed plugin only when the project's ``pytest_plugins``
setting names it. A run and a listing start their sessions one way, so both
are driven here with the same project.

The plugin is a real installed distribution, as pip would leave one: a
``dist-info`` directory with a ``pytest11`` entry point, on ``sys.path``.
"""

import sys
from pathlib import Path

import pytest

from otto.suite.run import RunOptions, run_tests, selected_tests

_MODULE = "otto_probe_pytest_plugin"
_ENTRY_POINT = "ottoprobe"

_NOT_LOADED = f"""\
import sys


def test_without_the_plugin(request):
    assert {_MODULE!r} not in sys.modules
    assert not request.config.pluginmanager.has_plugin({_ENTRY_POINT!r})
"""

_LOADED = """\
def test_with_the_plugin(probe):
    assert probe == "from the plugin"
"""


@pytest.fixture
def probe_plugin(tmp_path, monkeypatch) -> str:
    """Install a ``pytest11`` plugin whose module defines a ``probe`` fixture; return its name."""
    site = tmp_path / "site"
    dist = site / f"{_MODULE}-1.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {_MODULE}\nVersion: 1.0\n")
    (dist / "entry_points.txt").write_text(f"[pytest11]\n{_ENTRY_POINT} = {_MODULE}\n")
    (site / f"{_MODULE}.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef probe():\n    return 'from the plugin'\n"
    )
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.delitem(sys.modules, _MODULE, raising=False)
    return _ENTRY_POINT


def _run(names: list[str], output_dir: Path) -> int:
    return run_tests(names=names, output_dir=output_dir).exit_code


def _listing(names: list[str], _output_dir: Path) -> int:
    return selected_tests(names).exit_code


_ENTRIES = pytest.mark.parametrize("entry", [_run, _listing], ids=["run", "listing"])


@_ENTRIES
def test_an_installed_plugin_the_project_does_not_name_is_not_imported(
    entry, one_project, probe_plugin, tmp_path
):
    one_project(files={"tests/test_unnamed_plugin.py": _NOT_LOADED})
    assert entry(["test_without_the_plugin"], tmp_path / "out") == 0
    assert _MODULE not in sys.modules


@_ENTRIES
def test_an_installed_plugin_the_project_names_is_loaded(
    entry, one_project, probe_plugin, tmp_path
):
    one_project(
        files={"tests/test_named_plugin.py": _LOADED},
        extra=f'pytest_plugins = ["{probe_plugin}"]',
    )
    assert entry(["test_with_the_plugin"], tmp_path / "out") == 0
    assert _MODULE in sys.modules


def _runtime_plugins_once(random_order: bool) -> str:
    """A test file asserting otto's runtime plugins are each registered once, by entry point."""
    return f"""\
import asyncio


def test_runtime_plugins(request):
    plugins = request.config.pluginmanager
    assert plugins.has_plugin("asyncio")
    assert plugins.has_plugin("timeout")
    assert plugins.has_plugin("randomly") is {random_order}


async def test_async():
    await asyncio.sleep(0)
"""


@pytest.mark.parametrize(
    "entry",
    [
        "asyncio",
        "pytest_asyncio.plugin",
        "timeout",
        "pytest_timeout",
        "randomly",
        "pytest_randomly",
    ],
)
@pytest.mark.parametrize("random_order", [True, False], ids=["random", "no-random"])
def test_a_project_naming_one_of_otto_s_plugins_loads_it_once(
    entry, random_order, one_project, tmp_path
):
    """Named by its entry point or its module, otto's own plugin is one plugin (#2007).

    Its module spelling registered it under the module's name, then otto's
    ``-p <entry point>`` resolved to the same module, and pluggy refused the
    second name: every session of the project failed before collecting.
    Under ``--no-random``, otto's word stands: a project naming pytest-randomly
    does not shuffle the run.
    """
    one_project(
        files={"tests/test_runtime_plugins.py": _runtime_plugins_once(random_order)},
        extra=f'pytest_plugins = ["{entry}"]',
    )
    result = run_tests(
        names=["test_runtime_plugins", "test_async"],
        run_options=RunOptions(random_order=random_order),
        output_dir=tmp_path / "out",
    )
    assert result.exit_code == 0


@pytest.mark.parametrize("entry", ["pytest_asyncio.plugin", "pytest_timeout", "pytest_randomly"])
def test_a_listing_of_a_project_naming_one_of_otto_s_plugins_by_module_collects(entry, one_project):
    one_project(
        files={"tests/test_runtime_plugins.py": _runtime_plugins_once(False)},
        extra=f'pytest_plugins = ["{entry}"]',
    )
    listing = selected_tests(["test_runtime_plugins"])
    assert listing.exit_code == 0
    assert [t.name for t in listing.tests["sut"]] == ["test_runtime_plugins"]


def test_a_plugin_named_by_its_entry_point_and_its_module_loads_once(
    one_project, probe_plugin, tmp_path
):
    one_project(
        files={"tests/test_named_plugin.py": _LOADED},
        extra=f'pytest_plugins = ["{probe_plugin}", "{_MODULE}"]',
    )
    assert _run(["test_with_the_plugin"], tmp_path / "out") == 0
