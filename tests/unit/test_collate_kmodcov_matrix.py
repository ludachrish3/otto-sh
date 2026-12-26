"""The kmodcov observation hook and collator, over synthetic items and records."""

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.collate_kmodcov_matrix import collate, report
from scripts.collate_kmodcov_matrix import main as collate_main
from scripts.render_kmodcov_matrix import render
from tests._fixtures import kmodcov_matrix, kmodcov_routes
from tests._fixtures.kmodcov_guests import kernel_entry
from tests._fixtures.kmodcov_matrix import (
    BED,
    BUILD,
    COMPILED,
    CONTROL_SURFACE,
    CROSS_PROFILE,
    GUEST,
    LOADED,
    METHODS,
    RECIPE_PATH,
    ROUNDTRIP,
    SURFACES,
    Surface,
    build_matrix,
    surface_for,
    validation_errors,
)
from tests._fixtures.kmodcov_published_all import published_all  # noqa: F401 -- a fixture
from tests.e2e.cov._kmodcov_observation import (
    FORMAT,
    OBSERVATION,
    contract_of,
    profile_of_item,
    read_records,
    record_phase,
    run_id,
)
from tests.e2e.cov._project5_build import TOOLCHAINS_KEY, Toolchain

pytestmark = pytest.mark.interpreter_agnostic

PARSE = "tests/e2e/cov/test_kmodcov_toolchains_e2e.py::TestCoverage::test_parse_hits"
CROSS = (
    "tests/e2e/cov/test_kmodcov_kernel_builds.py::test_both_modules_are_objects_for_the_columns_isa"
)


# A guest contract the tree does not declare yet: the guest rows arrive with the
# conformance suite, so the guest tests add one row of their own to the table.
GUEST_CONTRACT = "tests/e2e/cov/test_kmodcov_guests_e2e.py::test_the_library_loads"


class _Config:
    def __init__(self):
        self.stash = {}


def _item(nodeid, *, config, params=None, fixturenames=()):
    callspec = SimpleNamespace(params=params) if params is not None else None
    item = SimpleNamespace(nodeid=nodeid, config=config, stash={}, fixturenames=list(fixturenames))
    if callspec is not None:
        item.callspec = callspec
    return item


def _report(when, *, failed=False, skipped=False, longrepr=""):
    return SimpleNamespace(
        when=when,
        failed=failed,
        skipped=skipped,
        passed=not failed and not skipped,
        longreprtext=longrepr,
    )


def _config_with(tc: Toolchain) -> _Config:
    config = _Config()
    config.stash[TOOLCHAINS_KEY] = {tc.name: tc}
    return config


GCC12 = Toolchain(
    "gcc-12", {"CC": "gcc-12"}, compiler_version="12.3.0", kernel_release="6.8.0-86-generic"
)


def test_contract_of_strips_the_parametrization():
    assert contract_of(f"{PARSE}[gcc-12]") == PARSE
    assert contract_of(CROSS) == CROSS


def test_a_bed_item_is_placed_by_its_built_with_param():
    item = _item(f"{PARSE}[gcc-12]", config=_Config(), params={"built_with": "gcc-12"})
    assert profile_of_item(item) == ("gcc-12", BED)


def test_a_build_item_is_placed_by_its_kernel_build_param():
    item = _item(
        f"{CROSS}[x86_64-cross]", config=_Config(), params={"kernel_build": "x86_64-cross"}
    )
    assert profile_of_item(item) == (CROSS_PROFILE, BUILD)


def test_a_build_item_for_a_provisioned_kernel_is_its_own_column():
    item = _item(f"{CROSS}[3.13]", config=_Config(), params={"kernel_build": "3.13"})
    assert profile_of_item(item) == ("3.13", BUILD)


def test_a_guest_item_is_placed_by_its_kmodcov_guest_param(monkeypatch):
    row = Surface("guest-library-loads", "guest: the library loads", GUEST, GUEST_CONTRACT)
    monkeypatch.setattr(kmodcov_matrix, "SURFACES", (*SURFACES, row))
    item = _item(
        f"{GUEST_CONTRACT}[kg2625-64-gcc]",
        config=_Config(),
        params={"kmodcov_guest": "kg2625-64-gcc"},
    )
    assert profile_of_item(item) == ("kg2625-64-gcc", GUEST)


def test_an_item_with_neither_is_not_placed():
    item = _item("tests/e2e/cov/test_other.py::test_x", config=_Config(), fixturenames=["tmp_path"])
    assert profile_of_item(item) is None


def test_nothing_is_written_before_teardown(tmp_path):
    item = _item(f"{PARSE}[gcc-12]", config=_config_with(GCC12), params={"built_with": "gcc-12"})
    assert record_phase(item, _report("setup"), tmp_path) is None
    assert record_phase(item, _report("call"), tmp_path) is None
    assert not list(tmp_path.glob("*.json"))


def test_a_passing_item_writes_one_record_with_its_provenance(tmp_path):
    config = _config_with(GCC12)
    item = _item(f"{PARSE}[gcc-12]", config=config, params={"built_with": "gcc-12"})
    for when in ("setup", "call"):
        record_phase(item, _report(when), tmp_path)
    path = record_phase(item, _report("teardown"), tmp_path)
    record = json.loads(path.read_text())
    assert record == {
        "kind": OBSERVATION,
        "format": FORMAT,
        "nodeid": PARSE,
        "item": f"{PARSE}[gcc-12]",
        "profile": "gcc-12",
        "venue": BED,
        "outcome": "passed",
        "compiler_version": "12.3.0",
        "kernel_release": "6.8.0-86-generic",
        "as_of": record["as_of"],
        "run_id": run_id(config),
    }


def test_the_outcome_is_read_from_the_reports_not_the_body(tmp_path):
    item = _item(f"{PARSE}[gcc-12]", config=_config_with(GCC12), params={"built_with": "gcc-12"})
    record_phase(item, _report("setup"), tmp_path)
    record_phase(item, _report("call", failed=True, longrepr="x\nE   assert 1 == 2"), tmp_path)
    record = json.loads(record_phase(item, _report("teardown"), tmp_path).read_text())
    assert record["outcome"] == "failed"
    assert record["failure_summary"] == "call: E   assert 1 == 2"


