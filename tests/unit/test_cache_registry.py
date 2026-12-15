"""The suite's cache registry: each cache is switched off and cleared by its name.

:mod:`tests._fixtures.suite_caches` is the one place that reads
``OTTO_TEST_CACHE_OFF`` and the one place that knows where a cache's state
lives. These tests drive it with explicit environments, never the session's.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import source_mtimes as sm
from tests._fixtures import suite_caches as sc
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.pytest_copy import pytest_copy


def test_every_cache_is_on_when_the_variable_is_absent():
    assert sc.switched_off({}) == []
    assert all(sc.enabled(name, {}) for name in sc.CACHES)


def test_a_named_cache_is_off_and_the_others_stay_on():
    environ = {sc.OFF_VARIABLE: " bytecode ,"}
    assert sc.switched_off(environ) == ["bytecode"]
    assert not sc.enabled("bytecode", environ)
    assert all(sc.enabled(name, environ) for name in sc.CACHES if name != "bytecode")


def test_all_switches_every_cache_off():
    assert sc.switched_off({sc.OFF_VARIABLE: sc.ALL}) == list(sc.CACHES)
    assert list(sc.CACHES) == ["bytecode", "verb-menu"]


def test_a_name_that_is_no_cache_is_an_error_not_a_cache_left_on():
    """A typo must stop the run: silently ignored, the cache it meant stays on."""
    with pytest.raises(sc.UnknownCacheError, match="bytecod "):
        sc.switched_off({sc.OFF_VARIABLE: "bytecod"})
    with pytest.raises(sc.UnknownCacheError):
        sc.enabled("no-such-cache", {})


def test_the_kept_bytecode_prefix_serves_a_session_with_the_cache_on(tmp_path):
    environ = {"XDG_CACHE_HOME": str(tmp_path)}
    prefix, private = sc.session_bytecode_prefix(environ)
    assert (prefix, private) == (str(sc.bytecode_prefix(environ)), False)
    assert Path(prefix).parent == sc.bytecode_root(environ) == tmp_path / "otto" / "pytest-pycache"
    assert Path(prefix).name == f"pytest-{sm.rewriter_digest()[:16]}"


def test_with_bytecode_off_the_session_gets_a_new_directory_of_its_own(tmp_path):
    environ = {"XDG_CACHE_HOME": str(tmp_path), sc.OFF_VARIABLE: "bytecode"}
    prefix, private = sc.session_bytecode_prefix(environ)
    try:
        assert private
        assert Path(prefix).is_dir()
        assert not list(Path(prefix).iterdir())
        assert tmp_path not in Path(prefix).parents, "the kept cache must not be touched"
    finally:
        Path(prefix).rmdir()


def test_an_inherited_prefix_wins_in_either_state_and_is_never_this_sessions_to_remove():
    """A worker inherits its controller's prefix: it must use it and must not remove it."""
    for off in ("", "bytecode"):
        environ = {"PYTHONPYCACHEPREFIX": "/chosen", sc.OFF_VARIABLE: off}
        assert sc.session_bytecode_prefix(environ) == ("/chosen", False)


def test_clear_removes_exactly_the_named_caches_locations(tmp_path):
    environ = {"XDG_CACHE_HOME": str(tmp_path)}
    kept = tmp_path / "otto" / "busybox" / "artifact"
    kept.parent.mkdir(parents=True)
    kept.write_text("not a test cache")
    pyc = sc.bytecode_prefix(environ) / "a" / "b.pyc"
    pyc.parent.mkdir(parents=True)
    pyc.write_bytes(b"x" * 10)
    another_pytests = sc.bytecode_root(environ) / "pytest-0123456789abcdef" / "a" / "b.pyc"
    another_pytests.parent.mkdir(parents=True)
    another_pytests.write_bytes(b"x" * 10)

    assert sc.clear(["bytecode"], environ) == [sc.bytecode_root(environ)]

    assert not sc.bytecode_root(environ).exists(), "every pytest's tree is the cache's"
    assert kept.read_text() == "not a test cache"
    assert sc.clear(["bytecode"], environ) == [], "clearing an absent cache removes nothing"


