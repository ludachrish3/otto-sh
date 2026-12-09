"""A variant scenario's file stores only what differs from its base, and resolves to every row."""

import dataclasses
import json
from typing import Any

import pytest

from . import _generate
from ._generate import (
    NOT_RUN,
    SAME_AS_BASE,
    based,
    check_all,
    collect,
    load,
    resolved,
    row_backends,
    row_keys,
    write_all,
)
from ._ledger import HarnessFault
from ._marks import GENERATION
from ._record import canonical, record_file, row_key
from ._store import committed_records
from .calls import ENABLED_BACKENDS, all_calls, calls_for
from .scenarios import check_bases, scenarios


def _part(line: str, outcome: str = "completed") -> dict:
    step = {"step": "typed", "channel": "c1.ch1", "line": line}
    return {"outside": [step], "cleanup": [], "internal": [], "outcome": {"outcome": outcome}}


def _record(scenario_id: str, rows: dict[str, tuple[str, str]]) -> dict:
    calls = [
        {"id": call_id, "live": _part(live), "dry": _part(dry, "declined")}
        for call_id, (live, dry) in rows.items()
    ]
    return record_file({"id": scenario_id}, calls)


def test_a_variant_stores_the_rows_that_differ_and_lists_the_rest():
    base = _record("b", {"same": ("a", "a"), "dry-differs": ("a", "a"), "gone": ("g", "g")})
    variant = _record("v", {"same": ("a", "a"), "dry-differs": ("a", "z"), "new": ("n", "n")})
    stored = based(variant, base)
    assert stored["scenario"]["base"] == "b"
    assert [row["id"] for row in stored["calls"]] == ["dry-differs", "new"]
    assert stored[SAME_AS_BASE] == ["same"]
    assert stored[NOT_RUN] == ["gone"]
    used = {v for row in stored["calls"] for p in ("live", "dry") for v in row[p].values()}
    assert set(stored["sequences"]) <= used
    assert set(stored["outcomes"]) <= used
    whole = resolved(json.loads(json.dumps(stored)), base)
    assert {row["id"] for row in whole["calls"]} == {"same", "dry-differs", "new"}
    assert whole["calls"] == [
        *(row for row in variant["calls"] if row["id"] != "new"),
        next(row for row in variant["calls"] if row["id"] == "new"),
    ]


def test_a_base_must_exist_and_have_no_base_of_its_own():
    ssh = scenarios()["unix-ssh"]
    variant = dataclasses.replace(ssh, id="v", base="unix-ssh")
    check_bases({"unix-ssh": ssh, "v": variant})
    with pytest.raises(ValueError, match="no base scenario"):
        check_bases({"v": variant})
    deeper = dataclasses.replace(ssh, id="w", base="v")
    with pytest.raises(ValueError, match="has a base of its own"):
        check_bases({"unix-ssh": ssh, "v": variant, "w": deeper})


@GENERATION
@pytest.mark.asyncio
async def test_a_variant_regenerates_alone_and_its_check_sees_a_stale_base(tmp_path, monkeypatch):
    ssh = scenarios()["unix-ssh"]
    variant = dataclasses.replace(ssh, id="unix-ssh-v", base="unix-ssh")
    monkeypatch.setattr(_generate, "scenarios", lambda: {"unix-ssh": ssh, "unix-ssh-v": variant})
    monkeypatch.setattr(
        _generate, "calls_for", lambda s: [c for c in calls_for(s) if c.id in ("run", "exec")]
    )
    await write_all(tmp_path)
    stored = json.loads((tmp_path / "unix-ssh-v.json").read_text())
    assert stored["calls"] == []
    assert stored[SAME_AS_BASE] == ["run", "exec"]
    assert load("unix-ssh-v", tmp_path)["calls"] == load("unix-ssh", tmp_path)["calls"]
    assert await check_all(tmp_path) == []

    base_file = tmp_path / "unix-ssh.json"
    base_file.write_text(base_file.read_text().replace('"run"', '"ran"', 1))
    stale_base = base_file.read_text()
    await write_all(tmp_path, only="unix-ssh-v")
    assert base_file.read_text() == stale_base
    assert await check_all(tmp_path, "unix-ssh-v") == ["unix-ssh"]


