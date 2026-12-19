"""The sub-cache leaf: the registry, the record format, the reader's rules and the switch."""

import json
import os
from pathlib import Path

import pytest

from otto import subcache
from otto.config import completion_cache as cc
from otto.config import subcache_store as store
from otto.home_root import store_name
from otto.subcache import (
    DAY_TTL_SECONDS,
    REASON_HISTORY_LENGTH,
    SCHEMA,
    SPECS,
    Record,
    due,
    inputs_path,
    moved_input,
    read_inputs,
    read_record,
    record_path,
    spec_for_key,
    spec_of,
)
from tests._fixtures.subcache_records import write_fake_record

NOW = 1_800_000_000.0


def rec(*, checked: float = NOW, built: float = NOW - 10, ttl: int = DAY_TTL_SECONDS) -> Record:
    return Record(
        payload={},
        generation="g",
        built_at=built,
        build_seconds=0.5,
        ttl_seconds=ttl,
        checked_at=checked,
    )


REGISTERED = spec_of("registered")


# --- the record file ---------------------------------------------------------------


def test_a_record_round_trips_through_the_writer_and_the_reader(tmp_path):
    inputs = [[str(tmp_path / "settings.toml"), 123, 45], [str(tmp_path / "gone"), None, None]]
    store.write_record(
        tmp_path / "v40",
        "projects",
        {"projects": ["a"]},
        inputs=inputs,
        ttl_seconds=300,
        build_seconds=1.25,
        reason=None,
        previous=None,
        now=NOW,
    )

    got = read_record(record_path(str(tmp_path / "v40"), "projects"))

    assert got is not None
    assert got.payload == {"projects": ["a"]}
    assert got.ttl_seconds == 300
    assert read_inputs(str(tmp_path / "v40"), "projects", got) == inputs
    assert got.build_seconds == 1.25
    assert got.built_at == got.checked_at == NOW
    assert got.generation
    assert got.otto_version
    assert got.retry is False


def test_a_record_another_schema_wrote_reads_as_absent(tmp_path):
    path = tmp_path / "builtin.json"
    obj = rec().to_json()
    obj["schema"] = 39
    path.write_text(json.dumps(obj))

    assert read_record(str(path)) is None


@pytest.mark.parametrize(
    "content",
    [
        None,  # absent
        b"{not json",
        b"\xff\xfe",
        b"[]",
        b'{"schema": 40}',
    ],
)
def test_an_absent_or_malformed_record_reads_as_absent(tmp_path, content):
    path = tmp_path / "builtin.json"
    if content is not None:
        path.write_bytes(content)

    assert read_record(str(path)) is None


def test_a_record_with_a_bool_ttl_is_malformed(tmp_path):
    path = tmp_path / "builtin.json"
    obj = rec().to_json()
    obj["ttl_seconds"] = True
    path.write_text(json.dumps(obj))

    assert read_record(str(path)) is None


def test_the_fixture_writes_what_the_reader_reads(tmp_path):
    written = write_fake_record(
        str(tmp_path), "labs_hosts", {"labs": []}, built_at=1.0, checked_at=2.0
    )

    got = read_record(record_path(str(tmp_path), "labs_hosts"))

    assert got is not None
    assert got.to_json() == written.to_json()


def test_a_rebuild_keeps_the_previous_history_and_adds_its_reason(tmp_path):
    directory = tmp_path / "v40"
    path = record_path(str(directory), "builtin")
    store.write_record(
        directory,
        "builtin",
        {},
        inputs=[],
        ttl_seconds=1,
        build_seconds=0,
        reason=None,
        previous=None,
        now=1.0,
    )
    first = read_record(path)
    assert first is not None
    assert first.history == []
    assert first.reason is None

    store.write_record(
        directory,
        "builtin",
        {},
        inputs=[],
        ttl_seconds=1,
        build_seconds=0,
        reason="expired",
        previous=first,
        now=2.0,
    )
    second = read_record(path)

    assert second is not None
    assert second.generation != first.generation
    assert (second.reason, second.reason_at) == ("expired", 2.0)
    assert second.history == [{"text": "expired", "at": 2.0}]