def test_a_setup_error_is_an_error_not_a_failure(tmp_path):
    item = _item(f"{PARSE}[gcc-12]", config=_config_with(GCC12), params={"built_with": "gcc-12"})
    record_phase(item, _report("setup", failed=True, longrepr="E   boom"), tmp_path)
    record = json.loads(record_phase(item, _report("teardown"), tmp_path).read_text())
    assert record["outcome"] == "error"


def test_a_skip_is_its_own_outcome(tmp_path):
    item = _item(f"{PARSE}[gcc-12]", config=_config_with(GCC12), params={"built_with": "gcc-12"})
    record_phase(item, _report("setup", skipped=True), tmp_path)
    record = json.loads(record_phase(item, _report("teardown"), tmp_path).read_text())
    assert record["outcome"] == "skipped"


def test_an_item_whose_fixture_never_produced_a_toolchain_records_null_provenance(tmp_path):
    item = _item(f"{PARSE}[gcc-12]", config=_Config(), params={"built_with": "gcc-12"})
    record_phase(
        item, _report("setup", failed=True, longrepr="E   gcc-12 is not on PATH"), tmp_path
    )
    record = json.loads(record_phase(item, _report("teardown"), tmp_path).read_text())
    assert record["outcome"] == "error"
    assert record["compiler_version"] is None
    assert record["kernel_release"] is None


def test_rerunning_an_item_replaces_its_record(tmp_path):
    item = _item(f"{PARSE}[gcc-12]", config=_config_with(GCC12), params={"built_with": "gcc-12"})
    for _ in range(2):
        for when in ("setup", "call", "teardown"):
            record_phase(item, _report(when), tmp_path)
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_the_first_write_of_a_session_clears_older_records(tmp_path):
    (tmp_path / "observation-stale.json").write_text("{}")
    item = _item(f"{PARSE}[gcc-12]", config=_config_with(GCC12), params={"built_with": "gcc-12"})
    for when in ("setup", "call", "teardown"):
        record_phase(item, _report(when), tmp_path)
    names = [p.name for p in tmp_path.glob("*.json")]
    assert "observation-stale.json" not in names
    assert len(names) == 1


def test_records_of_one_session_share_a_run_id():
    config = _config_with(GCC12)
    assert run_id(config) == run_id(config)
    assert run_id(config) != run_id(_config_with(GCC12))


def test_read_records_answers_every_record_sorted(tmp_path):
    for n in ("b", "a"):
        (tmp_path / f"observation-{n}.json").write_text(json.dumps({"n": n}))
    assert [r["n"] for r in read_records(tmp_path)] == ["a", "b"]
    assert read_records(tmp_path / "absent") == []


def test_every_surface_is_a_contract_the_hook_would_place():
    for surface in SURFACES:
        assert surface.venue in (BED, BUILD, GUEST, METHODS, kmodcov_matrix.ROUNDTRIP)
    assert CONTROL_SURFACE.venue == BED


def _item_for_surface(surface, *, config, profile="gcc-12"):
    if surface.venue == BED:
        return (
            _item(f"{surface.contract}[{profile}]", config=config, params={"built_with": profile}),
            profile,
        )
    if surface.venue == GUEST:
        guest = "kg2625-64-gcc"
        return (
            _item(f"{surface.contract}[{guest}]", config=config, params={"kmodcov_guest": guest}),
            guest,
        )
    if surface.venue == kmodcov_matrix.ROUNDTRIP:
        column = "kg2625-64-roundtrip"
        return (
            _item(
                f"{surface.contract}[{column}]",
                config=config,
                params={"kmodcov_round_trip_guest": column},
            ),
            column,
        )
    if surface.venue == METHODS:
        twin = "kg54-64-gcov"
        return (
            _item(
                f"{surface.contract}[{twin}]",
                config=config,
                params={"kmodcov_methods_guest": twin},
            ),
            twin,
        )
    return (
        _item(
            f"{surface.contract}[{CROSS_PROFILE}]",
            config=config,
            params={"kernel_build": CROSS_PROFILE},
        ),
        CROSS_PROFILE,
    )


@pytest.mark.parametrize("surface", SURFACES, ids=[s.id for s in SURFACES])
def test_every_surface_places_in_its_own_declared_venue_and_writes(surface, tmp_path):
    item, profile = _item_for_surface(surface, config=_Config())
    assert profile_of_item(item) == (profile, surface.venue)
    path = None
    for when in ("setup", "call", "teardown"):
        path = record_phase(item, _report(when), tmp_path)
    assert path is not None
    record = json.loads(path.read_text())
    assert record["venue"] == surface.venue
    assert record["profile"] == profile


def test_an_empty_parameter_set_places_nothing_and_writes_nothing(tmp_path):
    # pytest's stand-in item for a fixture parametrized with no cell at all.
    from _pytest.compat import NOTSET

    contract = next(s.contract for s in SURFACES if s.id == "guest-version-wrong-crc")
    item = _item(f"{contract}[NOTSET]", config=_Config(), params={"kmodcov_guest": NOTSET})
    assert profile_of_item(item) is None
    for when in ("setup", "call", "teardown"):
        assert record_phase(item, _report(when, skipped=True), tmp_path) is None
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize("odd", [object(), 7, None], ids=["object", "int", "none"])
def test_a_parameter_that_is_no_column_name_is_refused_by_name(tmp_path, odd):
    # Only the empty set's stand-in is no cell: anything else that is no string is a
    # fixture parametrized wrongly, and is named at the item's first phase.
    contract = next(s.contract for s in SURFACES if s.id == "guest-version-wrong-crc")
    item = _item(f"{contract}[odd]", config=_Config(), params={"kmodcov_guest": odd})
    for when in ("setup", "call", "teardown"):
        with pytest.raises(RuntimeError, match=r"wrong_version_is_refused\[odd\].*not a column id"):
            record_phase(item, _report(when), tmp_path)
    assert not list(tmp_path.glob("*.json"))