def _calls_by_scenario(monkeypatch, chosen):
    monkeypatch.setattr(
        _generate, "calls_for", lambda s: [c for c in calls_for(s) if c.id in chosen[s.id]]
    )


@GENERATION
@pytest.mark.asyncio
async def test_a_variant_resolves_to_exactly_its_generated_record(tmp_path, monkeypatch):
    every = scenarios()
    base = every["unix-ssh"]
    variant = dataclasses.replace(every["unix-ssh-no-elevation"], base="unix-ssh")
    table = {"unix-ssh": base, "unix-ssh-no-elevation": variant}
    monkeypatch.setattr(_generate, "scenarios", lambda: table)
    _calls_by_scenario(
        monkeypatch,
        {
            "unix-ssh": ("run", "run-sudo", "exec"),
            "unix-ssh-no-elevation": ("run", "run-sudo", "exec-sudo"),
        },
    )
    await write_all(tmp_path)
    stored = json.loads((tmp_path / "unix-ssh-no-elevation.json").read_text())
    assert stored[SAME_AS_BASE] == ["run"]
    assert [row["id"] for row in stored["calls"]] == ["run-sudo", "exec-sudo"]
    assert stored[NOT_RUN] == ["exec"]
    generated = await _generate.generate("unix-ssh-no-elevation")
    whole = {k: v for k, v in generated.items() if k != "steps"}
    assert load("unix-ssh-no-elevation", tmp_path) == json.loads(json.dumps(whole))


@GENERATION
@pytest.mark.asyncio
async def test_a_base_changed_alone_flags_its_untouched_variant(tmp_path, monkeypatch):
    ssh = scenarios()["unix-ssh"]
    variant = dataclasses.replace(ssh, id="unix-ssh-v", base="unix-ssh")
    monkeypatch.setattr(_generate, "scenarios", lambda: {"unix-ssh": ssh, "unix-ssh-v": variant})
    chosen = {"unix-ssh": ("run", "exec"), "unix-ssh-v": ("run", "exec")}
    _calls_by_scenario(monkeypatch, chosen)
    await write_all(tmp_path)
    variant_file = tmp_path / "unix-ssh-v.json"
    before = variant_file.read_text()
    chosen["unix-ssh"] = ("run", "exec", "run-sudo")  # the base changes; the variant does not
    base_record = await _generate.generate("unix-ssh")
    (tmp_path / "unix-ssh.json").write_text(_generate.scenario_text(base_record))
    table = json.loads((tmp_path / "_steps.json").read_text())
    _generate.merge_steps(table, base_record["steps"])
    (tmp_path / "_steps.json").write_text(canonical(table))
    assert variant_file.read_text() == before
    assert await check_all(tmp_path, "unix-ssh") == ["unix-ssh-v"]
    await write_all(tmp_path, only="unix-ssh")
    assert variant_file.read_text() != before
    assert await check_all(tmp_path) == []


def test_load_refuses_a_variant_whose_same_rows_its_base_lacks():
    base = _record("b", {"a": ("a", "a")})
    stored = based(_record("v", {"a": ("a", "a")}), base)
    stored[SAME_AS_BASE] = ["gone"]
    with pytest.raises(HarnessFault, match="its base lacks"):
        resolved(stored, base)


