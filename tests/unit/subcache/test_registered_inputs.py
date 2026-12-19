"""What the ``registered`` sub-cache is built from: every file the init modules loaded (#2160).

The names an init module registers can come from any module it imports, not
only from its own package tree under ``libs``: a ``PYTHONPATH`` directory, an
editable plugin's source. Each loaded module file outside the standard library
and site-packages is an input, and so is each loaded package's directory and
each ``libs`` directory, where a module that appears would be found; installed
plugins are covered by the site-packages directories' own stats.
"""

import contextlib
import importlib
import os
import site
import sys
import time
import types
from pathlib import Path

import pytest

from otto import bootstrap as bs
from otto.cli import expose
from otto.cli.main import _completion_collectors
from otto.config import project as config_project
from otto.config.collected_tests import loaded_module_files, site_packages_dirs, tracked_dependency
from otto.config.completion_tree import stat_triple
from otto.config.refresher import BuildContext, check_and_build
from otto.config.subcache_builders import build_registered, registered_input_paths
from otto.subcache import moved_input, read_record, record_path
from tests._fixtures.declared_lists import BOARD_LIST
from tests._fixtures.project_scaffold import make_project

_HELPERS = '''
from otto.instructions import instruction


@instruction("{name}-first")
async def first() -> None:
    """The instruction the helpers module registered at first."""
'''

_SECOND = '''

@instruction("{name}-second")
async def second() -> None:
    """The instruction added later, in the same helpers module."""
'''


@contextlib.contextmanager
def _workspace(mp: pytest.MonkeyPatch, ottopath: str, home: Path):
    """``OTTOPATH`` and ``OTTO_HOME`` set, and no bootstrap state in or out."""
    mp.setenv("OTTOPATH", ottopath)
    mp.setenv("OTTO_HOME", str(home))
    mp.delenv("OTTO_LAB", raising=False)
    mp.setattr(expose, "_discovered_host_classes", None)
    bs._reset()
    try:
        yield
    finally:
        bs._reset()


_SETTLED_AGO_NS = 10 * 10**9
"""How long before a test's first build its fixture files are dated: well before any bootstrap."""


def _settle(root: Path) -> None:
    """Date every file and directory under *root* as written well before the first build.

    A file written in the same clock tick as a bootstrap begins is stored as
    unknown (decision 11), and its next check rebuilds whatever moved; a test
    that asserts what a check finds starts from files no bootstrap overlaps.
    """
    then = time.time_ns() - _SETTLED_AGO_NS
    for path in [root, *root.rglob("*")]:
        os.utime(path, ns=(then, then))


@pytest.fixture
def no_bytecode(monkeypatch):
    """No ``__pycache__`` written into a package directory during a bootstrap.

    Writing the first one moves the directory during the bootstrap, so the
    first build stores it as unknown and its next check rebuilds once; these
    tests assert what one edit rebuilds, so they start without that.
    """
    monkeypatch.setattr(sys, "dont_write_bytecode", True)


class _Refreshers:
    """Each new refresher, in this process, as a fresh process would start it.

    A refresher is a process of its own: nothing the bootstrap imported is
    loaded yet and no init module's name is registered, so it reads each
    module's file as it stands. The registries and modules are restored to
    their state when this was made, as the per-test guard does
    (``tests/conftest.py``), and every module from *under* is unloaded.
    """

    def __init__(self, under: Path) -> None:
        from tests.conftest import _snapshot_tables

        self.under = str(under)
        self.snapshots, self.modules = _snapshot_tables(), frozenset(sys.modules)

    def new(self) -> BuildContext:
        from tests.conftest import _restore_tables

        _restore_tables(self.snapshots, self.modules)
        for name, module in list(sys.modules.items()):
            if (getattr(module, "__file__", None) or "").startswith(self.under):
                del sys.modules[name]
        importlib.invalidate_caches()
        bs._reset()
        return BuildContext(bs.bootstrap, _completion_collectors)

    def outcome(self, directory: Path, now: float) -> str:
        """Check and build ``registered`` in *directory* as a new refresher at *now*."""
        return check_and_build(directory, "registered", self.new(), now)


def _instructions(directory: Path) -> list[str]:
    record = read_record(record_path(str(directory), "registered"))
    assert record is not None
    assert not record.retry, record.reason
    return [row["name"] for row in record.payload["instructions"]]


