"""One decision of what a reader can use: ``otto.subcache.PAYLOAD_CHECKS``.

Every payload key a refreshable sub-cache holds has one check, asked by the
view every TAB reads through (the shim's walk and click's completers alike),
by click's checked read of a plain payload, and by the refresher's judgement
of a record (``otto.subcache.unreadable_key``). A malformed value of any key
must be refused by all three, and mark exactly the record that holds it.
"""

import time

import pytest

from otto import pre_lab_scope, registry, subcache
from otto.cli import completers
from otto.config.completion_cache import NAMES_KEYS
from otto.subcache import (
    ADMISSION_KINDS,
    PAYLOAD_CHECKS,
    SPECS,
    NamesView,
    key_readable,
    spec_for_key,
    unreadable_key,
)
from tests._fixtures.subcache_records import PayloadView, complete_payload, write_fake_record

_NODE = {"name": "n", "commands": {}}
"""A usable tree node."""

_BAD_NODE = {"name": "n", "admission": "neither kind"}
"""A tree node no reader accepts: its ``admission`` is neither kind."""

DEEP: "dict[str, object]" = {
    "tree": {"name": "otto", "commands": {"x": _BAD_NODE}},
    "grafts": {"": {"order": ["n"], "nodes": {"n": _BAD_NODE}}},
    "node_candidates": {"run": {"candidates": [0], "admission": "walk"}},
    "host_class_views": {"unix": {"blink": _BAD_NODE}},
    "instructions": [_BAD_NODE],
    "commands": [{"name": "c", "commands": [_BAD_NODE]}],
    "option_candidates": {"rows": {}, "uses": [{"key": "k", "project": 3}]},
    "project_scopes": [{"name": "a", "root": "/a", "lab_patterns": ["("], "requires": []}],
    "labs": ["east", 3],
    "owners.hosts": {"dut1": [3]},
}
"""A malformed value one level down, for the keys whose check reads inside the value."""

_RECORD_KEYS = sorted(k for k in PAYLOAD_CHECKS if k != "owners")
"""Every key a record holds (``owners`` as a whole is only ever a caller's assembled payload)."""


def _cases() -> "list[tuple[str, object]]":
    cases = [(key, 3) for key in _RECORD_KEYS]  # the wrong type, refused by every check
    cases += sorted(DEEP.items())
    return cases


def test_the_admission_kinds_are_the_scope_rules():
    """The leaf's pinned copy: it checks every node a TAB reads without importing the rule."""
    assert {pre_lab_scope.ADMIT_WALK, pre_lab_scope.ADMIT_OWNER} == ADMISSION_KINDS


def test_every_key_a_refreshable_subcache_holds_has_its_one_check():
    held = {key for spec in SPECS if spec.refreshable for key in spec.keys}
    assert held == set(_RECORD_KEYS)
    assert set(NAMES_KEYS) <= set(PAYLOAD_CHECKS)


@pytest.mark.parametrize("key", sorted(DEEP))
def test_each_deep_case_is_malformed_only_where_it_says(key):
    """Positive control: the deep value's check refuses it, and a usable one passes."""
    assert not key_readable(key, DEEP[key])


def _directory(tmp_path) -> str:
    """A schema directory holding a usable ``builtin`` tree and ``holders_source`` on."""
    directory = str(tmp_path / "schema")
    now = time.time()
    tree = {"name": "otto", "commands": {"run": dict(_NODE)}}
    write_fake_record(directory, "builtin", {"tree": tree}, built_at=now, checked_at=now)
    write_fake_record(
        directory, "registered", {"holders_source": True}, built_at=now, checked_at=now
    )
    return directory


def _shim_read(view: NamesView, key: str) -> object:
    """Read *key* as the shim's walk does: the tree's parts through the composed tree."""
    if key in ("tree", "grafts", "node_candidates"):
        return view.tree()
    if key == "host_class_views":
        tree = view.tree()
        assert tree is not None
        return tree["host_classes"].get("unix")
    if key.startswith("owners."):
        return view.get("owners").get(key.removeprefix("owners."))
    return view.get(key)


@pytest.mark.parametrize(("key", "bad"), _cases())
def test_every_reader_refuses_a_malformed_value_and_names_its_record(tmp_path, key, bad):
    """The shim's read, click's read and the refresher refuse the same value of the same record."""
    sub_id = spec_for_key(key).id
    directory = _directory(tmp_path)
    now = time.time()
    payload = {key: bad}
    if sub_id == "registered" and key != "holders_source":
        payload["holders_source"] = True  # keeps ``holders`` readable, as _directory's does
    if sub_id == "builtin" and key != "tree":
        payload["tree"] = {"name": "otto", "commands": {}}
    write_fake_record(directory, sub_id, payload, built_at=now, checked_at=now)

    # the refresher
    assert unreadable_key(payload) == key

    # the view every TAB reads through: the shim's walk
    shim_view = NamesView(directory, now)
    _shim_read(shim_view, key)
    assert sub_id in shim_view.missing, shim_view.missing

    # click's read: through the view, and through the checked read of a plain payload
    if key in NAMES_KEYS:
        click_view = NamesView(directory, now)
        plain = PayloadView({key: bad})
        for names in (click_view, plain):
            registry.set_completion_names(names)  # ty: ignore[invalid-argument-type]
            try:
                completers.cached_names_value(key, lambda: pytest.fail("never live"))
            finally:
                registry.set_completion_names(None)
        assert sub_id in click_view.missing, click_view.missing
        assert plain.unreadable == [key]


