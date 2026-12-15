"""A completion entry describes the code that built it: otto's, and Typer's (#455).

The cached command tree (every flag, default and completion row) is built by otto's
own modules and by Typer, which vendors click as ``typer._click``. An upgrade,
downgrade or in-place patch of either, in the same venv, the same directory and the
same Python, leaves the install's identity (``otto.home_root.install_identity``) as it
was, so the entry must say which code it was built from, by content: the shim and the
full path both check that through one function, ``otto.home_root.code_is_current``.

Each install here is a venv-like ``site-packages`` holding copies of otto and Typer,
imported ahead of the venv's own; each run is its own process, as a console script
would be. The change under test keeps the file's size and mtime, so only its content
tells it apart: no stat-based key could see it.
"""

import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
import typer

import otto
from otto import _shim_complete as sc
from otto import home_root
from otto.config import cache_maintenance
from otto.config import completion_cache as cc
from tests._fixtures.entry_runner import bash_tab
from tests._fixtures.generated_project import generate_project

_DRIVER = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    mode = sys.argv[2]
    sys.argv = ["otto"]
    if mode == "tab":
        from otto._shim import main
        main()
    elif mode == "shim":
        from otto import _shim_complete as sc
        out = sc.answer_or_reason(dict(os.environ))
        print(json.dumps({"items": out.items, "reason": out.reason, "stale": out.stale,
                          "path": sc.locate_cache(dict(os.environ))}))
    elif mode == "full":
        import typer
        from otto.config import completion_cache as cc
        from otto.config import project
        stale = cc.cache_is_stale(project.discover().projects)
        print(json.dumps({"stale": stale, "typer": typer.__file__}))
    """
)

_PATCHED = {"typer": Path("typer", "_click", "core.py"), "otto": Path("otto", "cli", "main.py")}
"""The file of each library the patch changes: what builds the tree's flags, and its root."""


def _site(tmp_path: Path) -> Path:
    """A venv-like site-packages holding copies of otto and Typer."""
    minor = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    site = tmp_path / "venv" / "lib" / minor / "site-packages"
    ignore = shutil.ignore_patterns("__pycache__")
    for module in (otto, typer):
        source = Path(module.__file__).parent
        shutil.copytree(source, site / source.name, ignore=ignore)
    return site


def _patch_keeping_stat(path: Path) -> None:
    """Change one byte of *path*'s content, keeping its size and its mtime.

    The last byte is a newline in every source file; a space in its place is still
    the same module to Python, and to every stat-based key.
    """
    st = path.stat()
    content = path.read_bytes()
    assert content.endswith(b"\n")
    path.write_bytes(content[:-1] + b" ")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns) == (st.st_size, st.st_mtime_ns)


def _lapse_markers(cache_dir: Path) -> None:
    """Date every marker beside the cache a day back: no window vouches for anything."""
    old = time.time() - 24 * 60 * 60
    for marker in cache_dir.glob("*.ok"):
        os.utime(marker, (old, old))