def test_an_edit_to_a_module_init_imports_from_outside_its_package_reaches_tab_after_one_check(
    tmp_path, monkeypatch, purge_tmp_imports, no_bytecode
):
    """The #2160 reproduction: the helpers live on ``PYTHONPATH``, beside no ``libs`` entry."""
    name = f"reg{abs(hash(str(tmp_path))) % 10**8}"
    helpers = tmp_path / "shared" / f"{name}_helpers.py"
    helpers.parent.mkdir()
    helpers.write_text(_HELPERS.format(name=name))
    monkeypatch.syspath_prepend(str(helpers.parent))
    project = make_project(
        tmp_path / name,
        name=name,
        extra=f'libs = ["pylib"]\ninit = ["{name}_init"]\n',
        files={f"pylib/{name}_init.py": f"import {name}_helpers  # noqa: F401\n"},
    )
    _settle(tmp_path)
    directory = tmp_path / "schema"
    refreshers = _Refreshers(tmp_path)
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        now = time.time()
        assert refreshers.outcome(directory, now) == "rebuilt"
        assert f"{name}-second" not in _instructions(directory)
        assert refreshers.outcome(directory, now + 61) == "fresh", "nothing moved yet"

        helpers.write_text(helpers.read_text() + _SECOND.format(name=name))
        assert refreshers.outcome(directory, now + 122) == "rebuilt"
    assert {f"{name}-first", f"{name}-second"} <= set(_instructions(directory))


_DISCOVERING_INIT = """
import importlib
import pkgutil

for _found in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{_found.name}")
"""

_ONE_INSTRUCTION = '''
from otto.instructions import instruction


@instruction("{instruction}")
async def {function}() -> None:
    """An instruction a module registers when imported."""
'''


def test_a_module_added_to_an_init_package_that_imports_its_modules_reaches_tab_after_one_check(
    tmp_path, monkeypatch, purge_tmp_imports, no_bytecode
):
    """An init package that imports every module in it: a new one appears in its directory."""
    name = f"disc{abs(hash(str(tmp_path))) % 10**8}"
    package = f"pylib/{name}_init"
    project = make_project(
        tmp_path / name,
        name=name,
        extra=f'libs = ["pylib"]\ninit = ["{name}_init"]\n',
        files={
            f"{package}/__init__.py": _DISCOVERING_INIT,
            f"{package}/first.py": _ONE_INSTRUCTION.format(
                instruction=f"{name}-first", function="first"
            ),
        },
    )
    _settle(tmp_path)
    directory = tmp_path / "schema"
    refreshers = _Refreshers(tmp_path)
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        now = time.time()
        assert refreshers.outcome(directory, now) == "rebuilt"
        assert f"{name}-first" in _instructions(directory)
        assert refreshers.outcome(directory, now + 61) == "fresh", "nothing moved yet"

        (project / package / "second.py").write_text(
            _ONE_INSTRUCTION.format(instruction=f"{name}-second", function="second")
        )
        assert refreshers.outcome(directory, now + 122) == "rebuilt"
    assert {f"{name}-first", f"{name}-second"} <= set(_instructions(directory))


def test_an_optional_module_created_in_libs_reaches_tab_after_one_check(
    tmp_path, monkeypatch, purge_tmp_imports, no_bytecode
):
    """An init module that tolerates its own failed import: the module appears in ``libs``."""
    name = f"opt{abs(hash(str(tmp_path))) % 10**8}"
    optional = f"{name}_optional"
    project = make_project(
        tmp_path / name,
        name=name,
        extra=f'libs = ["pylib"]\ninit = ["{name}_init"]\n',
        files={
            f"pylib/{name}_init.py": (
                f"try:\n    import {optional}  # noqa: F401\nexcept ImportError:\n    pass\n"
            )
        },
    )
    _settle(tmp_path)
    directory = tmp_path / "schema"
    refreshers = _Refreshers(tmp_path)
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        now = time.time()
        assert refreshers.outcome(directory, now) == "rebuilt"
        assert f"{name}-optional" not in _instructions(directory)
        assert refreshers.outcome(directory, now + 61) == "fresh", "nothing moved yet"

        (project / "pylib" / f"{optional}.py").write_text(
            _ONE_INSTRUCTION.format(instruction=f"{name}-optional", function="optional")
        )
        assert refreshers.outcome(directory, now + 122) == "rebuilt"
    assert f"{name}-optional" in _instructions(directory)