@pytest.mark.asyncio
async def test_every_scenario_runs_exactly_the_calls_it_lists():
    """From the committed record: the rows are the keys :func:`row_keys` gives for the calls
    listed, as a list, in order, no duplicate; and so are a variant's after it is stored
    against its base and resolved. A per-backend call with no backend is listed as not run."""
    every = scenarios()
    records = committed_records()
    for scenario_id, scenario in every.items():
        listed = calls_for(scenario)
        keys = [row_key(row) for row in records[scenario_id]["calls"]]
        assert keys == row_keys(scenario, listed), scenario_id
        assert len(keys) == len(set(keys)), scenario_id
        listed_not_run = _generate.not_run_of(records[scenario_id])
        assert listed_not_run == _generate.not_run(scenario, listed), scenario_id
        by_scenario = (_generate.NOT_SIMULATED, _generate.KINDS_NOT_DECLARED)
        bare = {
            i
            for reason, ids in listed_not_run.items()
            if reason not in by_scenario
            for i in ids
            if "@" not in i
        }
        dropped = {c.id for c in all_calls(scenario) if c.not_made is not None}
        expected = dropped | {c.id for c in listed if not row_backends(scenario, c)}
        assert bare == expected, scenario_id
        if scenario.base is not None:
            base = records[scenario.base]
            stored = json.loads(json.dumps(based(records[scenario_id], base)))
            again = [row_key(row) for row in resolved(stored, base)["calls"]]
            assert again == keys, scenario_id


@GENERATION
@pytest.mark.asyncio
async def test_a_per_backend_call_has_a_row_per_backend_and_none_with_no_backend(monkeypatch):
    from .calls import Call, calls_for

    async def probe(host, scenario, kind):
        return await host.run("id -un")

    def calls(scenario):
        # Two calls, not the scenario's whole set: the generation is of these alone.
        return [c for c in calls_for(scenario) if c.id == "run"] + [
            Call("moves", "run", None, "x", "", probe, per_backend=True)
        ]

    monkeypatch.setattr(_generate, "calls_for", calls)
    ssh = scenarios()["unix-ssh"]
    generation = await collect("unix-ssh")
    keys = [row_key(row) for row in generation.record["calls"]]
    enabled = [b for b in ssh.backends if b in ENABLED_BACKENDS]
    assert keys[0] == "run"
    assert [k for k in keys if k.startswith("moves")] == [f"moves@{b}" for b in enabled]
    assert "backend" not in generation.record["calls"][0]
    bare = dataclasses.replace(ssh, backends=())
    monkeypatch.setattr(_generate, "scenarios", lambda: {"unix-ssh": bare})
    generation = await collect("unix-ssh")
    assert not [k for k in (row_key(r) for r in generation.record["calls"]) if "moves" in k]
    not_run = _generate.not_run_of(generation.record)
    assert not_run["no transfer backend of this scenario has a double"] == ["moves"]


def test_a_variant_file_with_no_order_or_a_row_outside_it_is_refused():
    base = _record("b", {"a": ("a", "a")})
    stored = based(_record("v", {"a": ("a", "b"), "c": ("c", "c")}), base)
    without = {k: v for k, v in stored.items() if k != "order"}
    with pytest.raises(HarnessFault, match="no order"):
        resolved(without, base)
    stored["order"] = ["a"]
    with pytest.raises(HarnessFault, match="not in order"):
        resolved(stored, base)


@GENERATION
@pytest.mark.asyncio
async def test_a_call_naming_its_backends_is_made_with_those_alone(monkeypatch):
    from .calls import Call, calls_for

    async def probe(host, scenario, kind):
        return await host.run("id -un")

    def calls(scenario):
        return [c for c in calls_for(scenario) if c.id == "run"] + [
            Call(
                "moves", "run", None, "x", "", probe, per_backend=True, backends=frozenset({"sftp"})
            ),
            Call(
                "elsewhere",
                "run",
                None,
                "x",
                "",
                probe,
                per_backend=True,
                backends=frozenset({"ftp"}),
            ),
        ]

    monkeypatch.setattr(_generate, "calls_for", calls)
    generation = await collect("unix-ssh")
    keys = [row_key(row) for row in generation.record["calls"]]
    assert [k for k in keys if k.startswith(("moves", "elsewhere"))] == ["moves@sftp"]
    not_run = _generate.not_run_of(generation.record)
    assert not_run[_generate.NOT_ITS_BACKEND] == ["elsewhere"]
    assert "elsewhere@ftp" in not_run[_generate.NOT_MODELLED]
    assert not [i for ids in not_run.values() for i in ids if i.startswith("moves")]