def _a_run_compiling_during_the_clear(monkeypatch, prefix: Path) -> Path:
    """Another process writes one more file into *prefix* while it is being removed.

    The write happens inside the removal's first ``os.unlink``, after the
    directory was listed: the place a concurrent compile lands, without a
    second process or a sleep.
    """
    late = prefix / "late.cpython-310.pyc"
    unlink = os.unlink

    def unlink_while_another_run_writes(path, *args, **kwargs):
        if not late.exists():
            late.write_bytes(b"compiled meanwhile")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink_while_another_run_writes)
    return late


def test_clear_finishes_when_another_run_compiles_into_the_cache_meanwhile(tmp_path, monkeypatch):
    """The prefix is shared by every run on the machine: one may be compiling during a clear.

    The directory then cannot be removed ("Directory not empty"). The clear
    removes what it can, does not count the directory as removed, and
    ``left`` names it.
    """
    environ = {"XDG_CACHE_HOME": str(tmp_path)}
    prefix = sc.bytecode_root(environ)
    old = sc.bytecode_prefix(environ) / "a" / "b.cpython-310.pyc"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"x" * 10)
    late = _a_run_compiling_during_the_clear(monkeypatch, prefix)

    assert sc.clear(["bytecode"], environ) == []

    assert not old.exists()
    assert late.exists()
    assert sc.left(["bytecode"], environ) == [prefix]
    monkeypatch.undo()
    assert sc.clear(["bytecode"], environ) == [prefix]
    assert sc.left(["bytecode"], environ) == []


def test_the_command_says_what_a_clear_left_and_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    prefix = sc.bytecode_root({"XDG_CACHE_HOME": str(tmp_path)})
    (prefix / "a").mkdir(parents=True)
    (prefix / "a" / "b.cpython-310.pyc").write_bytes(b"x" * 10)
    _a_run_compiling_during_the_clear(monkeypatch, prefix)

    assert sc.main(["clear", "bytecode"]) == 1

    said = capsys.readouterr()
    assert "removed" not in said.out
    assert f"could not remove {prefix}: 1 files left" in said.err
    assert "another run" in said.err


def test_clear_refuses_a_name_that_is_no_cache(tmp_path):
    with pytest.raises(sc.UnknownCacheError):
        sc.clear(["everything"], {"XDG_CACHE_HOME": str(tmp_path)})


def test_status_names_each_cache_its_state_and_its_size(tmp_path):
    environ = {"XDG_CACHE_HOME": str(tmp_path), sc.OFF_VARIABLE: "bytecode"}
    pyc = sc.bytecode_prefix(environ) / "m.pyc"
    pyc.parent.mkdir(parents=True)
    pyc.write_bytes(b"x" * 2_000_000)

    lines = sc.status_lines(environ)

    assert lines[0] == "bytecode: off"
    assert f"  {sc.bytecode_root(environ)}: 1 files, 2.0 MB" in lines
    assert (
        f"  runs under this interpreter's pytest keep it in {sc.bytecode_prefix(environ)}" in lines
    )
    assert sc.status_lines({"XDG_CACHE_HOME": str(tmp_path)})[0] == "bytecode: on"


def test_status_says_where_an_inherited_prefix_sends_the_bytecode(tmp_path):
    """Such a run does not use the suite's own directory, and clear leaves the other alone."""
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    environ = {"XDG_CACHE_HOME": str(tmp_path / "home"), "PYTHONPYCACHEPREFIX": str(chosen)}

    lines = sc.status_lines(environ)

    said = [line for line in lines if str(chosen) in line]
    assert len(said) == 1, lines
    assert "clearing leaves it alone" in said[0]
    assert sc.clear(["all"], environ) == []
    assert chosen.is_dir()

    # The suite's own directory named as the prefix is no redirect: clear removes it.
    own = sc.bytecode_prefix(environ)
    own.mkdir(parents=True)
    environ["PYTHONPYCACHEPREFIX"] = str(own)
    assert not [line for line in sc.status_lines(environ) if "sends" in line]
    assert sc.clear(["bytecode"], environ) == [sc.bytecode_root(environ)]
    assert not [
        line for line in sc.status_lines({"XDG_CACHE_HOME": str(tmp_path)}) if "sends" in line
    ]