def test_an_editable_plugin_file_is_an_input(tmp_path, monkeypatch, purge_tmp_imports):
    """An editable plugin: a ``.pth`` file names its source directory, outside site-packages."""
    name = f"editable{abs(hash(str(tmp_path))) % 10**8}"
    source = tmp_path / "src" / name / "__init__.py"
    source.parent.mkdir(parents=True)
    source.write_text("REGISTERED = True\n")
    venv_site = tmp_path / "venv" / "lib" / "site-packages"
    venv_site.mkdir(parents=True)
    (venv_site / f"__editable__.{name}.pth").write_text(f"{tmp_path / 'src'}\n")
    monkeypatch.setattr(sys, "path", list(sys.path))
    site.addsitedir(str(venv_site))
    __import__(name)

    assert source in registered_input_paths([])


def test_site_packages_modules_are_covered_by_their_directory(monkeypatch):
    """No file under a site-packages directory is an input; each directory itself is."""
    sites = site_packages_dirs()
    assert sites, "otto and pytest are installed somewhere"
    installed = types.ModuleType("zz_installed_plugin")
    installed.__file__ = str(sites[0] / "zz_installed_plugin" / "__init__.py")
    monkeypatch.setitem(sys.modules, "zz_installed_plugin", installed)

    paths = registered_input_paths([])

    assert Path(installed.__file__) not in paths
    under_a_site = [p for p in paths if any(p.is_relative_to(site) and p != site for site in sites)]
    assert not under_a_site
    assert set(sites) <= set(paths)


def test_a_plugin_from_another_site_is_covered_by_that_sites_directory(tmp_path, monkeypatch):
    """A site holding neither otto nor pytest (a user site, a system site a venv sees): its
    plugin gets no stat of its own, so its directory must be an input (#2171)."""
    other = tmp_path / "user" / "lib" / "site-packages"
    plugin = other / "zz_user_plugin.py"
    plugin.parent.mkdir(parents=True)
    plugin.write_text("X = 1\n")
    module = types.ModuleType("zz_user_plugin")
    module.__file__ = str(plugin)
    monkeypatch.setitem(sys.modules, "zz_user_plugin", module)
    assert other not in site_packages_dirs(), "neither otto's nor pytest's site"

    paths = registered_input_paths([])

    assert plugin not in paths
    assert other in paths


def test_what_decides_whether_a_project_loads_is_an_input(tmp_path, monkeypatch):
    """A declared list that fails to load drops its project, and every name its init registers."""
    project = make_project(tmp_path / "listed", name="listed")
    products = project / ".otto" / "products.jsonnet"
    products.write_text(BOARD_LIST)
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        projects = config_project.discover().projects
        assert [p.root for p in projects] == [project]
        paths = registered_input_paths(projects)
    assert {project / ".otto" / "settings.toml", project / ".otto", products} <= set(paths)


def test_a_file_modified_during_the_bootstrap_is_stored_as_unknown(tmp_path, monkeypatch):
    """Decision 11: a loaded file whose mtime is not before the bootstrap's start is unknown."""
    project = make_project(tmp_path / "p", name="p")
    before = tmp_path / "zz_before.py"
    during = tmp_path / "zz_during.py"
    for path in (before, during):
        path.write_text("X = 1\n")
        module = types.ModuleType(path.stem)
        module.__file__ = str(path)
        monkeypatch.setitem(sys.modules, path.stem, module)
    _settle(tmp_path)
    started = time.time_ns()
    os.utime(during, ns=(started, started))
    with _workspace(monkeypatch, str(project), tmp_path / "home"):
        projects = config_project.discover().projects
        ctx = BuildContext.ready(
            projects, [], _completion_collectors(projects), bootstrap_started_ns=started
        )
        built = build_registered(ctx)

    assert [str(during), None, None] in built.inputs
    ours = [t for t in built.inputs if Path(t[0]).is_relative_to(tmp_path) and t[0] != str(during)]
    assert ours, "the project's files and the other module are inputs too"
    assert all(t == stat_triple(Path(t[0])) and t[1] is not None for t in ours), ours
    assert moved_input(built.inputs) == f"{during} appeared", "the next check rebuilds"