_SSH_KIND_FACTS = {
    "login": {"creds": ["ssh"], "accepts": {"ssh": True, "su": True}, "login": True},
    "own-credential": {"creds": ["ssh"], "accepts": {"ssh": True, "su": True}, "login": False},
    "credential-scoped-to-telnet": {"creds": ["telnet"], "login": False},
    "chain": {"creds": ["ssh"], "via": ["alice"], "accepts": {"su": True}, "login": False},
    "chain-two-hops": {
        "creds": ["ssh"],
        "via": ["alice", "carol"],
        "accepts": {"su": True},
        "login": False,
    },
    "no-credential": {"creds": [], "login": False},
    "root-no-credential": {"creds": [], "login": False},
    "root-credential-accepted": {
        "creds": ["ssh"],
        "accepts": {"ssh": False, "su": True},
        "login": False,
    },
    "root-credential-refused": {
        "creds": ["ssh"],
        "accepts": {"ssh": False, "su": False},
        "login": False,
    },
}


def test_a_kinds_facts_on_unix_ssh_read_as_the_world_is_built():
    ssh = scenarios()["unix-ssh"]
    facts = {k.kind: _generate.kind_facts(ssh, k) for k in ssh.kinds}
    assert facts == _SSH_KIND_FACTS
    assert _generate.host_facts(ssh) == {
        "users": True,
        "term": "ssh",
        "elevation": ["sudo", "su"],
        "reaches_root": {"can": True, "by": ["sudo"]},  # su exists; root has no credential
    }


def test_a_kinds_facts_follow_the_world_not_the_kinds_name():
    ssh = scenarios()["unix-ssh"]
    build = ssh.build_world

    def refusing(variant):
        world = build(variant)
        world.passwords = {k: v for k, v in world.passwords.items() if k != ("bob", "ssh")}
        world.tools = world.tools - {"su"}
        return world

    changed = dataclasses.replace(ssh, build_world=refusing)
    own = next(k for k in ssh.kinds if k.kind == "own-credential")
    assert _generate.kind_facts(changed, own)["accepts"] == {"ssh": False}
    assert _generate.host_facts(changed)["elevation"] == ["sudo"]


def test_a_device_has_no_users_and_a_containers_kinds_state_no_credential_facts():
    device = scenarios()["embedded-telnet"]
    assert _generate.host_facts(device)["users"] is False
    container = scenarios()["container-on-unix-ssh"]
    assert all(_generate.kind_facts(container, k) == {} for k in container.kinds)


def _step_credentials(record: dict[str, Any]) -> set[str]:
    """Every secret name a step of the record's rows carries (its ``credential`` field)."""
    found: set[str] = set()
    for row in record["calls"]:
        for part in (row.get("live"), row.get("dry")):
            for key in ("outside", "cleanup"):
                if not part or key not in part:
                    continue
                for step in record["sequences"][part[key]]:
                    credential = record["steps"][step].get("credential")
                    if credential:
                        found.add(credential)
    return found


@pytest.mark.asyncio
async def test_every_secret_name_a_step_carries_is_in_its_scenarios_password_table_and_back():
    """Readers take a name's meaning from this table, never from the name's spelling."""
    for scenario_id, record in committed_records().items():
        table = record["scenario"].get("passwords", {})
        assert set(table) == _step_credentials(record), scenario_id
        for name, entry in table.items():
            assert entry["source"] in _generate.PASSWORD_SOURCES, (scenario_id, name)


@pytest.mark.asyncio
async def test_unix_ssh_says_whose_each_password_is():
    table = committed_records()["unix-ssh"]["scenario"]["passwords"]
    assert table["root-refused"] == {
        "owner": "root",
        "source": "credential",
        "accepts": {"su": False, "sudo": False},
    }
    assert table["erin-supplied"]["owner"] == "erin"
    assert table["erin-supplied"]["source"] == "call"
    assert table["supplied"] == {"owner": None, "source": "call"}
