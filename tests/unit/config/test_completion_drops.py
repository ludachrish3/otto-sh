"""Completion's outlet: what the best-effort enumeration dropped, and why (otto.labs.drops).

A TAB never warns — a warning printed into a completing shell corrupts the
candidate list — so every skip along the host-enumeration chain was silent
until 2026-09-03, when four distinct "my host does not complete" causes were
reproduced and none of them could be told apart from the shell. These pins
cover each recording site, the ``labs_hosts`` TTL the records decide, and
the inventory line ``otto cache info`` prints.

``OTTO_HOME`` is relocated inside every test for the reason
``test_completion_cache_inventory.py`` gives: ``build_inventory`` falls back
to ``~/.otto/settings.toml``.
"""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import otto.config.completion_cache as cc
from otto.inventory.config import BuiltBinding
from otto.labs.drops import HostDrop, collecting_drops, record_drop
from tests._fixtures.completion_deadline import expire_when
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import json_lab_sources, write_lab_json
from tests._fixtures.project_scaffold import touch_settings

_CREDS = [{"login": "u", "password": "p"}]
_RECORD = {"dut-1": {"ip": "10.0.0.1"}}


def _project(tmp_path: Path, inventory_settings: dict, *, hosts: list[dict], name: str = "sut"):
    """A Project stand-in: one json lab source over ``<name>/lab``, the given ``[inventory]``."""
    sut = tmp_path / name
    lab = sut / "lab"
    lab.mkdir(parents=True, exist_ok=True)
    touch_settings(sut)
    write_lab_json(lab / "lab.json", hosts, declare_labs=True)
    return fake_project(
        name,
        root=sut,
        lab_sources=json_lab_sources(sut, [lab]),
        settings={"inventory": dict(inventory_settings)},
    )


def _json_inventory(tmp_path: Path, records: dict, *, name: str = "sut") -> dict:
    (tmp_path / name).mkdir(parents=True, exist_ok=True)
    (tmp_path / name / "inventory.json").write_text(json.dumps(records))
    return {"backend": "json", "path": "inventory.json", "supplies": ["ip"]}


def _ref(key: str, element: str) -> dict:
    return {"inventory": key, "element": element, "creds": _CREDS}


# --- the sink ---------------------------------------------------------------


def test_recording_without_a_sink_is_a_no_op_and_a_sink_collects_only_its_own_thread():
    record_drop("nowhere", "nobody is listening")  # must not raise, must not leak

    from_other_thread: list[HostDrop] = []

    def _elsewhere() -> None:
        with collecting_drops() as theirs:
            record_drop("theirs", "recorded on the worker")
        from_other_thread.extend(theirs)

    with collecting_drops() as mine:
        record_drop("mine", "recorded here")
        worker = threading.Thread(target=_elsewhere)
        worker.start()
        worker.join()

    assert mine == [HostDrop(where="mine", reason="recorded here")]
    assert from_other_thread == [HostDrop(where="theirs", reason="recorded on the worker")]


# --- the recording sites ------------------------------------------------------


def test_an_entry_whose_reference_cannot_resolve_is_dropped_by_place(tmp_path, monkeypatch):
    """The per-entry skip in the json backend names the file, element and index.

    The reproduced case: a lab entry references a key the inventory does not
    have. ``otto lab show`` fails loud on it; completion skipped it
    silently, and nothing said which entry.
    """
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    table = _json_inventory(tmp_path, _RECORD)
    project = _project(tmp_path, table, hosts=[_ref("dut-1", "dut"), _ref("ghost", "phantom")])

    ids = cc.collect_host_ids([project])
    drops = cc.collect_host_drops([project])

    assert "dut" in ids
    assert "phantom" not in ids
    assert len(drops) == 1, drops
    (drop,) = drops
    assert drop["project"] == "sut"
    assert drop["where"] == f"{project.root / 'lab' / 'lab.json'}: element 'phantom' hosts[0]"
    assert "ghost" in drop["reason"]


