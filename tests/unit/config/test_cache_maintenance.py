import os
import time
from pathlib import Path

import pytest

from otto.config.home import workspace_key
from tests._fixtures.cache_workspace import OLD, SESSION_DIR_BYTES, SUBCACHES, YOUNG, _mk_workspace


def test_matcher_accepts_a_real_workspace_key(tmp_path):
    """Couples the matcher to the LIVE key format — format drift breaks loudly."""
    from otto.config.cache_maintenance import prune

    real_key = workspace_key([tmp_path / "some-project"])
    ws = _mk_workspace(tmp_path, real_key)
    report = prune(tmp_path)
    assert ws / SUBCACHES in report.files_removed


def test_prune_age_boundary(tmp_path):
    from otto.config.cache_maintenance import prune

    old = _mk_workspace(tmp_path, "aaaaaaaa-old", cache_age=OLD)
    young = _mk_workspace(tmp_path, "bbbbbbbb-young", cache_age=YOUNG)
    report = prune(tmp_path, max_age_days=60)
    assert old / SUBCACHES in report.files_removed
    assert (young / SUBCACHES).is_dir()
    assert young in report.retained_young
    assert not old.exists()  # emptied -> rmdir'd
    assert old in report.dirs_removed


def test_prune_never_touches_an_env_bearing_dir_itself(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "cccccccc-active", cache_age=OLD, env=True)
    report = prune(tmp_path)
    assert not (ws / SUBCACHES).exists()  # cache file goes
    assert (ws / "env" / "bin" / "python").exists()  # venv survives
    assert ws.exists()
    assert ws in report.retained_nonempty


def test_prune_removes_the_sidecar_too(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "dddddddd-side", cache_age=OLD, sidecar=True)
    prune(tmp_path)
    assert not ws.exists()  # both files gone, dir emptied


def test_prune_ignores_non_matching_names(tmp_path):
    from otto.config.cache_maintenance import prune

    # Not a workspace key and not a named home-record directory: never reached.
    trap = tmp_path / "operator-notes"
    trap.mkdir()
    (trap / "completion_cache.json").write_text("{}")
    (tmp_path / "settings.toml").write_text("")  # scaffold-exempt: decoy prune must not touch
    report = prune(tmp_path, age_blind=True)
    assert (trap / "completion_cache.json").is_file()
    assert (tmp_path / "settings.toml").is_file()
    assert report.files_removed == []


def test_prune_skips_symlinked_candidates(tmp_path):
    from otto.config.cache_maintenance import prune

    real = tmp_path / "elsewhere"
    real.mkdir()
    (real / "completion_cache.json").write_text("{}")
    (tmp_path / "eeeeeeee-link").symlink_to(real)
    prune(tmp_path, age_blind=True)
    assert (real / "completion_cache.json").is_file()


def test_dry_run_removes_nothing_but_reports_everything(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "ffffffff-dry", cache_age=OLD)
    report = prune(tmp_path, dry_run=True)
    assert ws / SUBCACHES in report.files_removed
    assert report.bytes_freed > 0
    assert (ws / SUBCACHES).is_dir()
    assert ws.exists()


def test_clear_workspace_is_single_dir_and_keeps_the_dir(tmp_path):
    from otto.config.cache_maintenance import clear_workspace

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=YOUNG, legacy=True, sidecar=True)
    report = clear_workspace(ws)
    assert sorted(p.name for p in report.files_removed) == [
        "completion_cache.json",
        "remote_completion_cache.json",
        SUBCACHES.name,
    ]
    assert ws.exists()
    assert not (ws / "completion").exists()


def test_iter_workspaces_sorts_oldest_first_and_sees_env(tmp_path):
    """[Fix round 2, controller ruling] The sort key MUST be `oldest_cache_mtime`,
    the same field `otto cache info` renders in its age column — a mixed-age
    workspace (very old primary, very fresh sidecar) proves the two agree:
    sorting by `newest_cache_mtime` instead would put it last (its freshest
    file is the youngest of the three), even though the number rendered next
    to it (its OLDEST file) is the oldest of the three."""
    from otto.config.cache_maintenance import iter_workspaces

    _mk_workspace(tmp_path, "11111111-young", cache_age=YOUNG)
    _mk_workspace(tmp_path, "22222222-old", cache_age=OLD, env=True)
    _mk_workspace(
        tmp_path,
        "33333333-mixed",
        cache_age=70 * 86400,  # older than "old"'s 61d -- must sort FIRST
        sidecar=True,
        sidecar_age=1 * 86400,  # but its freshest file is the youngest of the three
    )
    infos = iter_workspaces(tmp_path)
    assert [i.key for i in infos] == ["33333333-mixed", "22222222-old", "11111111-young"]
    assert infos[0].has_env is False
    assert infos[1].has_env
    assert not infos[2].has_env
    # The rendered age column and the sort order are the SAME field: ascending
    # oldest_cache_mtime across the list means "oldest first" is literally true
    # of what a caller would print, not just of a different field that usually
    # agrees with it.
    ages = [i.oldest_cache_mtime for i in infos]
    assert ages == sorted(ages)