def test_a_nodeid_the_surface_table_does_not_name_writes_nothing(tmp_path):
    item = _item(
        "tests/e2e/cov/test_kmodcov_toolchains_e2e.py::TestCoverage::test_no_such_contract[gcc-12]",
        config=_Config(),
        params={"built_with": "gcc-12"},
    )
    assert profile_of_item(item) is None
    for when in ("setup", "call", "teardown"):
        assert record_phase(item, _report(when), tmp_path) is None
    assert not list(tmp_path.glob("*.json"))


def test_a_bed_fixture_item_under_a_build_surfaces_nodeid_raises():
    build_surface = next(s for s in SURFACES if s.venue == BUILD)
    item = _item(
        f"{build_surface.contract}[gcc-12]", config=_Config(), params={"built_with": "gcc-12"}
    )
    with pytest.raises(RuntimeError, match=build_surface.contract):
        profile_of_item(item)


def test_two_different_items_in_one_session_both_survive(tmp_path):
    config = _config_with(GCC12)
    cross_surface = next(s for s in SURFACES if s.contract == CROSS)
    item_a = _item(f"{PARSE}[gcc-12]", config=config, params={"built_with": "gcc-12"})
    item_b, _ = _item_for_surface(cross_surface, config=config)
    for item in (item_a, item_b):
        for when in ("setup", "call", "teardown"):
            record_phase(item, _report(when), tmp_path)
    assert len(list(tmp_path.glob("*.json"))) == 2
    records = read_records(tmp_path)
    assert {r["item"] for r in records} == {f"{PARSE}[gcc-12]", f"{CROSS}[{CROSS_PROFILE}]"}


def test_the_same_nodeid_under_two_profiles_both_survive(tmp_path):
    config = _config_with(GCC12)
    item_gcc12 = _item(f"{PARSE}[gcc-12]", config=config, params={"built_with": "gcc-12"})
    item_gcc13 = _item(f"{PARSE}[gcc-13]", config=config, params={"built_with": "gcc-13"})
    for item in (item_gcc12, item_gcc13):
        for when in ("setup", "call", "teardown"):
            record_phase(item, _report(when), tmp_path)
    records = read_records(tmp_path)
    assert len(records) == 2
    assert {r["profile"] for r in records} == {"gcc-12", "gcc-13"}


def test_an_xdist_worker_refuses_to_write_kmodcov_observations(tmp_path):
    config = _config_with(GCC12)
    config.workerinput = {}
    item = _item(f"{PARSE}[gcc-12]", config=config, params={"built_with": "gcc-12"})
    record_phase(item, _report("setup"), tmp_path)
    record_phase(item, _report("call"), tmp_path)
    with pytest.raises(RuntimeError, match="-n0"):
        record_phase(item, _report("teardown"), tmp_path)


CONTROL = CONTROL_SURFACE.contract


IMAGE = "ab" * 32
BASE_IMAGE = "cd" * 32


def _record(nodeid, profile, outcome, *, run="run-1", venue=BED, version="12.3.0", summary=None):
    r = {
        "kind": OBSERVATION,
        "format": FORMAT,
        "nodeid": nodeid,
        "item": f"{nodeid}[{profile}]",
        "profile": profile,
        "venue": venue,
        "outcome": outcome,
        "compiler_version": version,
        "kernel_release": "6.8.0-86-generic",
        "as_of": "2026-09-19",
        "run_id": run,
    }
    if venue in (GUEST, ROUNDTRIP, METHODS):
        r.update(image_sha256=IMAGE, image_verified=True)
    if summary:
        r["failure_summary"] = summary
    return r


def _fresh():
    return build_matrix(None)


def test_a_passing_contract_with_a_passing_control_is_measured_ok():
    result = collate(
        _fresh(), [_record(PARSE, "gcc-12", "passed"), _record(CONTROL, "gcc-12", "passed")]
    )
    cell = result.matrix["cells"]["parse-hits"]["gcc-12"]
    assert cell == {
        "status": "measured-ok",
        "nodeid": PARSE,
        "venue": BED,
        "as_of": "2026-09-19",
        "outcome": "passed",
        "compiler_version": "12.3.0",
        "kernel_release": "6.8.0-86-generic",
        "control": CONTROL,
    }
    assert result.matrix["cells"]["refuses-other-compiler"]["gcc-12"]["status"] == "measured-ok"
    assert result.ok


def test_a_failing_contract_is_measured_broken_with_its_summary():
    records = [
        _record(PARSE, "gcc-12", "failed", summary="call: E   assert 0 == 3"),
        _record(CONTROL, "gcc-12", "passed"),
    ]
    cell = collate(_fresh(), records).matrix["cells"]["parse-hits"]["gcc-12"]
    assert cell["status"] == "measured-broken"
    assert cell["outcome"] == "failed"
    assert cell["failure_summary"] == "call: E   assert 0 == 3"


def test_an_error_is_measured_broken():
    records = [
        _record(PARSE, "gcc-12", "error", summary="setup: E   boom"),
        _record(CONTROL, "gcc-12", "passed"),
    ]
    assert (
        collate(_fresh(), records).matrix["cells"]["parse-hits"]["gcc-12"]["status"]
        == "measured-broken"
    )


def test_rule_1_a_record_naming_no_surface_or_column_is_discarded_with_its_reason():
    records = [
        _record(
            "tests/e2e/cov/test_kmodcov_toolchains_e2e.py::TestCoverage::test_gone",
            "gcc-12",
            "passed",
        ),
        _record(PARSE, "gcc-99", "passed"),
        _record(PARSE, "default", "passed"),
    ]
    result = collate(_fresh(), records)
    assert result.kept == 0
    reasons = [d.reason for d in result.discarded]
    assert any("no surface" in r for r in reasons), reasons
    assert any("no column" in r for r in reasons), reasons
    assert result.matrix == _fresh()


