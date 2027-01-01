"""What the judge of a bed run says: records made from the promises are green, and each thing
that can go wrong with a run is one change to them."""

import collections
import functools
import io
import json
import subprocess
import sys
import zipfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from scripts import conformance_results
from scripts.conformance_results import (
    BED_WORKFLOW,
    LINE_LIMIT,
    SUMMARY_LINES,
    WHOLE,
    ReleaseResultsError,
    compare,
    judge,
    owed,
    release_results,
)
from scripts.local_gate_status import GhResult
from scripts.release_bed import MATRIX_FILES, RESULTS_FILE
from scripts.render_support_matrix import measured_table
from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.gitrepo import TmpGitRepo, git_env
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.support_matrix import SURFACES
from tests.conformance._container_cells import BED_CONTAINER
from tests.conformance._controls import positive_control_for
from tests.conformance._expected import CONTRACT, CONTROL
from tests.conformance._nc_rungs import NC_CONTRACT_MODULE, NETCAT, NcCell, nc_listed
from tests.conformance._observation import (
    CLEAN,
    EXPECTED,
    FAILED,
    KNOWN,
    LEAKED,
    MISSING,
    NOT_RUN,
    PASSED,
    SKIPPED,
    UNASKED,
    XPASSED,
    Record,
    read_records,
    write_record,
)
from tests.conformance._parts import NOT_THE_KNOWN
from tests.conformance._promise import PromisedItem, promised_items
from tests.conformance._recording import FRAME_VERDICT, record_phase
from tests.conformance._venue import BED, GUESTS, HERMETIC, UNIX, part_of_element

pytestmark = pytest.mark.interpreter_agnostic

_HALVES = (UNIX, GUESTS)

_RUNS = {UNIX: "run-unix", GUESTS: "run-guests", WHOLE: "run-unix"}

_owed = functools.cache(owed)


def _as_promised(key: "tuple[str, str, str]", one: PromisedItem, run: str) -> Record:
    parts = one.promise.parts if key[2] == CONTRACT else {}
    failed = [name for name, says in parts.items() if "fails" in says]
    return Record(
        run=run,
        behaviour=key[0],
        route=key[1],
        item=key[2],
        body=KNOWN if failed else PASSED,
        failed=failed,
        left={name: failed for name, says in parts.items() if "hidden" in says},
        frame=EXPECTED if key[2] in one.promise.leaks else CLEAN,
    )


@pytest.fixture(scope="module")
def green() -> "dict[str, list[Record]]":
    """The records of a run in which every item did what is promised."""
    return {
        half: [_as_promised(key, one, _RUNS[half]) for key, one in _owed(BED, half).items()]
        for half in _HALVES
    }


def _said(*given: object, **venue: str) -> "tuple[list[str], list[dict]]":
    """What the judge prints, and the routes."""
    blocks, routes = judge(*given, **venue)  # type: ignore[arg-type]
    return [line for block in blocks for line in block.lines()], routes


@pytest.fixture
def judged(monkeypatch) -> "Callable[[dict[str, list[Record]]], str]":
    monkeypatch.setattr(conformance_results, "owed", _owed)
    return lambda halves: "\n".join(_said(halves, _RUNS)[0])


def _first(
    records: "list[Record]", wanted: "Callable[[PromisedItem], object]", item: str = CONTRACT
) -> "tuple[int, PromisedItem]":
    """Where in *records* the first *item* is whose promise is *wanted*, and that promise."""
    owes = _owed(BED, WHOLE)
    return next(
        (at, one)
        for at, record in enumerate(records)
        if record.item == item and wanted(one := owes[record.behaviour, record.route, record.item])
    )


def _has(word: str) -> "Callable[[PromisedItem], bool]":
    return lambda one: any(word in says for says in one.promise.parts.values())


def _works(one: PromisedItem) -> bool:
    return not one.promise.leaks and not any(one.promise.parts.values())