def test_iter_workspaces_reports_oldest_cache_mtime_separately(tmp_path):
    """`oldest_cache_mtime` tracks the STALER of the two cache files, not the
    fresher one `newest_cache_mtime` already reports — a mixed-age workspace
    (old primary, young sidecar) must show a big gap between the two fields,
    since `prune` decides per file and the old primary is what it would act
    on regardless of the young sidecar sitting next to it."""
    from otto.config.cache_maintenance import iter_workspaces

    ws = _mk_workspace(tmp_path, "eeeeeeee-mixed", cache_age=OLD, sidecar=True, sidecar_age=YOUNG)
    (info,) = iter_workspaces(tmp_path)
    assert info.path == ws
    assert info.oldest_cache_mtime < info.newest_cache_mtime
    assert (time.time() - info.oldest_cache_mtime) >= OLD
    assert (time.time() - info.newest_cache_mtime) <= YOUNG + 5  # a few seconds' test slack


def test_iter_workspaces_oldest_cache_mtime_is_none_with_no_cache_files(tmp_path):
    from otto.config.cache_maintenance import iter_workspaces

    _mk_workspace(tmp_path, "eeeeeeef-envonly", cache_age=None, env=True)
    (info,) = iter_workspaces(tmp_path)
    assert info.oldest_cache_mtime is None
    assert info.newest_cache_mtime is None


def test_missing_home_is_empty_not_an_error(tmp_path):
    from otto.config.cache_maintenance import iter_workspaces, prune

    ghost = tmp_path / "nope"
    assert iter_workspaces(ghost) == []
    assert prune(ghost).files_removed == []


def test_cache_file_names_match_the_source_constants():
    """The module-level assert this used to be is elided under `python -O`;
    this test is the real pin, and it runs every time, `-O` or not."""
    from otto.config.cache_maintenance import REMOTE_FILE_NAME
    from otto.config.remote_completion_cache import REMOTE_CACHE_FILENAME

    assert REMOTE_FILE_NAME == REMOTE_CACHE_FILENAME


def test_the_schema_dir_matcher_matches_the_schema_dir(tmp_path):
    """Couples the matcher to the LIVE schema directory join -- a rename breaks loudly."""
    from otto.config.cache_maintenance import _SCHEMA_DIR_RE
    from otto.home_root import SCHEMA_DIRNAME, schema_dir

    path = Path(schema_dir(str(tmp_path)))
    assert path.parent == tmp_path / SCHEMA_DIRNAME
    assert _SCHEMA_DIR_RE.fullmatch(path.name)
    assert path.relative_to(tmp_path) == SUBCACHES


