"""What the otto_kmodcov stability and chaos lanes collect, and how a guest's allocations fail."""

import ast
import itertools

import pytest

from tests._fixtures import kmodcov_guests, kmodcov_matrix
from tests._fixtures.kmodcov_routes import (
    FAULT_INJECTION_GUESTS,
    INJECTION_METHODS,
    ROUTES,
    SCENARIOS,
    chaos_guests,
    conformance_guests,
    method_guests,
    round_trip_guests,
    stability_guests,
)
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_lanes as lanes
from tests.e2e.cov import _kmodcov_memory as memory
from tests.e2e.cov._kmodcov_cells import cell

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

GUESTS, ROUNDS, CHOSEN = "OTTO_KMODCOV_LANE_GUESTS", "OTTO_KMODCOV_ROUNDS", "OTTO_KMODCOV_SCENARIOS"
COMPILER, BOOTS = "OTTO_KMODCOV_COMPILER", "OTTO_KMODCOV_BOOTS"
MEMORY_BOOT, LEAK = "OTTO_KMODCOV_MEMORY_BOOT", "OTTO_KMODCOV_LEAK"
MODULES = {
    "kmodcov_stability": "tests/e2e/cov/test_kmodcov_stability_e2e.py",
    "kmodcov_chaos": "tests/e2e/cov/test_kmodcov_chaos_e2e.py",
}


@pytest.fixture(autouse=True)
def nothing_chosen(monkeypatch):
    for variable in (GUESTS, ROUNDS, CHOSEN, COMPILER, BOOTS, MEMORY_BOOT, LEAK):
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
    assert lanes.leak_asked() is None
    monkeypatch.setenv(LEAK, "4096")
    assert lanes.leak_asked() == 4096
    monkeypatch.setenv(LEAK, "0")
    with pytest.raises(
        ValueError, match="OTTO_KMODCOV_LEAK is '0', not a positive number of bytes"
    ):
        lanes.leak_asked()


def test_a_loss_on_purpose_is_refused_where_nothing_would_see_it(monkeypatch):
    monkeypatch.setenv(GUESTS, "kg54-64")
    monkeypatch.setenv(LEAK, "4096")
    assert {c.rounds for c in lanes.stability_cases()} == {300}
    monkeypatch.setenv(ROUNDS, "20")
    with pytest.raises(ValueError, match="kg54-64 would have none to fail"):
        lanes.stability_cases()
    monkeypatch.setenv(ROUNDS, "")
    monkeypatch.setenv(LEAK, "4k")
    with pytest.raises(ValueError, match="OTTO_KMODCOV_LEAK is '4k'"):
        lanes.stability_cases()


def test_the_lanes_build_with_gcc_unless_told_otherwise(monkeypatch):
    assert lanes.compiler_asked() == "gcc"
    for name in ROUTES:
        monkeypatch.setenv(COMPILER, name)
        assert lanes.compiler_asked() == name
        assert {c.compiler for c in lanes.stability_cases()} == {name}
        assert {c.compiler for c in lanes.chaos_cases()} == {name}


@pytest.mark.parametrize("wrong", ["clang", "gcc,clang21"])
@pytest.mark.parametrize("cases", ["stability_cases", "chaos_cases", "planted_leak_cases"])
def test_an_unknown_compiler_is_refused_at_collection(monkeypatch, wrong, cases):
    monkeypatch.setenv(COMPILER, wrong)
    with pytest.raises(ValueError, match=f"{COMPILER} is '{wrong}'; known are gcc, clang21"):
        getattr(lanes, cases)()


def test_clang_runs_all_that_gcc_runs(monkeypatch):
    with_gcc = lanes.stability_cases(), lanes.chaos_cases()
    monkeypatch.setenv(COMPILER, "clang21")
    with_clang = lanes.stability_cases(), lanes.chaos_cases()
    assert [(c.guest, c.boot, c.rounds) for c in with_clang[0]] == [
        (c.guest, c.boot, c.rounds) for c in with_gcc[0]
    ]
    assert [(c.guest, c.scenario) for c in with_clang[1]] == [
        (c.guest, c.scenario) for c in with_gcc[1]
    ]
    assert {c.guest for c in with_clang[0]} == set(stability_guests())
    for guest in stability_guests():
        built = cell(f"{guest}/clang21")
        assert not built.needs_attribution or kmodcov_matrix.cleared(built.column), guest


def test_the_boots_are_a_positive_number_and_two_when_unsaid(monkeypatch):
    assert lanes.boots_asked() == 2
    monkeypatch.setenv(BOOTS, "1")
    assert lanes.boots_asked() == 1
    assert {c.boot for c in lanes.stability_cases()} == {1}
    monkeypatch.setenv(BOOTS, "0")
    with pytest.raises(ValueError, match=f"{BOOTS} is '0', not a positive number of boots"):
        lanes.stability_cases()