def test_a_file_written_once_the_bootstrap_began_is_never_dated_before_it(tmp_path):
    """The bootstrap's start is read on the clock file times are stamped from.

    Linux stamps a file from a coarse clock that lags the fine one by up to a
    tick, so a start read from the fine clock would date a file written just
    after it as written before: a stat the bootstrap may not have loaded,
    stored as if it had.
    """
    written = tmp_path / "written.py"

    def load():
        written.write_text(str(time.time_ns()))
        return types.SimpleNamespace(projects=[], errors=[])

    for _ in range(200):
        ctx = BuildContext(load, lambda _projects: None)
        assert ctx.projects == []
        assert written.stat().st_mtime_ns >= ctx.bootstrap_started_ns


def test_an_input_edited_after_the_run_began_is_stored_unknown_however_early_discovery_ran(
    tmp_path, monkeypatch
):
    """The observation begins when the run does, not when the bootstrap does: a table check
    may run discovery (memoized for the run) first, and an edit between that and the
    bootstrap must never be stored as the state the records were built from (#2171)."""
    from otto.config import refresher

    began = 1_800_000_000_000_000_000
    monkeypatch.setattr(refresher, "file_clock_ns", lambda: began)
    read = tmp_path / "read_by_discovery.toml"
    read.write_text("[project]\n")
    os.utime(read, ns=(began - 10**9, began - 10**9))  # read by the run's discovery
    ctx = BuildContext(
        lambda: types.SimpleNamespace(projects=[], errors=[]),
        lambda _projects: None,
        lambda: [str(read)],
    )
    read.write_text("[project]\nname = 'edited'\n")  # after discovery, before the build
    os.utime(read, ns=(began + 10**9, began + 10**9))

    assert ctx.projects == []

    assert ctx.observed[str(read)] == [str(read), None, None]
    assert moved_input([ctx.observed[str(read)]]) == f"{read} appeared"


_TODAYS_ANSWERS = {
    "stdlib": False,
    "stdlib .pyc": False,
    "site-packages": False,
    "dist-packages": False,
    "project libs": True,
    "PYTHONPATH": True,
    ".pyc-only": True,
}
"""``tracked_dependency``'s answers before ``registered`` came to share it, written down."""


def _sample() -> dict[str, str]:
    stdlib = Path(os.__file__).parent
    return {
        "stdlib": str(stdlib / "json" / "__init__.py"),
        "stdlib .pyc": str(stdlib / "__pycache__" / "os.cpython-310.pyc"),
        "site-packages": "/venv/lib/python3.12/site-packages/typer/main.py",
        "dist-packages": "/usr/lib/python3/dist-packages/yaml/__init__.py",
        "project libs": "/work/proj/pylib/proj_init/__init__.py",
        "PYTHONPATH": "/opt/shared/helpers.py",
        ".pyc-only": "/opt/shared/sourceless.pyc",
    }


def test_the_tracked_file_rule_keeps_todays_answers():
    sample = _sample()
    assert {kind: tracked_dependency(path) for kind, path in sample.items()} == _TODAYS_ANSWERS
    modules = {kind: types.ModuleType(kind) for kind in sample}
    for kind, module in modules.items():
        module.__file__ = sample[kind]
    tracked = sorted(Path(sample[kind]) for kind, yes in _TODAYS_ANSWERS.items() if yes)
    assert loaded_module_files(modules) == tracked, "a .pyc-only module is named by its .pyc"


def test_a_module_whose_getattr_raises_names_its_file_and_runs_no_code(tmp_path):
    """A module-level ``__getattr__`` is the module's own code: the walk never calls it.

    A loaded module whose ``__getattr__`` imports something gone (here it raises at
    once) once failed the ``registered`` build for every project; the walk reads each
    module's own attributes, so it names the file and the package directory alone.
    """
    import types

    from otto.config.collected_tests import loaded_package_dirs

    package = tmp_path / "lazy_pkg"
    package.mkdir()
    init = package / "__init__.py"
    init.write_text("")
    module = types.ModuleType("lazy_pkg")
    module.__file__ = str(init)
    module.__path__ = [str(package)]
    calls: list[str] = []

    def getattr_(name):
        calls.append(name)
        raise ModuleNotFoundError("No module named '_gone'")

    module.__getattr__ = getattr_  # type: ignore[attr-defined]
    plain = types.ModuleType("plain")  # no __file__, no __path__: the attribute reads fall through
    plain.__getattr__ = getattr_  # type: ignore[attr-defined]
    not_a_module = types.SimpleNamespace(__getattr__=getattr_)
    modules = {"lazy_pkg": module, "plain": plain, "ns": not_a_module}
    assert loaded_module_files(modules) == [init]
    assert loaded_package_dirs(modules) == [package]
    assert calls == []