def test_prune_survives_a_directory_named_like_a_cache_file(tmp_path):
    """`lstat` succeeds on a directory sitting where a cache file's name is
    expected; `unlink` then raises `IsADirectoryError`. The walk must still
    finish and touch the other workspace, and the bogus entry must never be
    reported as removed."""
    from otto.config.cache_maintenance import prune

    trap = _mk_workspace(tmp_path, "88888888-trap", cache_age=None)
    bogus = trap / "completion_cache.json"
    bogus.mkdir()
    now = time.time()
    os.utime(bogus, (now - OLD, now - OLD))
    other = _mk_workspace(tmp_path, "99999999-other", cache_age=OLD)

    report = prune(tmp_path)

    assert bogus.is_dir()  # untouched
    assert bogus not in report.files_removed
    assert other / SUBCACHES in report.files_removed  # walk continued


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory modes; this guard needs an unwritable directory",
)
def test_prune_survives_a_permission_denied_workspace(tmp_path):
    """A workspace directory this process can't write into: `unlink` raises
    `PermissionError`. The walk must still finish and touch the other
    workspace, and the locked file must never be reported as removed."""
    from otto.config.cache_maintenance import prune

    locked = _mk_workspace(tmp_path, "aaaaaaab-locked", cache_age=None, legacy=True)
    other = _mk_workspace(tmp_path, "aaaaaaac-open", cache_age=OLD)
    locked.chmod(0o500)
    try:
        report = prune(tmp_path)
    finally:
        locked.chmod(0o700)  # so tmp_path cleanup can remove it

    assert locked / "completion_cache.json" not in report.files_removed
    assert (locked / "completion_cache.json").is_file()
    assert other / SUBCACHES in report.files_removed


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root ignores directory modes; this guard needs an unreadable directory",
)
def test_iter_workspaces_survives_a_permission_denied_workspace(tmp_path):
    """One unreadable workspace directory must not crash the whole listing —
    the read-only side of a maintenance pass must still show every other
    workspace fine."""
    from otto.config.cache_maintenance import iter_workspaces

    locked = _mk_workspace(tmp_path, "aaaaaaad-locked", cache_age=OLD)
    healthy = _mk_workspace(tmp_path, "aaaaaaae-open", cache_age=YOUNG)
    locked.chmod(0o000)
    try:
        infos = iter_workspaces(tmp_path)
    finally:
        locked.chmod(0o700)  # so tmp_path cleanup can remove it

    assert [i.key for i in infos] == [healthy.name]


def test_clear_workspace_survives_a_directory_named_like_a_cache_file(tmp_path):
    """Same defect, same fix, on the single-directory path: a directory sitting
    where a cache file's name is expected must not abort clearing the other
    cache file in the same workspace."""
    from otto.config.cache_maintenance import clear_workspace

    ws = _mk_workspace(tmp_path, "bbbbbbba-cleartrap", cache_age=None, sidecar=True)
    bogus = ws / "completion_cache.json"
    bogus.mkdir()

    report = clear_workspace(ws)

    assert bogus.is_dir()  # untouched
    assert bogus not in report.files_removed
    assert ws / "remote_completion_cache.json" in report.files_removed


def test_prune_mixed_age_dir_lands_only_in_retained_young(tmp_path):
    """`retained_young` and `retained_nonempty` are DISJOINT: a dir with an
    old primary (removed) and a young sidecar (kept) is non-empty for age
    reasons alone, and must land in exactly one bucket."""
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "cccccccb-mixed", cache_age=OLD, sidecar=True, sidecar_age=YOUNG)
    report = prune(tmp_path)
    assert not (ws / SUBCACHES).exists()
    assert (ws / "remote_completion_cache.json").is_file()
    assert ws in report.retained_young
    assert ws not in report.retained_nonempty


def test_prune_mixed_age_dir_lands_only_in_retained_young_dry_run(tmp_path):
    """The `dry_run=True` twin of `test_prune_mixed_age_dir_lands_only_in_retained_young`.

    [Reviewer-supplied gap] The dry-run branch computes `retained_nonempty`
    membership with its OWN `elif not young_here:` guard (a second copy of
    the real path's disjointness check, needed because dry-run never calls
    `rmdir` to let its `OSError` tell the real path apart). Mutating that
    `elif` to `else` left all 25 pre-existing tests in this module green --
    none of them exercised a workspace that is simultaneously young (an
    unremoved file survives) AND would-not-be-emptied under dry-run. This
    old-primary/young-sidecar workspace is exactly that case: dry-run must
    report it in `retained_young` only, never also in `retained_nonempty`.
    """
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "cccccccc-mixedry", cache_age=OLD, sidecar=True, sidecar_age=YOUNG)
    report = prune(tmp_path, dry_run=True)
    assert ws / SUBCACHES in report.files_removed  # would remove the stale primary
    assert (ws / "remote_completion_cache.json").is_file()  # sidecar untouched -- dry-run
    assert (ws / SUBCACHES).is_dir()  # nothing actually removed under dry-run
    assert ws in report.retained_young
    assert ws not in report.retained_nonempty
    assert ws not in report.dirs_removed


def test_prune_untouched_env_only_dir_lands_in_neither_bucket(tmp_path):
    """A workspace holding only an `env/` dir and no cache files ever has
    nothing for `prune` to act on: no `rmdir` attempt, and it lands in
    NEITHER retained list — not removed, not retained, just untouched."""
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "ddddddda-envonly", cache_age=None, env=True)
    report = prune(tmp_path)
    assert (ws / "env" / "bin" / "python").exists()
    assert ws.exists()
    assert ws not in report.retained_young
    assert ws not in report.retained_nonempty
    assert ws not in report.dirs_removed


