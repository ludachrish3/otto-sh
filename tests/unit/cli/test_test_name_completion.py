"""``otto test <TAB>`` offers what pytest collected: built once, checked behind the answer.

A test table is a sub-cache (``otto.subcache``, ``table:<root>``): the first
TAB with none has the refresher build it, and every later TAB answers at once
with what each file held when last collected, stat'ing nothing the table
tracks, exactly as the console-script shim does (both read it through
``otto._shim_complete.table_view``). Once its check window has lapsed the
view notes it due, the answer is given, and the refresher's check
(``otto.config.refresher.check_and_build`` with
``otto.config.subcache_builders.check_table``) re-collects exactly what moved.

The refresher's check runs in this process here (:func:`_check_tables`), so
every pytest session it starts is a real one over a generated project whose
modules log their import. The end-to-end test at the bottom runs the real
``otto`` console script, detached refresher included.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from otto.cli.test import _markers_completer, _names_completer
from otto.config import collected_tests as tr
from otto.config.env import is_otto_env_var
from otto.subcache import (
    BUILD_TIMEOUT_ENV_VAR,
    NamesView,
    locate_workspace_dir,
    read_inputs,
    read_record,
    record_path,
    schema_dir,
    table_id,
    workspace_roots,
)
from otto.suite import run_tests
from tests._fixtures.clickctx import chain
from tests._fixtures.import_log_project import ImportLogProject, logged_test
from tests._fixtures.recorded_tab import settle
from tests._fixtures.subcache_records import rewrite_record

_A = "class TestA:\n" + logged_test("test_a1", "    ") + "\n" + logged_test("test_a2", "    ")
_B = logged_test("test_b1")


def _bump(path: Path, seconds: int = 5) -> None:
    """Move *path*'s mtime forward, as the seconds between two real edits would."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def _projects():
    from otto.bootstrap import get_projects

    return get_projects()


_LAST_DUE: list[str] = []
"""The ids the last :func:`_tab`'s view noted due: what ``entry()`` queues after the answer."""


def _tab(incomplete: str = "", completer=None) -> list[str]:
    """``otto test <TAB>`` with no selection, through a view of this workspace's sub-caches.

    As ``entry()`` installs it for click; the ids it found due are kept in
    :data:`_LAST_DUE`. The ``projects`` record, which names every project's
    root, is built first if missing (the tables are what is under test).
    """
    from otto import registry
    from otto.config.completion_cache import subcache_dir

    directory = subcache_dir()
    assert directory is not None
    if read_record(record_path(str(directory), "projects")) is None:
        _check(["projects"])
    view = NamesView(str(directory), time.time())
    registry.set_completion_names(view)
    try:
        found = (completer or _names_completer)(chain("otto", "test", root_params={}), incomplete)
    finally:
        registry.set_completion_names(None)
    _LAST_DUE[:] = view.due
    return found


def _table_ids() -> list[str]:
    return [table_id(str(p.root)) for p in _projects()]


def _check_tables() -> list[str]:
    """The refresher's check of every project's table, in this process: each outcome.

    A missing table is built, one whose window lapsed is checked (and rebuilt
    when what it tracks moved), one inside its window is left alone.
    """
    return _check(_table_ids())


def _check(ids: "list[str]") -> list[str]:
    """The refresher's check of each sub-cache in *ids*, in this process: each outcome."""
    from otto.cli.main import _completion_collectors
    from otto.config.completion_cache import subcache_dir
    from otto.config.refresher import BuildContext, check_and_build

    projects = _projects()
    ctx = BuildContext.ready(projects, [], _completion_collectors(projects))
    directory = subcache_dir()
    assert directory is not None
    return [check_and_build(directory, i, ctx, time.time()) for i in ids]


def _age_the_check(seconds: float = 3600) -> None:
    """Date every table's last check *seconds* ago, as that long without a TAB would."""
    from otto.config.completion_cache import subcache_dir

    directory = str(subcache_dir())
    for sub_id in _table_ids():
        if read_record(record_path(directory, sub_id)) is not None:
            rewrite_record(sub_id, checked_at=time.time() - seconds)


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    """A home of this test's own: the sub-caches are per workspace home."""
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))