def test_each_guest_runs_300_rounds_or_as_many_as_its_lock_prover_lasts():
    rounds = {c.guest: c.rounds for c in lanes.stability_cases()}
    short = {"kg2625-32", "kg2625-64", "kg2632-64", "kg313-64"}
    assert {g for g, n in rounds.items() if n == 150} == short
    assert {n for g, n in rounds.items() if g not in short} == {300}


@pytest.mark.parametrize("guest", ["kg2616-64", "kg2616-64-plain"])
def test_the_guest_that_keeps_kernel_threads_has_a_ceiling_and_names_its_reason(monkeypatch, guest):
    assert lanes.CEILINGS[guest].rounds == 300
    monkeypatch.setenv(ROUNDS, "301")
    with pytest.raises(ValueError, match=f"{guest} runs at most 300: .*kernel threads"):
        lanes.rounds_for(guest)
    with pytest.raises(ValueError, match=r"kg54-64 runs at most 300: .*lock prover"):
        lanes.rounds_for("kg54-64")


def test_the_chaos_lanes_loads_come_from_the_same_ceilings():
    assert lanes.load_budget("kg313-64") == 449
    assert lanes.load_budget("kg2616-64") == lanes.load_budget("kg2616-64-plain") == 899
    assert lanes.load_budget("kg2616-32") is None
    assert lanes.load_budget("kg617-64-plain") is None


def _of(guest: str) -> "dict[str, lanes.StabilityCase]":
    return {c.id.split("/", 1)[1]: c for c in lanes.stability_cases() if c.guest == guest}


def test_one_guests_memory_is_judged_in_a_boot_of_its_own(monkeypatch):
    assert list(_of("kg313-64")) == ["boot-1", "boot-2"]
    monkeypatch.setenv(MEMORY_BOOT, "1")
    cases = _of("kg313-64")
    assert list(cases) == ["boot-1", "boot-2", "memory-1"]
    ordinary, memory = cases["boot-1"], cases["memory-1"]
    assert (ordinary.rounds, ordinary.proves_locking, ordinary.memory_judged) == (150, True, False)
    assert (memory.rounds, memory.proves_locking, memory.memory_judged) == (700, False, True)
    assert {c.guest for c in lanes.stability_cases() if c.workload == "memory"} == {"kg313-64"}
    # Everywhere else the ordinary boots prove the locking, and a debug guest's are judged.
    others = [c for c in lanes.stability_cases() if c.guest != "kg313-64"]
    assert all(c.proves_locking for c in others)
    assert {c.guest for c in others if c.memory_judged} == set(round_trip_guests()) - {"kg313-64"}


def test_a_plain_guest_has_no_control_boot_however_long_it_runs(monkeypatch):
    monkeypatch.setenv(ROUNDS, "300")
    monkeypatch.setenv(GUESTS, "kg54-64-plain,kg54-64,kg617-64-plain")
    measured = {c.guest: c.memory_measured for c in lanes.stability_cases()}
    assert measured == {"kg54-64": True, "kg54-64-plain": False, "kg617-64-plain": False}


def test_a_memory_boot_has_more_time_than_an_ordinary_one():
    assert lanes.timeout_s("kg313-64") == lanes.DEFAULT_TIMEOUT_S
    assert lanes.timeout_s("kg313-64", "memory") == 2 * lanes.DEFAULT_TIMEOUT_S
    assert lanes.timeout_s("kg617-64", "leaking") == lanes.timeout_s("kg617-64")


@pytest.mark.parametrize(("rounds", "long_enough"), [(99, False), (100, True)])
def test_a_boot_too_short_for_the_memory_check_is_not_judged(monkeypatch, rounds, long_enough):
    monkeypatch.setenv(ROUNDS, str(rounds))
    cases = lanes.stability_cases()
    debug = set(round_trip_guests())
    assert {c.guest for c in cases if c.memory_measured} == (debug if long_enough else set())
    judged = {c.guest for c in cases if c.memory_judged}
    assert judged == (debug - {"kg313-64"} if long_enough else set())


def test_a_memory_boot_is_refused_where_none_would_run(monkeypatch):
    monkeypatch.setenv(MEMORY_BOOT, "1")
    monkeypatch.setenv(GUESTS, "kg54-64")
    with pytest.raises(ValueError, match="none of kg54-64 has one; kg313-64 has"):
        lanes.stability_cases()
    monkeypatch.setenv(GUESTS, "kg313-64")
    for off in ("", "0"):
        monkeypatch.setenv(MEMORY_BOOT, off)
        assert {c.workload for c in lanes.stability_cases()} == {"ordinary"}
    monkeypatch.setenv(MEMORY_BOOT, "yes")
    with pytest.raises(ValueError, match=f"{MEMORY_BOOT} is 'yes', neither 1 nor 0"):
        lanes.stability_cases()