# ── the bytecode and pytest's cache otto's pytest sessions keep in a workspace ──


def test_session_dir_names_match_the_home_constants():
    from otto.config.cache_maintenance import SESSION_DIR_NAMES
    from otto.config.home import PYCACHE_DIRNAME, PYTEST_CACHE_DIRNAME

    assert SESSION_DIR_NAMES == [PYCACHE_DIRNAME, PYTEST_CACHE_DIRNAME]


def test_clear_workspace_empties_the_session_dirs_and_nothing_else(tmp_path):
    from otto.config.cache_maintenance import clear_workspace

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=YOUNG, env=True, session_dirs=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("mine")
    (ws / "pycache" / "home" / "link").symlink_to(outside)

    report = clear_workspace(ws)

    assert not (ws / "pycache").exists()
    assert not (ws / "pytest-cache").exists()
    assert (outside / "keep.txt").read_text() == "mine", "a symlink in the tree is never followed"
    assert (ws / "env" / "bin" / "python").exists()
    assert ws / "pycache" in report.files_removed
    assert ws / "pytest-cache" in report.files_removed
    assert report.bytes_freed >= SESSION_DIR_BYTES


def test_a_symlinked_session_dir_is_left_alone(tmp_path):
    from otto.config.cache_maintenance import clear_workspace, prune

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=OLD)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.pyc").write_text("")
    (ws / "pycache").symlink_to(elsewhere)

    clear_workspace(ws)
    prune(tmp_path, age_blind=True)

    assert (elsewhere / "x.pyc").is_file()
    assert (ws / "pycache").is_symlink()


def test_prune_age_blind_takes_the_session_dirs_and_the_workspace(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "aaaaaaaa-all", cache_age=YOUNG, session_dirs=True)

    report = prune(tmp_path, age_blind=True)

    assert not ws.exists()
    assert ws in report.dirs_removed
    assert ws / "pycache" in report.files_removed


def test_prune_keeps_the_session_dirs_of_a_workspace_with_a_young_cache(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(
        tmp_path, "aaaaaaaa-mix", cache_age=YOUNG, sidecar=True, sidecar_age=OLD, session_dirs=True
    )

    prune(tmp_path)

    assert (ws / "pycache").is_dir()
    assert (ws / "pytest-cache").is_dir()
    assert not (ws / "remote_completion_cache.json").exists()


def test_prune_takes_the_session_dirs_with_the_last_old_cache(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "aaaaaaaa-old", cache_age=OLD, session_dirs=True)

    report = prune(tmp_path)

    assert not ws.exists()
    assert ws in report.dirs_removed


def test_prune_takes_session_dirs_left_with_no_cache_file(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "aaaaaaaa-bare", cache_age=None, session_dirs=True)

    report = prune(tmp_path)

    assert not ws.exists()
    assert ws in report.dirs_removed


def test_prune_dry_run_reports_the_session_dirs_and_removes_nothing(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "aaaaaaaa-dry", cache_age=OLD, session_dirs=True)

    report = prune(tmp_path, dry_run=True)

    assert ws / "pycache" in report.files_removed
    assert ws / "pytest-cache" in report.files_removed
    assert ws in report.dirs_removed
    assert report.bytes_freed >= SESSION_DIR_BYTES
    assert (ws / "pycache").is_dir()
    assert (ws / "pytest-cache" / "v" / "randomly_seed").is_file()


def test_iter_workspaces_counts_the_session_dirs_as_cache(tmp_path):
    from otto.config.cache_maintenance import iter_workspaces

    ws = _mk_workspace(tmp_path, "aaaaaaaa-info", cache_age=YOUNG, session_dirs=True)

    [info] = iter_workspaces(tmp_path)

    assert info.path == ws
    assert info.extra_entries == 0
    assert info.cache_bytes == len("{}") + SESSION_DIR_BYTES


_CACHE_FILE_NAMES = [
    "completion_cache.json",
    "completion_cache.names.ok",
    "completion_cache.tests.ok",
    ".completion_collect.lock",
    ".completion_collect.failed",
    "remote_completion_cache.json",
]
"""Every cache file a workspace may hold, written out (the legacy ones and the remote one)."""


def _fill_completion_dir(ws):
    from otto.config.cache_maintenance import SESSION_DIR_NAMES

    ws.mkdir(parents=True, exist_ok=True)
    for name in _CACHE_FILE_NAMES:
        (ws / name).write_text("x")
    for name in SESSION_DIR_NAMES:
        (ws / name).mkdir(exist_ok=True)


def test_clear_workspace_never_follows_a_cache_file_symlink_out(tmp_path):
    from otto.config.cache_maintenance import clear_workspace

    outside = tmp_path / "outside.json"
    outside.write_text("keep")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "completion_cache.json").symlink_to(outside)
    (ws / "completion").symlink_to(tmp_path)
    clear_workspace(ws)
    assert outside.read_text() == "keep"
    assert not (ws / "completion_cache.json").is_symlink()
    assert (ws / "completion").is_symlink(), "a symlinked completion/ is never entered"


