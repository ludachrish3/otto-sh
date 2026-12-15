"""The declared-list render cache (#2118): what hits, what misses, what clear and prune remove."""

import os
import time
from pathlib import Path

import pytest

from otto.config import declared_cache
from otto.config.declared_cache import RecordKey, snapshot, store
from otto.inventory.config import ProtectedPaths

DAY = 86_400

NOTHING = ProtectedPaths(files=frozenset())
"""A catalog protecting no file: what most lookups here are judged under."""


def lookup(key, *, protected=NOTHING):
    """:func:`declared_cache.lookup` under *protected*, :data:`NOTHING` by default."""
    return declared_cache.lookup(key, protected=protected)


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    monkeypatch.setenv("OTTO_HOME", str(path))
    return path


def _project(tmp_path, name="proj"):
    root = tmp_path / name
    (root / ".otto").mkdir(parents=True)
    entry = root / ".otto" / "products.jsonnet"
    entry.write_text("[]")
    return root, entry


def _key(root, entry, *, roots=None, catalog="c1"):
    return RecordKey(
        project_root=root,
        seam="products",
        entry=entry,
        roots=tuple(roots if roots is not None else [root]),
        catalog=catalog,
    )


def _stored(key, text="[]"):
    store(key, text, snapshot(key), read=[key.entry])


def test_a_record_that_read_a_now_protected_file_misses(home, tmp_path):
    """Judged on every hit against the caller's catalog, by the one identity rule."""
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    assert lookup(key) == "[]"
    link = tmp_path / "inventory.json"
    os.link(entry, link)  # another spelling of the file the render read
    assert lookup(key, protected=ProtectedPaths(files=frozenset({link}))) is None
    assert lookup(key) == "[]"


def test_hit_after_store(home, tmp_path):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    assert lookup(key) is None
    _stored(key, "[1]")
    assert lookup(key) == "[1]"


def test_entry_change_misses(home, tmp_path):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    entry.write_text("[1, 2, 3]")
    assert lookup(key) is None


def test_imported_file_change_misses(home, tmp_path):
    root, entry = _project(tmp_path)
    lib = root / "lib.libsonnet"
    lib.write_text("{}")
    key = _key(root, entry)
    _stored(key)
    assert lookup(key) == "[]"
    lib.write_text("{a: 1}")
    assert lookup(key) is None


def test_root_order_change_misses(home, tmp_path):
    one, entry = _project(tmp_path, "one")
    two, _ = _project(tmp_path, "two")
    (one / "boards.libsonnet").write_text("{a: 1}")
    (two / "boards.libsonnet").write_text("{a: 2}")
    forward = _key(one, entry, roots=[one, two])
    reverse = _key(one, entry, roots=[two, one])
    _stored(forward)
    assert lookup(forward) == "[]"
    assert lookup(reverse) is None


def test_catalog_change_invalidates_record(home, tmp_path):
    root, entry = _project(tmp_path)
    _stored(_key(root, entry, catalog="a"))
    assert lookup(_key(root, entry, catalog="a")) == "[]"
    assert lookup(_key(root, entry, catalog="b")) is None


def test_record_older_than_24h_misses(home, tmp_path, monkeypatch):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    now = time.time()
    monkeypatch.setattr(declared_cache.time, "time", lambda: now)
    _stored(key)
    monkeypatch.setattr(declared_cache.time, "time", lambda: now + DAY - 1)
    assert lookup(key) == "[]"
    monkeypatch.setattr(declared_cache.time, "time", lambda: now + DAY + 1)
    assert lookup(key) is None


def test_other_otto_version_misses(home, tmp_path, monkeypatch):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    monkeypatch.setattr(declared_cache, "_otto_version", lambda: "999.0.0")
    assert lookup(key) is None


def test_other_library_digest_misses(home, tmp_path, monkeypatch):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    monkeypatch.setattr("otto.templating.imports.library_digest", lambda: "other")
    assert lookup(key) is None


@pytest.mark.parametrize("content", [b"", b"not json", b"[1]", b'{"text": 3}'])
def test_malformed_record_misses(home, tmp_path, content):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    (record,) = (home / "declared-lists").iterdir()
    record.write_bytes(content)
    assert lookup(key) is None


def test_a_record_without_its_read_files_misses(home, tmp_path):
    """A record that cannot say what its render read cannot be judged against the catalog."""
    import json

    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    (record,) = (home / "declared-lists").iterdir()
    written = json.loads(record.read_bytes())
    del written["read"]
    record.write_text(json.dumps(written))
    assert lookup(key) is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
def test_unwritable_cache_is_silent(home, tmp_path):
    root, entry = _project(tmp_path)
    key = _key(root, entry)
    directory = home / "declared-lists"
    directory.mkdir(parents=True)
    directory.chmod(0o500)
    try:
        store(key, "[]", snapshot(key), read=[entry])
        assert lookup(key) is None
    finally:
        directory.chmod(0o700)