def test_what_is_owed_is_every_drawn_item_once_and_its_control():
    """The halves share no item, and together they owe the whole. A netcat check has no control of
    its own, and the hermetic venue has no netcat."""
    netcat = {name: part_of_element(cell.element) for cell, name in nc_listed()}
    drawn = [one for one in promised_items(BED) if one.promise.drawn]
    assert len(drawn) == 1845 + len(netcat)
    assert len(_owed(BED, WHOLE)) == 2 * 1845 + len(netcat), "two items of one have one route"
    for half in _HALVES:
        owes = {route for behaviour, route, _ in _owed(BED, half) if behaviour == NETCAT}
        assert owes == {name for name, part in netcat.items() if part == half}
    assert not _owed(BED, UNIX).keys() & _owed(BED, GUESTS).keys()
    assert _owed(BED, UNIX).keys() | _owed(BED, GUESTS).keys() == _owed(BED, WHOLE).keys()
    assert any(one.resolved.kind == BED_CONTAINER for one in _owed(BED, UNIX).values())
    assert NETCAT not in {one.promise.behaviour for one in promised_items(HERMETIC)}


def test_records_that_say_what_is_promised_are_green(green, judged):
    lines, routes = _said(green, _RUNS)
    assert lines == []
    said = collections.Counter(part for one in routes for part in one["parts"].values())
    assert set(said) == {"worked", "refused", "failed", "not asked", "not covered"}
    assert all(one["parts"] for one in routes)
    assert {what for one in routes for what in one["beside"]} == {
        "the frame text of the contract",
        "the frame text of the control",
    }, "what is known to leak"
    assert (
        judged({WHOLE: green[UNIX] + [replace(one, run="run-unix") for one in green[GUESTS]]}) == ""
    )


@pytest.mark.parametrize("item", [CONTRACT, CONTROL])
def test_a_missing_and_a_doubled_record_are_named(green, judged, item):
    at, one = _first(green[UNIX], _works, item)
    lost = green[UNIX][at]
    without = green[UNIX][:at] + green[UNIX][at + 1 :]
    named = f"{one.promise.behaviour} ({item}) on {one.label}"
    to_do = "the item did not run: read the job of the unix half, then rerun that job"
    for records, says in ((without, "no record"), ([*green[UNIX], lost], "2 records")):
        assert judged(green | {UNIX: records}).splitlines() == [
            "unix: not the records owed: 1",
            f"  {says}: {named}",
            f"  -> {to_do}",
        ]


@pytest.mark.parametrize(
    ("name", "cell", "recorded"),
    [
        (
            "test_each_port_strategy_runs_where_the_table_lists_it[bb1161:ss]",
            NcCell("bb1161", tool="ss"),
            True,
        ),
        (
            "test_control_the_availability_check_fires_on_a_wrong_table[bb1350]",
            NcCell("bb1350"),
            False,
        ),
        ("test_control_the_identity_check_fires_on_a_wrong_path", None, False),
    ],
)
def test_a_netcat_check_leaves_a_record_by_its_own_name_and_a_control_none(
    tmp_path, monkeypatch, name, cell, recorded
):
    """Through every phase, as the conftest hands them: no netcat item has a resolved cell."""
    monkeypatch.setattr("tests.conformance._recording.records_dir", lambda: tmp_path)
    nodeid = f"tests/conformance/{NC_CONTRACT_MODULE}::{name}"
    item = cast(
        "pytest.Item",
        SimpleNamespace(
            name=name,
            nodeid=nodeid,
            path=Path(nodeid.partition("::")[0]),
            callspec=SimpleNamespace(params={} if cell is None else {"nc_cell": cell}),
            stash=pytest.Stash(),
            get_closest_marker=lambda _: None,
        ),
    )
    item.stash[FRAME_VERDICT] = CLEAN
    call = cast("pytest.CallInfo[None]", SimpleNamespace(excinfo=None))
    for when in ("setup", "call", "teardown"):
        report = pytest.TestReport(nodeid, (nodeid, None, name), {}, "passed", None, when)
        record_phase(item, report, call, None)
    left = [(one.behaviour, one.route, one.item, one.body) for one in read_records(tmp_path)]
    assert left == ([(NETCAT, name, CONTRACT, PASSED)] if recorded else [])


def test_a_netcat_check_that_failed_or_is_missing_is_named_and_counted(green, judged):
    """What to do about it is not an entry in the file of expected results."""
    at, gone, *_ = [n for n, one in enumerate(green[UNIX]) if one.behaviour == NETCAT]
    changed = [one for n, one in enumerate(green[UNIX]) if n != gone]
    changed[at] = replace(changed[at], body=FAILED, why="call: boom")
    said = judged(green | {UNIX: changed})
    lost, red = (f"netcat (contract) on {green[UNIX][n].route}" for n in (gone, at))
    assert f"  no record: {lost}\n" in said
    assert f"  {red}: failed, and no part says where: call: boom\n" in said
    assert "  -> fix it, or correct the host's row in tests/conformance/_nc_rungs.py" in said
    made = {"date": "d", "commit": "c", "green": False, "routes": judge({UNIX: changed}, _RUNS)[1]}
    of = len([one for one in green[UNIX] if one.behaviour == NETCAT])
    says = f"Netcat: {of - 2} of {of} checks gave what {{}} lists."
    assert says.format("{doc}`../cli/host/netcat-compatibility`") in measured_table(made)
    assert says.format("the netcat page") in measured_table(made, in_docs=False)


