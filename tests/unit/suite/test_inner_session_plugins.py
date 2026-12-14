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

from otto.suite.run import PytestPluginsError, RunOptions, run_tests, selected_tests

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


def _install_plugin(site: Path, monkeypatch, module: str, entry_point: str, fixture: str) -> None:
    """Install, under *site*, a ``pytest11`` plugin whose module defines *fixture*."""
    dist = site / f"{module}-1.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {module}\nVersion: 1.0\n")
    (dist / "entry_points.txt").write_text(f"[pytest11]\n{entry_point} = {module}\n")
    (site / f"{module}.py").write_text(
        f"import pytest\n\n\n@pytest.fixture\ndef {fixture}():\n    return 'from the plugin'\n"
    )
    monkeypatch.delitem(sys.modules, module, raising=False)


@pytest.fixture
def probe_plugin(tmp_path, monkeypatch) -> str:
    """Install a ``pytest11`` plugin whose module defines a ``probe`` fixture; return its name."""
    site = tmp_path / "site"
    _install_plugin(site, monkeypatch, _MODULE, _ENTRY_POINT, "probe")
    monkeypatch.syspath_prepend(str(site))
    return _ENTRY_POINT


def _run(names: list[str], output_dir: Path) -> int:
    return run_tests(names=names, output_dir=output_dir).exit_code


def _listing(names: list[str], _output_dir: Path) -> int:
    return selected_tests(names).exit_code


def _refresh(_names: list[str], _output_dir: Path) -> int:
    """Seed every project's test-names table, as TAB completion's collect child does."""
    from otto.bootstrap import get_projects
    from otto.suite.run import _refresh_tables

    return 0 if all(table is not None for table in _refresh_tables(get_projects())) else 1


_ENTRIES = pytest.mark.parametrize(
    "entry", [_run, _listing, _refresh], ids=["run", "listing", "refresh"]
)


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


def test_two_projects_in_one_run_each_load_their_own_plugins(two_projects, tmp_path, monkeypatch):
    """Each project's session holds the plugins it names, and not the other project's."""
    site = tmp_path / "site"
    _install_plugin(site, monkeypatch, "otto_probe_a", "probe_a", "probe_a")
    _install_plugin(site, monkeypatch, "otto_probe_b", "probe_b", "probe_b")
    monkeypatch.syspath_prepend(str(site))
    test = """\
import sys

import pytest


def test_{own}(request, probe_{own}):
    assert probe_{own} == "from the plugin"
    plugins = request.config.pluginmanager
    assert not plugins.has_plugin("probe_{other}")
    assert not plugins.has_plugin("otto_probe_{other}")
    other = sys.modules.get("otto_probe_{other}")
    assert other is None or not plugins.is_registered(other)
    with pytest.raises(pytest.FixtureLookupError):
        request.getfixturevalue("probe_{other}")
"""
    two_projects(
        a={"tests/test_a.py": test.format(own="a", other="b")},
        b={"tests/test_b.py": test.format(own="b", other="a")},
        a_extra='pytest_plugins = ["probe_a"]',
        b_extra='pytest_plugins = ["otto_probe_b"]',
    )
    result = run_tests(all_tests=True, output_dir=tmp_path / "out")
    assert result.exit_code == 0
    assert len(result.junit_paths) == 2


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


# ── a plugin that is not installed ───────────────────────────────────────────

_PASSES = "def test_passes():\n    pass\n"


@pytest.fixture
def sessions(monkeypatch) -> list[str]:
    """The project of every pytest session started, by name."""
    import otto.suite.run as run_module

    seen: list[str] = []
    real = run_module._run_pytest_session

    def spy(project, *args, **kwargs):
        seen.append(project.name)
        return real(project, *args, **kwargs)

    monkeypatch.setattr(run_module, "_run_pytest_session", spy)
    return seen


@_ENTRIES
def test_a_plugin_that_is_not_installed_is_a_settings_error_before_any_session(
    entry, one_project, sessions, tmp_path
):
    one_project(files={"tests/test_passes.py": _PASSES}, extra='pytest_plugins = ["pytest_mok"]')
    with pytest.raises(PytestPluginsError) as raised:
        entry(["test_passes"], tmp_path / "out")
    message = str(raised.value)
    assert "project 'sut'" in message
    assert "pytest_plugins" in message
    assert "'pytest_mok'" in message
    assert sessions == []


@_ENTRIES
def test_one_project_s_missing_plugin_stops_the_run_before_any_project_s_session(
    entry, two_projects, sessions, tmp_path
):
    """A run of several projects is not aborted partway: none of them starts."""
    two_projects(
        a={"tests/test_a.py": _PASSES},
        b={"tests/test_b.py": _PASSES},
        b_extra='pytest_plugins = ["pytest_mok"]',
    )
    with pytest.raises(PytestPluginsError, match="project 'project_b'"):
        entry(["test_passes"], tmp_path / "out")
    assert sessions == []


def test_every_missing_plugin_of_every_project_is_named_at_once(
    two_projects, probe_plugin, tmp_path
):
    """Only the missing entries are named: an installed one beside them is not.

    The installed one is the test's own plugin, so no other distribution need be.
    """
    two_projects(
        a={"tests/test_a.py": _PASSES},
        b={"tests/test_b.py": _PASSES},
        a_extra='pytest_plugins = ["pytest_mok"]',
        b_extra=f'pytest_plugins = ["{probe_plugin}", "pytest_mokk"]',
    )
    with pytest.raises(PytestPluginsError) as raised:
        _run(["test_passes"], tmp_path / "out")
    message = str(raised.value)
    assert "project 'project_a'" in message
    assert "'pytest_mok'" in message
    assert "project 'project_b'" in message
    assert "'pytest_mokk'" in message
    assert repr(probe_plugin) not in message


def test_the_completion_child_stamps_the_missing_plugin_as_its_reason(
    one_project, sessions, tmp_path, monkeypatch
):
    """TAB completion's collect child fails naming the project and the key, not silently."""
    from otto.bootstrap import get_projects
    from otto.config import collected_tests as tr
    from otto.config import completion_cache as cc
    from otto.suite.run import _refresh_tables

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    one_project(files={"tests/test_passes.py": _PASSES}, extra='pytest_plugins = ["pytest_mok"]')

    assert tr.collect_child_main(get_projects, _refresh_tables) == 1
    reason = (cc._cache_path().parent / cc.COLLECT_COOLDOWN_FILENAME).read_text()
    assert "project 'sut'" in reason
    assert "pytest_plugins" in reason
    assert "'pytest_mok'" in reason
    assert sessions == []


# ── the plugins otto keeps out ───────────────────────────────────────────────


@pytest.mark.parametrize("random_order", [True, False])
def test_the_session_blocks_every_name_of_the_plugins_a_project_may_not_name(random_order):
    """The session's ``-p no:`` blocks are the kept-out plugins' names, every one of them."""
    from otto.models.settings import NEVER_LOADED_PYTEST_PLUGINS
    from otto.suite.run import _ORDER_PLUGIN, _session_plugin_args

    args = _session_plugin_args([], random_order=random_order)
    blocked = {a.removeprefix("no:") for a in args if a.startswith("no:")} - {_ORDER_PLUGIN}
    assert blocked == {name for p in NEVER_LOADED_PYTEST_PLUGINS for name in p.names}
