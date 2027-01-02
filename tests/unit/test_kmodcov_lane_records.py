"""The otto_kmodcov lanes' own records: one per test, guest, scenario and boot."""

import json
from pathlib import Path

import pytest

from tests.e2e.cov import _kmodcov_lane_records as records
from tests.e2e.cov._kmodcov_lane_records import LaneRecord, write_lane_record
from tests.e2e.cov._kmodcov_observation import OBSERVATION

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

pytest_plugins = ["pytester"]


def _record(**over) -> LaneRecord:
    fields = {
        "lane": "stability",
        "nodeid": "tests/e2e/cov/test_x.py::test_rounds[kg54-64/boot-1]",
        "guest": "kg54-64",
        "scenario": None,
        "workload": "ordinary",
        "boot": 1,
        "compiler_asked": "gcc",
        "outcome": "passed",
        "rounds_asked": 300,
        "rounds_run": 300,
        "compiler": "gcc 5.4.0",
        "route": "kbuild",
        "accelerator": "kvm",
        "host_arch": "x86_64",
        "processor": "AMD EPYC 7763 64-Core Processor",
        "image_sha256": "ab" * 32,
        "kernel_release": "5.4.302",
        "slowest_round_s": 3.5,
        "memory_growth_kb": 12,
        "memory_control_kb": 8,
        "memory_judged": True,
        "files_lost": None,
        "dumps_enoent": None,
        "failure_summary": None,
    }
    return LaneRecord(**{**fields, **over})


def test_every_boot_and_scenario_keeps_its_own_record(tmp_path):
    chaos = {
        "lane": "chaos",
        "nodeid": "tests/e2e/cov/test_y.py::test_faults[kg54-64/full]",
        "workload": None,
    }
    written = [
        write_lane_record(tmp_path, r)
        for r in (
            _record(),
            _record(boot=2),
            _record(guest="kg54-64-plain"),
            _record(compiler_asked="clang21"),
            _record(workload="memory"),
            _record(workload="leaking"),
            _record(**chaos, scenario="full"),
            _record(**chaos, scenario="read-only"),
        )
    ]
    assert [p.name for p in written] == [
        "stability--test_rounds--kg54-64--gcc--ordinary--boot-1.json",
        "stability--test_rounds--kg54-64--gcc--ordinary--boot-2.json",
        "stability--test_rounds--kg54-64-plain--gcc--ordinary--boot-1.json",
        "stability--test_rounds--kg54-64--clang21--ordinary--boot-1.json",
        "stability--test_rounds--kg54-64--gcc--memory--boot-1.json",
        "stability--test_rounds--kg54-64--gcc--leaking--boot-1.json",
        "chaos--test_faults--kg54-64--gcc--full--boot-1.json",
        "chaos--test_faults--kg54-64--gcc--read-only--boot-1.json",
    ]
    assert sorted(tmp_path.iterdir()) == sorted(written)
    document = json.loads(written[1].read_text())
    assert (document["boot"], document["rounds_run"], document["accelerator"]) == (2, 300, "kvm")
    assert document["kind"] != OBSERVATION


def test_a_field_the_record_lacks_is_refused():
    with pytest.raises(ValueError, match="no field round_run"):
        records.note(object(), round_run=3)  # type: ignore[arg-type]


_PROBE = """
import pytest
from types import SimpleNamespace
from tests.e2e.cov._kmodcov_lane_records import note

CASES = [
    SimpleNamespace(
        guest="kg54-64", boot=n, compiler="clang21", workload="memory", id=f"kg54-64/boot-{n}"
    )
    for n in (1, 2, 3, 4, 5)
]


@pytest.fixture
def bed(request):
    case = request.getfixturevalue("case")
    assert case.boot != 2, "no guest"
    note(request.node, image_sha256="ab" * 32, kernel_release="5.4.302")
    yield
    assert case.boot != 3, "the guest did not stop"


@pytest.mark.kmodcov_stability
@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_rounds(case, bed, request):
    note(request.node, rounds_asked=300)
    if case.boot == 5:
        pytest.skip("not today")
    assert case.boot != 4, "round 7 differs"
    note(request.node, rounds_run=300, files_lost=0, dumps_enoent=2)


def test_of_no_lane():
    pass
"""


class _Hook:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        records.record_lane_phase(item, report, self.directory)
        return report


def test_a_record_is_written_after_the_teardown_whatever_failed(pytester, monkeypatch, tmp_path):
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    pytester.makepyfile(test_probe=_PROBE)
    pytester.inline_run(
        *("-p", "no:randomly", "-p", "no:asyncio", "-p", "no:playwright"),
        *("-p", "no:cacheprovider"),
        plugins=[_Hook(tmp_path)],
    )
    found = {
        d["boot"]: d for d in (json.loads(p.read_text()) for p in sorted(tmp_path.glob("*.json")))
    }
    assert {n: d["outcome"] for n, d in found.items()} == {
        1: "passed",
        2: "failed",
        3: "failed",
        4: "failed",
        5: "skipped",
    }
    assert found[2]["failure_summary"] == "setup: AssertionError: no guest"
    assert found[3]["failure_summary"] == "teardown: AssertionError: the guest did not stop"
    assert found[4]["failure_summary"] == "call: AssertionError: round 7 differs"
    assert found[1]["failure_summary"] is None
    # What a test learned before it failed is kept; what it never reached is null.
    assert (found[4]["rounds_asked"], found[4]["rounds_run"]) == (300, None)
    assert found[2]["image_sha256"] is None
    # What was asked for is known from the start; what was built only once it was read.
    assert (found[2]["compiler_asked"], found[2]["compiler"]) == ("clang21", None)
    assert found[2]["workload"] == "memory"
    # None counted is a finding of its own, and not the same as not looked at.
    assert (found[1]["files_lost"], found[1]["dumps_enoent"]) == (0, 2)
    assert (found[4]["files_lost"], found[4]["dumps_enoent"]) == (None, None)
    assert found[1]["image_sha256"] == "ab" * 32