def test_a_record_nobody_owes_here_is_named(green, judged):
    other = green[GUESTS][0]
    undrawn = next(one.promise for one in promised_items(BED) if not one.promise.drawn)
    strays = [replace(other, run="run-unix"), replace(other, run="run-unix", route="no such route")]
    strays.append(replace(strays[0], behaviour=undrawn.behaviour, route=undrawn.route))
    said = judged(green | {UNIX: green[UNIX] + strays})
    assert said.splitlines()[0] == "unix: not the records owed: 3"
    assert said.count("  not owed: ") == 3


@pytest.mark.parametrize("run", ["older", ""])
@pytest.mark.parametrize("many", [1, None], ids=["one", "all"])
def test_a_record_of_another_run_does_not_count(green, judged, run, many):
    """Also where every record agrees on it: the run is the one the directory is named by."""
    records = [replace(one, run=run) for one in green[UNIX][:many]]
    said = judged(green | {UNIX: records + green[UNIX][len(records) :]})
    assert f"{len(records)} records are of run {run!r}, not 'run-unix'" in said


def test_records_that_name_no_run_are_refused_where_their_directory_names_none_either(green):
    records = [replace(one, run="") for one in green[UNIX]]
    lines, _ = _said(green | {UNIX: records}, _RUNS | {UNIX: ""})
    assert lines[:2] == ["unix: not the records owed: 1", "  the directory names no run"]


def test_the_log_has_every_failure_and_the_summary_stays_under_github_s_limit(
    tmp_path, green, capsys, monkeypatch
):
    """GitHub drops a summary of more than 1 MiB whole."""
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    kept = {
        f"{half}-copy2-attempt1-success": [
            replace(one, body=FAILED, failed=[], left={}, why="x" * 4000) for one in green[half]
        ]
        for half in _HALVES
    }
    assert _main(tmp_path, kept) == 1
    printed = capsys.readouterr().out.splitlines()
    owes = len(_owed(BED, WHOLE)) - len([*nc_listed()])
    assert printed[0] == f"not as expected: {owes}"
    failures = [line for line in printed if ": failed, and no part says where: x" in line]
    assert len(failures) == len(_owed(BED, WHOLE))
    assert max(map(len, printed[:-1])) == LINE_LIMIT
    summary = (tmp_path / "summary.md").read_text()
    above = summary.partition("\n```\n")[0].splitlines()[1:]
    more = len(printed) - 1 - SUMMARY_LINES
    assert above == [*printed[:SUMMARY_LINES], f"and {more} more: in this job's log"]
    assert len(summary.encode()) < 2**20


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"body": FAILED, "why": "call: boom"}, "failed, and no part says where: call: boom"),
        ({"body": SKIPPED}, "was skipped"),
        ({"body": NOT_RUN, "frame": UNASKED, "trouble": "setup"}, "the body did not run"),
        ({"body": XPASSED}, "the body is 'xpassed'"),
        ({"trouble": "cleanup"}, "cleanup raised"),
        ({"frame": LEAKED}, "the frame check says 'leaked'"),
        ({"frame": UNASKED}, "the frame check says 'unasked'"),
        ({"frame": MISSING}, "the frame check says 'missing'"),
    ],
)
@pytest.mark.parametrize("item", [CONTRACT, CONTROL])
def test_an_item_that_works_has_no_other_way_to_be_green(green, judged, item, change, says):
    at, one = _first(green[UNIX], _works, item)
    changed = [*green[UNIX]]
    changed[at] = replace(changed[at], **change)
    said = judged(green | {UNIX: changed})
    assert said.startswith("not as expected: ")
    assert f"{one.promise.behaviour} ({item}) on {one.label}: {says}" in said