@pytest.mark.parametrize("rounds", ["20", "150", "700"])
def test_a_memory_boot_and_a_number_of_rounds_are_refused_together(monkeypatch, rounds):
    """No number fits both: the guest's other boots stop at 150 rounds, and this one runs 700."""
    monkeypatch.setenv(MEMORY_BOOT, "1")
    monkeypatch.setenv(ROUNDS, rounds)
    with pytest.raises(ValueError, match=f"{MEMORY_BOOT} and {ROUNDS} cannot be used together"):
        lanes.stability_cases()


def test_a_leak_by_hand_where_memory_has_its_own_boot_takes_that_boots_rounds(monkeypatch):
    monkeypatch.setenv(GUESTS, "kg313-64")
    monkeypatch.setenv(LEAK, "4096")
    monkeypatch.setenv(ROUNDS, "150")
    with pytest.raises(ValueError, match=r"asks for 150 rounds, .*kg313-64.* after 700"):
        lanes.stability_cases()
    monkeypatch.setenv(ROUNDS, "700")
    assert {c.rounds for c in lanes.stability_cases()} == {700}


def test_a_control_boot_serves_boots_of_the_same_kind_only(monkeypatch):
    first, second = list(_of("kg54-64").values())
    assert first.control == second.control == lanes.ControlKey("kg54-64", "gcc", 300, "ordinary")
    others = [
        lanes.StabilityCase("kg54-64-plain", 1, 300, "gcc", "ordinary"),
        lanes.StabilityCase("kg54-64", 1, 300, "clang21", "ordinary"),
        lanes.StabilityCase("kg54-64", 1, 200, "gcc", "ordinary"),
        lanes.StabilityCase("kg54-64", 1, 300, "gcc", "leaking", 4096),
        lanes.StabilityCase("kg54-64", 1, 300, "gcc", "memory"),
    ]
    assert len({first.control, *(c.control for c in others)}) == 6
    monkeypatch.setenv(MEMORY_BOOT, "1")
    cases = _of("kg313-64")
    # Its control boot proves the locking, or does not, as the boots it is compared with.
    for name, proves in (("boot-1", True), ("memory-1", False)):
        assert cases[name].control.proves_locking is cases[name].proves_locking is proves


def test_no_two_boots_share_an_evidence_directory(monkeypatch):
    monkeypatch.setenv(MEMORY_BOOT, "1")
    names = []
    for compiler in ROUTES:
        monkeypatch.setenv(COMPILER, compiler)
        cases = [*lanes.stability_cases(), *lanes.planted_leak_cases()]
        names += [c.id for c in (*cases, *lanes.chaos_cases())]
        names += sorted({c.control.id for c in cases})
    assert len(set(names)) == len(names)
    assert {"kg313-64/boot-1", "kg313-64/memory-1", "kg2625-64/leaking-1"} <= set(names)
    assert {"kg313-64/control", "kg313-64/memory-control"} <= set(names)
    assert {"kg313-64/clang21/boot-1", "kg54-64/clang21/full"} <= set(names)


def test_the_memory_check_is_proved_on_two_guests_with_gcc(monkeypatch):
    assert lanes.planted_leak_cases() == [
        lanes.StabilityCase("kg2616-32", 1, 300, "gcc", "leaking", 4096),
        lanes.StabilityCase("kg2625-64", 1, 150, "gcc", "leaking", 8192),
    ]
    assert all(c.memory_judged for c in lanes.planted_leak_cases())
    assert {c.leak for c in lanes.stability_cases()} == {0}
    monkeypatch.setenv(GUESTS, "kg54-64,kg2625-64")
    assert [c.guest for c in lanes.planted_leak_cases()] == ["kg2625-64"]


def test_a_planted_leak_is_over_the_limit_even_in_the_boot_that_lost_least():
    for case in lanes.planted_leak_cases():
        lost_kb = case.leak * (case.rounds - memory.FIRST_SAMPLE) / 1024
        assert lost_kb - 400 > memory.ALLOWANCE_KB[case.guest], case.id


@pytest.mark.parametrize(
    ("variable", "value"), [(COMPILER, "clang21"), (ROUNDS, "20"), (LEAK, "4096")]
)
def test_a_run_of_another_kind_leaves_the_proof_out(monkeypatch, variable, value):
    monkeypatch.setenv(variable, value)
    assert lanes.planted_leak_cases() == []


def test_a_leak_by_hand_is_looked_for_where_the_guests_memory_is_judged(monkeypatch):
    monkeypatch.setenv(LEAK, "4096")
    with pytest.raises(ValueError, match=r"from 100 rounds on; kg2616-64-plain, .*-plain would"):
        lanes.stability_cases()
    monkeypatch.setenv(GUESTS, ",".join(round_trip_guests()))
    cases = lanes.stability_cases()
    assert {(c.workload, c.leak) for c in cases} == {("leaking", 4096)}
    assert all(c.memory_judged for c in cases)
    (long, _), (short, _) = _of("kg313-64").values(), _of("kg2632-64").values()
    assert (long.rounds, long.proves_locking) == (700, False)
    assert (short.rounds, short.proves_locking) == (150, True)