def test_mark_checked_moves_only_the_check_stamp(tmp_path):
    directory = tmp_path / "v40"
    path = record_path(str(directory), "builtin")
    store.write_record(
        directory,
        "builtin",
        {"tree": {}},
        inputs=[],
        ttl_seconds=60,
        build_seconds=0,
        reason=None,
        previous=None,
        now=1.0,
    )
    before = read_record(path)
    assert before is not None

    store.mark_checked(directory, "builtin", before, 50.0)
    after = read_record(path)

    assert after is not None
    assert after.checked_at == 50.0
    assert after.to_json() == before.replace(checked_at=50.0).to_json()


def test_a_build_writes_its_inputs_sidecar_before_its_record(tmp_path, monkeypatch):
    """Sidecar first: a reader that finds the new record always finds its inputs beside it."""
    from otto.config import completion_cache

    directory = tmp_path / "v40"
    written: list[str] = []
    real = completion_cache._atomic_write_json

    def spy(path, obj):
        written.append(Path(path).name)
        return real(path, obj)

    monkeypatch.setattr(completion_cache, "_atomic_write_json", spy)
    triples = [[str(tmp_path / "settings.toml"), 1, 2]]
    store.write_record(
        directory, "projects", {"projects": []}, inputs=triples, ttl_seconds=60,
        build_seconds=0, reason=None, previous=None, now=1.0,
    )  # fmt: skip
    assert written == ["projects.inputs.json", "projects.json"]
    record = read_record(record_path(str(directory), "projects"))
    assert record is not None
    assert read_inputs(str(directory), "projects", record) == triples
    raw = json.loads(Path(record_path(str(directory), "projects")).read_text())
    assert "inputs" not in raw, "the record a TAB opens holds no inputs"


def test_mark_checked_leaves_the_inputs_sidecar_alone(tmp_path):
    directory = tmp_path / "v40"
    store.write_record(
        directory, "builtin", {"tree": {}}, inputs=[["/x", 1, 2]], ttl_seconds=60,
        build_seconds=0, reason=None, previous=None, now=1.0,
    )  # fmt: skip
    sidecar = Path(inputs_path(str(directory), "builtin"))
    stamp = (sidecar.stat().st_mtime_ns, sidecar.read_bytes())
    before = read_record(record_path(str(directory), "builtin"))
    assert before is not None
    assert store.mark_checked(directory, "builtin", before, 50.0)
    assert (sidecar.stat().st_mtime_ns, sidecar.read_bytes()) == stamp
    after = read_record(record_path(str(directory), "builtin"))
    assert after is not None
    assert read_inputs(str(directory), "builtin", after) == [["/x", 1, 2]]


@pytest.mark.parametrize(
    "spoil",
    [
        lambda path, _record: path.unlink(),
        lambda path, _record: path.write_text("{not json"),
        lambda path, record: path.write_text(
            json.dumps({"schema": SCHEMA, "generation": "another build", "inputs": []})
        ),
    ],
    ids=["missing", "unreadable", "another-build"],
)
def test_an_inputs_sidecar_that_is_not_this_builds_reads_as_unknown(tmp_path, spoil):
    record = write_fake_record(str(tmp_path), "projects", {}, built_at=1.0, checked_at=1.0)
    assert read_inputs(str(tmp_path), "projects", record) == []
    spoil(Path(inputs_path(str(tmp_path), "projects")), record)
    assert read_inputs(str(tmp_path), "projects", record) is None