def test_a_part_that_fails_or_is_left_out_without_an_entry_is_named(green, judged):
    at, one = _first(green[UNIX], lambda one: _works(one) and len(one.promise.parts) > 1)
    first, second = list(one.promise.parts)[:2]
    changed = [*green[UNIX]]
    changed[at] = replace(
        changed[at],
        body=FAILED,
        failed=[first],
        left={second: [first]},
        frame=LEAKED,
        why="call: the first line\nthe second",
    )
    said = judged(green | {UNIX: changed})
    named = f"{one.promise.behaviour} (contract) on {one.label}"
    rest = f"not asked: {second}; the frame check says 'leaked': call: the first line"
    assert said.splitlines() == [
        "not as expected: 1",
        f"  {named}: {first} failed; {rest}",
        "  -> fix it, or file it and add an entry to tests/conformance/expected.toml",
    ], "one line for a record"


def test_a_known_failure_left_unasked_is_not_called_fixed(green):
    _, one = _first(green[UNIX], _has("fails"))
    record = _as_promised((one.promise.behaviour, one.promise.route, CONTRACT), one, "r")
    part = record.failed[0]
    found = conformance_results.Differences()
    compare(one, replace(record, body=FAILED, failed=record.failed[1:], left={part: []}), found)
    assert found.passes == []
    ((line,),) = found.wrong.values()
    assert f"not asked: {part}" in line


def test_a_part_that_failed_in_another_way_than_the_known_one_failed(green):
    """It did not work, and the known failure is not fixed."""
    at, _ = _first(green[UNIX], _has("fails"))
    part, *rest = green[UNIX][at].failed
    changed = [*green[UNIX]]
    changed[at] = replace(changed[at], body=FAILED, failed=[part + NOT_THE_KNOWN, *rest])
    lines, routes = _said(green | {UNIX: changed}, _RUNS)
    assert any(f"{part}{NOT_THE_KNOWN} failed" in line for line in lines)
    assert not any("a known failure did not happen" in line for line in lines)
    assert routes == judge(green, _RUNS)[1], "the table says failed of it, as before"


def test_a_hidden_part_is_left_after_a_part_that_failed(green):
    _, hides = _first(green[UNIX] + green[GUESTS], _has("hidden"))
    record = _as_promised((hides.promise.behaviour, hides.promise.route, CONTRACT), hides, "r")
    name = next(iter(record.left))
    found = conformance_results.Differences()
    compare(hides, replace(record, left=record.left | {name: ["another part"]}), found)
    ((line,),) = found.wrong.values()
    assert line.endswith(f": {name} was not asked, after ['another part'], which did not fail")


@pytest.mark.parametrize(
    ("item", "change", "says"),
    [
        (CONTRACT, {"frame": LEAKED}, "the frame text of the contract"),
        (CONTROL, {"frame": LEAKED}, "the frame text of the control"),
        (CONTROL, {"frame": MISSING}, "the frame check of the control"),
        (CONTROL, {"body": FAILED}, "the control"),
        (CONTRACT, {"body": FAILED}, "the contract"),
        (CONTRACT, {"trouble": "cleanup"}, "the cleanup of the contract"),
    ],
)
def test_a_route_did_not_work_where_something_failed_beside_its_parts(green, item, change, says):
    """Its control's too: a check whose control fails has proved nothing."""
    at, one = _first(green[UNIX], _works, item)
    changed = [*green[UNIX]]
    changed[at] = replace(changed[at], **change)
    _, routes = judge(green | {UNIX: changed}, _RUNS)
    (route,) = (
        found
        for found in routes
        if (found["behaviour"], found["route"]) == (one.promise.behaviour, one.promise.route)
    )
    assert route["beside"] == [says]


def test_a_known_failure_that_passes_is_said_once_with_every_route(green, judged):
    """By its entry, so the one line of the file to change is named, and all it is about."""
    _, one = _first(green[GUESTS], _has("fails"))
    part = next(name for name, says in one.promise.parts.items() if "fails" in says)
    entry = one.owners["fails"][part]
    owes, changed, routes = _owed(BED, WHOLE), [], 0
    for record in green[GUESTS]:
        found = owes[record.behaviour, record.route, record.item]
        if record.item == CONTRACT and entry in found.entries and part in record.failed:
            routes += 1
            rest = [name for name in record.failed if name != part]
            changed.append(replace(record, failed=rest, body=KNOWN if rest else XPASSED))
        else:
            changed.append(record)
    lines = judged(green | {GUESTS: changed}).splitlines()
    title = f"a known failure did not happen: {entry.behaviour}: {entry.sentence}"
    assert lines[0] == f"{title}: {routes}"
    assert len([line for line in lines if line.endswith(f": {part}")]) == routes > 0
    assert lines[-1].endswith(", or narrow it to the routes where it still fails")
    assert sum(line.startswith("a known failure") for line in lines) == 1


