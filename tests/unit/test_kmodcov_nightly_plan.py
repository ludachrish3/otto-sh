"""The plan of the nightly old-kernel jobs: what each one runs, its limits, and what it collects.

What a job collects is read from fresh pytest processes, started as a runner starts them: with the
job's variables set from outside and the job's own modules and markers on the command line.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from otto.config.env import without_otto_env
from tests._ambient_env import AMBIENT_OPT_INS
from tests._fixtures import kmodcov_guests, kmodcov_routes
from tests._fixtures import kmodcov_nightly_plan as plan
from tests._fixtures.conformance_child import conformance_child_env
from tests._fixtures.make_recipes import makefile_live_recipe
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.e2e.cov import _kmodcov_lanes as lanes
from tests.e2e.cov._kmodcov_lane_records import LANE_MARKERS

# It tests the kernel-coverage lanes' helpers, which run on one Python only.
pytestmark = pytest.mark.interpreter_agnostic

NO_TWIN = ("kg2616-64", "kg2616-32", "kg2625-64", "kg2625-32", "kg2632-64")
MAKEFILE = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def nothing_chosen(monkeypatch):
    for variable in (plan.JOB_VARIABLE, plan.WEEKLY_VARIABLE, *plan.CHOSEN_BY_HAND):
        monkeypatch.delenv(variable, raising=False)


def _ask(monkeypatch, job: plan.Job) -> None:
    monkeypatch.setenv(plan.JOB_VARIABLE, job.selector)
    monkeypatch.setenv(plan.WEEKLY_VARIABLE, "1" if job.weekly else "")


def _variant(guest: str) -> "str | None":
    return kmodcov_guests.kernel_entry(kmodcov_guests.load_guest_recipe(), guest).get("variant")


# The jobs.


@pytest.mark.parametrize("weekly", [False, True])
def test_there_are_33_jobs_each_with_a_name_of_its_own(weekly):
    found = plan.jobs(weekly)
    assert len(found) == 33
    assert {j.weekly for j in found} == {weekly}
    kernels = list(kmodcov_guests.load_guest_recipe()["kernels"])
    assert [(j.kernel, j.part) for j in found] == [
        (k, p) for k in kernels for p in ("ordinary", "gcc", "clang21")
    ]


def test_no_two_jobs_of_either_night_share_a_name_or_a_command():
    both = [*plan.jobs(weekly=False), *plan.jobs(weekly=True)]
    assert len({j.name for j in both}) == len({j.command for j in both}) == 66
    # A job's name is part of its artifacts' names, which take no slash.
    assert all(re.fullmatch(r"[a-z0-9-]+", j.name) for j in both)


def test_a_jobs_command_names_its_kernel_its_part_and_the_weekly_run():
    target = "make kmodcov-nightly-job"
    assert plan.job("kg54-64", "gcc").command == f"{target} KERNEL=kg54-64 PART=gcc"
    weekly = plan.job("kg54-64", "gcc", weekly=True)
    assert weekly.command == f"{target} KERNEL=kg54-64 PART=gcc WEEKLY=1"


def test_every_module_guest_is_in_one_job_of_each_compiler():
    for compiler in kmodcov_routes.ROUTES:
        guests = [g for j in plan.jobs(weekly=False) if j.part == compiler for g in j.guests]
        assert guests == kmodcov_routes.stability_guests()
        assert len(guests) == 22


def test_every_published_guest_is_in_one_ordinary_job():
    guests = [g for j in plan.jobs(weekly=False) if j.part == "ordinary" for g in j.guests]
    assert guests == list(kmodcov_guests.published_guests())


def test_a_kernel_without_a_twin_runs_no_twin_test_and_says_so():
    without = []
    for job in plan.jobs(weekly=False):
        if job.part != "ordinary":
            continue
        methods = plan.MODULES["methods"].path
        if methods in job.legs[0].modules:
            assert job.left_out == {}
            assert job.guests_of("methods") == (f"{job.kernel}-gcov",)
            continue
        without.append(job.kernel)
        assert job.left_out == {"methods": f"{job.kernel} has no kernel-gcov twin"}
        with pytest.raises(ValueError, match=f"{job.kernel} has no kernel-gcov twin"):
            job.guests_of("methods")
    assert tuple(without) == NO_TWIN


def test_a_kernel_whose_guests_are_not_published_has_no_job_and_stops_no_other(monkeypatch):
    """The recipe has a new kernel before its guests exist, and every lane's row needs this list."""
    published = [g for g in kmodcov_guests.published_guests() if not g.startswith("kg617")]
    monkeypatch.setattr(kmodcov_guests, "published_guests", lambda: tuple(published))
    with pytest.raises(ValueError, match="kg617-64 has no published guest"):
        plan.job("kg617-64", "gcc")
    for weekly in (False, True):
        others = [j.kernel for j in plan.jobs(weekly=weekly)]
        assert len(others) == 30
        assert "kg617-64" not in others