def test_a_symlinked_workspace_is_refused_and_its_target_untouched(tmp_path):
    from otto.config.cache_maintenance import SESSION_DIR_NAMES, clear_workspace

    target = tmp_path / "target"
    _fill_completion_dir(target)
    link = tmp_path / "aaaaaaaa-link"
    link.symlink_to(target)
    report = clear_workspace(link)
    assert report.files_removed == []
    assert report.failures == []
    assert all((target / n).is_file() for n in _CACHE_FILE_NAMES)
    assert all((target / n).is_dir() for n in SESSION_DIR_NAMES)


def _read_only(ws):
    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    ws.chmod(0o500)


def test_a_file_that_cannot_be_removed_is_reported_as_a_failure(tmp_path):
    from otto.config.cache_maintenance import clear_workspace

    ws = tmp_path / "aaaaaaaa-ro"
    _fill_completion_dir(ws)
    _read_only(ws)
    try:
        report = clear_workspace(ws)
    finally:
        ws.chmod(0o700)
    assert report.files_removed == []
    assert ws / "completion_cache.json" in report.failures
    assert (ws / "completion_cache.json").is_file()


# ── otto-xdir/ is the one thing under the home no cache pass reaches ─────────


def _populated_xdir(home):
    """A default run tree under *home*, old enough that any age-based pass would take it."""
    from otto.home_root import XDIR_DIRNAME

    run = home / XDIR_DIRNAME / "test" / "20200101_000000_000"
    run.mkdir(parents=True)
    (run / ".otto-run").touch()
    log = run / "x.log"
    log.write_text("kept\n")
    past = time.time() - OLD
    for path in (log, run, run.parent, run.parent.parent):
        os.utime(path, (past, past))
    return log


def test_prune_spares_otto_xdir(tmp_path):
    from otto.config.cache_maintenance import prune

    log = _populated_xdir(tmp_path)
    ws = _mk_workspace(tmp_path, workspace_key([tmp_path / "proj"]), cache_age=OLD)
    report = prune(tmp_path)
    assert ws / SUBCACHES in report.files_removed  # the pass did run
    assert log.read_text() == "kept\n"


def test_prune_age_blind_spares_otto_xdir(tmp_path):
    # `otto cache clear --all` is prune(age_blind=True).
    from otto.config.cache_maintenance import prune

    log = _populated_xdir(tmp_path)
    ws = _mk_workspace(tmp_path, workspace_key([tmp_path / "proj"]), cache_age=YOUNG)
    report = prune(tmp_path, age_blind=True)
    assert ws / SUBCACHES in report.files_removed
    assert log.read_text() == "kept\n"


def test_clear_workspace_never_reaches_the_home_level(tmp_path, monkeypatch):
    from otto.config.cache_maintenance import clear_workspace
    from otto.config.home import workspace_home

    monkeypatch.setenv("OTTO_HOME", str(tmp_path))
    roots = [tmp_path / "proj"]
    ws = _mk_workspace(tmp_path, workspace_key(roots), cache_age=OLD, sidecar=True)
    assert workspace_home(roots) == ws
    log = _populated_xdir(tmp_path)
    report = clear_workspace(workspace_home(roots))
    assert ws / SUBCACHES in report.files_removed
    assert log.read_text() == "kept\n"


# ── the home-level records: last known lab names, and inventory snapshots ──

HOME_RECORD_DIRS = pytest.mark.parametrize("dirname", ["lab-names", "inventory-cache"])
"""Both home-level record directories, spelled as they land on disk: each is pruned the same way."""