def test_cache_disabled_never_stores_or_reads(home, tmp_path, monkeypatch):
    from otto.config.user_settings import CacheSetting

    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)
    assert lookup(key) == "[]"
    monkeypatch.setattr(
        "otto.config.user_settings.cache_enabled", lambda: CacheSetting(on=False, source="test")
    )
    assert lookup(key) is None
    other = _key(root, entry, catalog="other")
    _stored(other)
    assert len(list((home / "declared-lists").iterdir())) == 1


def _records(home) -> "list[Path]":
    directory = home / "declared-lists"
    return sorted(directory.iterdir()) if directory.is_dir() else []


def test_clear_workspace_removes_only_its_records(home, tmp_path):
    from otto.config.cache_maintenance import clear_declared

    mine, my_entry = _project(tmp_path, "mine")
    theirs, their_entry = _project(tmp_path, "theirs")
    _stored(_key(mine, my_entry))
    _stored(_key(theirs, their_entry))
    report = clear_declared(home, [mine])
    assert len(report.files_removed) == 1
    remaining = _records(home)
    assert len(remaining) == 1
    assert lookup(_key(theirs, their_entry)) == "[]"
    assert lookup(_key(mine, my_entry)) is None


def test_clear_workspace_dry_run_removes_nothing(home, tmp_path):
    from otto.config.cache_maintenance import clear_declared

    mine, my_entry = _project(tmp_path, "mine")
    _stored(_key(mine, my_entry))
    report = clear_declared(home, [mine], dry_run=True)
    assert len(report.files_removed) == 1
    assert len(_records(home)) == 1


def test_clear_all_and_prune(home, tmp_path):
    from otto.config.cache_maintenance import prune

    one, one_entry = _project(tmp_path, "one")
    two, two_entry = _project(tmp_path, "two")
    _stored(_key(one, one_entry))
    _stored(_key(two, two_entry))
    old, young = _records(home)
    past = time.time() - 2 * DAY
    os.utime(old, (past, past))

    dry = prune(home, dry_run=True)
    assert dry.files_removed == [old]
    assert old.exists()

    report = prune(home)  # the default age is 60 days; declared records go at 24 h
    assert report.files_removed == [old]
    assert _records(home) == [young]

    everything = prune(home, age_blind=True)
    assert everything.files_removed == [young]
    assert _records(home) == []


def test_symlinked_record_and_directory_are_left_alone(home, tmp_path):
    from otto.config.cache_maintenance import clear_declared, prune

    root, entry = _project(tmp_path)
    _stored(_key(root, entry))
    (record,) = _records(home)
    outside = tmp_path / "outside.json"
    outside.write_bytes(record.read_bytes())
    link = record.parent / "link.json"
    link.symlink_to(outside)
    clear_declared(home, [root])
    assert outside.is_file()
    assert link.is_symlink()
    prune(home, age_blind=True)
    assert outside.is_file()

    other = tmp_path / "other-home"
    other.mkdir()
    target = tmp_path / "elsewhere"
    target.mkdir()
    keep = target / "keep.json"
    keep.write_text("{}")
    (other / "declared-lists").symlink_to(target, target_is_directory=True)
    assert prune(other, age_blind=True).files_removed == []
    assert clear_declared(other, [root]).files_removed == []
    assert keep.is_file()


def test_declared_dirname_matches_the_home_constant():
    from otto.config.cache_maintenance import DECLARED_LISTS_DIRNAME
    from otto.config.home import DECLARED_CACHE_DIRNAME

    assert DECLARED_LISTS_DIRNAME == DECLARED_CACHE_DIRNAME


def test_declared_max_age_matches_the_lookup_window():
    from otto.config.cache_maintenance import DECLARED_LISTS_MAX_AGE_SECONDS

    assert DECLARED_LISTS_MAX_AGE_SECONDS == declared_cache.MAX_AGE_SECONDS


def test_a_failing_library_or_version_is_a_miss_and_a_silent_store(home, tmp_path, monkeypatch):
    from otto.templating.errors import TemplatingError

    root, entry = _project(tmp_path)
    key = _key(root, entry)
    _stored(key)

    def broken():
        raise TemplatingError("library unreadable")

    monkeypatch.setattr("otto.templating.imports.library_digest", broken)
    assert lookup(key) is None
    store(_key(root, entry, catalog="x"), "[]", [], read=[])  # returns quietly
    assert len(_records(home)) == 1


def test_prune_age_under_a_day_is_honoured_for_declared_lists(home, tmp_path):
    from otto.config.cache_maintenance import prune

    root, entry = _project(tmp_path)
    _stored(_key(root, entry))
    (record,) = _records(home)
    past = time.time() - DAY / 2
    os.utime(record, (past, past))
    assert prune(home).files_removed == []
    assert prune(home, max_age_days=0.25).files_removed == [record]


def test_clear_declared_lists_a_record_it_could_not_remove(home, tmp_path):
    from otto.config.cache_maintenance import clear_declared

    root, entry = _project(tmp_path)
    _stored(_key(root, entry))
    (record,) = _records(home)
    record.parent.chmod(0o500)
    try:
        report = clear_declared(home, [root])
    finally:
        record.parent.chmod(0o700)
    if os.geteuid() != 0:
        assert report.failures == [record]
        assert report.files_removed == []
