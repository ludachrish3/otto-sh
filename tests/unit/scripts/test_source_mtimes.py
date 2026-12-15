"""A restored bytecode cache is served to unchanged sources only.

:func:`scripts.source_mtimes.sync` hands a source its recorded time
only when its content is the recorded content. These tests drive it in a
private git repository, and the last two with a real interpreter and a real
``PYTHONPYCACHEPREFIX``: the cached bytecode of an unchanged module is used
as it is, and a module edited to the same size, with the same time on disk,
is compiled afresh. The times it hands out are one per content and none a
clock writes, which the copy and rewrite tests below hold it to.
"""

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import source_mtimes as sm
from tests._fixtures.gitrepo import git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.pytest_copy import pytest_copy

_T0 = 1_700_000_000 * 10**9
"""A fixed clock reading for the first sync."""

_FIRST = sm.EPOCH_NS + sm.SYNC_GAP_NS
"""Where a first sync's times start: the counter's start and the gap every sync skips."""

_SCRIPT = CHECKOUT_ROOT / "scripts" / "source_mtimes.py"
"""The command, for the tests that run it in an interpreter of their choosing."""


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


def _times(repo: Path) -> "dict[str, int]":
    return {name: (repo / name).stat().st_mtime_ns for name in ("pkg/a.py", "b.py")}


def test_the_first_sync_gives_every_tracked_source_its_own_time_and_leaves_the_rest(repo, tmp_path):
    cache = tmp_path / "cache"
    untracked_before = (repo / "c.py").stat().st_mtime_ns

    assert sm.sync(repo, cache, now_ns=_T0) == (0, 2)

    assert _times(repo) == {"b.py": _FIRST + 10**9, "pkg/a.py": _FIRST + 2 * 10**9}
    assert (repo / "c.py").stat().st_mtime_ns == untracked_before
    manifest = json.loads((cache / sm.MANIFEST_NAME).read_text())
    assert sorted(manifest["files"]) == ["b.py", "pkg/a.py"]
    assert manifest[sm.HIGH_WATER] == _FIRST + 2 * 10**9


def test_an_unchanged_source_gets_its_recorded_time_back_after_a_fresh_checkout(repo, tmp_path):
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    recorded = _times(repo)
    _fresh_checkout(repo, _T0 + 500 * 10**9)

    assert sm.sync(repo, cache, now_ns=_T0 + 600 * 10**9) == (2, 0)

    assert _times(repo) == recorded


def test_a_changed_source_gets_a_time_this_cache_never_handed_out(repo, tmp_path):
    """Same size and the recorded time on disk: the content decides, and the counter moves on."""
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    recorded = _times(repo)
    (repo / "pkg" / "a.py").write_text("VALUE = 2\n")
    os.utime(repo / "pkg" / "a.py", ns=(recorded["pkg/a.py"], recorded["pkg/a.py"]))

    assert sm.sync(repo, cache, now_ns=_T0) == (1, 1)

    changed = _times(repo)
    assert changed["pkg/a.py"] // 10**9 > max(recorded.values()) // 10**9, "whole seconds"
    assert changed["b.py"] == recorded["b.py"]
    assert json.loads((cache / sm.MANIFEST_NAME).read_text())[sm.HIGH_WATER] == changed["pkg/a.py"]


