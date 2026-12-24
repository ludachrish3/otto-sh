"""``make ci-local`` runs CI's hostless jobs from ci.yml itself, and its census keeps that true.

``scripts/ci_local.py`` reads ``.github/workflows/ci.yml`` and runs each job's
own steps (docs/contributing.md, "Running CI's jobs locally"). Its census fails
when the workflow holds a job, step, action, expression or condition ci-local
does not account for. The census over the real workflow is the first test
here: a ci.yml edit that ci-local cannot reproduce fails the unit suite, naming
the job and the step. The rest pin the pieces the census leans on, on
synthetic workflows, and the scheduler with a recording double in place of
the steps: nothing here runs a CI job.
"""

import copy
import subprocess
import threading
import time
from pathlib import Path

import pytest

from otto.utils import wait_for
from scripts import ci_local
from scripts.ci_local import CensusError, Context, Unit
from tests._fixtures.paths import CHECKOUT_ROOT

pytestmark = pytest.mark.interpreter_agnostic

_WORKFLOW = ci_local.load_workflow()


def _job(*steps: dict, **extra: object) -> dict:
    return {"runs-on": "ubuntu-latest", "steps": list(steps), **extra}


def _workflow(**jobs: dict) -> dict:
    """The real workflow's skipped jobs, so the census's stale-name checks hold, plus *jobs*."""
    real = _WORKFLOW["jobs"]
    names = {k for k in real if k in ci_local.SKIPPED or k in _NAMED}
    while missing := {n for k in names for n in ci_local.needs_of(real[k])} - names:
        names |= missing  # and what those jobs need, so each `needs:` resolves
    kept = {k: v for k, v in real.items() if k in names}
    return {"env": {"NO_COLOR": "1", "FORCE_COLOR": ""}, "jobs": {**copy.deepcopy(kept), **jobs}}


_NAMED = (
    ci_local.LIGHT_JOBS
    | ci_local.ASSET_BUILDERS
    | ci_local.PRIVATE_TMP
    | {job for job, _ in ci_local.OVERRIDES}
)


# ─── the census over the real workflow ──────────────────────────────────────


def test_the_census_accounts_for_every_job_and_step_of_ci_yml() -> None:
    units = ci_local.census(_WORKFLOW)
    run_jobs = {u.job_id for u in units}
    assert run_jobs.isdisjoint(ci_local.SKIPPED)
    assert run_jobs | set(ci_local.SKIPPED) == set(_WORKFLOW["jobs"])


def test_the_jobs_ci_local_exists_for_are_run_not_skipped() -> None:
    """The hostless jobs a local gate misses (issue #1732) are among what ci-local runs."""
    run_jobs = {u.job_id for u in ci_local.census(_WORKFLOW)}
    assert {
        "tests-primary",
        "repeat-primary",
        "tests",
        "coverage-hostless",
        "lint-python",
        "typecheck-python",
        "docs",
        "api-dump-invariance",
        "host-record",
        "budget-scope",
        "import-budget-delta",
    } <= run_jobs


def test_the_default_plan_is_the_primary_python_and_all_adds_every_leg() -> None:
    primary = ci_local.plan(_WORKFLOW, pythons=[ci_local.PRIMARY])
    everything = ci_local.census(_WORKFLOW)
    assert {u.python for u in primary} == {ci_local.PRIMARY}
    names = {u.name for u in primary}
    assert "tests_hostless_unit-3.10" in names
    assert "tests_changed_repeat_unit-3.10" in names
    assert "docs" in names
    assert not any(name.endswith("-3.14") for name in names)
    assert "tests_hostless_unit-3.14" in {u.name for u in everything}
    assert ci_local.all_minors(everything)[0] == ci_local.PRIMARY


def test_the_docs_job_runs_the_prose_lint_against_the_base() -> None:
    (docs,) = [u for u in ci_local.plan(_WORKFLOW, pythons=["3.10"]) if u.job_id == "docs"]
    ctx = Context(row=docs.row, base="b4se")
    runs = [ci_local.substitute(s.run, ctx) for s in docs.steps if s.kind == "run"]
    assert "uv run nox -s docs" in [r.strip() for r in runs]
    assert any(r.strip() == "make docs-prose BASE=b4se" for r in runs)