def test_the_reason_history_keeps_the_last_twenty(tmp_path):
    directory = tmp_path / "v40"
    path = record_path(str(directory), "registered")
    store.write_record(
        directory,
        "registered",
        {"commands": []},
        inputs=[],
        ttl_seconds=60,
        build_seconds=0,
        reason=None,
        previous=None,
        now=0.0,
    )
    built = read_record(path)
    assert built is not None

    for n in range(25):
        store.record_failure(
            directory, "registered", f"failure {n}", float(n), previous=read_record(path)
        )

    got = read_record(path)
    assert got is not None
    assert len(got.history) == REASON_HISTORY_LENGTH == 20
    assert got.history[-1] == {"text": "failure 24", "at": 24.0}
    assert got.history[0]["text"] == "failure 5"
    assert (got.reason, got.payload, got.generation) == (
        "failure 24",
        {"commands": []},
        built.generation,
    )
    failed = json.loads(Path(subcache.failure_path(str(directory), "registered")).read_text())
    assert failed == {"reason": "failure 24", "at": 24.0}


def test_a_failure_with_no_record_writes_only_the_failed_file(tmp_path):
    directory = tmp_path / "v40"

    store.record_failure(directory, "holders", "backend refused", 3.0, previous=None)

    assert read_record(record_path(str(directory), "holders")) is None
    assert Path(subcache.failure_path(str(directory), "holders")).exists()


# --- due -----------------------------------------------------------------------------


def test_a_record_inside_its_window_and_ttl_is_not_due():
    assert due(rec(checked=NOW - 59, built=NOW - 10), REGISTERED, NOW) is None


def test_a_lapsed_window_is_due():
    assert due(rec(checked=NOW - 61), REGISTERED, NOW) == "check window lapsed"


def test_an_expired_record_is_due():
    assert due(rec(built=NOW - 86401), REGISTERED, NOW) == "expired"


def test_a_record_slightly_in_the_future_counts_as_just_checked():
    assert due(rec(checked=NOW + 600, built=NOW + 600), REGISTERED, NOW) is None


def test_a_record_far_in_the_future_is_due():
    assert due(rec(checked=NOW + 86401), REGISTERED, NOW) == "stamped in the future"
    assert due(rec(built=NOW + 86401), REGISTERED, NOW) == "stamped in the future"


def test_a_sub_cache_with_no_window_ages_by_its_ttl_alone():
    tunnels = spec_of("tunnels")
    assert tunnels.window_seconds is None
    assert due(rec(checked=NOW - 100, built=NOW - 100, ttl=120), tunnels, NOW) is None
    assert due(rec(checked=NOW - 121, built=NOW - 121, ttl=120), tunnels, NOW) == "expired"


def test_a_record_judges_expiry_by_its_own_ttl():
    """A live build stores 5 min whatever its sub-cache's default TTL."""
    assert due(rec(checked=NOW, built=NOW - 301, ttl=300), spec_of("labs_hosts"), NOW) == "expired"


# --- the registry ----------------------------------------------------------------------


def test_every_names_key_belongs_to_exactly_one_subcache():
    from otto.subcache import OWNED_PAYLOAD_KEYS

    keys = [key for spec in SPECS for key in spec.keys]
    assert len(keys) == len(set(keys)), "a payload key is in two sub-caches"
    for key in cc.NAMES_KEYS:
        if key == "owners":
            continue
        assert spec_for_key(key) in SPECS, key
    for owned in OWNED_PAYLOAD_KEYS:
        assert spec_for_key(f"owners.{owned}") is spec_for_key(owned), owned


def test_the_registry_holds_the_planned_ttls_and_windows():
    by_id = {spec.id: spec for spec in SPECS}
    assert list(by_id) == [
        "builtin",
        "registered",
        "host_views",
        "projects",
        "labs_hosts",
        "docker_decl",
        "holders",
        "tunnels",
        "docker_observed",
    ]
    assert {spec.id for spec in SPECS if spec.ttl_seconds == DAY_TTL_SECONDS} == {
        "builtin",
        "registered",
        "host_views",
        "projects",
        "labs_hosts",
        "docker_decl",
        "docker_observed",
    }
    assert (by_id["holders"].ttl_seconds, by_id["tunnels"].ttl_seconds) == (300, 120)
    assert {spec.id for spec in SPECS if not spec.refreshable} == {"tunnels", "docker_observed"}
    assert {spec.id for spec in SPECS if spec.window_seconds is None} == {
        "tunnels",
        "docker_observed",
    }
    assert {spec.window_seconds for spec in SPECS} == {60, None}