def test_the_plan_needs_the_standard_library_alone():
    """The script that gives GitHub its job rows runs without the project's environment."""
    code = (
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "try:\n"
        "    import pytest\n"
        "except ImportError:\n"
        "    pass\n"
        "else:\n"
        "    raise SystemExit('this interpreter sees the environment')\n"
        "from tests._fixtures.kmodcov_nightly_plan import jobs\n"
        "print(*(f'{j.name} {j.limit_minutes}' for w in (False, True) for j in jobs(w)), sep='\\n')"
    )
    run = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", code, str(CHECKOUT_ROOT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    both = [*plan.jobs(weekly=False), *plan.jobs(weekly=True)]
    assert run.stdout.splitlines() == [f"{j.name} {j.limit_minutes}" for j in both]


# The two variables.


def test_an_empty_job_variable_asks_for_no_job(monkeypatch):
    assert plan.asked_job() is None
    monkeypatch.setenv(plan.JOB_VARIABLE, "")
    monkeypatch.setenv(plan.WEEKLY_VARIABLE, "0")
    assert plan.asked_job() is None


@pytest.mark.parametrize("weekly", [False, True])
def test_the_variables_name_one_job_of_the_plan(monkeypatch, weekly):
    for job in plan.jobs(weekly):
        _ask(monkeypatch, job)
        assert plan.asked_job() == job


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ("kg9-64/gcc", "kg9-64 is not a kernel; the kernels are kg2616-64, .*kg617-64"),
        ("kg54-64-plain/gcc", "kg54-64-plain is not a kernel"),
        ("/", "it names no kernel"),
        ("/gcc", "it names no kernel"),
        ("kg54-64", "'' is no part of a kernel's work; they are ordinary, gcc, clang21"),
        ("kg54-64/clang", "'clang' is no part"),
        ("kg54-64/gcc/full", "'gcc/full' is no part"),
    ],
)
def test_an_unknown_job_is_refused(monkeypatch, asked, why):
    monkeypatch.setenv(plan.JOB_VARIABLE, asked)
    with pytest.raises(ValueError, match=why):
        plan.asked_job()


@pytest.mark.parametrize("variable", plan.CHOSEN_BY_HAND)
def test_a_job_and_a_choice_by_hand_are_refused_together(monkeypatch, variable):
    monkeypatch.setenv(plan.JOB_VARIABLE, "kg54-64/gcc")
    monkeypatch.setenv(variable, "1")
    with pytest.raises(ValueError, match=rf"{plan.JOB_VARIABLE} .*decides what {variable}"):
        plan.asked_job()
    monkeypatch.setenv(variable, "")
    assert plan.asked_job() is not None


def test_the_weekly_run_is_a_job_or_it_is_refused(monkeypatch):
    monkeypatch.setenv(plan.WEEKLY_VARIABLE, "1")
    with pytest.raises(ValueError, match=f"{plan.WEEKLY_VARIABLE} .*{plan.JOB_VARIABLE} names no"):
        plan.asked_job()
    monkeypatch.setenv(plan.JOB_VARIABLE, "kg54-64/gcc")
    monkeypatch.setenv(plan.WEEKLY_VARIABLE, "yes")
    with pytest.raises(ValueError, match=f"{plan.WEEKLY_VARIABLE} is 'yes', neither 1 nor 0"):
        plan.asked_job()