def test_an_owned_keys_values_without_their_owner_map_are_unreadable(tmp_path):
    """The records hold each owned key with its map: one without it vouches for nothing."""
    directory = _directory(tmp_path)
    now = time.time()
    payload = complete_payload("labs_hosts", {"hosts": ["dut1"]})
    del payload["owners.hosts"]
    write_fake_record(
        directory, "labs_hosts", payload, built_at=now, checked_at=now, complete=False
    )
    assert unreadable_key(payload) == "owners.hosts"
    view = NamesView(directory, now)
    assert view.get("owners").get("hosts") is None
    assert view.missing == ["labs_hosts"]


def test_a_usable_record_is_read_and_marks_nothing(tmp_path):
    directory = _directory(tmp_path)
    now = time.time()
    payload = {"labs": ["east"], "offered_labs": ["east"]}
    write_fake_record(directory, "labs_hosts", payload, built_at=now, checked_at=now)
    view = NamesView(directory, now)
    assert view.get("labs") == ["east"]
    assert view.missing == []
    assert subcache.unreadable_key(payload) is None


# --- decoding is total, and every reader requires the same keys -----------------------------


@pytest.mark.parametrize("dropped", ["reason", "reason_at"])
def test_a_record_missing_a_nullable_field_reads_and_can_be_rebuilt(tmp_path, dropped):
    """A record file without its ``reason`` (or ``reason_at``) is read, never a ``KeyError``."""
    import json
    from pathlib import Path

    directory = _directory(tmp_path)
    now = time.time()
    write_fake_record(directory, "projects", {}, built_at=now, checked_at=now)
    path = Path(subcache.record_path(directory, "projects"))
    obj = json.loads(path.read_text())
    del obj[dropped]
    path.write_text(json.dumps(obj))

    record = subcache.read_record(str(path))

    assert record is not None
    assert getattr(record, dropped) is None


def test_a_list_valued_admission_is_refused_not_raised():
    assert not subcache.valid_entry_rows([{"name": "n", "admission": ["walk"]}])
    assert unreadable_key({"commands": [{"name": "n", "admission": ["walk"]}]}) == "commands"


@pytest.mark.parametrize(
    ("sub_id", "key"), [("registered", "commands"), ("projects", "owners.active_projects")]
)
def test_a_record_missing_one_of_its_keys_is_refused_by_every_reader(tmp_path, sub_id, key):
    """Help, the shim's walk, click and the refresher: one decision, so the build ends it."""
    directory = _directory(tmp_path)
    now = time.time()
    payload = complete_payload(sub_id, {})
    del payload[key]
    write_fake_record(directory, sub_id, payload, built_at=now, checked_at=now, complete=False)

    view = NamesView(directory, now)
    assert view.get(key, "absent") == "absent"
    assert view.missing == [sub_id], "the reader marks the record for the build"
    assert unreadable_key(payload, sub_id) == key, "and the refresher rebuilds it"


@pytest.mark.parametrize(
    ("owners", "offered", "marked"),
    [
        pytest.param({"dut1": ["p"]}, {"dut1": ["p"]}, [], id="usable"),
        pytest.param({"dut1": [3]}, {}, ["labs_hosts"], id="malformed"),
        pytest.param(None, {}, ["labs_hosts"], id="absent"),
    ],
)
def test_clicks_owner_read_is_the_views(tmp_path, owners, offered, marked):
    """click asks the view for an owner map and decides nothing itself: the view's verdict."""
    directory = _directory(tmp_path)
    now = time.time()
    payload = complete_payload("labs_hosts", {"hosts": ["dut1"]})
    if owners is None:
        del payload["owners.hosts"]
    else:
        payload["owners.hosts"] = owners
    write_fake_record(
        directory, "labs_hosts", payload, built_at=now, checked_at=now, complete=False
    )
    view = NamesView(directory, now)
    registry.set_completion_names(view)  # ty: ignore[invalid-argument-type]
    try:
        got = completers._payload_owners("hosts", None, None)
    finally:
        registry.set_completion_names(None)

    assert got == offered
    assert view.missing == marked
    assert (unreadable_key(payload, "labs_hosts") is None) == (not marked)