def _home_record(home, name, *, age, dirname="lab-names"):
    """Write a home-level record *name* under *home*'s *dirname*, *age* seconds old."""
    directory = home / dirname
    directory.mkdir(parents=True, exist_ok=True)
    record = directory / name
    record.write_text('{"names": ["router-lab.east"], "recorded_at": "2026-01-01T00:00:00+00:00"}')
    past = time.time() - age
    os.utime(record, (past, past))
    return record


def test_lab_names_dirname_matches_the_home_constant():
    from otto.config.cache_maintenance import LAB_NAMES_DIRNAME
    from otto.config.home import LAB_NAMES_CACHE_DIRNAME

    assert LAB_NAMES_DIRNAME == LAB_NAMES_CACHE_DIRNAME


def test_snapshot_dirname_matches_the_home_constant():
    from otto.config.cache_maintenance import SNAPSHOT_DIRNAME
    from otto.config.home import SNAPSHOT_CACHE_DIRNAME

    assert SNAPSHOT_DIRNAME == SNAPSHOT_CACHE_DIRNAME


@HOME_RECORD_DIRS
def test_prune_takes_old_home_records_and_keeps_young_ones(tmp_path, dirname):
    from otto.config.cache_maintenance import prune

    old = _home_record(tmp_path, "old.json", age=OLD, dirname=dirname)
    young = _home_record(tmp_path, "young.json", age=YOUNG, dirname=dirname)
    report = prune(tmp_path, max_age_days=60)
    assert report.files_removed == [old]
    assert report.bytes_freed > 0
    assert not old.exists()
    assert young.is_file()
    assert young.parent.is_dir()  # the directory itself stays


@HOME_RECORD_DIRS
def test_prune_age_blind_takes_every_home_record(tmp_path, dirname):
    # `otto cache clear --all` is prune(age_blind=True).
    from otto.config.cache_maintenance import prune

    young = _home_record(tmp_path, "young.json", age=YOUNG, dirname=dirname)
    temporary = _home_record(tmp_path, ".young.json.abc.tmp", age=YOUNG, dirname=dirname)
    report = prune(tmp_path, age_blind=True)
    assert sorted(report.files_removed) == sorted([young, temporary])
    assert not young.exists()
    assert not temporary.exists()


@HOME_RECORD_DIRS
def test_prune_dry_run_reports_home_records_and_removes_nothing(tmp_path, dirname):
    from otto.config.cache_maintenance import prune

    old = _home_record(tmp_path, "old.json", age=OLD, dirname=dirname)
    report = prune(tmp_path, dry_run=True)
    assert report.files_removed == [old]
    assert old.is_file()


@HOME_RECORD_DIRS
def test_a_symlinked_home_record_dir_is_never_entered(tmp_path, dirname):
    from otto.config.cache_maintenance import prune

    elsewhere = tmp_path / "elsewhere"
    target = _home_record(elsewhere, "keep.json", age=OLD, dirname=dirname)
    home = tmp_path / "home"
    home.mkdir()
    (home / dirname).symlink_to(target.parent, target_is_directory=True)
    report = prune(home, age_blind=True)
    assert report.files_removed == []
    assert target.is_file()


@HOME_RECORD_DIRS
def test_clear_workspace_never_reaches_the_home_records(tmp_path, dirname):
    from otto.config.cache_maintenance import clear_workspace

    record = _home_record(tmp_path, "rec.json", age=OLD, dirname=dirname)
    ws = _mk_workspace(tmp_path, workspace_key([tmp_path / "proj"]), cache_age=OLD)
    report = clear_workspace(ws)
    assert ws / SUBCACHES in report.files_removed
    assert record.is_file()


def test_clear_all_takes_a_snapshot_the_inventory_cache_wrote(tmp_path):
    """The real writer's files, not hand-made ones: what SnapshotCache leaves, clear --all takes."""
    from datetime import timedelta

    from otto.config.cache_maintenance import prune
    from otto.config.home import SNAPSHOT_CACHE_DIRNAME
    from otto.inventory.cache import SnapshotCache
    from tests._fixtures.named_inventory import FakeInventory

    cache = SnapshotCache(
        FakeInventory({"k": {"ip": "10.0.0.1"}}, supplies=["ip"]),
        ttl=timedelta(hours=1),
        cache_dir=tmp_path / SNAPSHOT_CACHE_DIRNAME,
        slug_material="fake",
    )
    cache.list_keys()
    written = sorted((tmp_path / SNAPSHOT_CACHE_DIRNAME).iterdir())
    assert written == sorted([cache.snapshot_path, cache.meta_path])
    report = prune(tmp_path, age_blind=True)
    assert sorted(report.files_removed) == written
    assert not any((tmp_path / SNAPSHOT_CACHE_DIRNAME).iterdir())