def test_a_record_naming_a_real_column_in_the_wrong_venue_is_discarded_with_its_reason():
    # "gcc-12" is a real bed column; claiming it measures the build venue names
    # a column that exists, but not in that venue.
    result = collate(_fresh(), [_record(PARSE, "gcc-12", "passed", venue=BUILD)])
    assert result.kept == 0
    reasons = [d.reason for d in result.discarded]
    assert any("another venue" in r for r in reasons), reasons
    assert result.matrix == _fresh()


def test_a_record_whose_row_and_column_do_not_meet_is_discarded_not_crashed():
    # PARSE is a bed contract; CROSS_PROFILE x BUILD is a real column, self-
    # consistent, but the grid holds no `parse-hits` cell in the build venue
    # -- this must be an attributed discard, not a KeyError on the sparse grid.
    result = collate(
        _fresh(), [_record(PARSE, CROSS_PROFILE, "passed", venue=BUILD, version="13.3.0")]
    )
    assert result.kept == 0
    reasons = [d.reason for d in result.discarded]
    assert any("row and column do not meet" in r for r in reasons), reasons
    assert result.matrix == _fresh()


def test_rule_2_a_skip_moves_nothing_and_is_discarded_with_its_reason():
    result = collate(
        _fresh(), [_record(PARSE, "gcc-12", "skipped"), _record(CONTROL, "gcc-12", "passed")]
    )
    assert result.matrix["cells"]["parse-hits"]["gcc-12"] == {"status": "untested"}
    assert any("skip" in d.reason for d in result.discarded)


def test_rule_3_a_pass_under_a_failed_control_is_measured_broken_naming_the_control():
    records = [
        _record(PARSE, "gcc-12", "passed"),
        _record(CONTROL, "gcc-12", "failed", summary="call: E   loaded"),
    ]
    result = collate(_fresh(), records)
    cell = result.matrix["cells"]["parse-hits"]["gcc-12"]
    assert cell["status"] == "measured-broken"
    assert cell["outcome"] == "passed"
    assert CONTROL in cell["failure_summary"]
    assert "failed" in cell["failure_summary"]
    assert any("control" in line for line in result.refused_reasons)
    control_cell = result.matrix["cells"]["refuses-other-compiler"]["gcc-12"]
    assert control_cell["failure_summary"] == f"call: E   loaded; {CONTROL}: the control failed"


def test_rule_3_a_pass_with_no_control_record_at_all_is_measured_broken():
    result = collate(_fresh(), [_record(PARSE, "gcc-12", "passed")])
    assert result.matrix["cells"]["parse-hits"]["gcc-12"]["status"] == "measured-broken"


def test_rule_3_a_control_from_another_run_does_not_count():
    records = [
        _record(PARSE, "gcc-12", "passed", run="run-2"),
        _record(CONTROL, "gcc-12", "passed", run="run-1"),
    ]
    assert (
        collate(_fresh(), records).matrix["cells"]["parse-hits"]["gcc-12"]["status"]
        == "measured-broken"
    )


def test_rule_3_a_build_cell_needs_no_control():
    cell = collate(
        _fresh(), [_record(CROSS, CROSS_PROFILE, "passed", venue=BUILD, version="13.3.0")]
    ).matrix["cells"]["build-target-isa"][CROSS_PROFILE]
    assert cell["status"] == "measured-ok"
    assert cell["control"] is None


def test_a_record_for_a_provisioned_kernel_column_lands_in_its_cell():
    matrix = _fresh()
    cell = collate(matrix, [_record(CROSS, "3.13", "passed", venue=BUILD, version="4.8.4")]).matrix
    assert cell["cells"]["build-target-isa"]["3.13"]["status"] == "measured-ok"
    assert cell["cells"]["build-target-isa"]["3.13"]["compiler_version"] == "4.8.4"


def test_rule_4_a_cell_the_run_did_not_draw_is_copied_unchanged():
    matrix = _fresh()
    old = {
        "status": "measured-ok",
        "nodeid": PARSE,
        "venue": BED,
        "as_of": "2026-01-01",
        "outcome": "passed",
        "compiler_version": "13.2.0",
        "kernel_release": "6.8.0-80-generic",
        "control": CONTROL,
    }
    matrix["cells"]["parse-hits"]["gcc-13"] = dict(old)
    result = collate(
        matrix, [_record(PARSE, "gcc-12", "passed"), _record(CONTROL, "gcc-12", "passed")]
    )
    assert result.matrix["cells"]["parse-hits"]["gcc-13"] == old


def test_rule_4_a_broken_cell_is_not_reset_by_a_run_that_did_not_draw_it():
    matrix = _fresh()
    matrix["cells"]["parse-hits"]["gcc-13"] = {
        "status": "measured-broken",
        "nodeid": PARSE,
        "venue": BED,
        "as_of": "2026-01-01",
        "outcome": "failed",
        "compiler_version": "13.2.0",
        "kernel_release": "6.8.0-80-generic",
        "control": CONTROL,
        "failure_summary": "x",
    }
    result = collate(matrix, [])
    assert result.matrix == matrix


def test_a_record_without_provenance_is_discarded_with_its_reason():
    record = _record(PARSE, "gcc-12", "error", version=None)
    record["kernel_release"] = None
    result = collate(_fresh(), [record, _record(CONTROL, "gcc-12", "passed")])
    assert result.matrix["cells"]["parse-hits"]["gcc-12"] == {"status": "untested"}
    assert any("provenance" in d.reason for d in result.discarded)


def test_a_record_of_another_format_is_discarded():
    record = _record(PARSE, "gcc-12", "passed")
    record["format"] = FORMAT + 1
    assert collate(_fresh(), [record]).kept == 0


def test_rule_5_the_collator_holds_no_version_control_vocabulary():
    from tests._fixtures.paths import CHECKOUT_ROOT

    module = CHECKOUT_ROOT / "scripts" / "collate_kmodcov_matrix.py"
    source = module.read_text(encoding="utf-8")
    body = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert "git" not in body.replace("git-ignored", "").replace("Git", "")