def test_a_broken_inventory_declaration_is_the_inventory_line_not_a_drop(tmp_path, monkeypatch):
    """Nothing is enumerated, and — the digest being ephemeral — nothing is written
    that could carry a drop; the case is ``describe_inventory``'s (the ``inventory``
    line)."""
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    broken = {"backend": "json"}  # no path
    first = _project(tmp_path, broken, hosts=[_ref("dut-1", "dut")], name="first")
    second = _project(tmp_path, {}, hosts=[_ref("dut-1", "dut")], name="second")

    assert cc.collect_host_drops([first, second]) == []
    described = cc.describe_inventory([first, second])
    assert described.text.startswith("BROKEN")
    assert "parse failed: path: Field required" in described.text


def test_a_malformed_lab_file_is_dropped_by_name(tmp_path, monkeypatch):
    """The best-effort document load names the file it could not parse.

    The broken file is a LISTED path: a directory entry expands to its
    ``lab.json`` only, so a stray file beside it is never read at all — the
    "supplement not in ``paths``" case is a file that does not appear in the
    ``lab files`` line, not a drop.
    """
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    project = _project(
        tmp_path, {}, hosts=[{"ip": "10.0.0.9", "element": "plain", "creds": _CREDS}]
    )
    broken = project.root / "broken.json"
    broken.write_text("{not json")
    project.lab_sources = json_lab_sources(project.root, [project.root / "lab", broken])

    ids = cc.collect_host_ids([project])
    drops = cc.collect_host_drops([project])

    assert "plain" in ids  # the good file still counts
    assert [d["where"] for d in drops] == [str(broken)], drops
    assert drops[0]["reason"]


def test_a_stalled_host_source_is_dropped_with_the_deadline(tmp_path, monkeypatch):
    """The deadline wrapper's give-up is a drop too, not just a warning."""
    monkeypatch.setenv(cc.HOST_SUMMARY_DEADLINE_ENV_VAR, "0.05")
    project = fake_project(root=tmp_path / "slow")

    def _stalls(abandoned: threading.Event) -> cc.ProjectEnumeration:
        abandoned.wait(5)  # returns as soon as the wrapper gives up on us
        return cc.ProjectEnumeration()

    result = cc._bounded(_stalls, project)

    assert result.summaries == []
    assert len(result.drops) == 1
    assert result.drops[0].where == str(project.root)
    assert "did not answer within" in result.drops[0].reason
    assert cc.HOST_SUMMARY_DEADLINE_ENV_VAR in result.drops[0].reason