# ── the completion sub-caches: one directory per schema under completion/ ────


def _dead_pid() -> int:
    """A pid that was this host's and is gone (started, exited and reaped)."""
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


def _fill_subcaches(ws):
    """Every kind of file a workspace's ``completion/`` holds besides a record, beside a record."""
    from otto import subcache
    from otto import subcache_refresh as sr
    from otto.home_root import schema_dir, store_name
    from tests._fixtures.subcache_records import write_fake_record

    directory = schema_dir(str(ws))
    write_fake_record(directory, "builtin", {}, built_at=time.time(), checked_at=time.time())
    Path(subcache.failure_path(directory, "registered")).write_text('{"reason": "x", "at": 1}')
    (Path(directory) / sr.STATE_FILENAME).write_text("{}")
    (Path(directory) / "builtin.json.tmp-123").write_text("half a record")  # a killed write
    assert sr.publication_lock(directory, "projects").claim(_dead_pid())
    sr.request(str(ws), store_name(), ["holders"])
    (Path(sr.completion_dir(str(ws))) / "observed-elsewhere.json").write_text("{}")
    return Path(directory)


def test_clear_removes_the_subcaches_and_the_legacy_files(tmp_path):
    from otto import subcache_refresh as sr
    from otto.config.cache_maintenance import LEGACY_FILE_NAMES, clear_workspace

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=None, subcaches={39: OLD})
    for name in LEGACY_FILE_NAMES:
        (ws / name).write_text("old layout")
    _fill_subcaches(ws)
    # A lock a refresher left when it died: unheld, so it goes too.
    assert sr.workspace_lock(str(ws)).claim(_dead_pid())

    report = clear_workspace(ws)

    assert report.failures == []
    assert sorted(p.name for p in ws.iterdir()) == []
    assert ws / "completion" / "v39" in report.files_removed
    assert ws / "completion_cache.json" in report.files_removed


def test_prune_and_clear_leave_a_held_refresher_lock_alone(tmp_path):
    """A running refresher keeps its lock and its requests; everything else under them goes."""
    from otto import subcache_refresh as sr
    from otto.config.cache_maintenance import clear_workspace, prune

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=None)
    _fill_subcaches(ws)
    lock = sr.workspace_lock(str(ws))
    generation = lock.claim(os.getpid())
    assert generation is not None
    completion = Path(sr.completion_dir(str(ws)))

    report = clear_workspace(ws)

    assert report.failures == []
    assert sorted(p.name for p in completion.iterdir()) == [sr.LOCK_DIRNAME, sr.REQUESTS_DIRNAME]
    assert lock.still_mine(generation)
    _fill_subcaches(ws)
    prune(tmp_path, age_blind=True)
    assert sorted(p.name for p in completion.iterdir()) == [sr.LOCK_DIRNAME, sr.REQUESTS_DIRNAME]
    assert lock.still_mine(generation)
    assert ws.exists()

    lock.release(generation)
    clear_workspace(ws)
    assert not completion.exists()


def test_prune_removes_a_schema_dir_unused_past_the_age_limit_and_keeps_the_current_one(tmp_path):
    from otto.config.cache_maintenance import prune

    ws = _mk_workspace(tmp_path, "abababab-two", cache_age=YOUNG, subcaches={39: OLD, 41: YOUNG})

    report = prune(tmp_path, max_age_days=60)

    assert not (ws / "completion" / "v39").exists()
    assert ws / "completion" / "v39" in report.files_removed
    assert (ws / SUBCACHES).is_dir()
    assert (ws / "completion" / "v41").is_dir(), "another otto's schema, still in use, stays"
    assert ws in report.retained_young


