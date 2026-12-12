"""A restored bytecode cache is served to unchanged sources only.

:func:`scripts.source_mtimes.sync` hands a source its recorded time
only when its content is the recorded content. These tests drive it in a
private git repository, and the last two with a real interpreter and a real
``PYTHONPYCACHEPREFIX``: the cached bytecode of an unchanged module is used
as it is, and a module edited to the same size, with the same time on disk,
is compiled afresh.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import source_mtimes as sm
from tests._fixtures.gitrepo import git_env

_T0 = 1_700_000_000 * 10**9
"""A fixed clock reading for the first sync."""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repository tracking ``pkg/a.py`` and ``b.py``; ``c.py`` is untracked."""
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("VALUE = 1\n")
    (root / "b.py").write_text("OTHER = 1\n")
    env = git_env(tmp_path)
    for words in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "first"]):
        subprocess.run(["git", *words], cwd=root, env=env, check=True)
    (root / "c.py").write_text("UNTRACKED = 1\n")
    return root


def _fresh_checkout(root: Path, at_ns: int) -> None:
    """Stamp every file under *root* with *at_ns*, as a new checkout would."""
    for path in root.rglob("*.py"):
        os.utime(path, ns=(at_ns, at_ns))


def test_the_first_sync_renews_every_tracked_source_and_leaves_the_rest(repo, tmp_path):
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME
    untracked_before = (repo / "c.py").stat().st_mtime_ns

    assert sm.sync(repo, manifest, now_ns=_T0) == (0, 2)

    renewed = _T0 + 10**9
    assert (repo / "pkg" / "a.py").stat().st_mtime_ns == renewed
    assert (repo / "b.py").stat().st_mtime_ns == renewed
    assert (repo / "c.py").stat().st_mtime_ns == untracked_before
    assert sorted(json.loads(manifest.read_text())["files"]) == ["b.py", "pkg/a.py"]


def test_an_unchanged_source_gets_its_recorded_time_back_after_a_fresh_checkout(repo, tmp_path):
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME
    sm.sync(repo, manifest, now_ns=_T0)
    recorded = (repo / "b.py").stat().st_mtime_ns
    _fresh_checkout(repo, _T0 + 500 * 10**9)

    assert sm.sync(repo, manifest, now_ns=_T0 + 600 * 10**9) == (2, 0)

    assert (repo / "b.py").stat().st_mtime_ns == recorded
    assert (repo / "pkg" / "a.py").stat().st_mtime_ns == recorded


def test_a_changed_source_gets_a_time_no_earlier_manifest_ever_recorded(repo, tmp_path):
    """Same size, and a clock that reads EARLIER than the first sync's: still a new time."""
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME
    sm.sync(repo, manifest, now_ns=_T0)
    recorded = (repo / "pkg" / "a.py").stat().st_mtime_ns
    (repo / "pkg" / "a.py").write_text("VALUE = 2\n")
    os.utime(repo / "pkg" / "a.py", ns=(recorded, recorded))

    assert sm.sync(repo, manifest, now_ns=_T0 - 10**12) == (1, 1)

    changed = (repo / "pkg" / "a.py").stat().st_mtime_ns
    assert changed // 10**9 > recorded // 10**9, "a .pyc compares whole seconds"
    assert (repo / "b.py").stat().st_mtime_ns == recorded
    assert json.loads(manifest.read_text())[sm.HIGH_WATER] == changed


def test_a_content_that_returns_never_gets_a_time_another_content_had(repo, tmp_path):
    """1 -> 2 -> 1: each sync of a changed content moves above the high-water mark."""
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME
    module = repo / "pkg" / "a.py"
    seen = []
    for value in (1, 2, 1):
        module.write_text(f"VALUE = {value}\n")
        sm.sync(repo, manifest, now_ns=_T0)
        seen.append(module.stat().st_mtime_ns)
    assert seen == sorted(set(seen)), seen


@pytest.mark.parametrize(
    "content",
    ["", "not json", "[]", '{"version": 99, "files": {}, "high_water_ns": 0}', '{"version": 1}'],
)
def test_a_manifest_that_cannot_be_trusted_is_ignored(repo, tmp_path, content):
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME
    manifest.parent.mkdir()
    manifest.write_text(content)

    assert sm.sync(repo, manifest, now_ns=_T0) == (0, 2)
    assert json.loads(manifest.read_text())["version"] == sm.VERSION


def test_a_record_of_the_wrong_shape_counts_as_changed(repo, tmp_path):
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME
    sm.sync(repo, manifest, now_ns=_T0)
    data = json.loads(manifest.read_text())
    data["files"]["b.py"] = [data["files"]["b.py"][0], "yesterday"]
    manifest.write_text(json.dumps(data))

    assert sm.sync(repo, manifest, now_ns=_T0) == (1, 1)


def _import_value(repo: Path, prefix: Path) -> str:
    """``pkg.a.VALUE`` as a new interpreter imports it, bytecode under *prefix*."""
    (repo / "pkg" / "__init__.py").touch()
    done = subprocess.run(
        [sys.executable, "-c", "import pkg.a; print(pkg.a.VALUE)"],
        cwd=repo,
        env={"PYTHONPYCACHEPREFIX": str(prefix), "PATH": os.environ.get("PATH", "")},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _cached(prefix: Path) -> Path:
    [pyc] = prefix.rglob("a.*.pyc")
    return pyc


def test_python_serves_the_restored_bytecode_of_an_unchanged_module(repo, tmp_path):
    """The saving: after a fresh checkout and a sync, the cached file is used, not rewritten."""
    prefix = tmp_path / "cache"
    manifest = prefix / sm.MANIFEST_NAME
    sm.sync(repo, manifest, now_ns=_T0)
    assert _import_value(repo, prefix) == "1"
    written = _cached(prefix).stat().st_mtime_ns

    _fresh_checkout(repo, _T0 + 500 * 10**9)
    sm.sync(repo, manifest, now_ns=_T0 + 600 * 10**9)

    assert _import_value(repo, prefix) == "1"
    assert _cached(prefix).stat().st_mtime_ns == written, "the cached bytecode was recompiled"


def test_python_never_serves_restored_bytecode_to_an_edited_module(repo, tmp_path):
    """The safety: same size, same time on disk as the cached bytecode records, new content.

    Without the sync this is exactly the stale hit (the control below shows
    Python serving the old value); with it the edit is what runs.
    """
    prefix = tmp_path / "cache"
    manifest = prefix / sm.MANIFEST_NAME
    module = repo / "pkg" / "a.py"
    sm.sync(repo, manifest, now_ns=_T0)
    assert _import_value(repo, prefix) == "1"
    recorded = module.stat().st_mtime_ns

    module.write_text("VALUE = 2\n")
    os.utime(module, ns=(recorded, recorded))
    assert _import_value(repo, prefix) == "1", "control: unsynced, Python serves the stale file"

    sm.sync(repo, manifest, now_ns=_T0)
    assert _import_value(repo, prefix) == "2"


def test_the_command_syncs_the_named_manifest(repo, tmp_path, capsys):
    manifest = tmp_path / "cache" / sm.MANIFEST_NAME

    assert sm.main(["sync", "--manifest", str(manifest), "--root", str(repo)]) == 0

    assert "0 unchanged sources given their recorded time, 2 changed" in capsys.readouterr().out
    assert sorted(json.loads(manifest.read_text())["files"]) == ["b.py", "pkg/a.py"]
