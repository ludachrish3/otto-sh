"""What the otto_kmodcov stability and chaos lanes collect, and how a guest's allocations fail."""

import ast
import itertools

import pytest

from tests._fixtures import kmodcov_guests, kmodcov_matrix
from tests._fixtures.kmodcov_routes import (
    FAULT_INJECTION_GUESTS,
    INJECTION_METHODS,
    SCENARIOS,
    chaos_guests,
    conformance_guests,
    method_guests,
    round_trip_guests,
    stability_guests,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_lanes as lanes

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

GUESTS, ROUNDS, CHOSEN = "OTTO_KMODCOV_LANE_GUESTS", "OTTO_KMODCOV_ROUNDS", "OTTO_KMODCOV_SCENARIOS"
MODULES = {
    "kmodcov_stability": "tests/e2e/cov/test_kmodcov_stability_e2e.py",
    "kmodcov_chaos": "tests/e2e/cov/test_kmodcov_chaos_e2e.py",
}


@pytest.fixture(autouse=True)
def nothing_chosen(monkeypatch):
    for variable in (GUESTS, ROUNDS, CHOSEN):
        monkeypatch.delenv(variable, raising=False)


def _options(guest: str, field: str) -> "set[str]":
    entry = kmodcov_guests.kernel_entry(kmodcov_guests.load_guest_recipe(), guest)
    return set(entry.get(field, ()))


def test_the_scenarios_are_the_eight_of_the_design():
    assert SCENARIOS == (
        "writers",
        "two-consumers",
        "unload-races",
        "churn",
        "full",
        "read-only",
        "removed",
        "allocation-failure",
    )


def test_the_stability_lane_boots_every_plain_and_debug_guest_twice():
    cases = lanes.stability_cases()
    assert {c.guest for c in cases} == {*conformance_guests(), *round_trip_guests()}
    assert not {c.guest for c in cases} & set(method_guests())
    assert [c.id for c in cases[:2]] == [f"{cases[0].guest}/boot-1", f"{cases[0].guest}/boot-2"]
    assert len({c.id for c in cases}) == len(cases) == 2 * len(stability_guests())


def test_every_scenario_runs_on_every_debug_guest_and_two_on_the_plain_ones():
    cases = lanes.chaos_cases()
    assert len({c.id for c in cases}) == len(cases)
    for scenario in SCENARIOS:
        on = {c.guest for c in cases if c.scenario == scenario}
        plain = set(conformance_guests()) if scenario in ("writers", "churn") else set()
        assert on == set(round_trip_guests()) | plain, scenario


def test_the_cases_of_one_guest_run_back_to_back():
    for cases in (lanes.stability_cases(), lanes.chaos_cases()):
        guests = [c.guest for c in cases]
        changes = sum(a != b for a, b in itertools.pairwise(guests))
        assert changes == len(set(guests)) - 1


def test_a_choice_narrows_the_lanes(monkeypatch):
    monkeypatch.setenv(GUESTS, "kg54-64, kg2616-32-plain")
    monkeypatch.setenv(CHOSEN, "churn,full")
    assert {c.guest for c in lanes.stability_cases()} == {"kg54-64", "kg2616-32-plain"}
    assert {c.id for c in lanes.chaos_cases()} == {
        "kg54-64/churn",
        "kg54-64/full",
        "kg2616-32-plain/churn",
    }


@pytest.mark.parametrize(
    ("variable", "value", "cases"),
    [
        (GUESTS, "kg54-46", lanes.stability_cases),
        (GUESTS, "kg54-46", lanes.chaos_cases),
        # A kernel-gcov twin is a published guest, and no guest of the lanes.
        (GUESTS, "kg54-64-gcov", lanes.stability_cases),
        (CHOSEN, "ful", lanes.chaos_cases),
    ],
)
def test_an_unknown_name_is_refused_with_the_known_ones(monkeypatch, variable, value, cases):
    monkeypatch.setenv(variable, value)
    known = "kg54-64" if variable == GUESTS else "full"
    with pytest.raises(ValueError, match=rf"{variable} names {value}; known are .*{known}"):
        cases()


def test_a_guest_no_chosen_scenario_runs_on_is_refused(monkeypatch):
    monkeypatch.setenv(GUESTS, "kg54-64,kg54-64-plain")
    monkeypatch.setenv(CHOSEN, "full")
    with pytest.raises(ValueError, match="kg54-64-plain, which none of the scenarios full"):
        lanes.chaos_cases()


def test_the_rounds_are_a_positive_number_or_each_guests_own(monkeypatch):
    assert lanes.rounds_asked() is None
    monkeypatch.setenv(ROUNDS, "")
    assert lanes.rounds_asked() is None
    monkeypatch.setenv(ROUNDS, "20")
    assert lanes.rounds_asked() == 20
    for wrong in ("0", "-1", "1.5", "many", "²"):
        monkeypatch.setenv(ROUNDS, wrong)
        with pytest.raises(ValueError, match="not a positive number of rounds"):
            lanes.rounds_asked()


def test_no_scenario_of_that_name():
    with pytest.raises(ValueError, match="is no scenario"):
        chaos_guests("fulll")


def test_every_debug_guest_has_its_way_to_fail_an_allocation():
    assert set(FAULT_INJECTION_GUESTS) == set(INJECTION_METHODS) == set(round_trip_guests())
    for guest, methods in INJECTION_METHODS.items():
        used = {*methods.load, *methods.dump}
        assert used <= {"sweep", "filter", "module", "override"}, guest
        assert methods.load, guest
        assert methods.dump, guest


def test_a_guest_that_uses_the_kernels_injector_has_one():
    for guest, methods in INJECTION_METHODS.items():
        if {*methods.load, *methods.dump} != {"override"}:
            assert "FAULT_INJECTION_DEBUG_FS" in _options(guest, "required"), guest


def test_the_leak_detector_is_spared_where_it_would_turn_itself_off():
    # From 5.4 the detector keeps a reserve and stays on by itself.
    for guest, methods in INJECTION_METHODS.items():
        has_detector = "DEBUG_KMEMLEAK" in _options(guest, "checks")
        assert methods.spare_leak_detector == (methods.slab_only and has_detector), guest


def test_the_2632_guest_has_the_detector_and_needs_no_sparing():
    assert "DEBUG_KMEMLEAK" in _options("kg2632-64", "checks")
    assert INJECTION_METHODS["kg2632-64"].spare_leak_detector is False


@pytest.mark.parametrize("marker", sorted(MODULES))
def test_a_lane_module_carries_its_own_marks_and_measures_no_matrix_column(marker):
    source = (CHECKOUT_ROOT / MODULES[marker]).read_text(encoding="utf-8")
    tree = ast.parse(source)
    (marks,) = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "pytestmark"
    ]
    assert isinstance(marks, ast.List)
    assert [ast.unparse(m) for m in marks.elts] == [
        "pytest.mark.integration",
        "pytest.mark.kmodcov",
        f"pytest.mark.{marker}",
        "pytest.mark.xdist_group('kmodcov_guests')",
    ]
    fixtures = {*kmodcov_matrix.CONTRACT_FIXTURES, *kmodcov_matrix.PARAM_VENUES}
    asked = {
        arg.arg
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        for arg in node.args.args
    }
    assert not asked & fixtures