def test_every_variable_of_these_lanes_is_a_choice_or_known_not_to_be_one():
    """A new one that chooses tests must be refused beside a job, or it would change it unseen."""
    no_choice = {
        # Where the kernels and the guests' files are, and whether and how they get there.
        "OTTO_KMODCOV_KERNELS_DIR",
        "OTTO_KMODCOV_GUEST_CACHE",
        "OTTO_KMODCOV_STAGE_TREES",
        "OTTO_KMODCOV_NO_PULL",
        # Passed by a test to the otto run it starts.
        "OTTO_KMODCOV_METHODS_PHASE",
        # They choose in modules that no job runs.
        "OTTO_KMODCOV_TOOLCHAINS",
        "OTTO_KMODCOV_CROSS_KDIR",
        "OTTO_KMODCOV_KERNELS",
    }
    declared = {name for name in AMBIENT_OPT_INS if name.startswith("OTTO_KMODCOV_")}
    asked = {plan.JOB_VARIABLE, plan.WEEKLY_VARIABLE}
    assert declared == {*plan.CHOSEN_BY_HAND, *asked, *no_choice}


# What the lanes run in a job.


@pytest.mark.parametrize("compiler", kmodcov_routes.ROUTES)
@pytest.mark.parametrize("weekly", [False, True])
def test_a_job_boots_every_guest_once_and_weekly_the_debug_ones_twice(
    monkeypatch, compiler, weekly
):
    for kernel in plan.kernels():
        job = plan.job(kernel, compiler, weekly=weekly)
        _ask(monkeypatch, job)
        cases = lanes.stability_cases()
        assert {c.compiler for c in cases} == {compiler}
        boots = {
            g: [c.boot for c in cases if c.guest == g and c.workload == "ordinary"]
            for g in job.guests
        }
        debug, plain = [1, 2] if weekly else [1], [1]
        assert boots == {g: plain if _variant(g) == "plain" else debug for g in job.guests}
        memory = [c.id for c in cases if c.workload == "memory"]
        compiled = "" if compiler == "gcc" else f"{compiler}/"
        wanted = weekly and kernel == "kg313-64"
        assert memory == ([f"kg313-64/{compiled}memory-1"] if wanted else [])


@pytest.mark.parametrize("weekly", [False, True])
def test_the_memory_check_is_proved_in_two_gcc_jobs_every_night(monkeypatch, weekly):
    proofs = {}
    for job in plan.jobs(weekly):
        if job.part != "ordinary":
            _ask(monkeypatch, job)
            proofs[job.selector] = [c.guest for c in lanes.planted_leak_cases()]
    assert {job: guests for job, guests in proofs.items() if guests} == {
        "kg54-64/gcc": ["kg54-64-plain"],
        "kg617-64/gcc": ["kg617-64-plain"],
    }


@pytest.mark.parametrize("compiler", kmodcov_routes.ROUTES)
def test_the_jobs_of_a_compiler_run_every_scenario_the_lane_has(monkeypatch, compiler):
    in_jobs = []
    for kernel in plan.kernels():
        _ask(monkeypatch, plan.job(kernel, compiler))
        in_jobs += lanes.chaos_cases()
    monkeypatch.setenv(plan.JOB_VARIABLE, "")
    monkeypatch.setenv("OTTO_KMODCOV_COMPILER", compiler)
    assert in_jobs == lanes.chaos_cases()


def test_a_lane_refuses_a_job_that_does_not_run_it(monkeypatch):
    _ask(monkeypatch, plan.job("kg54-64", "ordinary"))
    for cases in (lanes.stability_cases, lanes.planted_leak_cases, lanes.chaos_cases):
        with pytest.raises(ValueError, match="kg54-64/ordinary does not run"):
            cases()


# What `make` is told.


@pytest.mark.parametrize("weekly", [False, True])
def test_the_command_line_prints_the_legs_of_the_job_the_variables_name(
    monkeypatch, capsys, weekly
):
    for job in plan.jobs(weekly):
        _ask(monkeypatch, job)
        assert plan.main(["legs"]) == 0
        printed = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
        assert printed == [
            [leg.name, str(leg.limit_s), leg.markers, " ".join(leg.modules)] for leg in job.legs
        ]


@pytest.mark.parametrize(
    ("asked", "why"),
    [("", "names no job"), ("/gcc", "names no kernel"), ("kg9-64/gcc", "kg9-64 is not a kernel")],
)
def test_the_command_line_prints_no_leg_of_a_job_the_plan_does_not_have(
    monkeypatch, capsys, asked, why
):
    monkeypatch.setenv(plan.JOB_VARIABLE, asked)
    assert plan.main(["legs"]) == 2
    said = capsys.readouterr()
    assert said.out == ""
    assert why in said.err


# What the targets do with them: the real recipes, with `uv` a stub that writes down each call.