def test_a_test_table_is_its_own_subcache_with_the_ten_minute_window():
    table = subcache.table_id("/work/project")

    assert table == subcache.table_id("/work/project")
    assert table != subcache.table_id("/work/other")
    assert table.startswith(subcache.TABLE_PREFIX)
    assert len(table) == len("tests-") + 16
    spec = spec_of(table)
    assert (spec.id, spec.ttl_seconds, spec.window_seconds) == (table, 86400, 600)


def test_an_unknown_id_or_key_is_refused():
    with pytest.raises(KeyError):
        spec_of("nope")
    with pytest.raises(KeyError):
        spec_for_key("owners")


def test_the_schema_directory_is_named_for_the_schema_and_the_installation():
    assert subcache.schema_dir("/ws") == f"/ws/completion/{store_name()}"
    assert store_name().startswith("v40-")
    assert record_path("/ws/completion/v40", "builtin") == "/ws/completion/v40/builtin.json"


# --- moved_input: the shim's stat-pass rule ----------------------------------------------


def test_moved_input_follows_the_stat_pass_rule(tmp_path):
    present = tmp_path / "present.toml"
    present.write_text("x")
    st = present.stat()
    blocker = tmp_path / "blocker"
    blocker.write_text("")

    assert moved_input([]) is None
    assert moved_input([[str(present), st.st_mtime_ns, st.st_size]]) is None
    assert moved_input([[str(tmp_path / "never"), None, None]]) is None
    assert moved_input([[str(blocker / "under-a-file"), None, None]]) is None  # ENOTDIR is absent
    assert moved_input([[str(tmp_path / "gone"), 1, 2]]) == f"{tmp_path / 'gone'} is gone"
    assert moved_input([[str(present), None, None]]) == f"{present} appeared"
    assert moved_input([[str(present), st.st_mtime_ns, st.st_size + 1]]) == f"{present} changed"
    assert moved_input([[str(present), st.st_mtime_ns + 1, st.st_size]]) == f"{present} changed"
    # The first moved triple is the reason.
    assert (
        moved_input([[str(present), st.st_mtime_ns, st.st_size], [str(present), None, None]])
        == f"{present} appeared"
    )


def test_moved_input_judges_an_unreadable_path_by_its_stored_class(tmp_path):
    loop = tmp_path / "loop"
    loop.symlink_to(loop)  # ELOOP: unreadable, not absent

    assert moved_input([[str(loop), None, subcache.UNREADABLE_SIZE]]) is None
    assert moved_input([[str(loop), None, None]]) == f"{loop} cannot be read"


def test_moved_input_classes_a_path_as_corpus_snapshot_classify_does(tmp_path):
    """The mirror, compared directly: the same path, the same class (absent, unreadable,
    present), from ``moved_input`` and from ``otto.config.corpus_snapshot.classify``."""
    from otto.config.corpus_snapshot import Unreadable, classify

    present = tmp_path / "present"
    present.write_text("x")
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    for path in (present, tmp_path / "never", blocker / "under-a-file", loop):
        seen = classify(path)
        if seen is None:
            stored = [str(path), None, None]
        elif isinstance(seen, Unreadable):
            stored = [str(path), None, subcache.UNREADABLE_SIZE]
        else:
            stored = [str(path), seen.st_mtime_ns, seen.st_size]
        assert moved_input([stored]) is None, path


def test_the_restated_keys_and_numbers_equal_their_owners():
    """Each value the leaf restates (a TAB loads no ``otto.config``), pinned to its owner."""
    from otto.config import completion_tree

    assert subcache.UNREADABLE_SIZE == completion_tree.UNREADABLE_SIZE
    assert subcache.SCHEMA == cc.SCHEMA_VERSION
    assert subcache.TUNNELS_KEY == cc.DYNAMIC_TUNNELS_KEY
    assert subcache.DOCKER_OBSERVED_KEY == cc.DOCKER_OBSERVED_KEY