def test_no_time_is_ever_handed_to_two_contents_or_two_files(repo, tmp_path):
    """1 -> 2 -> 1, and the other file beside it: every time handed out is its own second."""
    cache = tmp_path / "cache"
    module = repo / "pkg" / "a.py"
    seen = []
    for value in (1, 2, 1):
        module.write_text(f"VALUE = {value}\n")
        sm.sync(repo, cache, now_ns=_T0)
        seen.append(module.stat().st_mtime_ns // 10**9)
    seen.append((repo / "b.py").stat().st_mtime_ns // 10**9)
    assert len(set(seen)) == len(seen), seen


def test_no_recorded_time_is_one_the_clock_writes(repo, tmp_path):
    """A file rewritten during the job carries the clock's time, never a recorded one."""
    cache = tmp_path / "cache"

    sm.sync(repo, cache)

    assert max(_times(repo).values()) < time.time_ns() - sm.CLOCK_MARGIN_NS


_SOUND = {
    "version": sm.VERSION,
    sm.CONFIG: hashlib.sha256().hexdigest(),  # the fixture repository tracks no configuration
    sm.REWRITER: sm.rewriter_digest(),  # the pytest running these tests
    sm.HIGH_WATER: sm.EPOCH_NS,
    "files": {},
}
"""A manifest the fixture repository's sync trusts: each case below spoils one thing."""


def test_a_sound_manifest_is_trusted(repo, tmp_path):
    """The control for the cases below: unspoiled, the manifest keeps its bytecode."""
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / sm.MANIFEST_NAME).write_text(json.dumps(_SOUND))
    assert _SOUND[sm.CONFIG] == sm.rewrite_config(repo)
    kept = _mirror(cache, repo / "b.py")
    kept.parent.mkdir(parents=True)
    kept.write_bytes(_COMPILED)

    sm.sync(repo, cache, now_ns=_T0)

    assert kept.exists()


@pytest.mark.parametrize(
    "content",
    [
        None,
        "",
        "not json",
        "[]",
        json.dumps({**_SOUND, "version": 99}),
        json.dumps({"version": sm.VERSION}),
        json.dumps({**_SOUND, sm.HIGH_WATER: 5}),
        json.dumps({**_SOUND, sm.HIGH_WATER: _T0 - 3600 * 10**9}),
        json.dumps({**_SOUND, sm.CONFIG: "another configuration's digest"}),
        json.dumps({key: value for key, value in _SOUND.items() if key != sm.CONFIG}),
        json.dumps({**_SOUND, sm.REWRITER: "another pytest's digest"}),
        json.dumps({key: value for key, value in _SOUND.items() if key != sm.REWRITER}),
    ],
    ids=[
        *["missing", "empty", "not-json", "a-list", "version", "keys", "below-epoch"],
        *["near-clock", "other-config", "no-config", "other-pytest", "no-pytest"],
    ],
)
def test_a_manifest_that_cannot_be_trusted_takes_its_bytecode_with_it(repo, tmp_path, content):
    """Bytecode with no manifest to stand under was stamped with times nobody can account for."""
    cache = tmp_path / "cache"
    orphan = cache / "deep" / "tree" / "a.cpython-310.pyc"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"stale")
    optimized = orphan.with_name("test_a.cpython-310-pytest-9.1.1.pyo")
    optimized.write_bytes(b"stale")
    kept = cache / "deep" / "notes.txt"
    kept.write_text("not bytecode")
    if content is not None:
        (cache / sm.MANIFEST_NAME).write_text(content)

    assert sm.sync(repo, cache, now_ns=_T0) == (0, 2)

    assert not orphan.exists()
    assert not optimized.exists(), "pytest's .pyo is bytecode too"
    assert kept.exists(), "only bytecode is the cache's to delete"
    manifest = json.loads((cache / sm.MANIFEST_NAME).read_text())
    assert manifest["version"] == sm.VERSION
    assert manifest[sm.HIGH_WATER] == _FIRST + 2 * 10**9


_COMPILED = bytes(16) + b"compiled in the job"
"""A stand-in cache file with the header of a pyc validated by time (flags word 0)."""


def _mirror(cache: Path, source: Path, tag: str = "cpython-310", suffix: str = ".pyc") -> Path:
    """Where a cache directory keeps the bytecode of *source*."""
    return cache / source.parent.relative_to("/") / f"{source.stem}.{tag}{suffix}"


def test_a_trusted_manifest_keeps_the_bytecode_of_tracked_sources_only(repo, tmp_path):
    """Untracked and generated files, scratch copies and other trees are not the manifest's."""
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    kept = [
        _mirror(cache, repo / "pkg" / "a.py"),
        _mirror(cache, repo / "b.py", "cpython-310-pytest-9.1.1"),
        _mirror(cache, repo / "b.py", "cpython-310-pytest-9.1.1", ".pyo"),
    ]
    dropped = [
        _mirror(cache, repo / "c.py"),
        _mirror(cache, repo / "c.py", "cpython-310-pytest-9.1.1", ".pyo"),
        _mirror(cache, repo / "pkg" / "generated.py"),
        _mirror(cache, tmp_path / "elsewhere" / "a.py"),
    ]
    for pyc in kept + dropped:
        pyc.parent.mkdir(parents=True, exist_ok=True)
        pyc.write_bytes(b"current")

    assert sm.sync(repo, cache, now_ns=_T0) == (2, 0)

    assert [pyc.exists() for pyc in kept] == [True, True, True]
    assert [pyc.exists() for pyc in dropped] == [False, False, False, False]