UV_STUB = """#!/bin/sh
case "$*" in
*"kmodcov_nightly_plan legs") shift 2; exec {python} "$@" ;;
*pytest*)
  printf '%s|%s' "$OTTO_KMODCOV_JOB" "$OTTO_KMODCOV_WEEKLY" >> {log}
  for word; do printf '|%s' "$word" >> {log}; done
  printf '\\n' >> {log}
  case "$*" in *"$RED_LEG"*) exit 3 ;; esac ;;
*) printf '%s\\n' "$*" >> {log} ;;
esac
"""
TIMEOUT_STUB = """#!/bin/sh
while case "$1" in -*) true ;; *) false ;; esac; do
  case "$1" in --kill-after=*) after=$1 ;; esac
  shift
done
printf '%s %s ' "$after" "$1" >> {log}
shift
exec "$@"
"""


def _make(tmp_path, *words: str, red_leg: str = "no leg") -> "tuple[int, list[str], str]":
    """Run `make` *words* on the stubs; return its status, the calls and what it said.

    It runs in a directory of its own: the recipes remove the records of the run before, and the
    checkout's are somebody's results.
    """
    stubs, log = tmp_path / "bin", tmp_path / "calls"
    stubs.mkdir(exist_ok=True)
    log.write_text("")
    for name, text in {"uv": UV_STUB, "timeout": TIMEOUT_STUB}.items():
        (stubs / name).write_text(text.format(python=sys.executable, log=log))
        (stubs / name).chmod(0o755)
    inherited = without_otto_env(os.environ)
    env = {k: v for k, v in inherited.items() if not k.startswith(("MAKE", "KMODCOV_"))}
    env |= {"PATH": f"{stubs}:{env['PATH']}", "RED_LEG": red_leg}
    env["PYTHONPATH"] = str(CHECKOUT_ROOT)
    old = tmp_path / "reports/kmodcov-nightly/records/of-the-run-before.json"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.touch()
    makefile, junit = str(CHECKOUT_ROOT / "Makefile"), f"JUNIT_DIR={tmp_path}/junit"
    run = subprocess.run(
        ["make", "--no-print-directory", "-f", makefile, *words, junit],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return run.returncode, log.read_text().splitlines(), run.stdout + run.stderr


def _legs_as_run(job: plan.Job, junit: str) -> "list[str]":
    """The calls of *job*'s legs, spelled from the plan."""
    return [
        "|".join(
            [
                f"--kill-after={plan.STOP_S}s {leg.limit_s} {job.selector}",
                "1" if job.weekly else "",
                *("run", "pytest", *leg.modules, "-m", leg.markers, "-n0"),
                *("--randomly-dont-reorganize", "--no-cov"),
                f"--junitxml={junit}/kmodcov-{leg.name}/kmodcov-{leg.name}.xml",
            ]
        )
        for leg in job.legs
    ]


@pytest.mark.parametrize(
    "job",
    [
        plan.job("kg313-64", "ordinary"),
        plan.job("kg313-64", "clang21"),
        plan.job("kg54-64", "gcc", weekly=True),
    ],
    ids=lambda job: job.name,
)
def test_the_target_runs_the_legs_of_the_plan_between_a_lease_and_its_return(tmp_path, job):
    status, calls, said = _make(tmp_path, *job.command.split()[1:])
    assert status == 0, said
    taken, reaped, *legs, reaped_again, returned = calls
    assert "bed_lease.py" in taken
    assert "acquire --needs-lab kmodcov" in taken
    assert "bed_reap.py" in reaped
    assert "bed_reap.py" in reaped_again
    assert " release " in returned
    assert legs == _legs_as_run(job, f"{tmp_path}/junit")
    assert not list(tmp_path.glob("reports/kmodcov-nightly/records/*")), "a run's records are its"


@pytest.mark.parametrize("red", ["stability", "chaos"])
@pytest.mark.parametrize(
    "words", [["kmodcov-nightly"], ["kmodcov-nightly-job", "KERNEL=kg313-64", "PART=gcc"]]
)
def test_a_failed_leg_fails_the_target_and_keeps_no_other_from_running(tmp_path, words, red):
    status, calls, _ = _make(tmp_path, *words, red_leg=f"kmodcov-{red}.xml")
    assert status == 2
    legs = [call for call in calls if "pytest" in call]
    assert [call.rpartition("/")[2] for call in legs] == [
        "kmodcov-stability.xml",
        "kmodcov-chaos.xml",
    ]
    assert " release " in calls[-1], "a failed run gives the lease back"


@pytest.mark.parametrize(
    ("words", "why"),
    [
        (["PART=gcc"], "names no kernel"),
        (["KERNEL=kg313-64"], "'' is no part"),
        (["KERNEL=kg9-64", "PART=gcc"], "kg9-64 is not a kernel"),
        (["KERNEL=kg313-64", "PART=icc"], "'icc' is no part"),
        (["KERNEL=kg313-64", "PART=gcc", "WEEKLY=yes"], "WEEKLY"),
    ],
)
def test_a_job_the_plan_does_not_have_fails_before_the_lease_is_taken(tmp_path, words, why):
    status, calls, said = _make(tmp_path, "kmodcov-nightly-job", *words)
    assert (status, calls) == (2, []), said
    assert why in said


# What a job collects, in a process of its own.


COLLECT = ("--collect-only", "-q", "-n0", "--no-cov")


def _pytest(
    variables: "dict[str, str]", *arguments: str, cwd: Path = CHECKOUT_ROOT
) -> "subprocess.CompletedProcess[str]":
    inherited = without_otto_env(conformance_child_env())
    env = {name: value for name, value in inherited.items() if not name.startswith("PYTEST_")}
    return subprocess.run(
        [sys.executable, "-m", "pytest", *arguments],
        cwd=cwd,
        env={**env, **variables},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _collect(variables: "dict[str, str]", *arguments: str) -> "subprocess.CompletedProcess[str]":
    return _pytest(variables, *COLLECT, "-p", "no:cacheprovider", *arguments)


def _ids(run: "subprocess.CompletedProcess[str]") -> "list[str]":
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]
    ids = [line for line in run.stdout.splitlines() if "::" in line]
    assert ids
    assert len(set(ids)) == len(ids)
    return ids


def _variables(job: plan.Job) -> "dict[str, str]":
    return {plan.JOB_VARIABLE: job.selector, plan.WEEKLY_VARIABLE: "1" if job.weekly else ""}


def _ids_of(job: plan.Job, leg: plan.Leg) -> "list[str]":
    """Return what *leg* collects, started with its own modules and markers."""
    return _ids(_collect(_variables(job), *leg.modules, "-m", leg.markers))


def _modules(ids: "list[str]") -> "set[str]":
    return {i.partition("::")[0] for i in ids}


def _markers_in_the_makefile(target: str) -> "list[str]":
    return re.findall(r'-m "([^"]*)"', "\n".join(makefile_live_recipe(MAKEFILE, target)))


SEVEN = {module.path for module in plan.MODULES.values()}


def test_every_module_of_these_tests_is_run_by_a_job_or_left_out_by_name():
    """A new module fails here, a lane's too, which `make kmodcov` does not select: give it to
    the plan, or name it in ``NOT_AT_NIGHT`` with the reason."""
    assert len(SEVEN) == 7
    assert _modules(_ids(_collect({}, "-m", "kmodcov"))) == SEVEN | set(plan.NOT_AT_NIGHT)


def test_a_leg_selects_the_markers_that_the_makefile_selects():
    (ordinary,) = _markers_in_the_makefile("kmodcov")
    stability, chaos = _markers_in_the_makefile("kmodcov-nightly")
    assert {"ordinary": ordinary, "stability": stability, "chaos": chaos} == plan.LEGS


def test_the_ordinary_jobs_share_out_the_guest_tests_of_make_kmodcov():
    (markers,) = _markers_in_the_makefile("kmodcov")
    whole = _ids(_collect({}, "-m", markers))
    left_out = {i for i in whole if i.partition("::")[0] in plan.NOT_AT_NIGHT}
    assert _modules(list(left_out)) == set(plan.NOT_AT_NIGHT)
    in_jobs: "list[str]" = []
    for kernel in plan.kernels():
        job = plan.job(kernel, "ordinary")
        (leg,) = job.legs
        mine = _ids_of(job, leg)
        assert _modules(mine) == set(leg.modules)
        in_jobs += mine
    assert len(set(in_jobs)) == len(in_jobs)
    assert set(in_jobs) == set(whole) - left_out


def test_what_no_job_runs_starts_no_old_kernel_guest():
    for path, why in plan.NOT_AT_NIGHT.items():
        source = (CHECKOUT_ROOT / path).read_text(encoding="utf-8")
        for starts_a_guest in ("guest_session", "lane_boot"):
            assert starts_a_guest not in source, path
        assert why, path


def _lane_ids(cases: "list[lanes.StabilityCase] | list[lanes.ChaosCase]", test: str) -> "set[str]":
    return {f"{test}[{c.id}]" for c in cases}


@pytest.mark.parametrize(
    ("kernel", "compiler", "weekly"),
    [
        # One of each kind: with a proof of the memory check, with neither, with a memory boot.
        ("kg617-64", "gcc", False),
        ("kg2616-32", "gcc", False),
        ("kg54-64", "clang21", False),
        ("kg313-64", "gcc", True),
        ("kg313-64", "clang21", True),
    ],
)
def test_a_lanes_job_collects_what_the_plan_says(monkeypatch, kernel, compiler, weekly):
    """The lanes' modules run the cases that the tests above read for every job in this process;
    here each leg is collected for real, and the variables come from outside."""
    job = plan.job(kernel, compiler, weekly=weekly)
    found = {leg.name: set(_ids_of(job, leg)) for leg in job.legs}
    _ask(monkeypatch, job)
    stability, chaos = (plan.MODULES[name].path for name in ("stability", "chaos"))
    rounds = f"{stability}::test_every_round_counts_the_same_and_leaves_nothing_behind"
    proof = f"{stability}::test_the_memory_check_finds_a_planted_leak"
    survives = f"{chaos}::test_the_library_survives_and_keeps_its_counts"
    assert found == {
        "stability": {
            *_lane_ids(lanes.stability_cases(), rounds),
            *_lane_ids(lanes.planted_leak_cases(), proof),
        },
        "chaos": _lane_ids(lanes.chaos_cases(), survives),
    }


@pytest.mark.parametrize(
    ("variables", "refusing", "why"),
    [
        ({plan.JOB_VARIABLE: "kg9-64/gcc"}, SEVEN, "kg9-64 is not a kernel"),
        ({plan.JOB_VARIABLE: "kg54-64/clang"}, SEVEN, "'clang' is no part"),
        (
            {plan.JOB_VARIABLE: "kg54-64/gcc"},
            SEVEN - {plan.MODULES["stability"].path, plan.MODULES["chaos"].path},
            "kg54-64/gcc does not run",
        ),
        (
            {plan.JOB_VARIABLE: "kg2616-64/ordinary"},
            {plan.MODULES[name].path for name in ("methods", "stability", "chaos")},
            "kg2616-64/ordinary does not run",
        ),
    ],
    ids=["kernel", "part", "other-part", "no-twin"],
)
def test_a_module_that_would_run_nothing_of_the_job_is_an_error_at_collection(
    variables, refusing, why
):
    run = _collect(variables, *sorted(SEVEN))
    assert run.returncode == 2, run.stdout[-3000:]
    assert set(re.findall(r"^ERROR (\S+)", run.stdout, re.MULTILINE)) == refusing
    reasons = re.findall(rf"^E   ValueError: ({plan.JOB_VARIABLE} .*)$", run.stdout, re.MULTILINE)
    assert len(reasons) == len(refusing)
    assert all(why in reason for reason in reasons)


STABILITY, CHAOS = plan.MODULES["stability"].path, plan.MODULES["chaos"].path


@pytest.mark.parametrize(
    ("selector", "arguments", "collected"),
    [
        ("kg54-64/ordinary", [plan.MODULES["access"].path], plan.MODULES["access"].path),
        ("kg54-64/gcc", [STABILITY, CHAOS], f"{CHAOS}, {STABILITY}"),
        ("kg54-64/gcc", [CHAOS, "-m", plan.LEGS["stability"]], "none"),
    ],
    ids=["too-few", "both-lanes", "nothing"],
)
def test_a_run_that_is_no_leg_of_its_job_is_an_error(selector, arguments, collected):
    run = _collect({plan.JOB_VARIABLE: selector}, *arguments)
    assert run.returncode == pytest.ExitCode.USAGE_ERROR, run.stdout[-3000:]
    said = f"ERROR: {plan.JOB_VARIABLE} {selector}: the modules collected are {collected};"
    assert said in run.stderr


@pytest.mark.parametrize(
    ("given", "named"),
    [
        (["-k", "writers"], "-k"),
        (["--deselect", f"{CHAOS}::test_the_library_survives"], "--deselect"),
        (["--lf"], "--last-failed"),
        (["--ff"], "--failed-first"),
        (["--nf"], "--new-first"),
        (["--sw"], "--stepwise"),
        (["--sw-skip"], "--stepwise"),
        ([f"{CHAOS}::test_the_library_survives_and_keeps_its_counts"], "a test's id"),
    ],
    ids=["k", "deselect", "last-failed", "failed-first", "new-first", "stepwise", "skip", "id"],
)
def test_a_run_told_to_take_some_tests_of_its_job_is_an_error(tmp_path, given, named):
    """The modules are all there, so nothing else would say that tests are missing."""
    module = [] if "::" in given[0] else [CHAOS]
    # Not `_collect`: it turns off the cache, and with it the options of the last run's failures.
    options = (*COLLECT, "-o", f"cache_dir={tmp_path}", *module, "-m", plan.LEGS["chaos"], *given)
    job = plan.job("kg313-64", "clang21")
    run = _pytest(_variables(job), *options)
    assert run.returncode == pytest.ExitCode.USAGE_ERROR, run.stdout[-3000:] + run.stderr
    assert f"ERROR: {plan.JOB_VARIABLE} {job.selector}: {named} " in run.stderr
    # By hand the same run is a choice like any other.
    if named == "-k":
        _ids(_pytest({}, *options))


@pytest.mark.parametrize("markers", ["", f"{plan.LEGS['chaos']} and not slow"])
def test_a_run_that_selects_by_other_markers_than_its_leg_is_an_error(markers):
    """Every module keeps a test, so the modules alone would not show it."""
    job = plan.job("kg313-64", "clang21")
    run = _collect(_variables(job), CHAOS, "-m", markers)
    assert run.returncode == pytest.ExitCode.USAGE_ERROR, run.stdout[-3000:] + run.stderr
    assert f"ERROR: {plan.JOB_VARIABLE} {job.selector}: -m {markers!r} is not how" in run.stderr


@pytest.mark.parametrize(
    ("selector", "status"),
    [("kg54-64/gcc", pytest.ExitCode.TESTS_FAILED), ("", pytest.ExitCode.OK)],
    ids=["job", "by-hand"],
)
def test_a_skipped_test_makes_a_job_red_and_is_named(tmp_path, selector, status):
    """Run with the lanes' own hook, over tests that start no guest."""
    hook = "from tests.e2e.cov.conftest import pytest_runtest_makereport\n"
    empty = "".join(
        f"@pytest.mark.{marker}\n"
        "@pytest.mark.parametrize('case', [])\n"
        f"def test_no_case_of_{marker}(case): pass\n"
        for marker in LANE_MARKERS
    )
    (tmp_path / "conftest.py").write_text(hook)
    (tmp_path / "test_some.py").write_text(
        "import pytest\n"
        "def test_runs(): pass\n"
        "@pytest.mark.skip(reason='by a mark')\n"
        "def test_marked(): pass\n"
        "def test_inside(): pytest.skip('in its body')\n"
        f"{empty}"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    # Wide enough that no reason is cut.
    environment = {
        plan.JOB_VARIABLE: selector,
        "PYTHONPATH": str(CHECKOUT_ROOT),
        "COLUMNS": "200",
    }
    run = _pytest(environment, "-p", "no:cacheprovider", "-rA", cwd=tmp_path)
    assert run.returncode == status, run.stdout + run.stderr
    # A skip by a mark happens before the test starts, which pytest reports as an error.
    failed = dict(re.findall(r"^(?:FAILED|ERROR) \S+::(\S+) - (.*)$", run.stdout, re.MULTILINE))
    if not selector:
        assert failed == {}
        return
    of_the_lanes = {f"test_no_case_of_{marker}[NOTSET]" for marker in LANE_MARKERS}
    assert set(failed) == {"test_marked", "test_inside", *of_the_lanes}
    for why in failed.values():
        assert f"{plan.JOB_VARIABLE} {selector} runs all its tests, and this one" in why
    assert "1 passed" in run.stdout
    assert "by a mark" in run.stdout
    assert "in its body" in run.stdout


# The limits.

LIMITS = {
    # Minutes: ordinary; GCC and Clang of a night; GCC and Clang of the weekly night.
    "kg2616-64": (90, 130, 130, 140, 140),
    "kg2616-32": (90, 130, 130, 140, 140),
    "kg2625-64": (90, 130, 130, 140, 140),
    "kg2625-32": (90, 130, 140, 140, 150),
    "kg2632-64": (90, 140, 140, 150, 150),
    "kg313-64": (90, 130, 130, 160, 160),
    "kg44-64": (90, 140, 140, 150, 150),
    "kg54-64": (90, 160, 140, 170, 150),
    "kg515-64": (90, 150, 150, 160, 160),
    "kg515-32": (90, 140, 140, 150, 150),
    "kg617-64": (90, 170, 150, 180, 160),
}


def _room_s(job: plan.Job) -> int:
    """What a step has besides its legs' own limits, in seconds."""
    return plan.OPEN_S + plan.CLOSE_S + plan.STOP_S * len(job.legs)


def test_the_limits_of_the_jobs():
    found = {
        k: (
            plan.job(k, "ordinary").limit_minutes,
            *(
                plan.job(k, compiler, weekly=weekly).limit_minutes
                for weekly in (False, True)
                for compiler in ("gcc", "clang21")
            ),
        )
        for k in plan.kernels()
    }
    assert found == LIMITS
    # The ordinary tests are the same on both nights.
    assert all(plan.job(k, "ordinary", weekly=True).limit_minutes == found[k][0] for k in found)


@pytest.mark.parametrize("weekly", [False, True])
def test_every_leg_has_twice_its_planned_time_and_each_limit_lies_inside_the_next(
    weekly, pytestconfig
):
    suites_own = int(pytestconfig.getini("timeout"))
    around = plan.SET_UP_MIN + plan.DIAGNOSTICS_MIN + plan.UPLOAD_MIN
    for job in plan.jobs(weekly):
        legs = job.legs
        for leg in legs:
            assert leg.limit_s >= round(2 * 60 * leg.planned_minutes, 3), (job.name, leg.name)
            assert job.test_limit_s + plan.TEARDOWN_S <= leg.limit_s, (job.name, leg.name)
        assert sum(leg.limit_s for leg in legs) + _room_s(job) <= job.step_minutes * 60, job.name
        assert job.step_minutes + around <= job.limit_minutes, job.name
        assert job.limit_minutes % 10 == 0, job.name
        # The ordinary tests name no limit of their own, so the suite's must come first.
        assert job.test_limit_s >= suites_own + 60, job.name


def test_the_plan_holds_what_was_measured_and_what_came_since():
    """The lanes' shares overlap, so together they are planned with more than the measured time."""
    for job in plan.jobs(weekly=False):
        planned = {leg.name: leg.planned_minutes for leg in job.legs}
        measured = plan.TEST_MINUTES[job.kernel][job.part]
        assert sum(planned.values()) >= measured, job.name
        if job.part != "ordinary":
            assert planned["chaos"] == pytest.approx(0.49 * measured)
            # 6.17's longer boots, and the two proofs of the memory check.
            since = {"kg617-64/gcc": 10, "kg617-64/clang21": 1.5, "kg54-64/gcc": 7}
            assert planned["stability"] == pytest.approx(
                0.67 * measured + since.get(job.selector, 0)
            )
    nightly = {j.selector: j.legs[0].planned_minutes for j in plan.jobs(weekly=False)}
    for job in plan.jobs(weekly=True):
        more = 0 if job.part == "ordinary" else 15.5 if job.kernel == "kg313-64" else 5.5
        assert job.legs[0].planned_minutes == pytest.approx(nightly[job.selector] + more)


def test_a_leg_that_is_told_to_stop_has_the_time_the_makefile_gives_it():
    assert f"\nKMODCOV_STOP := --kill-after={plan.STOP_S}s\n" in MAKEFILE


def test_a_lane_test_has_the_smaller_of_its_guests_limit_and_the_jobs(monkeypatch):
    by_hand = lanes.timeout_s("kg617-64"), lanes.timeout_s("kg313-64", "memory")
    assert by_hand == (7200, 7200)
    _ask(monkeypatch, plan.job("kg617-64", "gcc"))
    assert lanes.timeout_s("kg617-64") == plan.job("kg617-64", "gcc").test_limit_s < 3600
    _ask(monkeypatch, plan.job("kg313-64", "gcc", weekly=True))
    assert lanes.timeout_s("kg313-64", "memory") < 3600


def test_the_measured_minutes_cover_every_kernel_and_what_runs_longer_since():
    assert set(plan.TEST_MINUTES) == set(plan.kernels())
    assert all(set(row) == set(plan.PARTS) for row in plan.TEST_MINUTES.values())
    assert set(plan.LONGER_BOOTS_MIN) == set(lanes.OWN_ROUNDS)