def _command(
    tmp_path: Path, *words: str, off: str = "", pytest_at: "Path | None" = None
) -> "subprocess.CompletedProcess[str]":
    """Run the module's command; *pytest_at* puts a copy of pytest first on its path."""
    path = {} if pytest_at is None else {"PYTHONPATH": str(pytest_at)}
    return subprocess.run(
        [sys.executable, "-m", "tests._fixtures.suite_caches", *words],
        cwd=CHECKOUT_ROOT,
        env={"XDG_CACHE_HOME": str(tmp_path), sc.OFF_VARIABLE: off, "PATH": "", **path},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_command_clears_by_name_and_fails_on_an_unknown_one(tmp_path):
    """The make targets' command, end to end, against a private cache directory."""
    prefix = sc.bytecode_root({"XDG_CACHE_HOME": str(tmp_path)})
    sc.bytecode_prefix({"XDG_CACHE_HOME": str(tmp_path)}).mkdir(parents=True)

    cleared = _command(tmp_path, "clear", "bytecode")
    assert (cleared.returncode, cleared.stdout) == (0, f"removed {prefix}\n"), cleared.stderr
    assert not prefix.exists()

    unknown = _command(tmp_path, "clear", "bytecod")
    assert unknown.returncode == 2
    assert "names no test cache: bytecod" in unknown.stderr

    status = _command(tmp_path, "status", off="all")
    assert status.returncode == 0, status.stderr
    assert status.stdout.startswith("bytecode: off\n")


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"PYTHONPYCACHEPREFIX": "/chosen"},
        {"PYTHONPYCACHEPREFIX": "/chosen", sc.OFF_VARIABLE: "bytecode"},
    ],
    ids=["kept", "inherited", "inherited-and-off"],
)
def test_the_path_of_the_bytecode_cache_is_the_directory_a_session_compiles_into(tmp_path, environ):
    """One answer for the session and for whoever saves the directory (CI's cache steps).

    An inherited ``PYTHONPYCACHEPREFIX`` wins for both: a job that sets one
    must restore and save that directory, not one the suite never uses.
    """
    environ = {"XDG_CACHE_HOME": str(tmp_path), **environ}
    prefix, private = sc.session_bytecode_prefix(environ)
    assert not private
    assert sc.kept_at("bytecode", environ) == Path(prefix)


def test_each_pytest_keeps_the_suites_bytecode_in_a_tree_of_its_own(tmp_path):
    """A pytest whose rewriter changed under the same version is never served the other's.

    The kept directory is shared by every checkout and every run on the
    machine, and pytest validates a rewritten module by the test's time and
    size alone: a pytest patched in place, or another build of its version,
    would run the modules the one before it rewrote. The same code installed
    elsewhere is the same pytest, and keeps one tree; both trees are the
    cache's, so clearing it removes them together.
    """
    environ = {"XDG_CACHE_HOME": str(tmp_path / "home")}
    same = _command(tmp_path / "home", "path", "bytecode", pytest_at=pytest_copy(tmp_path / "copy"))
    changed = _command(
        tmp_path / "home",
        "path",
        "bytecode",
        pytest_at=pytest_copy(tmp_path / "changed", rewriter_changed=True),
    )
    assert same.returncode == changed.returncode == 0, same.stderr + changed.stderr

    assert Path(same.stdout.strip()) == sc.kept_at("bytecode", environ)
    assert changed.stdout != same.stdout
    assert sc.CACHES["bytecode"].locations(environ) == [Path(changed.stdout.strip()).parent]
    assert Path(same.stdout.strip()).parent == Path(changed.stdout.strip()).parent


def test_a_cache_kept_in_memory_has_no_path(tmp_path):
    assert sc.kept_at("verb-menu", {"XDG_CACHE_HOME": str(tmp_path)}) is None
    with pytest.raises(sc.UnknownCacheError):
        sc.kept_at("bytecod", {})


def test_the_command_prints_the_path_and_nothing_else(tmp_path):
    """The command CI's setup action asks, so the directory is decided here alone."""
    kept = _command(tmp_path, "path", "bytecode")
    assert (kept.returncode, kept.stdout) == (
        0,
        f"{sc.bytecode_prefix({'XDG_CACHE_HOME': str(tmp_path)})}\n",
    ), kept.stderr

    in_memory = _command(tmp_path, "path", "verb-menu")
    assert (in_memory.returncode, in_memory.stdout) == (1, "")
    assert "verb-menu keeps nothing on disk" in in_memory.stderr

    unknown = _command(tmp_path, "path", "bytecod")
    assert (unknown.returncode, unknown.stdout) == (2, "")