def test_bytecode_is_matched_to_its_source_by_the_whole_stem(repo, tmp_path):
    """``a.b.py`` is not ``a.py``: only the cache tag and the suffix are taken off the name.

    A tracked ``a.py`` must not carry over the bytecode of an untracked
    ``a.b.py`` beside it, and a tracked ``d.e.py`` keeps its own, in every
    shape a name takes: the interpreter's, an optimisation level's and
    pytest's, whose tag holds its dotted version.
    """
    cache = tmp_path / "cache"
    (repo / "pkg" / "d.e.py").write_text("DOTTED = 1\n")
    subprocess.run(["git", "add", "pkg/d.e.py"], cwd=repo, env=git_env(tmp_path), check=True)
    sm.sync(repo, cache, now_ns=_T0)
    shapes = [
        ("cpython-310", ".pyc"),
        ("cpython-310.opt-1", ".pyc"),
        ("cpython-310.opt-2", ".pyc"),
        ("cpython-310-pytest-9.1.1", ".pyc"),
        ("cpython-310-pytest-9.1.1", ".pyo"),
        ("pypy311-pp73-pytest-10.0.0.dev3+g1a2b3c4", ".pyc"),
    ]
    kept = [
        _mirror(cache, repo / "pkg" / source, tag, suffix)
        for source in ("a.py", "d.e.py")
        for tag, suffix in shapes
    ]
    dropped = [
        _mirror(cache, repo / "pkg" / source, tag, suffix)
        for source in ("a.b.py", "a.cpython-310.py", "d.py")
        for tag, suffix in shapes
    ]
    # Nothing a compiler names so: no tag at all, and a tag after the optimisation level.
    dropped += [
        _mirror(cache, repo / "pkg" / "a.py").with_name("a.pyc"),
        _mirror(cache, repo / "pkg" / "a.py", "opt-1.cpython-310"),
    ]
    for pyc in kept + dropped:
        pyc.parent.mkdir(parents=True, exist_ok=True)
        pyc.write_bytes(b"current")

    sm.sync(repo, cache, now_ns=_T0)

    assert [str(pyc.name) for pyc in kept if not pyc.exists()] == []
    assert [str(pyc.name) for pyc in dropped if pyc.exists()] == []


def _bytecode(cache: Path) -> "list[str]":
    return sorted(str(pyc.relative_to(cache)) for pyc in cache.rglob("*.py[co]"))


def test_a_prune_leaves_exactly_what_the_next_sync_would_keep(repo, tmp_path):
    """What a job compiles beside its tracked sources is dropped before the cache is saved.

    A test run fills the directory with the bytecode of the standard library,
    of installed packages and of scratch files. Saved as it is, every later
    job would download all of it and delete it in its sync.
    """
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    for source, tag in (
        (repo / "pkg" / "a.py", "cpython-310"),
        (repo / "b.py", "cpython-310-pytest-9.1.1"),
        (repo / "c.py", "cpython-310"),
        (repo / ".nox" / "lib" / "site-packages" / "dep.py", "cpython-310"),
        (tmp_path / "stdlib" / "json.py", "cpython-310"),
    ):
        pyc = _mirror(cache, source, tag)
        pyc.parent.mkdir(parents=True, exist_ok=True)
        pyc.write_bytes(_COMPILED)
    optimized = _mirror(cache, repo / "c.py", "cpython-310-pytest-9.1.1", ".pyo")
    optimized.write_bytes(_COMPILED)
    synced = tmp_path / "synced"
    shutil.copytree(cache, synced)
    manifest = (cache / sm.MANIFEST_NAME).read_bytes()
    times = _times(repo)

    assert sm.prune(repo, cache, now_ns=_T0) == 4

    sm.sync(repo, synced, now_ns=_T0)
    assert _bytecode(cache) == _bytecode(synced)
    assert len(_bytecode(cache)) == len(("pkg/a.py", "b.py"))
    assert (cache / sm.MANIFEST_NAME).read_bytes() == manifest, "a prune records nothing"
    assert _times(repo) == times, "a prune sets no time"


def test_a_prune_under_a_manifest_that_cannot_be_trusted_leaves_no_bytecode(repo, tmp_path):
    """The next sync would delete all of it, so none of it is worth saving."""
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    pyc = _mirror(cache, repo / "pkg" / "a.py")
    pyc.parent.mkdir(parents=True)
    pyc.write_bytes(_COMPILED)
    (cache / sm.MANIFEST_NAME).write_text("not json")

    assert sm.prune(repo, cache, now_ns=_T0) == 1

    assert _bytecode(cache) == []
    assert (cache / sm.MANIFEST_NAME).read_text() == "not json"


def test_a_prune_after_pytest_changed_keeps_no_module_the_old_pytest_rewrote(repo, tmp_path):
    """A rewritten module's name holds the pytest version, its source is still a tracked one.

    Kept by the rule for tracked sources, the old pytest's modules would be
    saved with every cache for as long as their tests exist, and never read
    again. The manifest names the pytest that wrote its bytecode, so after
    pytest changes nothing of the old one's is kept, a plain module's
    bytecode included: the next sync compiles under the new pytest.
    """
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    old = _mirror(cache, repo / "b.py", "cpython-310-pytest-9.0.0")
    plain = _mirror(cache, repo / "pkg" / "a.py")
    for pyc in (old, plain):
        pyc.parent.mkdir(parents=True, exist_ok=True)
        pyc.write_bytes(_COMPILED)
    manifest = json.loads((cache / sm.MANIFEST_NAME).read_text())
    assert manifest[sm.REWRITER] == sm.rewriter_digest(), "the sync names the pytest it ran under"
    (cache / sm.MANIFEST_NAME).write_text(json.dumps({**manifest, sm.REWRITER: "pytest 9.0.0"}))

    assert sm.prune(repo, cache, now_ns=_T0) == 2

    assert _bytecode(cache) == []