def test_main_reports_without_writing_and_writes_with_the_flag(tmp_path, capsys):
    records = tmp_path / "records"
    records.mkdir()
    for r in (_record(PARSE, "gcc-12", "passed"), _record(CONTROL, "gcc-12", "passed")):
        (records / f"{r['nodeid'].rsplit('::', 1)[1]}.json").write_text(json.dumps(r))
    matrix = tmp_path / "kmodcov_matrix.json"
    matrix.write_text(json.dumps(_fresh()))
    assert collate_main(["--records", str(records), "--matrix", str(matrix)]) == 0
    assert json.loads(matrix.read_text())["cells"]["parse-hits"]["gcc-12"] == {"status": "untested"}
    assert "WOULD change" in capsys.readouterr().out
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 0
    assert (
        json.loads(matrix.read_text())["cells"]["parse-hits"]["gcc-12"]["status"] == "measured-ok"
    )
    assert "artifact written" in capsys.readouterr().out


def test_main_exits_one_when_a_control_refused_a_verdict(tmp_path):
    records = tmp_path / "records"
    records.mkdir()
    (records / "a.json").write_text(json.dumps(_record(PARSE, "gcc-12", "passed")))
    matrix = tmp_path / "kmodcov_matrix.json"
    matrix.write_text(json.dumps(_fresh()))
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 1
    assert (
        json.loads(matrix.read_text())["cells"]["parse-hits"]["gcc-12"]["status"]
        == "measured-broken"
    )


def test_main_exits_two_on_an_artifact_that_fails_its_schema_after_collation(tmp_path):
    # gcc-13's cell is already malformed and this run's records never touch
    # it; gcc-12's cell DOES change (a real collation happens, so `--write`
    # has something to write). An implementation that writes before
    # validating would still corrupt the file here -- the byte-for-byte
    # comparison after catches that ordering bug that a records-free run
    # (nothing to write either way) cannot.
    records = tmp_path / "records"
    records.mkdir()
    for r in (_record(PARSE, "gcc-12", "passed"), _record(CONTROL, "gcc-12", "passed")):
        (records / f"{r['nodeid'].rsplit('::', 1)[1]}.json").write_text(json.dumps(r))
    matrix = tmp_path / "kmodcov_matrix.json"
    doc = _fresh()
    doc["cells"]["parse-hits"]["gcc-13"] = {"status": "untested", "as_of": "2026-01-01"}
    matrix.write_text(json.dumps(doc))
    before = matrix.read_bytes()
    assert collate_main(["--records", str(records), "--matrix", str(matrix), "--write"]) == 2
    assert matrix.read_bytes() == before


@pytest.fixture
def guest_matrix(monkeypatch):
    row = Surface("guest-library-loads", "guest: the library loads", GUEST, GUEST_CONTRACT)
    monkeypatch.setattr(kmodcov_matrix, "SURFACES", (*SURFACES, row))
    return build_matrix(None)


def _profile(matrix, profile_id):
    return next(p for p in matrix["profiles"] if p["id"] == profile_id)


def _unretire(matrix, profile_id):
    """Make retired column *profile_id* live: the clearance rules, on the columns they name."""
    _profile(matrix, profile_id).pop("lane")


def _only_the_lane_is_missing(matrix, profile_id):
    """Whether :func:`_unretire` is all the schema holds against *matrix*."""
    at = next(i for i, p in enumerate(matrix["profiles"]) if p["id"] == profile_id)
    return validation_errors(matrix) == [f"profiles/{at}: 'lane' is a required property"]


def test_a_guest_record_lands_in_a_loaded_cell(guest_matrix):
    record = _record(GUEST_CONTRACT, "kg2625-64-plain-gcc", "passed", venue=GUEST, version="4.7.3")
    record["kernel_release"] = "2.6.25.20"
    result = collate(guest_matrix, [record])
    cell = result.matrix["cells"]["guest-library-loads"]["kg2625-64-plain-gcc"]
    assert cell["status"] == "measured-ok"
    assert cell["venue"] == GUEST
    assert cell["control"] is None
    assert result.ok
    recipe = json.loads(RECIPE_PATH.read_text(encoding="utf-8"))
    assert _profile(result.matrix, "kg2625-64-plain-gcc") == {
        "id": "kg2625-64-plain-gcc",
        "title": "kg2625-64-plain gcc 4.7.3 (kbuild)",
        "venue": GUEST,
        "proof": LOADED,
        "guest": "kg2625-64-plain",
        "word": 64,
        "compiler": "gcc 4.7.3",
        "route": "kbuild",
        "checks": kernel_entry(recipe, "kg2625-64-plain")["checks"],
        "access": ["telnet", "ssh"],
    }
    clang32 = _profile(result.matrix, "kg2625-32-plain-clang")
    assert (clang32["word"], clang32["compiler"], clang32["route"]) == (
        32,
        "clang 21.1.8",
        "nokbuild",
    )
    assert validation_errors(result.matrix) == []


def test_a_build_record_never_marks_a_cell_loaded():
    result = collate(_fresh(), [_record(CROSS, "3.13", "passed", venue=BUILD, version="4.8.4")])
    assert result.matrix["cells"]["build-target-isa"]["3.13"]["status"] == "measured-ok"
    assert _profile(result.matrix, "3.13")["proof"] == COMPILED
    assert {p["proof"] for p in result.matrix["profiles"] if p["venue"] == BUILD} == {COMPILED}
    claimed = json.loads(json.dumps(result.matrix))
    _profile(claimed, "3.13")["proof"] = LOADED
    assert validation_errors(claimed), "a build column claiming loaded must not validate"


def test_a_2_6_16_cell_requires_its_attribution_note(guest_matrix):
    _unretire(guest_matrix, "kg2616-64-gcc")
    record = _record(GUEST_CONTRACT, "kg2616-64-gcc", "passed", venue=GUEST, version="4.7.3")
    refused = collate(guest_matrix, [record])
    # The module did not break: a pass the note does not back is no claim either way.
    cell = refused.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"]
    assert cell == {"status": "untested"}
    assert not refused.ok
    assert refused.refused_reasons == [
        (
            "guest-library-loads x kg2616-64-gcc: kg2616-64-gcc: no attribution note FINDINGS-5 "
            "on the column -- its cells are not claimed until that note clears them"
        )
    ]
    assert _only_the_lane_is_missing(refused.matrix, "kg2616-64-gcc")

    attributed = json.loads(json.dumps(guest_matrix))
    _profile(attributed, "kg2616-64-gcc")["attribution"] = "FINDINGS-5"
    accepted = collate(attributed, [record])
    assert accepted.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"]["status"] == (
        "measured-ok"
    )
    assert accepted.ok
    assert _only_the_lane_is_missing(accepted.matrix, "kg2616-64-gcc")