def test_every_entry_is_filed_under_its_own_name():
    assert all(name == cache.name for name, cache in sc.CACHES.items())


def test_a_cache_kept_in_memory_says_so_and_clears_to_nothing(tmp_path):
    environ = {"XDG_CACHE_HOME": str(tmp_path), sc.OFF_VARIABLE: "verb-menu"}
    lines = sc.status_lines(environ)
    start = lines.index("verb-menu: off")
    assert "  kept in memory only: nothing on disk to clear" in lines[start:]
    assert lines[0] == "bytecode: on"
    assert sc.clear(["verb-menu"], environ) == []


def test_the_verb_menu_asks_the_registry_unless_a_test_pins_it(monkeypatch):
    """Off in the environment: the block patches nothing, so discovery is the product's own."""
    from otto.cli import expose
    from tests._fixtures.verb_menu import stable_verb_menu

    discover = expose.collect_exposed_methods
    monkeypatch.setenv(sc.OFF_VARIABLE, "verb-menu")
    with stable_verb_menu():
        assert expose.collect_exposed_methods is discover
    monkeypatch.delenv(sc.OFF_VARIABLE)
    with stable_verb_menu():
        assert expose.collect_exposed_methods is not discover
    assert expose.collect_exposed_methods is discover


_SWITCH_PROBE = "_TEST_SUITE_CACHE_SWITCH_PROBE"
"""Set for the pin's inner session. Not ``OTTO_``-prefixed: the conftest would strip it."""


@pytest.mark.skipif(_SWITCH_PROBE not in os.environ, reason="probe for the subprocess pin below")
@pytest.mark.parametrize("copy", range(4))
def test_probe_the_switch_reaches_this_process(copy):
    """Runs only inside the pin's inner session, on its xdist workers."""
    assert not sc.enabled("verb-menu")
    assert not sc.enabled("bytecode")
    # What the session's conftest did with the switch, not what the registry would answer.
    assert sys.pycache_prefix == os.environ["PYTHONPYCACHEPREFIX"]
    assert Path(sys.pycache_prefix) != sc.bytecode_prefix(os.environ)
    (Path(os.environ[_SWITCH_PROBE]) / f"{copy}-{os.getpid()}").write_text(sys.pycache_prefix)


def test_the_switch_reaches_every_test_process_of_a_session(tmp_path):
    """End to end: the variable set in the shell is read as set inside tests, on xdist workers.

    And the session's conftest acts on it: with ``bytecode`` off every process
    compiles into one private directory, which is gone when the session ends.

    The root conftest strips undeclared ``OTTO_*`` variables at import, in the
    controller, before its workers start; while the switch was undeclared a
    session honoured it for the bytecode cache alone and every in-test reader
    saw every cache on.
    """
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            f"{Path(__file__)}::test_probe_the_switch_reaches_this_process",
            "-n2",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
        ],
        env={
            **{name: value for name, value in os.environ.items() if name != "PYTHONPYCACHEPREFIX"},
            _SWITCH_PROBE: str(tmp_path),
            sc.OFF_VARIABLE: "verb-menu,bytecode",
        },
        cwd=str(CHECKOUT_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    assert "4 passed" in done.stdout, f"the probe did not run:\n{done.stdout}"
    used = {Path(record.read_text()) for record in tmp_path.iterdir()}
    assert len(used) == 1, f"the session's processes did not share one directory: {used}"
    [private] = used
    assert private.name.startswith("otto-pytest-pycache-off-")
    assert not private.exists(), "the private directory outlived its session"


def test_a_misspelt_switch_stops_a_run_whose_prefix_is_inherited():
    """The inherited prefix decides the directory; it must not skip the check of the names."""
    with pytest.raises(sc.UnknownCacheError):
        sc.session_bytecode_prefix({"PYTHONPYCACHEPREFIX": "/chosen", sc.OFF_VARIABLE: "bytecod"})


def test_a_name_that_is_no_cache_is_refused_beside_all():
    with pytest.raises(sc.UnknownCacheError):
        sc.switched_off({sc.OFF_VARIABLE: "all,bytecod"})
    assert sc.switched_off({sc.OFF_VARIABLE: "all,bytecode"}) == list(sc.CACHES)