def test_the_command_prunes_the_named_cache(repo, tmp_path, capsys):
    cache = tmp_path / "cache"
    sm.sync(repo, cache)
    kept = _mirror(cache, repo / "b.py")
    dropped = _mirror(cache, tmp_path / "stdlib" / "json.py")
    for pyc in (kept, dropped):
        pyc.parent.mkdir(parents=True, exist_ok=True)
        pyc.write_bytes(_COMPILED)
    capsys.readouterr()

    assert sm.main(["prune", "--cache", str(cache), "--root", str(repo)]) == 0

    assert "1 bytecode files of no tracked source" in capsys.readouterr().out
    assert kept.exists()
    assert not dropped.exists()


@pytest.mark.parametrize("optimize", [None, "1"], ids=["debug", "optimized"])
def test_pytest_never_passes_a_regenerated_untracked_test_on_restored_bytecode(
    repo, tmp_path, optimize
):
    """A generated test file: same path, size and time in two runs, another content.

    The sync cannot give an untracked file a time, so it carries none of its
    bytecode over; the control shows pytest passing the red file without it.
    Under ``PYTHONOPTIMIZE`` pytest keeps its rewritten modules as ``.pyo``,
    and those are bytecode like any other.
    """
    cache = tmp_path / "cache"
    test = repo / "test_generated.py"
    stamp = 1_800_000_020 * 10**9
    env = {"PYTHONPYCACHEPREFIX": str(cache), "PATH": os.environ.get("PATH", "")}
    if optimize:
        env["PYTHONOPTIMIZE"] = optimize

    def outcome(body: str, *, synced: bool) -> int:
        test.write_text(f"def test_it():\n    assert {body}\n")
        os.utime(test, ns=(stamp, stamp))
        if synced:
            sm.sync(repo, cache, now_ns=_T0)
        return subprocess.run(
            [
                *[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                *["-p", "no:randomly", "-o", "addopts=", "--rootdir", str(repo), str(test)],
            ],
            cwd=repo,
            env=env,
            capture_output=True,
            check=False,
        ).returncode

    assert outcome("1 == 1", synced=True) == 0
    kept = "*.pyo" if optimize else "*.pyc"
    assert list(cache.rglob(f"test_generated.*-pytest-{kept}")), "pytest kept no rewritten module"
    assert outcome("1 == 2", synced=False) == 0, "control: the stale rewritten module runs"
    assert outcome("1 == 1", synced=True) == 0
    assert outcome("1 == 2", synced=True) == 1


@pytest.mark.parametrize("time", ["yesterday", 5, 10**30])
def test_a_record_of_the_wrong_shape_counts_as_changed(repo, tmp_path, time):
    """A time that is no integer, or none this cache's counter handed out."""
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    manifest = cache / sm.MANIFEST_NAME
    data = json.loads(manifest.read_text())
    data["files"]["b.py"] = [data["files"]["b.py"][0], time]
    manifest.write_text(json.dumps(data))

    assert sm.sync(repo, cache, now_ns=_T0) == (1, 1)


def test_a_recorded_time_moved_by_a_small_sum_is_never_handed_to_that_file(repo, tmp_path):
    """A test adds a second to the last file renewed, compiles, and takes it off again.

    The moved time must not be the next one the counter gives the file: the
    bytecode compiled under it would then stand for the file's next content.
    """
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    module = repo / "pkg" / "a.py"
    moved = {module.stat().st_mtime_ns + shift * 10**9 for shift in range(-120, 121)}

    module.write_text("VALUE = 2\n")
    sm.sync(repo, cache, now_ns=_T0)

    assert module.stat().st_mtime_ns not in moved


def test_a_sync_that_dies_part_way_never_hands_its_times_out_again(repo, tmp_path, monkeypatch):
    """The manifest is on disk before any time is set, so the counter has moved on."""
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    module = repo / "pkg" / "a.py"
    module.write_text("VALUE = 2\n")
    given = []

    def dying_utime(path, ns):
        given.append(ns[0])
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(sm.os, "utime", dying_utime)
        with pytest.raises(KeyboardInterrupt):
            sm.sync(repo, cache, now_ns=_T0)
    lost = json.loads((cache / sm.MANIFEST_NAME).read_text())["files"]["pkg/a.py"][1]

    module.write_text("VALUE = 3\n")
    sm.sync(repo, cache, now_ns=_T0)

    assert given, "the sync died before it set a time"
    assert module.stat().st_mtime_ns > lost


def _import_value(repo: Path, prefix: Path, *options: str) -> str:
    """``pkg.a.VALUE`` as a new interpreter imports it, bytecode under *prefix*."""
    (repo / "pkg" / "__init__.py").touch()
    done = subprocess.run(
        [sys.executable, *options, "-c", "import pkg.a; print(pkg.a.VALUE)"],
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
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    assert _import_value(repo, cache) == "1"
    written = _cached(cache).stat().st_mtime_ns

    _fresh_checkout(repo, _T0 + 500 * 10**9)
    sm.sync(repo, cache, now_ns=_T0 + 600 * 10**9)

    assert _import_value(repo, cache) == "1"
    assert _cached(cache).stat().st_mtime_ns == written, "the cached bytecode was recompiled"


def test_python_never_serves_restored_bytecode_to_an_edited_module(repo, tmp_path):
    """The safety: same size, same time on disk as the cached bytecode records, new content.

    Without the sync this is exactly the stale hit (the control below shows
    Python serving the old value); with it the edit is what runs.
    """
    cache = tmp_path / "cache"
    module = repo / "pkg" / "a.py"
    sm.sync(repo, cache, now_ns=_T0)
    assert _import_value(repo, cache) == "1"
    recorded = module.stat().st_mtime_ns

    module.write_text("VALUE = 2\n")
    os.utime(module, ns=(recorded, recorded))
    assert _import_value(repo, cache) == "1", "control: unsynced, Python serves the stale file"

    sm.sync(repo, cache, now_ns=_T0)
    assert _import_value(repo, cache) == "2"


@pytest.mark.parametrize("mode", ["UNCHECKED_HASH", "CHECKED_HASH"])
def test_python_never_serves_a_restored_hash_based_pyc_to_an_edited_module(repo, tmp_path, mode):
    """A pyc validated by hash, or by nothing, is not carried over (PEP 552).

    The sync invalidates by giving a changed source a new time, and Python
    reads no time for a hash-based pyc: an unchecked one is served whatever
    the source says, and a checked one is served unchecked as well under
    ``--check-hash-based-pycs never``. Neither stands under the manifest.
    """
    import py_compile

    cache = tmp_path / "cache"
    module = repo / "pkg" / "a.py"
    sm.sync(repo, cache, now_ns=_T0)
    (repo / "pkg" / "__init__.py").touch()
    compiled = Path(
        subprocess.run(
            [
                *[sys.executable, "-c"],
                (
                    "import py_compile, sys; print(py_compile.compile(sys.argv[1], doraise=True, "
                    "invalidation_mode=py_compile.PycInvalidationMode[sys.argv[2]]))"
                ),
                *[str(module), mode],
            ],
            cwd=repo,
            env={"PYTHONPYCACHEPREFIX": str(cache), "PATH": os.environ.get("PATH", "")},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    assert compiled.is_relative_to(cache)
    assert py_compile.PycInvalidationMode[mode].name == mode
    by_time = _mirror(cache, repo / "b.py", compiled.name.split(".", 1)[1].removesuffix(".pyc"))
    by_time.write_bytes(compiled.read_bytes()[:4] + bytes(12) + b"a timestamp pyc's header")

    module.write_text("VALUE = 2\n")
    never = ["--check-hash-based-pycs", "never"]
    assert _import_value(repo, cache, *never) == "1", "control: unsynced, the stale pyc is served"

    sm.sync(repo, cache, now_ns=_T0)

    assert _import_value(repo, cache, *never) == "2"
    assert _import_value(repo, cache) == "2"
    assert by_time.exists(), "a pyc validated by time stays the manifest's"


def test_python_runs_a_module_rewritten_after_the_sync(repo, tmp_path):
    """A same-size rewrite during the job, with no second sync: the edit is what runs."""
    cache = tmp_path / "cache"
    sm.sync(repo, cache)
    assert _import_value(repo, cache) == "1"

    (repo / "pkg" / "a.py").write_text("VALUE = 2\n")

    assert _import_value(repo, cache) == "2"


def test_python_tells_apart_two_sources_copied_to_one_path_with_their_times(repo, tmp_path):
    """Two same-size sources copied, times kept, to one path in turn (a test's scratch copy).

    The copy's bytecode is found by path, time and size alone, so two sources
    sharing a time would let the second copy run the first one's bytecode.
    """
    cache = tmp_path / "cache"
    (repo / "pkg" / "other.py").write_text("VALUE = 2\n")
    subprocess.run(["git", "add", "pkg/other.py"], cwd=repo, env=git_env(tmp_path), check=True)
    sm.sync(repo, cache, now_ns=_T0)
    scratch = tmp_path / "scratch"
    (scratch / "pkg").mkdir(parents=True)

    values = []
    for source in ("a.py", "other.py"):
        shutil.copy2(repo / "pkg" / source, scratch / "pkg" / "a.py")
        values.append(_import_value(scratch, cache))

    assert values == ["1", "2"]


def test_pytest_never_passes_an_edited_test_on_restored_rewritten_bytecode(repo, tmp_path):
    """pytest's own cache of rewritten test modules: same size, same time on disk, now red."""
    cache = tmp_path / "cache"
    test = repo / "test_case.py"
    test.write_text("def test_it():\n    assert 1 == 1\n")
    subprocess.run(["git", "add", "test_case.py"], cwd=repo, env=git_env(tmp_path), check=True)

    def outcome() -> int:
        return subprocess.run(
            [
                *[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                *["-p", "no:randomly", "-o", "addopts=", "--rootdir", str(repo), str(test)],
            ],
            cwd=repo,
            env={"PYTHONPYCACHEPREFIX": str(cache), "PATH": os.environ.get("PATH", "")},
            capture_output=True,
            check=False,
        ).returncode

    sm.sync(repo, cache, now_ns=_T0)
    assert outcome() == 0
    assert list(cache.rglob("test_case.*-pytest-*.pyc")), "pytest kept no rewritten module"
    recorded = test.stat().st_mtime_ns

    test.write_text("def test_it():\n    assert 1 == 2\n")
    os.utime(test, ns=(recorded, recorded))
    assert outcome() == 0, "control: unsynced, pytest runs the stale rewritten module"

    sm.sync(repo, cache, now_ns=_T0)
    assert outcome() == 1


_PASS_HOOK = """
def pytest_assertion_pass(item, lineno, orig, expl):
    raise RuntimeError("the assertion pass hook ran")
"""


def test_pytest_never_runs_bytecode_rewritten_under_another_configuration(repo, tmp_path):
    """Warm must be cold: what pytest's rewriter emits depends on its configuration.

    ``enable_assertion_pass_hook`` makes the rewriter call a hook after every
    passing assertion, and nothing in a rewritten module's name or header
    says which way it was written. A change that leaves the test alone,
    turns the option on and adds a hook that raises is red on a cold cache;
    on bytecode restored from before the change the hook was never called.
    """
    cache = tmp_path / "cache"
    test = repo / "test_case.py"
    test.write_text("def test_it():\n    assert 1 == 1\n")
    config = repo / "pyproject.toml"
    config.write_text("[tool.pytest.ini_options]\nminversion = '7'\n")
    env = git_env(tmp_path)
    subprocess.run(["git", "add", "test_case.py", "pyproject.toml"], cwd=repo, env=env, check=True)

    def outcome(prefix: Path) -> int:
        return subprocess.run(
            [
                *[sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                *["-p", "no:randomly", "-o", "addopts=", "--rootdir", str(repo), str(test)],
            ],
            cwd=repo,
            env={"PYTHONPYCACHEPREFIX": str(prefix), "PATH": os.environ.get("PATH", "")},
            capture_output=True,
            check=False,
        ).returncode

    sm.sync(repo, cache, now_ns=_T0)
    assert outcome(cache) == 0
    assert list(cache.rglob("test_case.*-pytest-*.pyc")), "pytest kept no rewritten module"

    config.write_text(
        "[tool.pytest.ini_options]\nminversion = '7'\nenable_assertion_pass_hook = true\n"
    )
    (repo / "conftest.py").write_text(_PASS_HOOK)
    subprocess.run(["git", "add", "conftest.py"], cwd=repo, env=env, check=True)
    _fresh_checkout(repo, _T0 + 500 * 10**9)
    assert outcome(tmp_path / "cold") == 1, "control: on no cache at all, the hook fails the test"

    counts = sm.sync(repo, cache, now_ns=_T0 + 600 * 10**9)

    assert outcome(cache) == 1
    assert counts == (0, 4), "the manifest of another configuration is not trusted at all"


def test_pytest_never_runs_bytecode_another_build_of_it_rewrote(repo, tmp_path):
    """Warm must be cold: what pytest's rewriter emits depends on its code, which no name records.

    A pytest whose rewriter changed under the same version (patched in place,
    built from another commit) names its rewritten modules as the one before
    it did and validates them by the test's time and size alone. Here the
    changed rewriter adds a failing test to every module it rewrites: on a
    cold cache the run is red, and on bytecode the installed pytest wrote
    the added test never ran. The sync runs as CI runs it, a command in the
    interpreter the tests run in, which here imports the changed copy.
    """
    cache = tmp_path / "cache"
    test = repo / "test_case.py"
    test.write_text("def test_it():\n    assert 1 == 1\n")
    subprocess.run(["git", "add", "test_case.py"], cwd=repo, env=git_env(tmp_path), check=True)
    changed = pytest_copy(tmp_path / "changed", rewriter_changed=True)

    def run(argv: "list[str]", prefix: Path, pytest_at: "Path | None") -> int:
        env = {**git_env(tmp_path), "PYTHONPYCACHEPREFIX": str(prefix)}
        if pytest_at is not None:
            env["PYTHONPATH"] = str(pytest_at)
        return subprocess.run(
            [sys.executable, *argv], cwd=repo, env=env, capture_output=True, check=False
        ).returncode

    def sync(pytest_at: "Path | None" = None) -> int:
        # Its own bytecode elsewhere, as in CI: compiled into the cache, the
        # stdlib it imports would be bytecode there with no manifest yet.
        argv = [str(_SCRIPT), "sync", "--cache", str(cache), "--root", str(repo)]
        return run(argv, tmp_path / "tool", pytest_at)

    def outcome(pytest_at: "Path | None" = None, prefix: Path = cache) -> int:
        return run(
            [
                *["-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly"],
                *["-o", "addopts=", "--rootdir", str(repo), str(test)],
            ],
            prefix,
            pytest_at,
        )

    assert sync() == 0
    assert outcome() == 0
    assert list(cache.rglob("test_case.*-pytest-*.pyc")), "pytest kept no rewritten module"
    assert outcome(changed, tmp_path / "cold") == 1, "control: cold, the changed rewriter is red"
    assert outcome(changed) == 0, "control: unsynced, the installed pytest's bytecode runs"

    assert sync(changed) == 0

    assert outcome(changed) == 1


def test_the_rewrite_configuration_is_every_tracked_pytest_configuration_file(repo, tmp_path):
    """One digest over whatever pytest could read its options from, wherever it lies."""
    env = git_env(tmp_path)
    seen = [sm.rewrite_config(repo)]

    def tracked(name: str, text: str) -> None:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        subprocess.run(["git", "add", name], cwd=repo, env=env, check=True)
        seen.append(sm.rewrite_config(repo))

    tracked("pyproject.toml", "[tool.pytest.ini_options]\nminversion = '7'\n")
    tracked("pkg/pytest.ini", "[pytest]\n")
    tracked("pkg/pytest.ini", "[pytest]\nenable_assertion_pass_hook = true\n")
    tracked("tox.ini", "[pytest]\n")
    tracked("setup.cfg", "[tool:pytest]\n")
    tracked("pkg/deep/.pytest.ini", "[pytest]\n")
    tracked("pytest.toml", "[pytest]\n")
    assert len(set(seen)) == len(seen), "every one of these changes the configuration"

    (repo / "untracked" / "pytest.ini").parent.mkdir()
    (repo / "untracked" / "pytest.ini").write_text("[pytest]\n")
    (repo / "b.py").write_text("OTHER = 2\n")
    assert sm.rewrite_config(repo) == seen[-1], "a source, or a file git does not track, is not"


def test_a_pyproject_counts_by_its_pytest_table_where_the_interpreter_can_read_it(repo, tmp_path):
    """A dependency bump or a version in ``pyproject.toml`` does not cost a cold cache.

    Before Python 3.11 there is no ``tomllib`` to find the table with, and the
    whole file counts: more than pytest reads, never less.
    """
    reads_tables = importlib.util.find_spec("tomllib") is not None
    config = repo / "pyproject.toml"
    config.write_text("[project]\nversion = '1'\n[tool.pytest.ini_options]\nminversion = '7'\n")
    subprocess.run(["git", "add", "pyproject.toml"], cwd=repo, env=git_env(tmp_path), check=True)
    before = sm.rewrite_config(repo)

    config.write_text("[project]\nversion = '2'\n[tool.pytest.ini_options]\nminversion = '7'\n")
    assert (sm.rewrite_config(repo) == before) is reads_tables

    config.write_text("[project]\nversion = '2'\n[tool.pytest.ini_options]\nminversion = '8'\n")
    assert sm.rewrite_config(repo) != before
    config.write_text("[project\n")
    assert sm.rewrite_config(repo) not in (before, ""), "unreadable: the whole file counts"


def test_the_command_prints_the_rewrite_configuration(repo, capsys):
    assert sm.main(["config", "--root", str(repo)]) == 0
    assert capsys.readouterr().out.strip() == sm.rewrite_config(repo)


def test_the_rewriter_is_the_code_of_the_pytest_the_interpreter_imports(tmp_path):
    """By content: the same code elsewhere is the same pytest, a changed rewriter another one.

    The command runs where ``PYTHONPATH`` puts a copy first, so it names the
    copy: the pytest that interpreter would run, which is the one whose
    bytecode the cache would hold. Its version and metadata are the
    installed ones in all three cases.
    """

    def named(pytest_at: Path) -> str:
        ran = subprocess.run(
            [sys.executable, str(_SCRIPT), "rewriter"],
            env={"PYTHONPATH": str(pytest_at), "PATH": ""},
            capture_output=True,
            text=True,
            check=True,
        )
        return ran.stdout.strip()

    installed = sm.rewriter_digest()
    assert named(pytest_copy(tmp_path / "copy")) == installed
    assert named(pytest_copy(tmp_path / "changed", rewriter_changed=True)) != installed
    assert len(installed) == len(hashlib.sha256().hexdigest())


@pytest.mark.parametrize("command", ["sync", "prune", "rewriter"])
def test_the_command_refuses_an_interpreter_that_imports_no_pytest(repo, tmp_path, command):
    """It cannot name the pytest the cache is trusted under, so it touches nothing.

    ``python3`` on a runner is such an interpreter; ``uv run`` gives it the
    tests' environment.
    """
    cache = tmp_path / "cache"
    sm.sync(repo, cache, now_ns=_T0)
    kept = _mirror(cache, repo / "b.py")
    kept.parent.mkdir(parents=True)
    kept.write_bytes(_COMPILED)
    manifest = (cache / sm.MANIFEST_NAME).read_bytes()
    times = _times(repo)

    ran = subprocess.run(
        # -S: no site directory, so no pytest to find.
        [sys.executable, "-S", str(_SCRIPT), command, "--cache", str(cache), "--root", str(repo)],
        env=git_env(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )

    assert (ran.returncode, ran.stdout) == (2, "")
    assert "imports no pytest package" in ran.stderr
    assert "uv run" in ran.stderr
    assert kept.exists()
    assert (cache / sm.MANIFEST_NAME).read_bytes() == manifest
    assert _times(repo) == times


def test_the_command_syncs_the_named_cache(repo, tmp_path, capsys):
    cache = tmp_path / "cache"

    assert sm.main(["sync", "--cache", str(cache), "--root", str(repo)]) == 0

    assert "0 unchanged sources given their recorded time, 2 changed" in capsys.readouterr().out
    assert sorted(json.loads((cache / sm.MANIFEST_NAME).read_text())["files"]) == [
        "b.py",
        "pkg/a.py",
    ]


@pytest.mark.parametrize("command", ["sync", "prune"])
def test_the_command_refuses_a_directory_of_bytecode_it_never_recorded(
    repo, tmp_path, capsys, command
):
    """Pointed at a cache it did not make, the command deletes nothing.

    The suite's local bytecode directory is shared by every checkout on the
    machine and holds no manifest: a sync there would find no bytecode of
    this checkout's it can trust and delete every other checkout's. In CI
    the directory is empty or was saved with its manifest, so this never
    stops a job.
    """
    cache = tmp_path / "shared"
    others = _mirror(cache, tmp_path / "another-checkout" / "pkg" / "a.py")
    others.parent.mkdir(parents=True)
    others.write_bytes(_COMPILED)
    times = _times(repo)

    assert sm.main([command, "--cache", str(cache), "--root", str(repo)]) == 2

    said = capsys.readouterr()
    assert said.out == ""
    assert "holds bytecode and no manifest" in said.err
    assert "--take-over" in said.err
    assert others.exists()
    assert not (cache / sm.MANIFEST_NAME).exists()
    assert _times(repo) == times

    assert sm.main([command, "--cache", str(cache), "--root", str(repo), "--take-over"]) == 0
    assert not others.exists()


def test_the_command_takes_an_empty_directory_and_one_with_a_manifest_unasked(repo, tmp_path):
    """What CI gives it: no cache yet, or a restored one, whose manifest came with it."""
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "notes.txt").write_text("no bytecode")
    assert sm.main(["sync", "--cache", str(cache), "--root", str(repo)]) == 0

    stray = _mirror(cache, tmp_path / "elsewhere" / "a.py")
    stray.parent.mkdir(parents=True)
    stray.write_bytes(_COMPILED)
    (cache / sm.MANIFEST_NAME).write_text("a manifest of a layout long gone")
    assert sm.main(["sync", "--cache", str(cache), "--root", str(repo)]) == 0
    assert not stray.exists(), "an untrusted manifest still takes its bytecode with it"