@pytest.fixture
def one_project(one_project, monkeypatch):
    """The shared fixture's project, also on ``OTTOPATH``: the refresher's check discovers it."""

    def make(**kwargs):
        root = one_project(**kwargs)
        monkeypatch.setenv("OTTOPATH", str(root))
        return root

    return make


@pytest.fixture
def project(one_project, tmp_path) -> ImportLogProject:
    shell = ImportLogProject(tmp_path / "sut")
    shell.root = one_project(
        files={
            "tests/test_a.py": shell.module("test_a", _A),
            "tests/test_b.py": shell.module("test_b", _B),
            "tests/sub/conftest.py": (
                "def pytest_configure(config):\n"
                "    config.addinivalue_line('markers', 'nested_mine: from tests/sub')\n"
            ),
            "tests/sub/test_c.py": shell.module(
                "test_c", "import pytest\n\n\n@pytest.mark.nested_mine\n" + logged_test("test_c1")
            ),
        }
    )
    return shell


@pytest.fixture
def sessions(monkeypatch) -> list:
    """Every pytest session started: its files (``None`` = whole tree), directories, kind."""
    import otto.suite.run as run_module

    seen: list = []
    real = run_module._run_pytest_session

    def spy(project, selection, run=None, **kwargs):
        files = selection.candidates
        seen.append(
            {
                "files": None if files is None else sorted(Path(c).name for c in files),
                "dirs": sorted(Path(d).name for d in selection.candidate_dirs),
                "collect_only": run is None,
            }
        )
        return real(project, selection, run, **kwargs)

    monkeypatch.setattr(run_module, "_run_pytest_session", spy)
    return seen


# ── the build ────────────────────────────────────────────────────────────────


def test_a_refresh_that_finds_a_new_dependency_succeeds(one_project, tmp_path, monkeypatch):
    """A record's first-seen dependency has no stat until the next read: that is not a failure.

    The table is one refresh short of current by design; the check builds it,
    and the names are right.
    """
    root = one_project(
        files={
            "tests/base.py": "class Base:\n    def test_x(self):\n        pass\n",
            "tests/helper2.py": "class Other:\n    def test_z(self):\n        pass\n",
            "tests/test_d.py": "from base import Base\n\n\nclass TestD(Base):\n    pass\n",
        }
    )
    assert _check_tables() == ["rebuilt"]
    test_d = root / "tests" / "test_d.py"
    test_d.write_text(
        "from base import Base\nfrom helper2 import Other\n\n\n"
        "class TestD(Base):\n    pass\n\n\nclass TestE(Other):\n    pass\n"
    )
    _bump(test_d)
    for name in ["base", "helper2", "test_d"]:
        sys.modules.pop(name, None)

    _age_the_check()
    assert _check_tables() == ["rebuilt"]

    [project] = _projects()
    table = tr.read_table(project)
    assert table is not None
    assert {"TestD::test_x", "TestE::test_z"} <= set(table.names)


# ── a warm table: answer at once, refresh behind ──────────────────────────────


def _warm(project: ImportLogProject, tmp_path: Path, sessions: list) -> None:
    """Run once, so the table holds what pytest collected; then forget the run."""
    assert run_tests(names=["test_b1"], output_dir=tmp_path / "warm").exit_code == 0
    project.next_run()
    sessions.clear()


def _save(project: ImportLogProject, rel: str, source: str) -> Path:
    path = project.write(rel, source)
    _bump(path)
    return path


def test_a_tab_after_a_save_answers_at_once_and_checks_behind(project, tmp_path, sessions):
    _warm(project, tmp_path, sessions)
    _save(
        project, "tests/test_b.py", project.module("test_b", _B + "\n\n" + logged_test("test_b2"))
    )
    _age_the_check()

    answer = _tab("test_b")

    assert answer == ["test_b1"], "the file's last-known names, at once"
    assert sessions == [], "nothing collected before the answer"
    assert _table_ids() == _LAST_DUE, "the table is queued for its check, behind the answer"

    # The refresher's check: exactly the saved file.
    assert _check_tables() == ["rebuilt"]
    assert sessions == [{"files": ["test_b.py"], "dirs": [], "collect_only": True}]
    assert project.imported() == ["test_b"]

    assert _tab("test_b") == ["test_b1", "test_b2"]
    assert _LAST_DUE == [], "the build started the window again"