def test_main_exits_one_when_an_attribution_note_is_missing(
    guest_matrix, tmp_path, monkeypatch, capsys
):
    # Only retired columns stand on a note today, so one live column is given one here.
    column = "kg2616-64-plain-gcc"
    monkeypatch.setitem(kmodcov_matrix.CLEARANCE, column, "FINDINGS-5")
    record = _record(GUEST_CONTRACT, column, "passed", venue=GUEST, version="4.7.3")
    records = tmp_path / "records"
    records.mkdir()
    (records / "a.json").write_text(json.dumps(record))
    path = tmp_path / "kmodcov_matrix.json"
    path.write_text(json.dumps(guest_matrix))
    assert collate_main(["--records", str(records), "--matrix", str(path), "--write"]) == 1
    assert "no attribution note FINDINGS-5" in capsys.readouterr().out
    written = json.loads(path.read_text())
    assert written["cells"]["guest-library-loads"][column] == {"status": "untested"}


def test_a_refused_2_6_16_pass_leaves_an_earlier_verdict_exactly_as_it_was(guest_matrix):
    _unretire(guest_matrix, "kg2616-64-gcc")
    earlier = {
        "status": "measured-broken",
        "nodeid": GUEST_CONTRACT,
        "venue": GUEST,
        "as_of": "2026-12-01",
        "outcome": "failed",
        "compiler_version": "4.7.3",
        "kernel_release": "2.6.16.62",
        "control": None,
        "failure_summary": "call: E   assert 0 == 3",
    }
    guest_matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"] = dict(earlier)
    record = _record(GUEST_CONTRACT, "kg2616-64-gcc", "passed", venue=GUEST, version="4.7.3")
    result = collate(guest_matrix, [record])
    kept = result.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"]
    assert json.dumps(kept) == json.dumps(earlier)
    assert result.changed == {}
    assert not result.ok


def test_a_refused_2_6_16_pass_is_not_counted_as_re_measured(guest_matrix):
    _unretire(guest_matrix, "kg2616-64-gcc")
    record = _record(GUEST_CONTRACT, "kg2616-64-gcc", "passed", venue=GUEST, version="4.7.3")
    result = collate(guest_matrix, [record])
    assert result.unchanged_with_records == []
    assert len(result.refused_reasons) == 1
    lines = report(result, records_dir=Path("records"), writing=False)
    assert not any("re-measured" in line for line in lines)
    assert any("no attribution note FINDINGS-5" in line for line in lines)


METHODS_CONTRACT = "tests/e2e/cov/test_kmodcov_methods_e2e.py::test_both_methods_agree"


@pytest.fixture
def methods_matrix():
    assert surface_for(METHODS_CONTRACT).id == "methods-agree"
    return build_matrix(None)


def _guest_record(outcome: str, **over) -> dict:
    record = _record(GUEST_CONTRACT, "kg2625-64-plain-gcc", outcome, venue=GUEST, version="4.7.3")
    record.update(over)
    return record


def test_a_guest_cell_names_the_image_its_test_booted(guest_matrix):
    result = collate(guest_matrix, [_guest_record("passed")])
    cell = result.matrix["cells"]["guest-library-loads"]["kg2625-64-plain-gcc"]
    assert (cell["status"], cell["image_sha256"]) == ("measured-ok", IMAGE)
    assert "base_image_sha256" not in cell
    assert validation_errors(result.matrix) == []


@pytest.mark.parametrize("missing", ["image_sha256", "image_verified"])
@pytest.mark.parametrize("outcome", ["passed", "failed"])
def test_a_guest_record_without_its_image_is_discarded(guest_matrix, outcome, missing):
    result = collate(guest_matrix, [_guest_record(outcome, **{missing: None})])
    assert result.kept == 0
    (reason,) = [d.reason for d in result.discarded]
    assert reason.startswith("names no kernel image")


def test_a_methods_record_without_its_base_image_is_discarded(methods_matrix):
    result = collate(methods_matrix, [_methods_record(base_image_sha256=None)])
    assert result.kept == 0
    (reason,) = [d.reason for d in result.discarded]
    assert reason.startswith("names no kernel image")


def test_a_pass_on_an_unverified_image_moves_nothing(guest_matrix):
    result = collate(guest_matrix, [_guest_record("passed", image_verified=False)])
    assert result.matrix == guest_matrix
    (reason,) = [d.reason for d in result.discarded]
    assert reason.startswith("passed on an unverified kernel image")


@pytest.mark.parametrize("outcome", ["failed", "error"])
def test_a_failure_before_a_verified_boot_is_written_without_a_digest(guest_matrix, outcome):
    result = collate(guest_matrix, [_guest_record(outcome, image_verified=False)])
    cell = result.matrix["cells"]["guest-library-loads"]["kg2625-64-plain-gcc"]
    assert cell["status"] == "measured-broken"
    assert "image_sha256" not in cell
    assert validation_errors(result.matrix) == []


def test_a_bed_or_build_cell_may_not_name_an_image():
    result = collate(
        _fresh(), [_record(PARSE, "gcc-12", "passed"), _record(CONTROL, "gcc-12", "passed")]
    )
    assert validation_errors(result.matrix) == []
    result.matrix["cells"]["parse-hits"]["gcc-12"]["image_sha256"] = IMAGE
    assert validation_errors(result.matrix) != []