def test_a_hidden_part_that_was_asked_and_a_leak_that_is_gone_are_said_by_their_entry(green):
    _, hides = _first(green[UNIX] + green[GUESTS], _has("hidden"))
    record = _as_promised((hides.promise.behaviour, hides.promise.route, CONTRACT), hides, "r")
    found = conformance_results.Differences()
    compare(hides, replace(record, left={}), found)
    assert not found.wrong
    assert len(found.passes) == len(record.left)
    assert all(entry.hides for entry, _ in found.passes)

    for item in (CONTRACT, CONTROL):
        records = green[UNIX] + green[GUESTS]
        at, leaks = _first(records, lambda one, item=item: item in one.promise.leaks, item)
        found = conformance_results.Differences()
        compare(leaks, replace(records[at], frame=MISSING), found)
        assert not found.wrong
        ((entry, _),) = found.passes
        assert (entry.leaks is not None, entry.item) == (True, item)


def _main(tmp_path, kept: "dict[str, list[Record]]") -> int:
    """Judge copy 2 of *kept*: each half's records by the rest of their artifact's name."""
    argv = ["judge", "--commit", "abc", "--copy", "2", "--out", str(tmp_path / "out.json")]
    for name, records in kept.items():
        half = name.partition("-")[0]
        where = tmp_path / "kept" / f"conformance-records-lane-{name}" / f"{half}-run-{half}"
        where.mkdir(parents=True)
        for record in records:
            write_record(where, record)
    return conformance_results.main([*argv, "--records", str(tmp_path / "kept")])


def test_the_file_says_what_was_measured_where_and_when(tmp_path, green, capsys, monkeypatch):
    """Also of a red run, which exits 1. The job's summary has the page's own table of it."""
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    kept = {
        "unix-copy2-attempt1-success": green[UNIX][:2],
        "guests-copy2-attempt1-success": green[GUESTS][:2],
    }
    assert _main(tmp_path, kept) == 1
    made = json.loads((tmp_path / "out.json").read_text())
    assert (made["commit"], made["copy"], made["green"]) == ("abc", 2, False)
    assert made["runs"] == {UNIX: "run-unix", GUESTS: "run-guests"}
    assert len(made["routes"]) == 1845 + len([*nc_listed()])
    assert sum(bool(one["parts"]) for one in made["routes"]) == 2
    assert "no record" in capsys.readouterr().out
    above, _, table = (tmp_path / "summary.md").read_text().partition("\n```\n\n")
    assert table == "\n".join(measured_table(made, in_docs=False))
    lost = len(_owed(BED, UNIX)) - 2
    assert above.startswith(f"```text\nunix: not the records owed: {lost}\n"), "what is wrong first"


@pytest.mark.parametrize("left", ["another copy", "two runs", "nothing"])
def test_a_half_with_no_run_s_records_is_nothing_to_judge(tmp_path, green, capsys, left):
    """The step before the counted one says the same of it, by the same code."""
    copy = 1 if left == "another copy" else 2
    kept = {
        "unix-copy2-attempt1-success": green[UNIX][:1],
        f"guests-copy{copy}-attempt1-success": [] if left == "nothing" else green[GUESTS][:1],
    }
    if left == "two runs":
        where = tmp_path / "kept" / "conformance-records-lane-guests-copy2-attempt1-success"
        write_record(where / "guests-older", green[GUESTS][1])
    assert _main(tmp_path, kept) == 2
    halves = ["halves", "--records", str(tmp_path / "kept"), "--copy"]
    assert conformance_results.main([*halves, "2"]) == 2
    says = "the guests half left no records (it died before a test ran): rerun it, then this job"
    assert capsys.readouterr().err.splitlines() == [says, says]
    assert not (tmp_path / "out.json").exists()


def test_both_halves_are_there_also_where_a_job_was_red(tmp_path, green):
    """What they measured is the judge's to say."""
    kept = {
        "unix-copy2-attempt1-failure": green[UNIX][:1],
        "guests-copy2-attempt1-success": green[GUESTS][:1],
    }
    assert _main(tmp_path, kept) == 1
    halves = ["halves", "--records", str(tmp_path / "kept"), "--copy", "2"]
    assert conformance_results.main(halves) == 0