def test_a_new_file_is_found_by_its_directory(project, tmp_path, sessions):
    _warm(project, tmp_path, sessions)
    project.write("tests/sub/test_d.py", project.module("test_d", logged_test("test_d1")))
    _bump(project.root / "tests" / "sub")
    _age_the_check()

    assert "test_d1" not in _tab(), "an omission until the refresh, never a phantom"
    assert _table_ids() == _LAST_DUE
    assert _check_tables() == ["rebuilt"]

    assert sessions == [{"files": [], "dirs": ["sub"], "collect_only": True}]
    assert project.imported() == ["test_c", "test_d"]
    assert "test_d1" in _tab()


def test_a_deleted_files_names_stay_until_the_check(project, tmp_path, sessions):
    """Last-known, like every other record: the TAB does not stat the file to find it gone."""
    _warm(project, tmp_path, sessions)
    (project.root / "tests" / "test_b.py").unlink()
    _bump(project.root / "tests")

    assert "test_b1" in _tab()
    assert _LAST_DUE == [], "inside the check window"

    _age_the_check()
    assert "test_b1" in _tab()
    assert _table_ids() == _LAST_DUE
    assert _check_tables() == ["rebuilt"]

    assert "test_b1" not in _tab()


def test_a_warm_tab_stats_nothing_the_table_tracks(project, tmp_path, sessions, monkeypatch):
    """O(1) in the corpus: the table's ``env`` paths are stat'ed, no test file or directory."""
    _warm(project, tmp_path, sessions)
    tests = str(project.root / "tests")
    stats: list[str] = []
    real = os.stat

    def spy(path, *args, **kwargs):
        stats.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", spy)

    assert "test_b1" in _tab()

    assert stats, "the spy sees the TAB's stat calls"
    assert [p for p in stats if p == tests or p.startswith(tests + os.sep)] == []


def test_a_run_before_the_refresh_collects_the_saved_file_itself(project, tmp_path, sessions):
    _warm(project, tmp_path, sessions)
    _save(
        project,
        "tests/test_b.py",
        project.module("test_b", _B + "\n\n" + logged_test("test_b_new")),
    )
    _age_the_check()
    assert "test_b_new" not in _tab()
    assert _table_ids() == _LAST_DUE  # ...but the refresher has not checked it yet

    result = run_tests(names=["test_b_new"], output_dir=tmp_path / "out")

    assert result.exit_code == 0
    assert project.ran_tests() == ["test_b_new"]
    assert sessions == [{"files": None, "dirs": [], "collect_only": False}]
    assert "test_b_new" in _tab()


def _table_record_path(project_) -> str:
    """The table record of *project_* in this process's workspace."""
    from otto.config.completion_cache import subcache_dir

    directory = subcache_dir()
    assert directory is not None
    return record_path(str(directory), table_id(str(project_.root)))


def _table_record(project_):
    record = read_record(_table_record_path(project_))
    assert record is not None
    return record


def test_a_run_restarts_the_check_window_and_the_ttl(project, tmp_path, sessions):
    """A run classified the whole table before it wrote it, so the next TAB starts no
    check; and every named run collects the whole tree, so it dates the table too."""
    _warm(project, tmp_path, sessions)
    [project_] = _projects()
    dated = int(time.time()) - 3600
    rewrite_record(
        table_id(str(project_.root)),
        lambda p: p["table"].__setitem__("generated_at", dated),
        checked_at=time.time() - 3600,
    )
    _save(
        project, "tests/test_b.py", project.module("test_b", _B + "\n\n" + logged_test("test_b2"))
    )

    assert run_tests(names=["test_b2"], output_dir=tmp_path / "out").exit_code == 0

    assert sessions == [{"files": None, "dirs": [], "collect_only": False}]
    assert time.time() - _table_record(project_).checked_at < 60, "the window restarted"
    table = tr.read_table(project_)
    assert table is not None
    assert table.generated_at > dated, "a run that collected the whole tree dates it"