def _methods_record(**over) -> dict:
    record = _record(METHODS_CONTRACT, "kg54-64-gcov", "passed", venue=METHODS, version="9.4.0")
    record.update(
        kernel_release="5.4.302",
        base_release="5.4.302-base",
        base_compiler_version="9.4.0-base",
        base_image_sha256=BASE_IMAGE,
    )
    record.update(over)
    return record


def test_a_methods_record_folds_in_with_both_guests_and_renders(methods_matrix):
    result = collate(methods_matrix, [_methods_record()])
    cell = result.matrix["cells"]["methods-agree"]["kg54-64-gcov"]
    assert cell["status"] == "measured-ok"
    assert cell["control"] is None
    assert (cell["base_release"], cell["base_compiler_version"]) == ("5.4.302-base", "9.4.0-base")
    assert (cell["image_sha256"], cell["base_image_sha256"]) == (IMAGE, BASE_IMAGE)
    assert result.ok
    assert validation_errors(result.matrix) == []

    page = render(result.matrix, rendered_on=dt.date(2026, 12, 18))
    row = next(x for x in page.splitlines() if x.startswith("| `kg54-64-gcov` | kg54-64-gcov |"))
    assert "kg54-64 |" in row
    for value in ("5.4.302", "9.4.0", "5.4.302-base", "9.4.0-base", "measured, as of"):
        assert value in row
    grid = next(x for x in page.splitlines() if x.startswith("| methods: both methods agree |"))
    assert (grid.count("✅"), grid.count("○")) == (1, 5)


@pytest.mark.parametrize("missing", ["base_release", "base_compiler_version"])
def test_a_methods_record_without_its_base_provenance_is_discarded(methods_matrix, missing):
    result = collate(methods_matrix, [_methods_record(**{missing: None})])
    assert result.kept == 0
    assert result.matrix["cells"]["methods-agree"]["kg54-64-gcov"] == {"status": "untested"}
    assert any("base" in d.reason for d in result.discarded)


def test_a_guest_record_carries_no_base_fields(guest_matrix):
    record = _record(GUEST_CONTRACT, "kg2625-64-plain-gcc", "passed", venue=GUEST, version="4.7.3")
    cells = collate(guest_matrix, [record]).matrix["cells"]
    cell = cells["guest-library-loads"]["kg2625-64-plain-gcc"]
    assert "base_release" not in cell


def _ok_2616(matrix) -> dict:
    cell = {
        "status": "measured-ok",
        "nodeid": GUEST_CONTRACT,
        "venue": GUEST,
        "as_of": "2026-12-14",
        "outcome": "passed",
        "compiler_version": "4.7.3",
        "kernel_release": "2.6.16.62",
        "control": None,
    }
    matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"] = dict(cell)
    _profile(matrix, "kg2616-64-gcc")["attribution"] = "FINDINGS-5"
    return cell


def test_a_revoked_note_retracts_the_columns_measured_ok_cells(guest_matrix, tmp_path, monkeypatch):
    _unretire(guest_matrix, "kg2616-64-gcc")
    earlier = _ok_2616(guest_matrix)
    note = tmp_path / "FINDINGS-5-attribution.md"
    monkeypatch.setitem(kmodcov_matrix.NOTES, "FINDINGS-5", note)

    note.write_text("2.6.16 cells: CLEARED TO RUN\n")
    kept = collate(guest_matrix, [])
    assert kept.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"] == earlier
    assert kept.retracted == []

    note.write_text("2.6.16 cells: BLOCKED (revoked)\n")
    result = collate(guest_matrix, [])
    assert result.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"] == {"status": "untested"}
    assert result.changed[("guest-library-loads", "kg2616-64-gcc")] == (
        earlier,
        {"status": "untested"},
    )
    assert result.retracted == [
        "guest-library-loads x kg2616-64-gcc: FINDINGS-5 no longer clears it"
    ]
    lines = report(result, records_dir=Path("records"), writing=False)
    assert any("FINDINGS-5 no longer clears it" in line for line in lines)
    assert _only_the_lane_is_missing(result.matrix, "kg2616-64-gcc")


def test_a_retracted_cell_measured_again_keeps_its_first_before(
    guest_matrix, tmp_path, monkeypatch
):
    earlier = _ok_2616(guest_matrix)
    note = tmp_path / "FINDINGS-5-attribution.md"
    note.write_text("2.6.16 cells: BLOCKED (revoked)\n")
    monkeypatch.setitem(kmodcov_matrix.NOTES, "FINDINGS-5", note)
    _unretire(guest_matrix, "kg2616-64-gcc")
    record = _record(GUEST_CONTRACT, "kg2616-64-gcc", "failed", venue=GUEST, version="4.7.3")
    result = collate(guest_matrix, [record])
    before, after = result.changed[("guest-library-loads", "kg2616-64-gcc")]
    assert before == earlier
    assert after == result.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"]
    assert after["status"] == "measured-broken"


def test_a_pass_the_note_no_longer_clears_moves_nothing(guest_matrix, tmp_path, monkeypatch):
    _unretire(guest_matrix, "kg2616-64-gcc")
    _profile(guest_matrix, "kg2616-64-gcc")["attribution"] = "FINDINGS-5"
    monkeypatch.setitem(kmodcov_matrix.NOTES, "FINDINGS-5", tmp_path / "absent.md")
    record = _record(GUEST_CONTRACT, "kg2616-64-gcc", "passed", venue=GUEST, version="4.7.3")
    result = collate(guest_matrix, [record])
    assert result.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"] == {"status": "untested"}
    assert not result.ok
    assert any("FINDINGS-5 does not clear" in why for why in result.refused_reasons)


def _one_unsupported_tree(tmp_path, monkeypatch, tree="5.4-x86_64"):
    """Point the route-support table at a copy recording *tree*'s clang route unsupported."""
    data = kmodcov_routes.route_support()
    data[tree]["clang21"] = {
        "status": "unsupported",
        "reason": "the descriptor does not compile",
        "evidence": "a build log",
    }
    path = tmp_path / "support.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(kmodcov_routes, "ROUTE_SUPPORT", path)