def test_prune_schema_dirs_reports_and_removes_only_the_unused(tmp_path):
    from otto.config.cache_maintenance import prune_schema_dirs

    ws = _mk_workspace(tmp_path, "abababab-two", cache_age=YOUNG, subcaches={39: OLD})
    now = time.time()

    assert prune_schema_dirs(ws, 60 * 86400, now, dry_run=True) == [ws / "completion" / "v39"]
    assert (ws / "completion" / "v39").is_dir()
    assert prune_schema_dirs(ws, 60 * 86400, now) == [ws / "completion" / "v39"]
    assert not (ws / "completion" / "v39").exists()
    assert (ws / SUBCACHES).is_dir()


def test_prune_removes_the_legacy_cache_file(tmp_path):
    """The one-file cache nothing reads any more goes whatever its age."""
    from otto.config.cache_maintenance import LEGACY_FILE_NAMES, prune

    legacy_only = _mk_workspace(tmp_path, "abababab-old", cache_age=None)
    in_use = _mk_workspace(tmp_path, "cdcdcdcd-use", cache_age=YOUNG)
    for ws in (legacy_only, in_use):
        for name in LEGACY_FILE_NAMES:
            (ws / name).write_text("old layout")  # written just now: young

    report = prune(tmp_path)

    assert not legacy_only.exists()
    assert legacy_only / "completion_cache.json" in report.files_removed
    assert sorted(p.name for p in in_use.iterdir()) == ["completion"]
    assert in_use in report.retained_young


def test_iter_workspaces_counts_the_subcaches_by_their_schema_dirs(tmp_path):
    from otto.config.cache_maintenance import iter_workspaces

    ws = _mk_workspace(tmp_path, "abababab-two", cache_age=YOUNG, subcaches={39: OLD})
    _fill_subcaches(ws)

    [info] = iter_workspaces(tmp_path)

    assert info.extra_entries == 0
    assert time.time() - info.oldest_cache_mtime >= OLD
    assert time.time() - info.newest_cache_mtime < OLD
    assert info.cache_bytes > 0


def test_a_refresher_starting_during_clear_finds_the_lock_held_and_the_pass_frees_it(
    tmp_path, monkeypatch
):
    """The pass holds the workspace lock while it removes: a refresher can't start mid-pass
    and lose its lock to the removal; it starts once the pass is done."""
    from otto import subcache_refresh as sr
    from otto.config import cache_maintenance as cm

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=None)
    _fill_subcaches(ws)
    lock = sr.workspace_lock(str(ws))
    claims: list[object] = []
    real_remove_tree = cm._remove_tree

    def remove_tree(path):
        if not claims:
            claims.append(lock.claim(os.getpid()))  # a refresher starting mid-pass
        return real_remove_tree(path)

    monkeypatch.setattr(cm, "_remove_tree", remove_tree)

    report = cm.clear_workspace(ws)

    assert claims == [None], "the lock was held by the pass"
    assert report.failures == []
    assert not (ws / "completion").exists()
    assert lock.claim(os.getpid()) is not None, "free again once the pass is done"


def test_a_clear_that_fails_mid_pass_still_frees_the_lock(tmp_path, monkeypatch):
    from otto import subcache_refresh as sr
    from otto.config import cache_maintenance as cm

    ws = _mk_workspace(tmp_path, "abababab-cur", cache_age=None)
    _fill_subcaches(ws)

    def broken(_path):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(cm, "_remove_tree", broken)

    with pytest.raises(RuntimeError, match="disk on fire"):
        cm.clear_workspace(ws)

    assert sr.workspace_lock(str(ws)).owner() is None
    assert not Path(sr.workspace_lock(str(ws)).path).exists()


@pytest.mark.parametrize("age_blind", [False, True])
def test_a_dry_run_prune_reports_exactly_what_the_real_prune_removes(tmp_path, age_blind):
    """Each schema directory once, with its bytes once: the dry run's list is the real one's."""
    from otto.config.cache_maintenance import prune

    _mk_workspace(tmp_path, "abababab-old", cache_age=OLD, subcaches={39: OLD}, sidecar=True)
    _mk_workspace(tmp_path, "cdcdcdcd-mix", cache_age=YOUNG, subcaches={39: OLD})

    dry = prune(tmp_path, dry_run=True, age_blind=age_blind)
    real = prune(tmp_path, age_blind=age_blind)

    assert len(dry.files_removed) == len(set(dry.files_removed)), dry.files_removed
    assert sorted(dry.files_removed) == sorted(real.files_removed)
    assert dry.bytes_freed == real.bytes_freed
    assert sorted(dry.dirs_removed) == sorted(real.dirs_removed)