# ── the check behind a TAB: the refresher does the stat pass ───────────────────

_BASE = "class Base:\n    def test_x(self):\n        pass\n"


@pytest.fixture
def checked(one_project, tmp_path, sessions) -> Path:
    """A project whose table is current, its check window lapsed, sessions cleared.

    ``tests/test_d.py``'s tests come from ``tests/base.py``: a dependency.
    """
    root = one_project(
        files={
            "tests/base.py": _BASE,
            "tests/test_a.py": "def test_a1():\n    pass\n",
            "tests/test_d.py": "from base import Base\n\n\nclass TestD(Base):\n    pass\n",
            "tests/sub/test_c.py": "def test_c1():\n    pass\n",
        }
    )
    for _ in range(3):  # the seed, then the read that stamps the first-seen dependency
        _forget_test_modules()
        _age_the_check()
        _check_tables()
        [project_] = _projects()
        if tr.classify(project_, tr.read_table(project_)).is_current:
            break
    else:
        raise AssertionError("the table never became current")
    _age_the_check()
    _forget_test_modules()
    sessions.clear()
    return root


def _forget_test_modules() -> None:
    for name in ["base", "test_a", "test_c", "test_d", "test_e"]:
        sys.modules.pop(name, None)


def _checked_table(sessions) -> tuple[list, "tr.ProjectTable"]:
    _check_tables()
    [project_] = _projects()
    table = tr.read_table(project_)
    assert table is not None
    assert tr.classify(project_, table).is_current, "the check leaves the table current"
    return list(sessions), table


def test_a_check_of_a_current_table_collects_and_writes_nothing(checked, sessions):
    [project_] = _projects()
    before = _table_record(project_)

    found, _table = _checked_table(sessions)

    assert found == []
    after = _table_record(project_)
    assert after.built_at == before.built_at, "the table is not rebuilt"
    assert after.payload == before.payload
    assert time.time() - after.checked_at < 60, "but it was checked just now"


def _edit(path: Path, text: str) -> None:
    path.write_text(text)
    _bump(path)


@pytest.mark.parametrize(
    ("change", "collected", "offered", "gone"),
    [
        (
            lambda root: _edit(
                root / "tests/test_a.py", "def test_a1():\n    pass\n\n\ndef test_a2():\n    pass\n"
            ),
            [{"files": ["test_a.py"], "dirs": [], "collect_only": True}],
            "test_a2",
            None,
        ),
        (
            lambda root: (
                (root / "tests/sub/test_e.py").write_text("def test_e1():\n    pass\n"),
                _bump(root / "tests/sub"),
            ),
            [{"files": [], "dirs": ["sub"], "collect_only": True}],
            "test_e1",
            None,
        ),
        (
            lambda root: (
                (root / "tests/sub/test_c.py").unlink(),
                _bump(root / "tests/sub"),
            ),
            None,
            None,
            "test_c1",
        ),
        (
            lambda root: _edit(
                root / "tests/base.py", _BASE + "\n    def test_y(self):\n        pass\n"
            ),
            [{"files": ["test_d.py"], "dirs": [], "collect_only": True}],
            "TestD::test_y",
            None,
        ),
        (
            lambda root: (root / "pytest.ini").write_text("[pytest]\n"),
            [{"files": None, "dirs": [], "collect_only": True}],
            "test_a1",
            None,
        ),
    ],
    ids=["edited-file", "new-file", "deleted-file", "edited-dependency", "added-config"],
)
def test_a_check_refreshes_exactly_what_moved(checked, sessions, change, collected, offered, gone):
    """Each change, on its own, makes the check re-read the right files, and nothing else."""
    change(checked)

    found, table = _checked_table(sessions)

    if collected is not None:
        assert found == collected
    if offered is not None:
        assert offered in table.names
    if gone is not None:
        assert gone not in table.names
        assert not [k for k in table.files if k.endswith("test_c.py")], "its record is dropped"
    [project_] = _projects()
    assert time.time() - _table_record(project_).checked_at < 60