@pytest.mark.usefixtures("published_all")
def test_a_record_under_an_unsupported_column_is_discarded_and_the_cell_stays_untested(
    guest_matrix, tmp_path, monkeypatch
):
    _one_unsupported_tree(tmp_path, monkeypatch, "5.4-x86_64-plain")
    matrix = build_matrix(None)
    record = _record(GUEST_CONTRACT, "kg54-64-plain-clang", "passed", venue=GUEST, version="21.1.8")
    record["kernel_release"] = "5.4.302"
    result = collate(matrix, [record])
    assert result.kept == 0
    reasons = [d.reason for d in result.discarded]
    assert any("names an unsupported column" in r for r in reasons), reasons
    cell = result.matrix["cells"]["guest-library-loads"]["kg54-64-plain-clang"]
    assert cell == {"status": "untested"}
    assert result.matrix == matrix


ROUND_TRIP_CONTRACT = (
    "tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py::test_library_round_trips_under_the_checks"
)
GUEST_CONTRACT_REAL = next(s.contract for s in SURFACES if s.id == "guest-reset-zeroes")


@pytest.fixture
def round_trip_matrix():
    assert kmodcov_matrix.surface_for(ROUND_TRIP_CONTRACT).venue == kmodcov_matrix.ROUNDTRIP
    return build_matrix(None)


def test_a_round_trip_observation_never_lands_in_a_retired_profile(round_trip_matrix):
    retired = _profile(round_trip_matrix, "kg2625-64-gcc")
    assert retired["lane"] == "retired"
    assert "guest-debug-round-trip" not in [
        s for s, row in round_trip_matrix["cells"].items() if "kg2625-64-gcc" in row
    ]
    assert list(round_trip_matrix["cells"]["guest-debug-round-trip"]) == [
        p["id"] for p in round_trip_matrix["profiles"] if p["venue"] == kmodcov_matrix.ROUNDTRIP
    ]
    live = _record(
        ROUND_TRIP_CONTRACT,
        "kg2625-64-roundtrip",
        "passed",
        venue=kmodcov_matrix.ROUNDTRIP,
        version="4.7.3",
    )
    stray = _record(ROUND_TRIP_CONTRACT, "kg2625-64-gcc", "passed", venue=GUEST, version="4.7.3")
    old = _record(GUEST_CONTRACT_REAL, "kg2625-64-gcc", "failed", venue=GUEST, version="4.7.3")
    result = collate(round_trip_matrix, [live, stray, old])
    cell = result.matrix["cells"]["guest-debug-round-trip"]["kg2625-64-roundtrip"]
    assert cell["status"] == "measured-ok"
    assert cell["control"] is None
    assert result.kept == 1
    reasons = [d.reason for d in result.discarded]
    assert any("retired column" in r for r in reasons), reasons
    assert all(
        row.get("kg2625-64-gcc") == round_trip_matrix["cells"][s].get("kg2625-64-gcc")
        for s, row in result.matrix["cells"].items()
    )
    assert validation_errors(result.matrix) == []


def test_a_revoked_note_leaves_a_retired_columns_cells_as_measured(
    guest_matrix, tmp_path, monkeypatch
):
    earlier = _ok_2616(guest_matrix)
    assert _profile(guest_matrix, "kg2616-64-gcc")["lane"] == "retired"
    note = tmp_path / "FINDINGS-5-attribution.md"
    note.write_text("2.6.16 cells: BLOCKED (revoked)\n")
    monkeypatch.setitem(kmodcov_matrix.NOTES, "FINDINGS-5", note)
    result = collate(guest_matrix, [])
    assert result.matrix["cells"]["guest-library-loads"]["kg2616-64-gcc"] == earlier
    assert result.retracted == []
    assert result.changed == {}
    page = render(result.matrix, rendered_on=dt.date(2026, 12, 21))
    row = next(x for x in page.splitlines() if x.startswith("| `kg2616-64-gcc` | kg"))
    assert "FINDINGS-5 no longer clears" in row
    grid = next(x for x in page.splitlines() if x.startswith("| guest: the library loads |"))
    columns = [p["id"] for p in result.matrix["profiles"] if p["venue"] == GUEST]
    assert grid.split(" | ")[1 + columns.index("kg2616-64-gcc")] == "○"


def test_a_version_control_record_for_a_retired_column_moves_nothing():
    matrix = build_matrix(None)
    contract = next(s.contract for s in SURFACES if s.id == "guest-version-wrong-crc")
    assert "kg2625-64-gcc" not in matrix["cells"]["guest-version-wrong-crc"]
    stray = _record(contract, "kg2625-64-gcc", "passed", venue=GUEST, version="4.7.3")
    live = _record(contract, "kg2625-64-plain-gcc", "passed", venue=GUEST, version="4.7.3")
    result = collate(matrix, [stray, live])
    assert result.kept == 1
    assert result.matrix["cells"]["guest-version-wrong-crc"]["kg2625-64-plain-gcc"]["status"] == (
        "measured-ok"
    )
    assert "kg2625-64-gcc" not in result.matrix["cells"]["guest-version-wrong-crc"]


@pytest.mark.parametrize("damage", ["lane", "stray"])
def test_main_refuses_a_matrix_whose_retired_column_is_damaged(tmp_path, capsys, damage):
    doc = kmodcov_matrix.load_matrix()
    if damage == "lane":
        _unretire(doc, "kg2625-64-gcc")
    else:
        row = next(s for s in SURFACES if s.live_only)
        old = doc["cells"]["guest-reset-zeroes"]["kg2625-64-gcc"]
        doc["cells"][row.id]["kg2625-64-gcc"] = {**old, "nodeid": row.contract}
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps(doc))
    before = path.read_bytes()
    records = tmp_path / "records"
    records.mkdir()
    record = _record(GUEST_CONTRACT_REAL, "kg2625-64-gcc", "failed", venue=GUEST, version="4.7.3")
    (records / "r.json").write_text(json.dumps(record))
    assert collate_main(["--records", str(records), "--matrix", str(path), "--write"]) == 2
    out = capsys.readouterr().out
    assert ("'lane' is a required property" if damage == "lane" else "kg2625-64-gcc") in out
    assert path.read_bytes() == before