def test_an_enumeration_that_raises_is_dropped_for_the_project(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    project = _project(tmp_path, {}, hosts=[])

    def _explodes(*, projects, profiles):
        raise RuntimeError("backend on fire")

    monkeypatch.setattr("otto.labs.sources.build_lab_sources", _explodes)

    drops = cc.collect_host_drops([project])

    assert [d["where"] for d in drops] == [str(project.root)]
    assert "backend on fire" in drops[0]["reason"]


# --- the payload ------------------------------------------------------------------


_DEADLINE = {"project": "sut", "where": "sut", "reason": "did not answer", "timed_out": True}
_FAILED = {"project": "sut", "where": "sut", "reason": "host source failed", "timed_out": False}


#: The last schema whose writer stored a deadline answer for the full TTL (#744).
def test_a_payload_from_a_host_enumeration_past_its_deadline_is_served_on_the_live_ttl(
    tmp_path, monkeypatch
):
    """A deadline drop caps the ``labs_hosts`` TTL (#744).

    Stored with the normal TTL, the deadline's ``hosts: ["local"]`` left
    ``otto host <TAB>`` offering only ``local`` for a day. It is still an
    answer worth serving, as TAB after TAB would otherwise each pay the
    deadline: it is served, on the five-minute tier, so it is rebuilt after.
    """
    from otto.config.subcache_builders import labs_hosts_ttl_seconds
    from otto.subcache import DAY_TTL_SECONDS, LIVE_TTL_SECONDS

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    project = _project(tmp_path, {}, hosts=[])
    assert labs_hosts_ttl_seconds([project], {"host_drops": []}) == DAY_TTL_SECONDS, "control"
    deadline = {"hosts": ["local"], "host_drops": [_DEADLINE]}
    assert labs_hosts_ttl_seconds([project], deadline) == LIVE_TTL_SECONDS


def test_a_payload_with_only_ordinary_drops_keeps_the_normal_ttl(tmp_path, monkeypatch):
    """A failed or skipped source is an answer, kept with its reason for the full TTL."""
    from otto.config.subcache_builders import labs_hosts_ttl_seconds
    from otto.subcache import DAY_TTL_SECONDS

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    project = _project(tmp_path, {}, hosts=[])
    payload = {"hosts": ["local"], "host_drops": [_FAILED]}
    assert labs_hosts_ttl_seconds([project], payload) == DAY_TTL_SECONDS


def test_one_enumeration_answers_both_host_collectors_even_past_the_deadline(tmp_path, monkeypatch):
    """``collect_host_ids`` and ``collect_host_ids_by_lab`` share ONE enumeration (#744).

    The enumeration misses its deadline on its first call only; a later call
    would answer at once. A collector that missed the memo would therefore
    enumerate again and find ``dut-1``, writing ``hosts`` and ``hosts_by_lab``
    that disagree. Exactly one enumeration runs, and both agree on its outcome.
    """
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cc, "_SUMMARY_MEMO", {})
    project = _project(
        tmp_path,
        {},
        hosts=[{"ip": "10.0.0.9", "element": "dut-1", "creds": _CREDS, "labs": ["bench"]}],
    )
    real = cc._enumerate_host_summaries
    entered = threading.Event()
    never = threading.Event()
    calls: list[int] = []

    def _slow_first(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            never.wait(5)  # past the deadline; abandoned, released at teardown
        return real(*args, **kwargs)

    # The deadline passes once the first enumeration is stuck, not on the clock:
    # the real names step before it must finish however slow the runner (#1655).
    expire_when(monkeypatch, entered)

    monkeypatch.setattr(cc, "_enumerate_host_summaries", _slow_first)
    try:
        hosts = cc.collect_host_ids([project])
        by_lab = cc.collect_host_ids_by_lab([project])
    finally:
        never.set()

    bucketed = {host for ids in by_lab.values() for host in ids}
    assert set(hosts) - {"local"} == bucketed, "two enumerations, two answers"
    assert "dut-1" not in bucketed, "the one enumeration missed its deadline"
    assert len(calls) == 1, "a second collector enumerated again"


def test_a_payload_missing_host_drops_still_reads_as_an_empty_list():
    """A record without the key: empty, not a miss and not a crash."""
    assert cc.names_value({}, "host_drops") == []


# --- describe_inventory --------------------------------------------------------------


def test_describe_inventory_names_each_case(tmp_path, monkeypatch):
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    none = _project(tmp_path, {}, hosts=[], name="none")
    assert cc.describe_inventory([none]) == cc.InventoryDescription(text="none declared")

    broken = _project(tmp_path, {"backend": "json"}, hosts=[], name="broken")
    described = cc.describe_inventory([broken])
    assert described.text.startswith("BROKEN")
    assert "parse failed: path: Field required" in described.text
    assert "no host completes" in described.text

    table = _json_inventory(tmp_path, _RECORD, name="declared")
    declared = _project(tmp_path, table, hosts=[], name="declared")
    described = cc.describe_inventory([declared])
    assert "inventory.json" in described.text
    assert "freshness" not in described.text


def test_describe_inventory_says_an_unfingerprinted_inventory_lives_the_live_ttl(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    project = _project(tmp_path, {}, hosts=[])
    unfingerprinted = SimpleNamespace(label="probe:live", fingerprint=lambda: None)
    monkeypatch.setattr(
        "otto.inventory.config.build_binding_from_declarations",
        lambda *, declarations, user_settings, user_settings_file=None, protected=None: (
            BuiltBinding(compiled=None, creds=None, inventory=unfingerprinted)
        ),
    )

    described = cc.describe_inventory([project])

    assert described.text.startswith("probe:live")
    assert "cannot report freshness, so completion rebuilds its hosts after 5m" in described.text


def test_one_inventory_decision_asks_its_view_for_its_files_once(tmp_path):
    """The record's inputs and its TTL read one answer: a provider that fails, then succeeds,
    can never give a day's TTL to a record that tracks none of its files (#2171)."""
    asked: list[int] = []
    inventory_file = tmp_path / "inventory.json"

    class Alternating:
        def stat_paths(self):
            asked.append(1)
            return None if len(asked) == 1 else [inventory_file]

    decision = cc.InventoryDecision(text="x", cacheable=True, view=Alternating())
    assert decision.files().kind == "opaque"
    assert decision.files().kind == "opaque", "the same answer, never asked again"
    assert asked == [1]