def test_an_edited_pytest_ini_makes_the_next_table_check_rebuild(checked, sessions):
    """A pytest config is an input of the table's record: its edit is the check's reason.

    The TAB stats no config; the refresher's check, once the window lapses,
    finds the stored stat moved (``otto.subcache.moved_input``) and rebuilds
    the table with a whole-tree collection.
    """
    from otto.config.completion_cache import subcache_dir

    ini = checked / "pytest.ini"
    ini.write_text("[pytest]\n")
    assert _check_tables() == ["rebuilt"], "control: adding it is a moved input too"
    _age_the_check()
    sessions.clear()
    _edit(ini, "[pytest]\nmarkers =\n    slow: a slow test\n")

    assert _check_tables() == ["rebuilt"]

    [project_] = _projects()
    record = _table_record(project_)
    assert str(ini) in record.reason, record.reason
    assert sessions == [{"files": None, "dirs": [], "collect_only": True}]
    inputs = read_inputs(str(subcache_dir()), table_id(str(project_.root)), record)
    assert [str(ini), ini.stat().st_mtime_ns, ini.stat().st_size] in inputs


# ── markers ──────────────────────────────────────────────────────────────────


def test_the_markers_are_what_pytest_registered_and_applied(project, sessions):
    from otto.suite.markers import OTTO_MARKERS

    assert _check_tables() == ["rebuilt"]
    offered = _tab("", _markers_completer)

    assert "nested_mine" in offered, "registered by a nested conftest"
    assert "asyncio" in offered, "registered by a plugin"
    assert set(OTTO_MARKERS) <= set(offered)
    assert _tab("slow or nest", _markers_completer) == ["slow or nested_mine"]
    assert len(sessions) == 1, "one collection, for the build"


@pytest.mark.filterwarnings("ignore::pytest.PytestUnknownMarkWarning")
def test_a_marker_only_applied_is_offered(project, sessions):
    project.write(
        "tests/test_e.py",
        project.module(
            "test_e", "import pytest\n\n\n@pytest.mark.applied_only\n" + logged_test("test_e1")
        ),
    )

    assert _check_tables() == ["rebuilt"]
    assert "applied_only" in _tab("app", _markers_completer)


# ── the real console script ───────────────────────────────────────────────────

_OTTO = Path(sys.executable).with_name("otto")


def _env(project: Path, home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env.update(OTTOPATH=str(project), OTTO_HOME=str(home))
    env[BUILD_TIMEOUT_ENV_VAR] = "60"  # a loaded machine must not turn the first TAB partial
    return env


def _real_tab(env: dict[str, str]) -> list[str]:
    done = subprocess.run(
        [str(_OTTO)],
        env={
            **env,
            "_OTTO_COMPLETE": "complete_bash",
            "COMP_WORDS": "otto test ",
            "COMP_CWORD": "2",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


def _wait_for(predicate, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "the detached refresher never finished"
        time.sleep(0.1)


def test_the_console_script_seeds_once_then_checks_behind_the_answer(tmp_path):
    from tests._fixtures.generated_project import generate_project

    project = generate_project(tmp_path, files=4, dirs=2)
    env = _env(project, tmp_path / "home")

    assert "test_x" in _real_tab(env), "the first TAB waited for the build"

    settle(env)
    nested = next(project.rglob("sub*/test_*.py"))
    nested.write_text("def test_x():\n    pass\n\ndef test_saved():\n    pass\n")
    _bump(nested)
    [root] = workspace_roots(env)
    table = table_id(root)

    # The build started the check window; let it lapse, as ten minutes would.
    directory = schema_dir(locate_workspace_dir(env))
    rewrite_record(table, directory=directory, checked_at=time.time() - 3600)
    answer = _real_tab(env)
    assert "test_x" in answer
    assert "test_saved" not in answer, "last-known names: the check is behind the answer"

    def refreshed() -> bool:
        settle(env)
        record = read_record(record_path(directory, table))
        files = (record.payload["table"] if record else {}).get("files", {})
        return any(
            name == "test_saved"
            for rec in files.values()
            for _classes, name in rec.get("tests", [])
        )

    _wait_for(refreshed)
    assert "test_saved" in _real_tab(env)