def test_budget_scope_reports_host_record_independently(tmp_path: Path) -> None:
    """A host record change need not move the import budget."""
    scope = next(u for u in ci_local.census(_WORKFLOW) if u.job_id == "budget-scope")
    step = next(s for s in scope.steps if s.id == "scope")
    output = tmp_path / "output"
    stubs = """
uv() {
    case "$*" in
        *--budget-eligible*) echo run=false ;;
        *--host-record-eligible*) echo run=true ;;
        *base-tag*) echo v1 ;;
        *) return 1 ;;
    esac
}
git() { echo head; }
"""
    subprocess.run(
        ["bash", "-ec", stubs + step.run],
        env={"CI_LOCAL_BASE": "base", "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    values = ci_local.parse_outputs(output.read_text())
    assert values["run"] == "false"
    assert values["host_record"] == "true"


def test_no_step_ci_local_runs_reaches_for_root() -> None:
    for unit in ci_local.census(_WORKFLOW):
        for step in unit.steps:
            if step.kind == "run":
                assert not ci_local.DENIED.search(step.run), (unit.name, step.label)


# ─── what the census refuses ────────────────────────────────────────────────


def test_a_new_plain_hostless_job_is_run_without_an_edit_here() -> None:
    wf = _workflow(**{"new-lint": _job({"run": "make check-something"}, needs=["gate-admission"])})
    (unit,) = [u for u in ci_local.census(wf) if u.job_id == "new-lint"]
    assert [s.run for s in unit.steps] == ["make check-something"]


@pytest.mark.parametrize(
    ("job", "needle"),
    [
        (_job({"uses": "some/action@v1"}), "some/action@v1"),
        (_job({"run": "echo ${{ secrets.TOKEN }}"}), "secrets.TOKEN"),
        (_job({"run": "true", "if": "github.actor == 'me'"}), "github.actor"),
        (_job({"run": "true", "if": "contains(github.ref, 'x')"}), "contains"),
        (_job({"run": "sudo rm -rf /opt/x"}), "root"),
        (_job({"run": "scripts/ci_drop_unused_apt_sources.sh"}), "root"),
        (_job({"run": "scripts/ci_apt_install.sh unexpected"}), "root"),
        (_job({"run": "true"}, container={"image": "x"}), "container"),
        (_job({"run": "true", "shell": "pwsh"}), "shell"),
        (_job({"run": "true"}, needs=["no-such-job"]), "no-such-job"),
        (_job({"run": "true"}, needs="no-such-job"), "no-such-job"),
        ({"uses": "./.github/workflows/other.yml"}, "uses"),
        (_job({"run": "make web"}), "ASSET_BUILDERS"),
        (_job({"run": "git checkout -q --detach abc"}), "root"),
        (_job({"run": "git reset --hard"}), "root"),
        (_job({"run": 'echo "$GITHUB_REPOSITORY"'}), "GITHUB_REPOSITORY"),
        (
            _job({"run": "true"}, strategy={"matrix": {"python": ["3.10"], "exclude": []}}),
            "exclude",
        ),
        ({"runs-on": "windows-latest", "steps": [{"run": "true"}]}, "Ubuntu"),
        (_job(), "no steps"),
    ],
)
def test_the_census_refuses_what_ci_local_cannot_reproduce(job: dict, needle: str) -> None:
    with pytest.raises(CensusError, match="new-job") as caught:
        ci_local.census(_workflow(**{"new-job": job}))
    assert needle in str(caught.value)


def test_a_workflow_level_value_ci_local_cannot_resolve_fails_the_census() -> None:
    wf = copy.deepcopy(_WORKFLOW)
    wf["env"]["SHA"] = "${{ github.sha }}"
    with pytest.raises(CensusError, match="workflow-level env"):
        ci_local.census(wf)
    wf = copy.deepcopy(_WORKFLOW)
    wf["defaults"] = {"run": {"shell": "sh"}}
    with pytest.raises(CensusError, match="defaults"):
        ci_local.census(wf)


def test_an_actions_version_is_not_read_as_a_python() -> None:
    wf = _workflow(**{"new-job": _job({"uses": "actions/setup-node@v7.3.12"}, {"run": "true"})})
    (unit,) = [u for u in ci_local.census(wf) if u.job_id == "new-job"]
    assert unit.python == ci_local.PRIMARY


def test_the_primary_python_is_the_noxfiles() -> None:
    noxfile = (CHECKOUT_ROOT / "noxfile.py").read_text(encoding="utf-8")
    assert f'PRIMARY_PYTHON = "{ci_local.PRIMARY}"' in noxfile


def test_multi_line_outputs_are_read_as_a_runner_reads_them() -> None:
    text = "a=1\nnotes<<EOF\nline one\nline=two\nEOF\nb=x=y\n"
    assert ci_local.parse_outputs(text) == {"a": "1", "notes": "line one\nline=two", "b": "x=y"}


def test_the_composite_pin_ignores_line_endings() -> None:
    assert ci_local.pin_of(b"a\r\nb\r\n") == ci_local.pin_of(b"a\nb\n")


def test_a_scalar_needs_names_one_job() -> None:
    wf = _workflow(**{"new-job": _job({"run": "true"}, needs="lint-python")})
    (unit,) = [u for u in ci_local.census(wf) if u.job_id == "new-job"]
    assert ci_local.needs_of(unit.job) == ["lint-python"]


def test_an_edited_override_step_fails_the_census_until_it_is_read_again() -> None:
    wf = copy.deepcopy(_WORKFLOW)
    (job_id, key), override = next(iter(ci_local.OVERRIDES.items()))
    (step,) = [s for s in wf["jobs"][job_id]["steps"] if ci_local.step_key(s) == key]
    step["run"] += "\necho one more check\n"
    with pytest.raises(CensusError, match=r"changed in ci\.yml") as caught:
        ci_local.census(wf)
    assert override.pin in str(caught.value)


def test_an_override_whose_step_is_gone_fails_the_census() -> None:
    wf = copy.deepcopy(_WORKFLOW)
    job_id, key = next(iter(ci_local.OVERRIDES))
    wf["jobs"][job_id]["steps"] = [
        s for s in wf["jobs"][job_id]["steps"] if ci_local.step_key(s) != key
    ]
    with pytest.raises(CensusError, match="no longer has"):
        ci_local.census(wf)


def test_a_skipped_job_ci_yml_dropped_fails_the_census() -> None:
    wf = copy.deepcopy(_WORKFLOW)
    del wf["jobs"]["report-failure"]
    with pytest.raises(CensusError, match="report-failure"):
        ci_local.census(wf)


def test_a_changed_composite_action_fails_the_census(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(ci_local.COMPOSITE_PINS, "./.github/actions/hostless-setup", "0" * 12)
    with pytest.raises(CensusError, match="hostless-setup changed"):
        ci_local.census(_WORKFLOW)


def test_the_composite_pin_is_the_action_files_digest() -> None:
    for uses, pin in ci_local.COMPOSITE_PINS.items():
        assert ci_local.pin_of((CHECKOUT_ROOT / uses / "action.yml").read_bytes()) == pin


# ─── conditions, expressions, environment ───────────────────────────────────


@pytest.mark.parametrize(
    ("expr", "failed", "expected"),
    [
        (None, False, True),
        (None, True, False),
        ("always()", True, True),
        ("failure()", False, False),
        ("failure()", True, True),
        ("${{ !cancelled() && github.event_name == 'pull_request' }}", True, True),
        ("github.event_name == 'pull_request'", True, False),
        ("matrix.session == 'tests_hostless_unit'", False, True),
        ("matrix.session == 'tests_hostless_e2e'", False, False),
        ("failure() && github.ref == 'refs/heads/main'", True, False),
        ("needs.budget-scope.outputs.run == 'true'", False, True),
    ],
)
def test_conditions_read_as_github_reads_them(
    expr: "str | None", failed: bool, expected: bool
) -> None:
    ctx = Context(row={"session": "tests_hostless_unit"}, outputs={"budget-scope": {"run": "true"}})
    assert ci_local.condition(expr, ctx, failed=failed) is expected


def test_expressions_resolve_to_the_row_the_base_and_needed_outputs() -> None:
    ctx = Context(
        row={"python": "3.12"}, base="abc123", outputs={"budget-scope": {"base": "abc123"}}
    )
    text = (
        "x-${{ matrix.python }} ${{ github.event.pull_request.base.sha }} "
        "${{ needs.budget-scope.outputs.base }}"
    )
    assert ci_local.substitute(text, ctx) == "x-3.12 abc123 abc123"


def test_the_environment_is_cis_with_the_pull_requests_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_OUTPUT", "/somewhere/else")
    monkeypatch.delenv("CI", raising=False)
    env = ci_local.base_env(_WORKFLOW, "abc123")
    assert env["CI"] == "true"
    assert env["GITHUB_ACTIONS"] == "true"
    assert env["CHANGED_TESTS_RANGE"] == "abc123..HEAD"
    assert env["GITHUB_EVENT_NAME"] == "pull_request"
    assert env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == str(ci_local.DEFAULT_WORKERS)
    assert ci_local.base_env(_WORKFLOW, "abc123", workers=1)["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "1"
    assert ci_local.RUNNER_VARIABLES - {"GITHUB_OUTPUT"} <= set(env)  # GITHUB_OUTPUT: per step
    monkeypatch.setenv("ONLY", "docs")
    assert "ONLY" not in ci_local.base_env(_WORKFLOW, "abc123")
    assert "GITHUB_OUTPUT" not in env
    for name, value in _WORKFLOW["env"].items():
        assert env[name] == str(value), name  # an empty value stays set, and empty


def test_a_unit_runs_its_steps_with_the_jobs_env_and_reads_their_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Steps run under bash -eo pipefail; after a failed step only an `if: always()` one runs."""
    monkeypatch.setattr(ci_local, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ci_local, "OUT_DIR", tmp_path / "out")
    (tmp_path / "out").mkdir()
    job = {"env": {"OTTO_X": "${{ matrix.python }}"}, "outputs": {"o": "${{ steps.s.outputs.k }}"}}
    steps = [
        ci_local.Step(
            label="write",
            kind="run",
            run='echo "k=$OTTO_X-$STEP_Y" >> "$GITHUB_OUTPUT"',
            id="s",
            env={"STEP_Y": "y"},
        ),
        ci_local.Step(
            label="resolved when it runs, not when it is planned",
            kind="run",
            run=(
                'echo "${{ github.event.pull_request.base.sha }}'
                ' ${{ needs.budget-scope.outputs.base }}" > resolved'
            ),
        ),
        ci_local.Step(label="fail", kind="run", run="false | true; exit 3"),
        ci_local.Step(label="after a failure", kind="run", run="touch skipped"),
        ci_local.Step(label="always", kind="run", run="touch always", if_="always()"),
    ]
    unit = Unit("j", "j (3.12)", "3.12", {"python": "3.12"}, job, steps)
    ctx = Context(row=unit.row, base="abc123", outputs={"budget-scope": {"base": "def456"}})
    result = ci_local.run_unit(unit, {"PATH": "/usr/bin:/bin"}, ctx, threading.Event())
    assert result.verdict == "failed"
    assert result.reason == "fail"
    assert result.outputs == {"o": "3.12-y"}
    assert not (tmp_path / "skipped").exists()
    assert (tmp_path / "always").exists()
    assert (tmp_path / "resolved").read_text() == "abc123 def456\n"


def test_the_plan_keeps_expressions_for_the_run_to_resolve() -> None:
    """The census resolves to placeholders; a planned step must never carry one."""
    for unit in ci_local.plan(_WORKFLOW, pythons=["3.10"], base="BASE"):
        for step in unit.steps:
            assert "<budget-scope." not in step.run, (unit.name, step.label)
            assert "BASE=BASE" not in step.run, (unit.name, step.label)


def test_a_step_that_outlives_its_timeout_is_ended_with_its_children(tmp_path: Path) -> None:
    script = f"sleep 60 & echo $! > {tmp_path}/child; wait"
    with (tmp_path / "log").open("w") as out, pytest.raises(subprocess.TimeoutExpired):
        ci_local.bash(script, {"PATH": "/usr/bin:/bin"}, out, 1)
    child = int((tmp_path / "child").read_text())
    wait_for(
        lambda: not Path(f"/proc/{child}").exists(),
        5,
        on_timeout=f"the step's child {child} outlived its process group's end",
    )


def test_a_timed_out_step_that_obeys_sigterm_ends_without_waiting_out_the_grace(
    tmp_path: Path,
) -> None:
    """The step's shell is reaped while waiting: a zombie would hold its group the whole grace."""
    started = time.monotonic()
    with (tmp_path / "log").open("w") as out, pytest.raises(subprocess.TimeoutExpired):
        ci_local.bash("sleep 60 & wait", {"PATH": "/usr/bin:/bin"}, out, 1)
    assert time.monotonic() - started < 1 + ci_local.TERM_GRACE_S / 2


def test_a_step_that_ignores_sigterm_is_killed_after_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci_local, "TERM_GRACE_S", 0.5)
    script = f"trap '' TERM; sleep 60 & echo $! > {tmp_path}/child; wait"
    with (tmp_path / "log").open("w") as out, pytest.raises(subprocess.TimeoutExpired):
        ci_local.bash(script, {"PATH": "/usr/bin:/bin"}, out, 1)
    child = int((tmp_path / "child").read_text())
    assert not Path(f"/proc/{child}").exists()


# ─── artifacts ──────────────────────────────────────────────────────────────


def test_an_uploaded_coverage_file_downloads_where_the_fold_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    units = ci_local.plan(_WORKFLOW, pythons=["3.10"])
    monkeypatch.setattr(ci_local, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ci_local, "ARTIFACTS", tmp_path / "reports/ci-local/artifacts")
    (tmp_path / "reports/coverage").mkdir(parents=True)
    (tmp_path / "reports/coverage/.coverage").write_text("data")
    (leg,) = [u for u in units if u.name == "tests_hostless_unit-3.10"]
    (fold,) = [u for u in units if u.job_id == "coverage-hostless"]
    (up,) = [s for s in leg.steps if s.kind == "upload"]
    (down,) = [s for s in fold.steps if s.kind == "download"]
    up.with_ = {k: ci_local.substitute(v, Context(row=leg.row)) for k, v in up.with_.items()}
    assert ci_local.upload(up, lambda _: None)
    assert ci_local.download(down, lambda _: None)
    folded = tmp_path / "reports/coverage/hostless/coverage-tests_hostless_unit-3.10/.coverage"
    assert folded.read_text() == "data"


def test_a_missing_upload_fails_only_when_the_step_says_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci_local, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ci_local, "ARTIFACTS", tmp_path / "artifacts")
    step = ci_local.Step(label="up", kind="upload", with_={"name": "a", "path": "nothing/*"})
    assert ci_local.upload(step, lambda _: None)
    step.with_["if-no-files-found"] = "error"
    assert not ci_local.upload(step, lambda _: None)


# ─── the scheduler ──────────────────────────────────────────────────────────


def _unit(job_id: str, name: str = "", **job: object) -> Unit:
    return Unit(job_id, name or job_id, "3.10", {}, job, [])


class _Recorder:
    """Stands in for run_unit: records the overlap and answers each job's verdict."""

    def __init__(self, red: "frozenset[str]" = frozenset(), outputs: "dict | None" = None) -> None:
        self.red = red
        self.outputs = outputs or {}
        self.order: "list[str]" = []
        self.live: "set[str]" = set()
        self.overlaps: "list[set[str]]" = []
        self.lock = threading.Lock()
        self.jobs: "dict[str, str]" = {}

    def __call__(self, unit: Unit, env: object, ctx: object, stop: object) -> ci_local.Result:
        with self.lock:
            self.order.append(unit.name)
            self.live.add(unit.name)
            self.overlaps.append({n for n in self.live if self.jobs[n] not in ci_local.LIGHT_JOBS})
        time.sleep(0.02)
        with self.lock:
            self.live.discard(unit.name)
        verdict = "failed" if unit.job_id in self.red else "ok"
        return ci_local.Result(unit, verdict, outputs=self.outputs.get(unit.job_id, {}))


def _schedule(
    monkeypatch: pytest.MonkeyPatch, units: "list[Unit]", recorder: _Recorder, jobs: int = 4
):
    monkeypatch.setattr(ci_local, "run_unit", recorder)
    recorder.jobs = {u.name: u.job_id for u in units}
    return ci_local.Scheduler(units, env={}, base="b", jobs=jobs, say=lambda _: None).run()


def test_a_job_waits_for_what_it_needs_and_is_skipped_when_that_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    units = [
        _unit("tests-primary", "unit-leg"),
        _unit("coverage-hostless", needs=["gate-admission", "tests-primary"]),
        _unit("lint-python", needs=["gate-admission"]),
    ]
    rec = _Recorder(red=frozenset({"tests-primary"}))
    results = {r.unit.job_id: r for r in _schedule(monkeypatch, units, rec)}
    assert results["tests-primary"].verdict == "failed"
    assert results["coverage-hostless"].verdict == "skipped"
    assert results["lint-python"].verdict == "ok"


def test_the_budget_delta_runs_only_when_budget_scope_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def units() -> "list[Unit]":
        return [
            _unit("budget-scope"),
            _unit(
                "import-budget-delta",
                needs=["budget-scope"],
                **{"if": "needs.budget-scope.outputs.run == 'true'"},
            ),
        ]

    off = _schedule(monkeypatch, units(), _Recorder(outputs={"budget-scope": {"run": "false"}}))
    assert [r.verdict for r in off] == ["ok", "skipped"]
    on = _schedule(monkeypatch, units(), _Recorder(outputs={"budget-scope": {"run": "true"}}))
    assert [r.verdict for r in on] == ["ok", "ok"]


def test_heavy_jobs_never_overlap_and_asset_builders_run_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    units = [
        _unit("tests-primary", "a"),
        _unit("tests-primary", "b"),
        _unit("repeat-primary"),
        _unit("docs"),
        _unit("wheel-smoke"),
        _unit("lint-python"),
        _unit("typecheck-python"),
        _unit("check-ts"),
        _unit("after-docs", needs="docs"),
    ]
    rec = _Recorder()
    results = _schedule(monkeypatch, units, rec, jobs=4)
    assert all(r.verdict == "ok" for r in results)
    for live in rec.overlaps:
        assert len(live) <= 1, live
    builders_first = min(rec.order.index("docs"), rec.order.index("wheel-smoke"))
    others = ("a", "b", "repeat-primary", "lint-python", "typecheck-python", "check-ts")
    assert builders_first > max(rec.order.index(n) for n in others)
    assert rec.order.index("after-docs") > rec.order.index("docs")


def test_a_unit_that_can_never_start_is_red_not_a_hang(monkeypatch: pytest.MonkeyPatch) -> None:
    units = [_unit("a", needs="b"), _unit("b", needs="a")]
    results = _schedule(monkeypatch, units, _Recorder())
    assert [r.verdict for r in results] == ["failed", "failed"]


def test_only_pulls_in_the_jobs_a_chosen_job_needs() -> None:
    everything = ci_local.census(_WORKFLOW)
    fold = [u for u in everything if u.job_id == "coverage-hostless"]
    chosen = ci_local.with_needs(fold, everything, ["3.10"])
    assert {u.job_id for u in chosen} == {"coverage-hostless", "tests-primary"}


def test_a_needed_job_runs_even_when_its_python_was_not_chosen() -> None:
    """``PYTHONS=3.14 ONLY=import-budget-delta`` still runs budget-scope, which says whether to."""
    everything = ci_local.census(_WORKFLOW)
    delta = [u for u in everything if u.name == "import-budget-delta (3.14)"]
    chosen = ci_local.with_needs(delta, everything, ["3.14"])
    assert [u.name for u in chosen] == ["budget-scope", "import-budget-delta (3.14)"]


def test_only_refuses_a_name_that_is_no_job(capsys: pytest.CaptureFixture[str]) -> None:
    assert ci_local.main(["--only", "docs,no-such-job", "--list"]) == 2
    assert "no-such-job" in capsys.readouterr().out


# ─── wiring ─────────────────────────────────────────────────────────────────


def test_make_ci_local_runs_this_script_and_says_what_it_skips() -> None:
    makefile = (CHECKOUT_ROOT / "Makefile").read_text(encoding="utf-8")
    (line,) = [ln for ln in makefile.splitlines() if ln.startswith("ci-local:")]
    assert "BusyBox" in line
    assert "dashboard" in line
    assert "bed" in line
    recipe = makefile.split(line, 1)[1].splitlines()[1]
    assert "scripts/ci_local.py" in recipe