@pytest.mark.parametrize("status", [0, 1])
def test_the_results_of_a_whole_run_are_green_only_where_pytest_was(tmp_path, green, status):
    """An item that has no record, as a witness of the bed, can fail beside them."""
    where = tmp_path / "whole-run-unix"
    for record in [*green[UNIX], *(replace(one, run="run-unix") for one in green[GUESTS])]:
        write_record(where, record)
    out = tmp_path / "out.json"
    argv = ["judge", "--whole", str(where), "--status", str(status), "--commit", "abc"]
    assert conformance_results.main([*argv, "--out", str(out)]) == status
    assert json.loads(out.read_text())["green"] is (status == 0)


@pytest.mark.parametrize(
    ("attempts", "taken"),
    [
        (["1-failure", "2-success"], "2-success"),
        (["1-success", "2-failure"], "1-success"),
        (["9-success", "10-success"], "10-success"),
        (["1-failure", "2-cancelled"], "2-cancelled"),
    ],
    ids=["red-then-green", "green-then-red", "ten-after-nine", "only-red"],
)
def test_a_half_is_judged_by_its_last_green_attempt(tmp_path, attempts, taken):
    """The other half, which ran once, keeps its first attempt; no other copy is looked at."""
    for name in [
        *(f"unix-copy1-attempt{one}" for one in attempts),
        "guests-copy1-attempt1-success",
    ]:
        (tmp_path / f"conformance-records-lane-{name}").mkdir()
    (tmp_path / "conformance-records-lane-unix-copy2-attempt11-success").mkdir()
    found, red = conformance_results.attempts_to_judge(tmp_path, 1)
    assert {half: where.name.split("attempt")[1] for half, where in found.items()} == {
        UNIX: taken,
        GUESTS: "1-success",
    }
    assert bool(red) is not taken.endswith("success")


def test_records_as_promised_are_red_while_their_job_was(tmp_path, green, capsys):
    kept = {
        "unix-copy2-attempt1-failure": green[UNIX],
        "guests-copy2-attempt1-success": green[GUESTS],
    }
    assert _main(tmp_path, kept) == 1
    said = capsys.readouterr().out
    assert said.startswith("unix: no attempt of its job was green")
    assert "\n  -> read the job conformance-bed-unix\n" in said
    assert json.loads((tmp_path / "out.json").read_text())["green"] is False


# --- a real run ---

_WORKERS = 2

_SKIPS_ON_THE_LOCAL_HOST = """
import pytest

def pytest_runtest_setup(item):
    cell = item.callspec.params["resolved_cell"]
    if cell.kind == "local" and item.originalname == "CONTRACT":
        pytest.skip("not today")
"""


def test_what_a_real_run_leaves_is_what_its_judge_is_owed(tmp_path, monkeypatch):
    """A contract and its control, through both entries, on two workers.

    The contract is skipped in its setup on one host: those items are named, and no other.
    """
    surface = next(one for one in SURFACES if one.id == "exec-exit-code")
    where = tmp_path / "whole-real-1"
    (tmp_path / "skips.py").write_text(
        _SKIPS_ON_THE_LOCAL_HOST.replace("CONTRACT", surface.contract.rpartition("::")[2])
    )
    env = conformance_child_env(
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(tmp_path),
        OTTO_CONFORMANCE_CELLS="all",
        OTTO_CONFORMANCE_RUN="real-1",
        OTTO_CONFORMANCE_OBSERVATIONS=str(where),
    )
    asked = [surface.contract, positive_control_for(surface.id)]
    only = ["-m", "conformance and not conformance_bed", f"-n{_WORKERS}", "--no-cov"]
    quiet = ["-q", "-p", "no:cacheprovider", "-p", "no:randomly", "-p", "skips"]
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", *asked, *only, *quiet, f"--basetemp={tmp_path / 'b'}"],
        env=env,
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    owes = {key: one for key, one in owed(HERMETIC).items() if key[0] == surface.id}
    assert {one.resolved.entry for one in owes.values()} == {"run", "exec"}, "premise"
    monkeypatch.setattr(conformance_results, "owed", lambda *_: owes)
    records = {WHOLE: read_records(where)}
    lines, routes = _said(records, {WHOLE: "real-1"}, venue=HERMETIC)
    skipped = {
        f"  {surface.id} (contract) on {one.label}: was skipped"
        for key, one in owes.items()
        if one.resolved.kind == "local" and key[2] == CONTRACT
    }
    named = {line.partition(";")[0] for line in lines[1:-1]}
    assert named == skipped, ran.stdout + ran.stderr
    assert sum(one["parts"] == {"item": "worked"} for one in routes) == len(routes) - len(skipped)