@pytest.fixture
def install(tmp_path):
    """Run otto from the copied site-packages, in a project workspace or the project-free one."""
    site = _site(tmp_path)
    driver = tmp_path / "driver.py"
    driver.write_text(_DRIVER)
    project = generate_project(tmp_path / "proj", files=2, dirs=1, top_level=1)
    base = {k: v for k, v in os.environ.items() if not k.startswith("OTTO") and k != "OTTOPATH"}
    base.update(
        OTTO_HOME=str(tmp_path / "home"), PYTHONDONTWRITEBYTECODE="1", **bash_tab("otto ru")
    )

    def run(mode: str, workspace: str) -> str:
        env = dict(base)
        if workspace == "project":
            env["OTTOPATH"] = str(project)
        done = subprocess.run(
            [sys.executable, str(driver), str(site), mode],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    return site, run


@pytest.mark.parametrize(
    ("library", "workspace"),
    [("typer", "project"), ("typer", "free"), ("otto", "project")],
    ids=["typer-project", "typer-project-free", "otto-project"],
)
def test_code_patched_in_place_stales_the_entry_for_the_shim_and_the_full_path(
    install, library, workspace
):
    site, run = install
    assert run("tab", workspace).split() == ["run"]
    shim = json.loads(run("shim", workspace))
    assert shim["items"] == ["run"], "positive control: the shim answers the warm entry"
    full = json.loads(run("full", workspace))
    assert full["typer"].startswith(str(site)), "positive control: the copy of Typer is imported"
    assert not full["stale"], "positive control: the full path finds the entry current"

    _patch_keeping_stat(site / _PATCHED[library])
    _lapse_markers(Path(shim["path"]).parent)
    out = json.loads(run("shim", workspace))
    assert out["items"] is None
    assert out["stale"], out["reason"]
    assert json.loads(run("full", workspace))["stale"]

    # The next full-path TAB rewrites the entry for the code as it is now.
    assert run("tab", workspace).split() == ["run"]
    assert json.loads(run("shim", workspace))["items"] == ["run"]


# --- the shared check, in process ----------------------------------------------


@pytest.fixture
def fake_code(tmp_path, monkeypatch):
    """A stand-in for Typer, ``fakecli``, imported from a venv-like site-packages.

    The only package whose code is recorded; its modules leave ``sys.modules`` after.
    """
    import importlib

    site = tmp_path / "fake-venv" / "lib" / "python3" / "site-packages"
    package = site / "fakecli"
    files = {
        "__init__.py": "from ._click.core import FLAG\n",
        "_click/__init__.py": "",
        "_click/core.py": "FLAG = '--dry-run'\n",
        "_click/unused.py": "",
    }
    for rel, text in files.items():
        (package / rel).parent.mkdir(parents=True, exist_ok=True)
        (package / rel).write_text(text)
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setattr(home_root, "CODE_PACKAGES", ("fakecli",))
    importlib.import_module("fakecli")
    yield package
    for name in [m for m in sys.modules if m.partition(".")[0] == "fakecli"]:
        del sys.modules[name]


def test_the_code_record_is_the_files_of_the_modules_that_ran(fake_code):
    assert home_root.loaded_code_files() == [
        str(fake_code / "__init__.py"),
        str(fake_code / "_click" / "__init__.py"),
        str(fake_code / "_click" / "core.py"),
    ], "a module nothing imported built nothing"


def test_otto_and_typer_are_the_code_a_tree_is_built_from():
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
    from otto.config.completion_tree import build_shim_payload

    build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    files = home_root.loaded_code_files()
    roots = (str(Path(otto.__file__).parent) + os.sep, str(Path(typer.__file__).parent) + os.sep)
    assert all(path.startswith(roots) for path in files)
    # A re-export that hides a child module must not silently drop its code.
    expected = {
        module.__file__
        for name, module in sys.modules.copy().items()
        if name.partition(".")[0] in home_root.CODE_PACKAGES and getattr(module, "__file__", None)
    }
    assert expected <= set(files)
    assert str(Path(otto.__file__).parent / "cli" / "main.py") in files
    assert str(Path(typer.__file__).parent / "_click" / "core.py") in files


def test_the_digest_is_the_content_of_the_files(fake_code):
    files = home_root.loaded_code_files()
    core = fake_code / "_click" / "core.py"
    before = home_root.files_digest(files)
    later = core.stat().st_mtime_ns + 5_000_000_000
    os.utime(core, ns=(later, later))
    assert home_root.files_digest(files) == before, "a stat is not the code"
    _patch_keeping_stat(core)
    patched = home_root.files_digest(files)
    assert patched != before
    core.unlink()
    assert home_root.files_digest(files) != patched


def test_the_shim_and_the_full_path_share_one_code_check():
    """One function, not a mirror: the shim's name is the leaf's own function object."""
    assert sc.code_is_current is home_root.code_is_current
    assert sc.marker_path is home_root.marker_path
    assert sc.MARKER_FILENAMES is cache_maintenance.MARKER_FILENAMES
    assert not hasattr(cc, "code_is_current")
    assert not hasattr(cc, "code_to_store")


@pytest.fixture
def free_entry(fake_code, tmp_path, monkeypatch):
    """The project-free entry, written over ``fakecli``'s code; yields the package and the file."""
    from otto import bootstrap
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
    from otto.config.completion_tree import build_shim_payload

    monkeypatch.delenv("OTTOPATH", raising=False)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    cc.write_cache(
        [], [], ["local"], shim=build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    )
    cache = cc._cache_path()
    assert cache is not None
    yield fake_code, cache
    bootstrap.invalidate()


def _shim_serves() -> bool:
    out = sc.answer_or_reason({**os.environ, **bash_tab("otto ru")})
    assert out.items is not None or out.stale, out.reason
    return out.items == ["run"]


def _full_path_serves() -> bool:
    return cc.read_cache([]) is not None


_READERS = {"shim": _shim_serves, "full path": _full_path_serves}


@pytest.mark.parametrize("reader", list(_READERS))
@pytest.mark.parametrize("change", ["patch", "remove"])
def test_each_reader_sees_a_change_to_the_code_once_its_check_is_due(free_entry, reader, change):
    """The same entry and the same change, through each reader: both ask ``code_is_current``."""
    package, cache = free_entry
    serves = _READERS[reader]
    assert serves(), "positive control"
    core = package / "_click" / "core.py"
    if change == "patch":
        _patch_keeping_stat(core)
    else:
        core.unlink()
    assert serves(), "inside the window the marker vouches for the code: no file of it is read"
    _lapse_markers(cache.parent)
    assert not serves()
    assert not serves(), "a check that failed records nothing: the entry stays stale"


@pytest.mark.parametrize("reader", list(_READERS))
def test_a_module_nothing_imported_changes_no_entry(free_entry, reader):
    package, cache = free_entry
    (package / "_click" / "unused.py").write_text("FLAG = '--other'\n")
    (package / "_click" / "added.py").write_text("")
    _lapse_markers(cache.parent)
    assert _READERS[reader]()


def test_the_marker_window_decides_when_the_code_is_read(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def digest(files: list[str]) -> str:
        calls.append(files)
        return "D"

    monkeypatch.setattr(home_root, "files_digest", digest)
    marker = tmp_path / "completion_cache.code.ok"
    window = home_root.CODE_CHECK_SECONDS
    record = {"files": ["/a.py"], "digest": "D"}

    # No marker: the code is read, and a match starts the window.
    assert home_root.code_is_current(record, str(marker), time.time())
    assert (calls, marker.exists()) == ([["/a.py"]], True)
    stamp = 1_000_000.0
    os.utime(marker, (stamp, stamp))
    for age in (0, window - 1):
        assert home_root.code_is_current(record, str(marker), stamp + age)
    assert len(calls) == 1, "a marker inside the window vouches with no file of the code read"
    for now in (stamp + window, stamp - 1):  # the window over; a marker from the future
        os.utime(marker, (stamp, stamp))
        assert home_root.code_is_current(record, str(marker), now)
    assert len(calls) == 3
    # Another digest: not current, and the marker is not stamped.
    os.utime(marker, (stamp, stamp))
    assert not home_root.code_is_current({**record, "digest": "E"}, str(marker), stamp + window)
    assert marker.stat().st_mtime == stamp
    # No record, or a malformed one, is never current, whatever the marker says.
    for bad in (None, "D", {"digest": "D"}, {"files": [1], "digest": "D"}):
        assert not home_root.code_is_current(bad, str(marker), stamp)


def test_a_writer_records_the_code_of_every_section_it_keeps(monkeypatch):
    monkeypatch.setattr(home_root, "files_digest", "+".join)
    monkeypatch.setattr(home_root, "loaded_code_files", lambda: ["/b.py"])
    assert home_root.code_to_store(None) == ({"files": ["/b.py"], "digest": "/b.py"}, True)
    kept = {"files": ["/a.py", "/b.py"], "digest": "K"}
    assert home_root.code_to_store(kept) == (kept, False), "nothing new ran: nothing is read"
    union = {"files": ["/a.py", "/b.py"], "digest": "/a.py+/b.py"}
    assert home_root.code_to_store({"files": ["/a.py"], "digest": "K"}) == (union, True)


def test_a_rebuild_inside_the_window_reads_no_code_and_never_extends_it(tmp_path, monkeypatch):
    """A rebuild trusts the record the marker vouches for and leaves the marker alone, so
    rebuilds coming faster than the window never put the next check off; a rebuild after
    the code changed stores the new digest and starts a window."""
    from otto import bootstrap
    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
    from otto.config.completion_tree import build_shim_payload

    code = {"digest": "D", "calls": 0}

    def digest(_files: list[str]) -> str:
        code["calls"] += 1
        return code["digest"]

    monkeypatch.setattr(home_root, "files_digest", digest)
    monkeypatch.delenv("OTTOPATH", raising=False)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    bootstrap.invalidate()
    shim = build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
    try:
        cc.write_cache([], [], ["local"], shim=shim)
        cache = cc._cache_path()
        assert cache is not None
        marker = cache.parent / sc.MARKER_FILENAMES["code"]
        assert json.loads(cache.read_text())["code"]["digest"] == "D"
        assert code["calls"] == 1
        inside = time.time() - home_root.CODE_CHECK_SECONDS / 2
        os.utime(marker, (inside, inside))
        cc.write_cache([], [], ["local"], shim=shim)
        assert code["calls"] == 1
        assert marker.stat().st_mtime == inside
        code["digest"] = "E"
        _lapse_markers(cache.parent)
        cc.write_cache([], [], ["local"], shim=shim)
        assert json.loads(cache.read_text())["code"]["digest"] == "E"
        assert time.time() - marker.stat().st_mtime < home_root.CODE_CHECK_SECONDS
        assert cc.read_cache([]) is not None
    finally:
        bootstrap.invalidate()


def test_the_command_tree_is_built_without_the_click_distribution(tmp_path):
    """Typer vendors click (``typer._click``), so ``CODE_PACKAGES`` names Typer alone: a
    change to the ``click`` distribution cannot change an entry. If this fails, the tree
    is built with it, and it belongs in ``CODE_PACKAGES``."""
    code = textwrap.dedent(
        """
        import sys
        from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, app
        from otto.config.completion_tree import build_shim_payload
        build_shim_payload([], app=app, pending_key=PENDING_SUBCMD_ARGS_KEY)
        print(sorted(m for m in sys.modules if m == "click" or m.startswith("click.")))
        """
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTTO") and k != "OTTOPATH"}
    env["OTTO_HOME"] = str(tmp_path / "home")
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == "[]"
    assert home_root.CODE_PACKAGES == ("otto", "typer")


def test_the_code_marker_is_cleared_with_the_cache():
    assert sc.MARKER_FILENAMES["code"] in cache_maintenance.CACHE_FILE_NAMES