def test_a_loss_on_purpose_is_a_positive_number_of_bytes(monkeypatch):
    monkeypatch.delenv("OTTO_KMODCOV_LEAK", raising=False)
    assert lanes.leak_asked() is None
    monkeypatch.setenv("OTTO_KMODCOV_LEAK", "4096")
    assert lanes.leak_asked() == 4096
    monkeypatch.setenv("OTTO_KMODCOV_LEAK", "0")
    with pytest.raises(
        ValueError, match="OTTO_KMODCOV_LEAK is '0', not a positive number of bytes"
    ):
        lanes.leak_asked()


def test_a_loss_on_purpose_is_refused_where_nothing_would_see_it(monkeypatch):
    monkeypatch.setenv(GUESTS, "kg54-64")
    monkeypatch.setenv("OTTO_KMODCOV_LEAK", "4096")
    assert {c.rounds for c in lanes.stability_cases()} == {300}
    monkeypatch.setenv(ROUNDS, "20")
    with pytest.raises(ValueError, match="no memory check to fail"):
        lanes.stability_cases()
    monkeypatch.setenv(ROUNDS, "")
    monkeypatch.setenv("OTTO_KMODCOV_LEAK", "4k")
    with pytest.raises(ValueError, match="OTTO_KMODCOV_LEAK is '4k'"):
        lanes.stability_cases()