# --- the deadline parser ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 2.0),
        ("", 2.0),
        ("abc", 2.0),
        ("0", 2.0),
        ("-3", 2.0),
        ("nan", 2.0),
        ("4.5", 4.5),
        ("inf", float("inf")),
    ],
)
def test_seconds_from_env_reads_a_positive_number_else_the_default(raw, expected, monkeypatch):
    environ = {} if raw is None else {"X": raw}
    assert subcache.seconds_from_env(environ, "X", 2.0) == expected
    if raw is None:
        monkeypatch.delenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, raw)
    assert cc._host_summary_deadline() == expected


# --- the switch -----------------------------------------------------------------------------


def test_the_sentinel_reads_off_current_and_removes_itself_when_stale(tmp_path, monkeypatch):
    """Absent: one ``stat``, on. Current: off. Stale (the file was edited): removed, unknown."""
    from otto import home_root

    home = str(tmp_path)
    sentinel = tmp_path / home_root.DISABLED_SENTINEL
    stats: list[str] = []
    real_stat = os.stat

    def counting_stat(path, *args, **kwargs):
        stats.append(str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(home_root.os, "stat", counting_stat)
    assert home_root.cache_disabled(home) is False
    assert stats == [str(sentinel)]

    settings = tmp_path / "settings.toml"
    settings.write_text("[cache]\nenabled = false\n")  # scaffold-exempt: user-level
    st = settings.stat()
    home_root.write_cache_disabled(home, st.st_mtime_ns, st.st_size)
    assert home_root.cache_disabled(home) is True

    settings.write_text("[cache]\nenabled = true\n# edited\n")  # scaffold-exempt: user-level
    assert home_root.cache_disabled(home) is None
    assert not sentinel.exists()
    # Unknown until the setting is resolved: the sentinel's absence is not "on" yet.
    assert home_root.cache_disabled(home) is None
    home_root.setting_resolved()
    assert home_root.cache_disabled(home) is False

    sentinel.write_text("not a stat\n")  # unreadable as a stat: stale too
    assert home_root.cache_disabled(home) is None
    assert not sentinel.exists()


def test_otto_cache_disable_switches_every_cache_path_off_and_enable_back_on(tmp_path, monkeypatch):
    from otto.config import remote_completion_cache
    from otto.config.user_settings import set_cache_enabled

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "ws"

    from otto.home_root import DISABLED_SENTINEL, cache_disabled

    set_cache_enabled(False)
    assert cache_disabled(str(tmp_path / "home")) is True
    assert cc.workspace_cache_home(workspace) is None
    assert cc.subcache_dir() is None
    assert remote_completion_cache._path() is None

    set_cache_enabled(True)
    # Turning it on removes the sentinel: the next TAB's one stat reads on, not unknown.
    assert not (tmp_path / "home" / DISABLED_SENTINEL).exists()
    assert cache_disabled(str(tmp_path / "home")) is False
    assert cc.workspace_cache_home(workspace) == workspace
    home = cc.workspace_cache_home()
    assert home is not None
    assert cc.subcache_dir() == home / "completion" / store_name()
    assert remote_completion_cache._path() == home / remote_completion_cache.REMOTE_CACHE_FILENAME


def test_a_fill_asks_one_day_old_rule_of_the_file_and_of_the_record(tmp_path):
    """``fill_due`` (the file's mtime) and ``fill_if_due`` (the record read) share
    ``home_root.day_old``, so they agree exactly at the boundary."""
    from otto import home_root

    now = 1_800_000_000.0
    day = home_root.DAY_TTL_SECONDS
    assert home_root.day_old(now - day, now)
    assert not home_root.day_old(now - day + 1, now)
    directory = tmp_path / "records"
    record = write_fake_record(
        str(directory), "projects", {}, built_at=now - day, checked_at=now - day
    )
    os.utime(subcache.record_path(str(directory), "projects"), (now - day, now - day))
    assert cc.fill_due(directory, "projects", now) == "expired"
    assert home_root.day_old(max(record.built_at, record.checked_at), now)