# --- the results a release was certified with ---


@pytest.fixture(scope="module")
def whole(green) -> dict:
    """The results file of a green run, without its commit."""
    return {"green": True, "copy": 1, "routes": judge(green, _RUNS)[1]}


_KEPT = {"expired": False, "workflow_run": {"id": 99}}


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({}, ""),
        ({"message": "Release v1.0.0"}, "does not name one set of measured results"),
        ({"lines": 2}, "does not name one set of measured results"),
        ({"kept": None}, "HTTP 404"),
        ({"kept": _KEPT | {"expired": True}}, "is expired"),
        ({"kept": _KEPT | {"workflow_run": {"id": 98}}}, "is not of run 99"),
        ({"path": "another.yml"}, "is one of another.yml"),
        ({"head_sha": "b" * 40}, "tested " + "b" * 40),
        ({"file": {"green": False}}, "it is not green"),
        ({"file": {"copy": 2}}, "it is not copy 1's"),
        ({"file": {"commit": "a" * 40}}, "it is of commit " + "a" * 40),
        ({"file": {"routes": []}}, "it is not of every route"),
        ({"elsewhere": True}, "is not an ancestor of v1.0.0"),
        ({"also": "src/otto/x.py"}, "in more than it may: src/otto/x.py"),
        ({"also": "pyproject.toml"}, "pyproject.toml changed in more than the version"),
    ],
    ids=[
        "its own",
        "no line",
        "two lines",
        "gone",
        "expired",
        "another run",
        "another workflow",
        "the run of another commit",
        "red",
        "copy 2",
        "another commit",
        "not whole",
        "no ancestor",
        "code after the measurement",
        "more than the version",
    ],
)
def test_a_release_takes_only_the_results_its_tag_names(tmp_path, monkeypatch, whole, change, says):
    for name, value in git_env(tmp_path).items():
        monkeypatch.setenv(name, value)
    tree = TmpGitRepo(tmp_path / "work")
    tree.git("remote", "add", "origin", "https://github.com/o/r.git")
    at = '[project]\nversion = "{0}"\n[tool.bumpversion]\ncurrent_version = "{0}"\n'
    tree.write("pyproject.toml", at.format("0.9.0"))
    measured = tree.commit("what GitHub tested")
    if change.get("elsewhere"):
        tree.git("checkout", "-q", "--orphan", "other")
    tree.write("pyproject.toml", at.format("1.0.0"))
    tree.write("CHANGELOG.md", "# 1.0.0")
    for matrix in MATRIX_FILES:
        tree.write(matrix, "{}")
    if also := change.get("also"):
        tree.write(also, at.format("1.0.0") + "# more\n")
    tree.commit("the matrix, the changelog and the version")
    line = f"Bed-results: run 99 artifact 7 commit {measured}"
    said = "\n".join(["Release v1.0.0", "", *[line] * change.get("lines", 1)])
    tree.git("tag", "-a", "v1.0.0", "-m", change.get("message", said))
    text = json.dumps(whole | {"commit": measured} | change.get("file", {}))
    kept = change.get("kept", _KEPT)

    def download(endpoint: str) -> bytes:
        assert endpoint == "repos/o/r/actions/artifacts/7/zip", "by its id, whatever its name"
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr(RESULTS_FILE, text)
        return packed.getvalue()

    def gh(argv):
        if argv[1].endswith("/artifacts/7"):
            return GhResult(0, json.dumps(kept), "") if kept else GhResult(1, "", "HTTP 404")
        assert argv[1].endswith("/runs/99")
        run = {"path": BED_WORKFLOW, "head_sha": measured}
        return GhResult(0, json.dumps({name: change.get(name, run[name]) for name in run}), "")

    if not says:
        assert release_results(tree.root, "v1.0.0", gh=gh, download=download) == text
        return
    with pytest.raises((ReleaseResultsError, OSError)) as refused:
        release_results(tree.root, "v1.0.0", gh=gh, download=download)
    assert says in str(refused.value)
